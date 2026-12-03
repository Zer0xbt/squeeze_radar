# SqueezeRadar AI — Multi-Venue Derivatives Microstructure & Short-Squeeze Intelligence Terminal

**SqueezeRadar AI** is a real-time, multi-exchange crypto derivatives microstructure terminal that aggregates live market data across **Binance Futures, Bybit Linear, OKX Perpetual Swaps, and Hyperliquid (on-chain)** — requiring **zero exchange API keys** — to detect trapped leverage, estimate untouched liquidation magnet clusters, validate signal edge via a causal historical event-study backtester, and synthesize actionable trade theses.

### Light Mode (Default)
![SqueezeRadar AI Light Mode](docs/screenshots/light.png)

### Dark Mode
![SqueezeRadar AI Dark Mode](docs/screenshots/dark.png)

### Project Walkthrough Deck
> **[View SqueezeRadar AI — How I Built It (4-Slide PDF)](docs/screenshots/walkthrough.pdf)** — A 2-minute walkthrough covering the 4-venue public data pipeline, three-layer architecture, signal & backtesting pipeline, and trading desk impact.

---

## Why SqueezeRadar AI Goes Beyond Standard Coinglass Dashboards

| Limitation of Typical Tools | How SqueezeRadar AI Solves It |
| :--- | :--- |
| **Single-exchange or opaque metrics** | Normalizes & weights **4 live venues** (Binance, Bybit, OKX, Hyperliquid) for Open Interest, 8h-normalized Funding (scaling 1h/4h/8h schedules accurately), Mark-Index Basis, and Cross-Venue Dispersion. |
| **Black-box liquidation heatmaps** | Explicit **Timeframe-Adaptive Liquidation Cluster Model** (`15m` tactical `10x–100x` up to `1d` macro `2x–20x`) anchored to volume & OI-expansion impulses, **with Swept-Liquidity Decay** so already-wiped price levels are automatically down-weighted. |
| **No orderbook context** | Integrates live **L2 Orderbook Depth (±1% / ±2%) & Ask-Vacuum Ratio** to measure whether thin resting ask liquidity above a short liquidation cluster makes an explosive squeeze mechanically likely. |
| **Raw numbers with zero historical proof** | Includes a **Causal 20-Day Event-Study Backtester** that reconstructs historical 3-factor proxy scores bar-by-bar (no lookahead, non-overlapping 12h windows, net of 10 bps round-trip fees) to report **Hit Rate, MFE/MAE, Profit Factor, and Edge vs. Random Baseline**. |
| **Generic LLM prompt wrappers** | Uses a transparent **6-Factor Quant Scoring Engine (0–100)** first, then feeds exact cited metrics + synchronized backtest stats into an **AI Microstructure Strategist** (supports Gemini/OpenAI via `.env`, plus an offline **Deterministic Quant Reasoning Engine** fallback). |

---

## Architecture

```
┌─────────────────────────────────────────────────────────────────────────┐
│                    LIVE PUBLIC EXCHANGE FEEDS (No Keys)                 │
│  Binance Futures REST+WS  │  Bybit v5 REST+WS  │  OKX v5 REST+WS  │ HL  │
└──────────────┬────────────┴─────────┬──────────┴─────────┬────────┴──┬──┘
               │                      │                    │           │
               ▼                      ▼                    ▼           ▼
┌─────────────────────────────────────────────────────────────────────────┐
│                FastAPI Async Aggregator & WebSocket Hub                 │
│  • Symbol & unit normalization (1000PEPE / kPEPE / PEPE-USDT-SWAP)      │
│  • Rate-limit-safe tiered TTL caches & Bybit klines/orderbook fallback  │
│  • Multi-venue live liquidation tape ring buffer (BN / BB / OKX WS)     │
└──────────────┬───────────────────────────────────────────┬──────────────┘
               │                                           │
               ▼                                           ▼
┌────────────────────────────────────┐   ┌────────────────────────────────┐
│       Quant Microstructure         │   │   AI Microstructure Strategist │
│  1. Liquidation Cluster + Decay    │   │  • Gemini / OpenAI JSON mode   │
│  2. Orderbook Vacuum & Walls       │──▶│  • Deterministic Quant Engine  │
│  3. 6-Factor Squeeze Scorer (0-100)│   │    fallback (zero API key req) │
│  4. Causal 20d Event Backtester    │   └────────────────┬───────────────┘
└──────────────┬─────────────────────┘                    │
               └───────────────────┬──────────────────────┘
                                   ▼
┌─────────────────────────────────────────────────────────────────────────┐
│          React + TypeScript + Tailwind + TradingView Charts UI          │
│  • Light-first Terminal with Live Dark Mode Toggle                      │
│  • Full Binance USDT-M Scanner (Pinned BTC/ETH, Vol Rank, Top-25 Deep)  │
│  • 1000-Bar Chart (15m/1h/4h/1d) + NMS-Spaced Liq Magnet Overlays       │
│  • Liquidation Ladder, Causal 20d Backtester & Live Multi-Venue Tape    │
└─────────────────────────────────────────────────────────────────────────┘
```

---

## Two-Tier Full-Market Scanner (400+ Perpetuals, Zero Rate-Limit Bans)

1. **Dynamic Discovery (`/fapi/v1/exchangeInfo`, cached 1h):** Automatically discovers all active `TRADING` Binance USDT-M `PERPETUAL` contracts and dynamically normalizes `1000*` / `1000000*` contracts (e.g., `1000SATSUSDT`, `1000RATSUSDT`, `1000PEPEUSDT`).
2. **Tier 1 (Batch All 400+ Contracts):** Aggregates batch 24h tickers, funding rates, mark-index basis, and Bybit/OKX/Hyperliquid OI across the entire market in a handful of batch requests to compute `volume_24h_usd` and fast Tier-1 crowding scores.
3. **Tier 2 (Top 25 Deep Microstructure):** Automatically selects `BTC`, `ETH`, and the top 23 coins by 24h USD volume + extreme `|funding|` for full 6-factor scoring (klines, 15m OI history, cached funding/L-S ratios, L2 orderbook depth, and liquidation clusters). Clicking **any** of the 400+ markets runs deep microstructure + backtesting + AI analysis on demand.

---

## Quantitative Methodology

### 1. Dual-Sided Squeeze Score (`0–100`)
Both **Short Squeeze Score** (upside forced-buyback risk) and **Long Flush Score** (downside liquidation risk) are scored on a standardized `15m` microstructure baseline across 6 orthogonal components:
1. **Funding Crowding (`0–26`)**: Normalized 8h OI-weighted funding magnitude + trailing funding Z-score (missing venue prints are excluded cleanly).
2. **OI Buildup Pressure (`0–22`)**: 1h and 4h Open Interest surges occurring while price stalls (trapped leverage accumulating).
3. **Taker / CVD Flow (`0–18`)**: 1h Taker Buy/Sell Ratio & 4h Cumulative Volume Delta slope detecting passive absorption.
4. **Cluster Proximity Fuel (`0–16`)**: Distance and OI-normalized size of nearest untouched liquidation cluster relative to 4h ATR.
5. **Orderbook Vacuum (`0–10`)**: `Bid Depth (1%) / Ask Depth (1%)` ratio showing asymmetric liquidity thinness.
6. **Cross-Venue & Whale Divergence (`0–8`)**: Funding dispersion in bps across venues + symmetric log-ratio of Top Trader vs. Global Retail L/S positioning.

### 2. Timeframe-Adaptive Liquidation Cluster & Swept-Decay Estimator
* Adapts lookback window, price envelope, and leverage tiers to chart timeframe (`15m`: `10x–100x` ±14%, `1h`: `5x–50x` ±26%, `4h`: `3x–25x` ±45%, `1d`: `2x–20x` ±72%).
* **Swept-Decay Filter**: Performs an $O(N)$ forward scan of subsequent bars' highs/lows—if price has already wicked through a projected liquidation level, its weight decays by 90% so the terminal highlights **fresh, untouched liquidity magnets**.

---

## Tech Stack

* **Backend:** Python 3.11+, FastAPI, Uvicorn, `httpx`, `websockets`, `numpy`, Pydantic v2
* **Frontend:** React 19, TypeScript, Vite, Tailwind CSS v4, TradingView `lightweight-charts` v5, Lucide Icons
* **Testing:** `pytest`, `pytest-asyncio`

---

## Quick Start

### What You Need (Prerequisites)

| Requirement | Minimum Version | macOS Install | Windows Install | Linux (Ubuntu / Debian) |
| :--- | :--- | :--- | :--- | :--- |
| **Git** | Any | `brew install git` | `winget install Git.Git` | `sudo apt install -y git` |
| **Python** | `3.11+` | `brew install python@3.11` | `winget install Python.Python.3.11` | `sudo apt install -y python3 python3-venv python3-pip` |
| **Node.js & npm** | `Node 20+` | `brew install node` | `winget install OpenJS.NodeJS.LTS` | `curl -fsSL https://deb.nodesource.com/setup_20.x \| sudo -E bash - && sudo apt install -y nodejs` |

> **Exchange & AI Keys:** No exchange API keys are needed (uses live public Binance, Bybit, OKX & Hyperliquid feeds). For AI, **no key is required** (the built-in Quant Reasoning Engine works immediately out of the box), or click **"AI Key"** right inside the **AI Microstructure Strategist** panel in the web UI to paste any free-tier key (**OpenRouter `openrouter/free`**, **DeepSeek**, **Groq**, **Google Gemini**, or local **Ollama**) without editing `.env`.

---

### All-In-One Single Command (Clone + Install + Run Everything)

**macOS / Linux:**
```bash
git clone https://github.com/Zer0xbt/squeeze_radar.git && cd squeeze_radar && (cd backend && $(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3) -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -r requirements.txt && cp .env.example .env) && (cd frontend && npm install && npm run build) && chmod +x scripts/dev.sh && ./scripts/dev.sh
```

**macOS / Linux (if already cloned):**
```bash
cd squeeze_radar && (cd backend && $(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3) -m venv .venv && .venv/bin/pip install --upgrade pip && .venv/bin/pip install -r requirements.txt && cp .env.example .env) && (cd frontend && npm install && npm run build) && chmod +x scripts/dev.sh && ./scripts/dev.sh
```
Open **http://localhost:5173** (or **http://localhost:8000**).

**Windows (PowerShell):**
```powershell
git clone https://github.com/Zer0xbt/squeeze_radar.git; cd squeeze_radar; python -m venv backend\.venv; .\backend\.venv\Scripts\python -m pip install --upgrade pip; .\backend\.venv\Scripts\pip install -r backend\requirements.txt; copy backend\.env.example backend\.env; cd frontend; npm install; npm run build; cd ..\backend; .\.venv\Scripts\uvicorn app.main:app --host 0.0.0.0 --port 8000
```
Open **http://localhost:8000** (serves both the built UI and the API/WebSocket server).

---

### Step-by-Step Setup (If You Prefer Separate Terminals)

#### 1. Clone the Repository
```bash
git clone https://github.com/Zer0xbt/squeeze_radar.git
cd squeeze_radar
```

#### 2. Start Backend (Terminal 1)

macOS / Linux:
```bash
cd backend
$(command -v python3.13 || command -v python3.12 || command -v python3.11 || command -v python3) -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
cp .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Windows (PowerShell):
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
pip install -r requirements.txt
copy .env.example .env
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

#### 3. Start Frontend (Terminal 2)
```bash
cd frontend
npm install
npm run dev
```

Open **http://localhost:5173** in your browser.

> **Cloud Deployment Note:** Deploy the backend in a **non-US region** (e.g., Frankfurt or Singapore on Render/Railway/Fly.io) to avoid `fapi.binance.com` HTTP 451 US geo-blocks (and even on US hosts, Bybit klines/orderbook fallback keeps charts operational). Because FastAPI serves `frontend/dist`, the entire app runs cleanly from one URL.

---

## Running Tests & Verification

Backend unit & API tests (macOS / Linux):
```bash
cd backend && .venv/bin/pytest -v
```

Backend unit & API tests (Windows PowerShell):
```powershell
cd backend; .\.venv\Scripts\pytest -v
```

Frontend TypeScript check & production build:
```bash
cd frontend && npm run build
```

---

## Key API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/health` | Service health, tracked asset count, buffered live liquidations |
| `GET` | `/api/scanner` | Two-tier multi-venue squeeze radar across all active USDT-M perps (`?refresh=true` forces poll) |
| `GET` | `/api/asset/{base}` | Deep microstructure snapshot, timeframe-adaptive clusters, L2 orderbook walls, 1000-bar candles (`?interval=15m\|1h\|4h\|1d`) |
| `GET` | `/api/backtest/{base}` | Causal 20-day event study (`?direction=SHORT_SQUEEZE\|LONG_SQUEEZE&threshold=40&lookback_days=20`) |
| `POST` | `/api/analyze/{base}` | Synthesize structured AI Microstructure Trade Thesis (`?direction=...&threshold=40`) |
| `GET` | `/api/liquidations` | Buffered real-time liquidations from Binance, Bybit & OKX |
| `WS` | `/api/ws/live` | Live streaming WebSocket pushing scanner refreshes and sub-second liquidation events |
