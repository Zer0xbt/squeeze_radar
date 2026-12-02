"""Cross-exchange perpetual symbol and unit-scale normalization with dynamic registry."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VenueSymbolSpec:
    binance: str
    bybit: str
    okx: str
    hyperliquid: str
    binance_scale: float = 1.0
    bybit_scale: float = 1.0
    okx_scale: float = 1.0
    hl_scale: float = 1.0


SPECIAL_SPECS: dict[str, VenueSymbolSpec] = {
    "PEPE": VenueSymbolSpec(
        binance="1000PEPEUSDT",
        bybit="1000PEPEUSDT",
        okx="PEPE-USDT-SWAP",
        hyperliquid="kPEPE",
        binance_scale=1000.0,
        bybit_scale=1000.0,
        okx_scale=1.0,
        hl_scale=1000.0,
    ),
    "BONK": VenueSymbolSpec(
        binance="1000BONKUSDT",
        bybit="1000BONKUSDT",
        okx="BONK-USDT-SWAP",
        hyperliquid="kBONK",
        binance_scale=1000.0,
        bybit_scale=1000.0,
        okx_scale=1.0,
        hl_scale=1000.0,
    ),
    "FLOKI": VenueSymbolSpec(
        binance="1000FLOKIUSDT",
        bybit="1000FLOKIUSDT",
        okx="FLOKI-USDT-SWAP",
        hyperliquid="kFLOKI",
        binance_scale=1000.0,
        bybit_scale=1000.0,
        okx_scale=1.0,
        hl_scale=1000.0,
    ),
    "SHIB": VenueSymbolSpec(
        binance="1000SHIBUSDT",
        bybit="SHIB1000USDT",
        okx="SHIB-USDT-SWAP",
        hyperliquid="kSHIB",
        binance_scale=1000.0,
        bybit_scale=1000.0,
        okx_scale=1.0,
        hl_scale=1000.0,
    ),
}

DYNAMIC_SPECS: dict[str, VenueSymbolSpec] = {}
_REVERSE_DYNAMIC_MAP: dict[str, str] = {}

_STATIC_ALIAS_MAP: dict[str, str] = {
    "1000PEPEUSDT": "PEPE",
    "PEPE-USDT-SWAP": "PEPE",
    "PEPEUSDT": "PEPE",
    "KPEPE": "PEPE",
    "1000BONKUSDT": "BONK",
    "BONK-USDT-SWAP": "BONK",
    "BONKUSDT": "BONK",
    "KBONK": "BONK",
    "1000FLOKIUSDT": "FLOKI",
    "FLOKI-USDT-SWAP": "FLOKI",
    "FLOKIUSDT": "FLOKI",
    "KFLOKI": "FLOKI",
    "1000SHIBUSDT": "SHIB",
    "SHIB1000USDT": "SHIB",
    "SHIB-USDT-SWAP": "SHIB",
    "SHIBUSDT": "SHIB",
    "KSHIB": "SHIB",
}


def _extract_scaled_base(binance_sym: str) -> tuple[str, float]:
    """Parse base ticker and multiplier from Binance symbol (e.g., 1000SATSUSDT -> ('SATS', 1000.0))."""
    s = binance_sym.upper()
    core = s.removesuffix("USDT")
    if core.startswith("1000000") and len(core) > 7:
        return core[7:], 1_000_000.0
    if core.startswith("10000") and len(core) > 5:
        return core[5:], 10_000.0
    if core.startswith("1000") and len(core) > 4:
        return core[4:], 1000.0
    return core, 1.0


def register_binance_symbol(binance_sym: str) -> str:
    """Register any discovered Binance USDT-M perp into the dynamic symbol registry and return its normalized base."""
    s = binance_sym.upper()
    if s in _STATIC_ALIAS_MAP:
        return _STATIC_ALIAS_MAP[s]

    base, scale = _extract_scaled_base(s)
    if base in SPECIAL_SPECS:
        return base

    bybit_sym = s
    okx_sym = f"{base}-USDT-SWAP"
    hl_sym = f"k{base}" if scale == 1000.0 else base
    hl_scale = 1000.0 if scale == 1000.0 else 1.0

    spec = VenueSymbolSpec(
        binance=s,
        bybit=bybit_sym,
        okx=okx_sym,
        hyperliquid=hl_sym,
        binance_scale=scale,
        bybit_scale=scale,
        okx_scale=1.0,
        hl_scale=hl_scale,
    )
    DYNAMIC_SPECS[base] = spec
    _REVERSE_DYNAMIC_MAP[s] = base
    _REVERSE_DYNAMIC_MAP[okx_sym] = base
    _REVERSE_DYNAMIC_MAP[hl_sym.upper()] = base
    return base


def get_spec(base: str) -> VenueSymbolSpec:
    b = base.upper().replace("USDT", "").replace("-SWAP", "").strip("/")
    if b in SPECIAL_SPECS:
        return SPECIAL_SPECS[b]
    if b in DYNAMIC_SPECS:
        return DYNAMIC_SPECS[b]
    return VenueSymbolSpec(
        binance=f"{b}USDT",
        bybit=f"{b}USDT",
        okx=f"{b}-USDT-SWAP",
        hyperliquid=b,
    )


def base_from_venue_symbol(raw_symbol: str) -> str | None:
    s = raw_symbol.upper()
    if s in _STATIC_ALIAS_MAP:
        return _STATIC_ALIAS_MAP[s]
    if s in _REVERSE_DYNAMIC_MAP:
        return _REVERSE_DYNAMIC_MAP[s]
    if s.endswith("-USDT-SWAP"):
        return s.removesuffix("-USDT-SWAP")
    if s.endswith("USDT"):
        base, _ = _extract_scaled_base(s)
        return base
    return s
