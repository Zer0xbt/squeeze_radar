"""AI Microstructure Strategist: DeepSeek/OpenRouter/Groq/Gemini/OpenAI/Ollama + deterministic fallback."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import httpx

from app.config import settings
from app.models.schemas import AiStrategistThesis, AssetDetailResponse, EventBacktestResult

logger = logging.getLogger(__name__)

VALID_BIASES = {"SHORT_SQUEEZE", "LONG_SQUEEZE", "NEUTRAL"}


def _strip_json_fences(text: str) -> str:
    # Strip <think>...</think> blocks emitted by reasoning models like deepseek-reasoner / DeepSeek-R1 first
    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL).strip()
    cleaned = re.sub(r"^```(?:json)?\s*", "", cleaned)
    cleaned = re.sub(r"\s*```$", "", cleaned)
    return cleaned.strip()


def _build_quant_prompt_context(detail: AssetDetailResponse, backtest: EventBacktestResult | None) -> dict:
    f = detail.features
    top_short = sorted(
        [c for c in detail.clusters if c.side == "short_liq"],
        key=lambda c: c.estimated_usd,
        reverse=True,
    )[:3]
    top_long = sorted(
        [c for c in detail.clusters if c.side == "long_liq"],
        key=lambda c: c.estimated_usd,
        reverse=True,
    )[:3]

    return {
        "symbol": detail.symbol,
        "price": f.price,
        "regime": f.regime.value,
        "short_squeeze_score": detail.short_squeeze_score,
        "long_squeeze_score": detail.long_squeeze_score,
        "dominant_bias": detail.dominant_bias,
        "oi_total_usd": f.oi_total_usd,
        "oi_change_1h_pct": f.oi_change_1h_pct,
        "oi_change_4h_pct": f.oi_change_4h_pct,
        "weighted_funding_8h_pct": f.weighted_funding_8h_pct,
        "funding_zscore": f.funding_zscore,
        "funding_dispersion_bps": f.funding_dispersion_bps,
        "taker_buy_sell_ratio_1h": f.taker_buy_sell_ratio_1h,
        "cvd_4h_slope": f.cvd_4h_slope,
        "top_trader_ls_ratio": f.top_trader_ls_ratio,
        "global_ls_ratio": f.global_ls_ratio,
        "ask_vacuum_ratio": detail.orderbook.ask_vacuum_ratio,
        "top_short_clusters": [{"price": c.price, "usd": c.estimated_usd, "dist_pct": c.distance_pct} for c in top_short],
        "top_long_clusters": [{"price": c.price, "usd": c.estimated_usd, "dist_pct": c.distance_pct} for c in top_long],
        "backtest_summary": (
            {
                "lookback_days": backtest.lookback_days,
                "score_threshold": backtest.score_threshold,
                "signals": backtest.total_signals,
                "hit_rate_12h_pct": backtest.hit_rate_12h_pct,
                "edge_over_baseline_pct": backtest.edge_over_baseline_pct,
                "avg_return_12h_pct": backtest.avg_return_12h_pct,
                "profit_factor": backtest.profit_factor,
            }
            if backtest
            else None
        ),
    }


def _deterministic_quant_thesis(
    detail: AssetDetailResponse, backtest: EventBacktestResult | None
) -> AiStrategistThesis:
    """Zero-hallucination deterministic microstructure strategist when no external LLM key is set."""
    f = detail.features
    ob = detail.orderbook
    short_clusters = sorted(
        [c for c in detail.clusters if c.side == "short_liq"],
        key=lambda c: c.estimated_usd,
        reverse=True,
    )
    long_clusters = sorted(
        [c for c in detail.clusters if c.side == "long_liq"],
        key=lambda c: c.estimated_usd,
        reverse=True,
    )

    is_short_sq = detail.short_squeeze_score >= detail.long_squeeze_score
    active_score = detail.short_squeeze_score if is_short_sq else detail.long_squeeze_score
    bias = detail.dominant_bias

    def _fmt_px(px: float) -> str:
        return f"${px:,.6f}" if px < 1 else f"${px:,.4f}" if px < 100 else f"${px:,.2f}"

    def _fmt_usd(u: float) -> str:
        return f"${u/1e6:.2f}M" if u >= 1e6 else f"${u/1e3:.0f}K"

    if bias == "SHORT_SQUEEZE":
        headline = f"Short-Squeeze Setup Building on {detail.base} (Score {detail.short_squeeze_score:.0f}/100)"
        primary_targets = short_clusters[:3]
        magnet_targets = [
            f"{_fmt_px(c.price)} (+{c.distance_pct:.2f}% | ~{_fmt_usd(c.estimated_usd)} {c.dominant_leverage} shorts)"
            for c in primary_targets
        ] or ["No dense untouched short cluster nearby"]
        trigger_px = primary_targets[0].price if primary_targets else f.price * (1 + f.atr_4h_pct / 200)
        trigger_zone = (
            f"Break & hold above {_fmt_px(f.price * 1.004)} with taker ratio > 1.05x to ignite first cluster at {_fmt_px(trigger_px)}"
        )
        inval_px = long_clusters[0].price if long_clusters else f.price * (1 - max(1.2, f.atr_4h_pct) / 100)
        inval = f"Sustained 15m close below {_fmt_px(inval_px)} with OI unwinding (-3%+ OI drop) invalidates trapped-short thesis."
        first_target_label = magnet_targets[0].split("|")[0].strip()
        playbook = [
            "1. Confirm trigger: verify 15m volume spike (>1.5x median) & live liquidation tape firing on short-liquidation buyback side.",
            f"2. Scale out 50% at primary cluster ({first_target_label}) where forced buy orders peak.",
            "3. Trail stop behind VWAP / nearest untouched opposing liquidity pocket; respect invalidation unconditionally.",
        ]
    elif bias == "LONG_SQUEEZE":
        headline = f"Crowded-Long Cascade Risk on {detail.base} (Score {detail.long_squeeze_score:.0f}/100)"
        primary_targets = long_clusters[:3]
        magnet_targets = [
            f"{_fmt_px(c.price)} ({c.distance_pct:.2f}% | ~{_fmt_usd(c.estimated_usd)} {c.dominant_leverage} longs)"
            for c in primary_targets
        ] or ["No dense untouched long cluster nearby"]
        trigger_px = primary_targets[0].price if primary_targets else f.price * (1 - f.atr_4h_pct / 200)
        trigger_zone = (
            f"Loss of {_fmt_px(f.price * 0.996)} bid support triggers cascading liquidations toward {_fmt_px(trigger_px)}"
        )
        inval_px = short_clusters[0].price if short_clusters else f.price * (1 + max(1.2, f.atr_4h_pct) / 100)
        inval = f"Reclaim of {_fmt_px(inval_px)} accompanied by rising spot/taker CVD neutralizes flush risk."
        first_target_label = magnet_targets[0].split("|")[0].strip()
        playbook = [
            "1. Confirm trigger: verify 15m breakdown volume (>1.5x median) & live liquidation tape firing on long-liquidation flush side.",
            f"2. Scale out 50% at primary cluster ({first_target_label}) where cascading market sells peak.",
            "3. Trail stop above breakdown VWAP; cover immediately if OI flushes without follow-through.",
        ]
    else:
        headline = f"Balanced Derivatives Microstructure on {detail.base} — Await Leverage Imbalance"
        magnet_targets = [
            *(
                [f"Upside Magnet: {_fmt_px(short_clusters[0].price)} (+{short_clusters[0].distance_pct:.2f}%, {_fmt_usd(short_clusters[0].estimated_usd)})"]
                if short_clusters
                else []
            ),
            *(
                [f"Downside Magnet: {_fmt_px(long_clusters[0].price)} ({long_clusters[0].distance_pct:.2f}%, {_fmt_usd(long_clusters[0].estimated_usd)})"]
                if long_clusters
                else []
            ),
        ] or ["Liquidity evenly distributed"]
        trigger_zone = "Wait for OI 4h Δ > +2.5% paired with funding Z-score |Z| > 1.0 before committing directional size."
        inval = f"Avoid mid-range chop inside ±{f.atr_4h_pct:.2f}% 4h ATR envelope."
        playbook = [
            "1. Stand aside: neither side shows sufficient trapped leverage or funding crowding for asymmetric squeeze edge.",
            "2. Set alerts for funding Z-score crossing ±1.0 paired with 4h OI expansion > +2.5%.",
            "3. Re-evaluate only when price approaches an untouched magnet pocket with orderbook vacuum confirmation.",
        ]

    bt_note = ""
    if backtest and backtest.total_signals > 0:
        bt_note = (
            f" Causal {backtest.lookback_days}d event study (thr ≥ {backtest.score_threshold:.0f}) shows "
            f"{backtest.hit_rate_12h_pct:.1f}% 12h hit rate ({backtest.edge_over_baseline_pct:+.1f}% edge vs baseline, "
            f"PF {backtest.profit_factor:.2f}) across {backtest.total_signals} signals."
        )

    regime_diag = (
        f"{detail.base} is currently in {f.regime.value.replace('_', ' ')} across {len(detail.venues)} venues. "
        f"Aggregate OI stands at {_fmt_usd(f.oi_total_usd)} ({f.oi_change_4h_pct:+.2f}% over 4h) while "
        f"OI-weighted 8h funding is {f.weighted_funding_8h_pct:+.4f}% (Z={f.funding_zscore:+.2f}, cross-venue dispersion {f.funding_dispersion_bps:.2f} bps). "
        f"1h taker buy/sell ratio is {f.taker_buy_sell_ratio_1h:.2f}x with 4h CVD slope {f.cvd_4h_slope:+.3f} and "
        f"orderbook ask-vacuum ratio {ob.ask_vacuum_ratio:.2f}x.{bt_note}"
    )

    warnings: list[str] = []
    if f.funding_dispersion_bps >= 1.5:
        warnings.append(f"High cross-venue funding dispersion ({f.funding_dispersion_bps:.2f} bps) — watch for venue-specific basis snapbacks.")
    if is_short_sq and f.cvd_4h_slope < -0.05:
        warnings.append(f"Negative 4h CVD slope ({f.cvd_4h_slope:+.3f}) indicates passive sellers still absorbing; wait for taker buy confirmation.")
    if not is_short_sq and f.cvd_4h_slope > 0.05:
        warnings.append(f"Positive 4h CVD slope ({f.cvd_4h_slope:+.3f}) shows active dip buying — shorting into spot bids carries squeeze risk.")
    if ob.nearest_ask_wall_price and is_short_sq:
        warnings.append(f"Resting ask wall detected near {_fmt_px(ob.nearest_ask_wall_price)} ({_fmt_usd(ob.nearest_ask_wall_usd)}) — may stall initial breakout.")
    if not warnings:
        warnings.append("Monitor 4h OI delta: if OI collapses before magnet sweep, squeeze fuel is dissipating via organic exits.")

    conf = int(min(92, max(28, round(active_score * 0.95 + (5 if backtest and backtest.edge_over_baseline_pct > 5 else 0)))))

    return AiStrategistThesis(
        symbol=detail.symbol,
        generated_at=int(time.time()),
        engine_mode="quant_reasoning_engine",
        headline=headline,
        bias=bias,
        confidence=conf,
        regime_diagnosis=regime_diag,
        trigger_zone=trigger_zone,
        magnet_targets=magnet_targets,
        invalidation_level=inval,
        trap_warnings=warnings,
        execution_playbook=playbook,
        cited_metrics={
            "OI Total": _fmt_usd(f.oi_total_usd),
            "OI 4h Δ": f"{f.oi_change_4h_pct:+.2f}%",
            "Weighted Funding": f"{f.weighted_funding_8h_pct:+.4f}% (Z={f.funding_zscore:+.2f})",
            "Taker Buy/Sell": f"{f.taker_buy_sell_ratio_1h:.2f}x",
            "Ask Vacuum": f"{ob.ask_vacuum_ratio:.2f}x",
            "Whale vs Retail L/S": f"{f.top_trader_ls_ratio:.2f} vs {f.global_ls_ratio:.2f}",
        },
    )


def _validated_llm_thesis(
    parsed: dict,
    mode: str,
    detail: AssetDetailResponse,
    fallback: AiStrategistThesis,
) -> AiStrategistThesis:
    bias_raw = str(parsed.get("bias", detail.dominant_bias)).upper()
    bias = bias_raw if bias_raw in VALID_BIASES else detail.dominant_bias
    conf_raw = int(parsed.get("confidence", fallback.confidence))
    conf = max(0, min(100, conf_raw))
    return AiStrategistThesis(
        symbol=detail.symbol,
        generated_at=int(time.time()),
        engine_mode=mode,  # type: ignore[arg-type]
        headline=str(parsed.get("headline") or fallback.headline),
        bias=bias,  # type: ignore[arg-type]
        confidence=conf,
        regime_diagnosis=str(parsed.get("regime_diagnosis") or fallback.regime_diagnosis),
        trigger_zone=str(parsed.get("trigger_zone") or fallback.trigger_zone),
        magnet_targets=[str(x) for x in (parsed.get("magnet_targets") or fallback.magnet_targets)],
        invalidation_level=str(parsed.get("invalidation_level") or fallback.invalidation_level),
        trap_warnings=[str(x) for x in (parsed.get("trap_warnings") or fallback.trap_warnings)],
        execution_playbook=[str(x) for x in (parsed.get("execution_playbook") or fallback.execution_playbook)],
        cited_metrics=fallback.cited_metrics,
    )


async def _call_openai_compatible(
    *,
    mode: str,
    url: str,
    api_key: str | None,
    model: str,
    system_prompt: str,
    context: dict,
    detail: AssetDetailResponse,
    fallback: AiStrategistThesis,
    extra_headers: dict[str, str] | None = None,
) -> tuple[AiStrategistThesis | None, str | None]:
    headers = {"Content-Type": "application/json", **(extra_headers or {})}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    payload: dict = {
        "model": model,
        "temperature": 0.2,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": json.dumps(context)},
        ],
    }
    lower_model = model.lower()
    if mode in ("openai", "deepseek", "groq") and "reasoner" not in lower_model and "r1" not in lower_model:
        payload["response_format"] = {"type": "json_object"}
    last_err: str | None = None
    try:
        async with httpx.AsyncClient(timeout=18.0) as client:
            for attempt in range(2):
                r = await client.post(url, headers=headers, json=payload)
                if r.status_code == 200:
                    txt = r.json()["choices"][0]["message"]["content"]
                    parsed = json.loads(_strip_json_fences(txt))
                    return _validated_llm_thesis(parsed, mode, detail, fallback), None
                last_err = f"{mode} ({model}) returned HTTP {r.status_code}"
                logger.warning("%s strategist returned HTTP %s: %s", mode, r.status_code, r.text[:200])
                if r.status_code in (429, 503) and attempt == 0:
                    await asyncio.sleep(0.8)
                    continue
                break
    except Exception as exc:
        last_err = f"{mode} error: {exc}"
        logger.warning("%s strategist failed, trying next provider: %s", mode, exc)
    return None, last_err


async def _call_gemini(
    *,
    api_key: str,
    model: str,
    system_prompt: str,
    context: dict,
    detail: AssetDetailResponse,
    fallback: AiStrategistThesis,
) -> tuple[AiStrategistThesis | None, str | None]:
    models_to_try = [model]
    if model != "gemini-2.5-flash":
        models_to_try.append("gemini-2.5-flash")

    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [{"text": f"{system_prompt}\n\nDATA:\n{json.dumps(context)}"}],
            }
        ],
        "generationConfig": {"responseMimeType": "application/json", "temperature": 0.2},
    }
    last_err: str | None = None
    try:
        async with httpx.AsyncClient(timeout=18.0) as client:
            for m in models_to_try:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{m}:generateContent"
                for attempt in range(3):
                    r = await client.post(url, headers={"x-goog-api-key": api_key}, json=payload)
                    if r.status_code == 200:
                        txt = r.json()["candidates"][0]["content"]["parts"][0]["text"]
                        parsed = json.loads(_strip_json_fences(txt))
                        return _validated_llm_thesis(parsed, "gemini", detail, fallback), None
                    last_err = f"Gemini ({m}) returned HTTP {r.status_code}"
                    logger.warning("Gemini strategist (%s) returned HTTP %s: %s", m, r.status_code, r.text[:200])
                    if r.status_code in (503, 429) and attempt < 2:
                        await asyncio.sleep(0.8 * (attempt + 1))
                        continue
                    break
                if last_err and "404" not in last_err:
                    break
    except Exception as exc:
        last_err = f"Gemini error: {exc}"
        logger.warning("Gemini strategist failed, trying next provider: %s", exc)
    return None, last_err


async def generate_ai_thesis(
    detail: AssetDetailResponse,
    backtest: EventBacktestResult | None,
    provider: str = "auto",
    model_override: str | None = None,
    api_key_override: str | None = None,
    ollama_base_url_override: str | None = None,
) -> AiStrategistThesis:
    """Try UI-specified or env-configured LLM providers (DeepSeek/OpenRouter/Groq/Gemini/OpenAI/Ollama), else quant engine."""
    context = _build_quant_prompt_context(detail, backtest)
    fallback = _deterministic_quant_thesis(detail, backtest)

    if provider == "quant_reasoning_engine":
        return fallback

    system_prompt = (
        "You are an institutional crypto derivatives microstructure strategist. "
        "Given exact live multi-venue derivatives metrics, liquidation cluster levels, orderbook depth vacuum, "
        "and historical event-study backtest stats, produce a concise, strictly grounded JSON trade thesis. "
        "NEVER invent numbers not present in the input JSON. Return ONLY valid JSON with keys: "
        "headline (str), bias ('SHORT_SQUEEZE'|'LONG_SQUEEZE'|'NEUTRAL'), confidence (int 0-100), "
        "regime_diagnosis (str), trigger_zone (str), magnet_targets (list[str]), invalidation_level (str), "
        "trap_warnings (list[str]), execution_playbook (list[str])."
    )

    clean_key = (api_key_override or "").strip() or None
    clean_model = (model_override or "").strip() or None

    # Handle explicit UI-selected provider first
    if provider != "auto":
        if provider == "gemini":
            key = clean_key or settings.gemini_api_key
            if key:
                res, err = await _call_gemini(
                    api_key=key,
                    model=clean_model or settings.gemini_model,
                    system_prompt=system_prompt,
                    context=context,
                    detail=detail,
                    fallback=fallback,
                )
                if res is not None:
                    return res
                if err:
                    fallback.fallback_note = f"{err} — showing Quant Engine fallback"
            return fallback

        provider_endpoints: dict[str, tuple[str, str | None, str, dict[str, str] | None]] = {
            "deepseek": (
                "https://api.deepseek.com/v1/chat/completions",
                clean_key or settings.deepseek_api_key,
                clean_model or settings.deepseek_model,
                None,
            ),
            "openrouter": (
                "https://openrouter.ai/api/v1/chat/completions",
                clean_key or settings.openrouter_api_key,
                clean_model or settings.openrouter_model,
                {"HTTP-Referer": "https://github.com/Zer0xbt/squeeze_radar", "X-Title": "SqueezeRadar AI"},
            ),
            "groq": (
                "https://api.groq.com/openai/v1/chat/completions",
                clean_key or settings.groq_api_key,
                clean_model or settings.groq_model,
                None,
            ),
            "openai": (
                "https://api.openai.com/v1/chat/completions",
                clean_key or settings.openai_api_key,
                clean_model or settings.openai_model,
                None,
            ),
            "ollama": (
                f"{(ollama_base_url_override or settings.ollama_base_url).rstrip('/')}/chat/completions",
                None,
                clean_model or settings.ollama_model or "deepseek-r1:8b",
                None,
            ),
        }
        if provider in provider_endpoints:
            url, key, model, extra_hdrs = provider_endpoints[provider]
            if provider == "ollama" or key:
                res, err = await _call_openai_compatible(
                    mode=provider,
                    url=url,
                    api_key=key,
                    model=model,
                    system_prompt=system_prompt,
                    context=context,
                    detail=detail,
                    fallback=fallback,
                    extra_headers=extra_hdrs,
                )
                if res is not None:
                    return res
                if err:
                    fallback.fallback_note = f"{err} — showing Quant Engine fallback"
        return fallback

    openai_providers: list[tuple[str, str, str | None, str, dict[str, str] | None]] = []
    if settings.deepseek_api_key:
        openai_providers.append(
            ("deepseek", "https://api.deepseek.com/v1/chat/completions", settings.deepseek_api_key, settings.deepseek_model, None)
        )
    if settings.openrouter_api_key:
        openai_providers.append(
            (
                "openrouter",
                "https://openrouter.ai/api/v1/chat/completions",
                settings.openrouter_api_key,
                settings.openrouter_model,
                {"HTTP-Referer": "https://github.com/Zer0xbt/squeeze_radar", "X-Title": "SqueezeRadar AI"},
            )
        )
    if settings.groq_api_key:
        openai_providers.append(
            ("groq", "https://api.groq.com/openai/v1/chat/completions", settings.groq_api_key, settings.groq_model, None)
        )
    if settings.openai_api_key:
        openai_providers.append(
            ("openai", "https://api.openai.com/v1/chat/completions", settings.openai_api_key, settings.openai_model, None)
        )
    if settings.ollama_model:
        base = settings.ollama_base_url.rstrip("/")
        openai_providers.append(("ollama", f"{base}/chat/completions", None, settings.ollama_model, None))

    last_err: str | None = None
    for mode, url, key, model, extra_hdrs in openai_providers:
        res, err = await _call_openai_compatible(
            mode=mode,
            url=url,
            api_key=key,
            model=model,
            system_prompt=system_prompt,
            context=context,
            detail=detail,
            fallback=fallback,
            extra_headers=extra_hdrs,
        )
        if res is not None:
            return res
        last_err = err or last_err

    if settings.gemini_api_key:
        res, err = await _call_gemini(
            api_key=settings.gemini_api_key,
            model=settings.gemini_model,
            system_prompt=system_prompt,
            context=context,
            detail=detail,
            fallback=fallback,
        )
        if res is not None:
            return res
        last_err = err or last_err

    if last_err:
        fallback.fallback_note = f"{last_err} — showing Quant Engine fallback"
    return fallback
