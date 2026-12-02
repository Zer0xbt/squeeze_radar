import { useState } from "react";
import { ExternalLink, Eye, EyeOff, KeyRound, RefreshCw } from "lucide-react";
import type { AiProviderChoice, AiStrategistThesis, UserAiConfig } from "../types/market";

interface AiStrategistPanelProps {
  thesis: AiStrategistThesis | null;
  loading: boolean;
  aiConfig: UserAiConfig;
  onSaveAiConfig: (cfg: UserAiConfig) => void;
  onRunAnalysis: () => void;
}

const PROVIDER_META: Record<
  AiProviderChoice,
  {
    label: string;
    defaultModel: string;
    needsKey: boolean;
    keyUrl?: string;
    keyHint?: string;
  }
> = {
  auto: {
    label: "Auto (Built-in Quant / Server)",
    defaultModel: "",
    needsKey: false,
    keyHint: "Uses server key if configured, otherwise runs built-in Quant Reasoning Engine.",
  },
  openrouter: {
    label: "OpenRouter (Free DeepSeek / Llama)",
    defaultModel: "openrouter/free",
    needsKey: true,
    keyUrl: "https://openrouter.ai/keys",
    keyHint: "Free tier with no credit card required — routes free DeepSeek & Llama models.",
  },
  deepseek: {
    label: "DeepSeek Official (V3 / R1)",
    defaultModel: "deepseek-chat",
    needsKey: true,
    keyUrl: "https://platform.deepseek.com/api_keys",
    keyHint: "Use deepseek-chat (V3) or deepseek-reasoner (R1).",
  },
  groq: {
    label: "Groq (Free Llama 3.3 70B)",
    defaultModel: "llama-3.3-70b-versatile",
    needsKey: true,
    keyUrl: "https://console.groq.com/keys",
    keyHint: "Free high-speed inference tier.",
  },
  gemini: {
    label: "Google Gemini (Free Tier)",
    defaultModel: "gemini-2.5-flash",
    needsKey: true,
    keyUrl: "https://aistudio.google.com/apikey",
    keyHint: "Free Google AI Studio key.",
  },
  openai: {
    label: "OpenAI",
    defaultModel: "gpt-4o-mini",
    needsKey: true,
    keyUrl: "https://platform.openai.com/api-keys",
    keyHint: "Standard OpenAI API key.",
  },
  ollama: {
    label: "Ollama (Local Free, No Key)",
    defaultModel: "deepseek-r1:8b",
    needsKey: false,
    keyUrl: "https://ollama.com",
    keyHint: "Runs locally via http://localhost:11434 (e.g. ollama pull deepseek-r1:8b).",
  },
  quant_reasoning_engine: {
    label: "Built-in Quant Engine (Offline)",
    defaultModel: "",
    needsKey: false,
    keyHint: "Deterministic microstructure reasoning with zero external API calls.",
  },
};

export function AiStrategistPanel({
  thesis,
  loading,
  aiConfig,
  onSaveAiConfig,
  onRunAnalysis,
}: AiStrategistPanelProps) {
  const [showConfig, setShowConfig] = useState(false);
  const [draft, setDraft] = useState<UserAiConfig>(aiConfig);
  const [showKey, setShowKey] = useState(false);

  const meta = PROVIDER_META[draft.provider];
  const hasUserKey = Boolean(aiConfig.apiKey.trim()) || aiConfig.provider === "ollama";

  const handleOpenConfig = () => {
    setDraft(aiConfig);
    setShowConfig((s) => !s);
  };

  const handleProviderChange = (provider: AiProviderChoice) => {
    setDraft({
      provider,
      model: PROVIDER_META[provider].defaultModel,
      apiKey: provider === aiConfig.provider ? aiConfig.apiKey : "",
    });
  };

  const handleSave = (e: React.FormEvent) => {
    e.preventDefault();
    onSaveAiConfig({
      provider: draft.provider,
      model: draft.model.trim(),
      apiKey: draft.apiKey.trim(),
    });
    setShowConfig(false);
  };

  const handleClear = () => {
    const reset: UserAiConfig = { provider: "auto", apiKey: "", model: "" };
    setDraft(reset);
    onSaveAiConfig(reset);
    setShowConfig(false);
  };

  return (
    <div className="panel p-5 flex flex-col gap-4 h-full">
      <div className="flex flex-wrap items-center justify-between gap-2 hairline-b pb-3">
        <div>
          <h3 className="text-xs font-semibold text-[var(--text-primary)]">
            AI Microstructure Strategist
          </h3>
          <p className="text-[11px] text-[var(--text-muted)]">
            Quant thesis grounded in 4-venue metrics &amp; 20d edge
          </p>
        </div>

        <div className="flex items-center gap-2">
          {thesis && (
            <span className="text-[10px] font-mono-num text-[var(--text-muted)]">
              {thesis.engine_mode.replaceAll("_", " ")}
            </span>
          )}
          <button
            type="button"
            onClick={handleOpenConfig}
            className="flex items-center gap-1.5 px-2.5 py-1.5 rounded-md panel-subtle hover:bg-[var(--bg-hover)] text-[11px] font-medium text-[var(--text-primary)] transition cursor-pointer"
            title="Configure DeepSeek, OpenRouter, Groq, Gemini, or local Ollama"
          >
            <KeyRound className="w-3 h-3" />
            <span>{hasUserKey ? "Key Active" : "AI Key"}</span>
          </button>
          <button
            type="button"
            onClick={onRunAnalysis}
            disabled={loading}
            className="flex items-center gap-1.5 px-3 py-1.5 rounded-md bg-[var(--text-primary)] text-[var(--bg-panel)] hover:opacity-90 disabled:opacity-50 text-xs font-medium transition cursor-pointer"
          >
            <RefreshCw className={`w-3 h-3 ${loading ? "animate-spin" : ""}`} />
            {loading ? "Analyzing..." : "Refresh Thesis"}
          </button>
        </div>
      </div>

      {showConfig && (
        <form onSubmit={handleSave} className="panel-subtle rounded-md p-3.5 space-y-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="font-semibold text-[var(--text-primary)]">
              Bring Your Own Free AI Key (Browser-Only)
            </span>
            {meta.keyUrl && (
              <a
                href={meta.keyUrl}
                target="_blank"
                rel="noreferrer"
                className="inline-flex items-center gap-1 text-[11px] font-medium underline text-[var(--text-primary)]"
              >
                Get free key <ExternalLink className="w-3 h-3" />
              </a>
            )}
          </div>

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
            <div>
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">Provider</label>
              <select
                value={draft.provider}
                onChange={(e) => handleProviderChange(e.target.value as AiProviderChoice)}
                className="w-full panel px-2.5 py-1.5 text-xs text-[var(--text-primary)] focus:outline-none"
              >
                {Object.entries(PROVIDER_META).map(([key, info]) => (
                  <option key={key} value={key}>
                    {info.label}
                  </option>
                ))}
              </select>
            </div>

            <div>
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">Model ID</label>
              <input
                value={draft.model}
                onChange={(e) => setDraft({ ...draft, model: e.target.value })}
                placeholder={meta.defaultModel || "Auto"}
                disabled={draft.provider === "auto" || draft.provider === "quant_reasoning_engine"}
                className="w-full panel px-2.5 py-1.5 text-xs font-mono-num text-[var(--text-primary)] placeholder:text-[var(--text-muted)] disabled:opacity-50 focus:outline-none"
              />
            </div>
          </div>

          {meta.needsKey && (
            <div>
              <label className="block text-[10px] text-[var(--text-muted)] mb-1">
                API Key (saved only in your browser localStorage)
              </label>
              <div className="relative">
                <input
                  type={showKey ? "text" : "password"}
                  value={draft.apiKey}
                  onChange={(e) => setDraft({ ...draft, apiKey: e.target.value })}
                  placeholder="Paste API key..."
                  className="w-full panel pl-2.5 pr-8 py-1.5 text-xs font-mono-num text-[var(--text-primary)] placeholder:text-[var(--text-muted)] focus:outline-none"
                />
                <button
                  type="button"
                  onClick={() => setShowKey((v) => !v)}
                  className="absolute right-2 top-1.5 text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                >
                  {showKey ? <EyeOff className="w-3.5 h-3.5" /> : <Eye className="w-3.5 h-3.5" />}
                </button>
              </div>
            </div>
          )}

          {meta.keyHint && <p className="text-[11px] text-[var(--text-muted)]">{meta.keyHint}</p>}

          <div className="flex items-center justify-end gap-2 pt-1">
            <button
              type="button"
              onClick={handleClear}
              className="px-2.5 py-1 rounded panel text-[11px] text-[var(--text-secondary)] hover:bg-[var(--bg-hover)] cursor-pointer"
            >
              Reset Default
            </button>
            <button
              type="submit"
              className="px-3 py-1 rounded bg-[var(--text-primary)] text-[var(--bg-panel)] text-[11px] font-medium hover:opacity-90 cursor-pointer"
            >
              Save &amp; Run Thesis
            </button>
          </div>
        </form>
      )}

      {!thesis ? (
        <div className="py-10 text-center text-xs text-[var(--text-muted)]">
          {loading ? "Synthesizing microstructure thesis..." : "Click Refresh Thesis to analyze."}
        </div>
      ) : (
        <div className="space-y-4">
          {thesis.fallback_note && (
            <div className="px-3 py-1.5 rounded-md panel-subtle text-[11px] text-amber-600 dark:text-amber-400">
              {thesis.fallback_note}
            </div>
          )}
          <div className="flex items-start justify-between gap-4">
            <div>
              <div className="text-sm font-semibold text-[var(--text-primary)]">{thesis.headline}</div>
              <p className="text-xs text-[var(--text-secondary)] mt-1 leading-relaxed">
                {thesis.regime_diagnosis}
              </p>
            </div>
            <span
              className="px-2 py-0.5 rounded text-[11px] font-mono-num font-semibold shrink-0"
              style={{
                backgroundColor:
                  thesis.bias === "SHORT_SQUEEZE"
                    ? "var(--bull-soft)"
                    : thesis.bias === "LONG_SQUEEZE"
                      ? "var(--bear-soft)"
                      : "var(--bg-subtle)",
                color:
                  thesis.bias === "SHORT_SQUEEZE"
                    ? "var(--bull)"
                    : thesis.bias === "LONG_SQUEEZE"
                      ? "var(--bear)"
                      : "var(--text-secondary)",
              }}
            >
              {thesis.confidence}% CONF
            </span>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 hairline-t text-xs">
            <div className="space-y-2">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Trigger &amp; Invalidation
              </div>
              <p className="text-[var(--text-secondary)] leading-relaxed text-[11px]">
                <strong className="text-[var(--text-primary)] font-medium">Trigger: </strong>
                {thesis.trigger_zone}
              </p>
              <p className="text-[var(--text-secondary)] leading-relaxed text-[11px]">
                <strong style={{ color: "var(--bear)" }} className="font-medium">Invalidation: </strong>
                {thesis.invalidation_level}
              </p>
            </div>

            <div className="space-y-2 md:border-l md:border-[var(--border-hairline)] md:pl-4">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Magnet Targets
              </div>
              <ul className="space-y-1 font-mono-num text-[11px] text-[var(--text-primary)]">
                {thesis.magnet_targets.map((m, i) => (
                  <li key={i} className="truncate" title={m}>
                    • {m}
                  </li>
                ))}
              </ul>
            </div>
          </div>

          <div className="grid grid-cols-1 md:grid-cols-2 gap-4 pt-3 hairline-t text-xs">
            <div className="space-y-1.5">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Trap Warnings
              </div>
              <ul className="space-y-1 text-[var(--text-secondary)] text-[11px]">
                {thesis.trap_warnings.map((w, i) => (
                  <li key={i}>• {w}</li>
                ))}
              </ul>
            </div>

            <div className="space-y-1.5 md:border-l md:border-[var(--border-hairline)] md:pl-4">
              <div className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                Execution Playbook
              </div>
              <ul className="space-y-1 text-[var(--text-secondary)] text-[11px]">
                {thesis.execution_playbook.map((step, i) => (
                  <li key={i}>{step}</li>
                ))}
              </ul>
            </div>
          </div>

          <div className="flex flex-wrap gap-x-4 gap-y-1.5 pt-3 hairline-t text-[10px] font-mono-num text-[var(--text-muted)]">
            {Object.entries(thesis.cited_metrics).map(([k, v]) => (
              <span key={k}>
                {k}: <strong className="text-[var(--text-primary)] font-medium">{v}</strong>
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
