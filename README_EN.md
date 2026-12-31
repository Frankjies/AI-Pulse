<div align="center">

<p>
  <img src="assets/ai_pulse_logo.png" width="96" height="96" alt="AI Pulse Logo" />
</p>

<h1>AI Pulse · Daily AI Discovery Radar</h1>

<p><strong>A local-first desktop radar for daily AI breakthroughs &amp; creative builds — triage hardcore research, playable demos, and an automated Monday Weekly Briefing in 5 minutes a day.</strong></p>

<p>
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

<p>
  <img src="https://img.shields.io/badge/Python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.11+" />
  <img src="https://img.shields.io/badge/FastAPI-Local%20Engine-009688?style=flat-square&logo=fastapi&logoColor=white" alt="FastAPI" />
  <img src="https://img.shields.io/badge/SQLite-FTS5%20Vault-003B57?style=flat-square&logo=sqlite&logoColor=white" alt="SQLite FTS5" />
  <img src="https://img.shields.io/badge/Tests-144%20Passing-3CC496?style=flat-square" alt="144 Passing Tests" />
  <img src="https://img.shields.io/badge/Version-v0.2.2-7C6AF6?style=flat-square" alt="v0.2.2" />
  <img src="https://img.shields.io/badge/License-MIT-E0B863?style=flat-square" alt="MIT License" />
</p>

</div>

---

<p align="center">
  <img src="docs/screenshots/demo.gif" alt="AI Pulse v0.2 10-Second Visual Tour — Obsidian Ink, Warm Ivory Print, Bilingual Switch, Single-Card Deep Dive, Morning Deck & Weekly Briefing" width="100%" />
</p>

> **Why AI Pulse?**
> Keeping up with AI usually forces an ugly trade-off: reading raw paper dumps feels dry, while scrolling social feeds buries real breakthroughs under reposts and wrapper hype. **AI Pulse** runs locally on your machine, concurrently crawls 7 high-signal sources, merges duplicate mentions of the same project across arXiv / GitHub / Hugging Face / HN / Bluesky, filters low-effort slop, and delivers a balanced **Dual-Track Daily Radar** (Hardcore Research × Creative & Playable Builds) plus an automated **Monday Weekly Briefing**. Everything lives in your local SQLite database — try it immediately with **zero API keys**, or plug in Gemini, DeepSeek, OpenAI, OpenRouter, or local Ollama for rich editorial summaries and on-demand single-card Deep Dives.

---

## Showcase

| Native English Mode & Instant In-Place Retranslate | Obsidian Ink Dark — Daily Signal Hero |
| :---: | :---: |
| <img src="docs/screenshots/daily-en.png" alt="AI Pulse Daily Radar — Native English Mode" width="100%" /> | <img src="docs/screenshots/daily-dark.png" alt="AI Pulse Daily Radar — Obsidian Ink Dark Theme" width="100%" /> |
| **Curated Signal Grid & 7-Day Star Sparklines** | **Automated Monday Weekly AI Briefing** |
| <img src="docs/screenshots/feed-cards.png" alt="Curated Signal Cards with Cached Thumbnails" width="100%" /> | <img src="docs/screenshots/weekly-briefing.png" alt="Weekly AI Briefing View" width="100%" /> |
| **5-Min Morning Triage Deck (`S` Save · `X` Skip · `O` Open)** | **Warm Ivory Print Editorial Light Theme (Press `T`)** |
| <img src="docs/screenshots/morning-deck.png" alt="5-Minute Morning Triage Deck" width="100%" /> | <img src="docs/screenshots/warm-ivory.png" alt="Warm Ivory Print Light Theme" width="100%" /> |

---

## Key Features

- **7-Source Concurrent Ingestion**
  Asynchronously fetches **GitHub Rising & Trending**, **arXiv**, **Hugging Face Daily Papers**, **Hugging Face Spaces**, **Hacker News**, **Tier-1 AI Lab RSS Feeds**, and **X / Bluesky** (3 selectable tiers, defaulting to zero-cost Tier 0), with local thumbnail caching and procedural SVG art fallback.
- **Bounded Union-Find Deduplication + Hub-Key Circuit Breaker**
  Automatically canonicalizes a project's arXiv paper, GitHub repository, HF Space demo, and community discussions into a single cross-source card with a live resonance radar. A built-in **Hub-Key Circuit Breaker** prevents over-merging, and any merged cluster can be split in one click inside the Inspector Drawer.
- **Dual-Track Balance + Anti-Filter-Bubble Design**
  Tune the ratio between **Track A (Algorithmic & Research)** and **Track B (Creative & Applied Builds)** via a live quota slider while preserving wildcard slots for fast-rising grassroots repos. No hidden click-tracking — personalization only applies to explicit topics you opt into.
- **Two-Pass Quota-Saving LLM Funnel (Multi-Provider)**
  - **Pass 1 compact screening** → **Pass 2 deep editorial synthesis**, keeping daily free-tier Gemini usage under 5%.
  - Supports **Google Gemini** natively plus **4 one-click OpenAI-compatible presets**: **DeepSeek**, **OpenAI**, **OpenRouter**, and **Local Ollama** (100% offline, $0).
  - **Zero-Key Fallback**: works out of the box using deterministic local rule summaries when no API key is configured.
- **5-Minute Morning Triage Deck & Keyboard-First UX**
  Burn through your morning radar distraction-free: `J`/`K` navigate, `S` bookmark & advance, `X` mark read & skip, `O` open source link, `Enter` open the spring slide-over Inspector Drawer, `Ctrl+K` global Command Palette, and `T` instant toggle between *Obsidian Ink* and *Warm Ivory Print*.
- **Single-Card On-Demand Deep Dive (Architecture + Limitations + Repro Commands)**
  Trigger a live, SSRF-guarded fetch of a project's GitHub README, arXiv metadata, or homepage right inside the Inspector Drawer to synthesize a structured **Executive Verdict, Core Architecture Breakdown, Key Innovations, Limitations & Risks**, and runnable **Quick-Start Commands** — cached locally in SQLite with one-click append to your personal notes.
- **Instant Bilingual UI (`中 / EN`) + ~5s In-Place Retranslate**
  Switch the entire workspace between English and Simplified Chinese in one click, and hit **Re-translate (~5s)** to translate today's curated cards in place without re-scraping the web — preserving 100% of bookmarks, notes, reproduction status, scores, and cached thumbnails.
- **Visual Custom Source Manager (RSS, GitHub Watchlist, Focus Topics)**
  Add, toggle, and organize custom **RSS / Atom feeds**, **GitHub Watchlist repositories**, and **Focus Topics** visually inside *Source Monitor & Settings*, backed by strict SSRF/slug validation and atomic YAML persistence.
- **Built-In Daily Auto-Sync Scheduler & Monday Weekly Briefing**
  A lightweight background scheduler automatically triggers your daily sync at your configured `schedule_time` (default `07:30`) and compiles the past 7 days into a **Monday Weekly AI Briefing** with **Top 10 Milestones** and one-click UTF-8 Obsidian Markdown export.
- **Windows DPAPI Local Key Encryption & In-App Update Notifications**
  Binds strictly to `127.0.0.1`, enforces Host/CSRF/SSRF guards, automatically encrypts saved API keys & tokens at rest on Windows via **DPAPI (`CurrentUser`)** (zero plaintext secrets on disk), and checks GitHub Releases every 6 hours for subtle in-app update notifications with graceful offline fallback (see [SECURITY.md](SECURITY.md)).

---

## Quick Start

### Option 1: Portable Windows Release (Recommended)

1. Download the latest `AI-Pulse-win-x64.zip` from GitHub **[Releases](https://github.com/Frankjies/AI-Pulse/releases)**.
2. Extract to any folder and double-click `AI-Pulse.exe`.
3. On first launch, follow the built-in **2-Step Quickstart** on `http://127.0.0.1:8765`: either configure an LLM provider or click **Zero-Key Trial**, then hit **Fetch First Daily Radar**.

### Option 2: Run from Source (3 Commands)

Requires **Python 3.11+**.

```bash
git clone https://github.com/Frankjies/AI-Pulse.git && cd AI-Pulse
python -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python backend/main.py --port 8765
```

> **Windows PowerShell / CMD**: replace `.venv/bin/` with `.\.venv\Scripts\`.
> Open `http://127.0.0.1:8765` in your browser, or pass `--desktop` on Windows to launch the standalone desktop window with system tray support. You can also run `scripts/register_task.ps1` to schedule silent daily syncs at 07:30.

---

## Configuration & Multi-LLM Setup

Everything can be configured visually inside **Source Monitor & Settings** (with a built-in **Test API Connectivity** button). You can also copy `config/settings.example.yaml` to `config/settings.yaml` (git-ignored) or set environment variables:

| Provider / Preset | Setup Entry | Default Model | Notes |
| :--- | :--- | :--- | :--- |
| **Zero-Key Rule Mode** | No setup required | Local rule engine | $0, instant first-run experience |
| **Google Gemini** (Default) | Gemini Tab / `GEMINI_API_KEY` | `gemini-2.5-flash` / `gemini-3-flash-preview` | Free Google AI Studio tier covers daily two-pass funnel |
| **DeepSeek** | OpenAI-Compatible Preset | `deepseek-chat` | `https://api.deepseek.com/v1` — high-value synthesis |
| **OpenAI** | OpenAI-Compatible Preset | `gpt-4o-mini` | `https://api.openai.com/v1` — rock-solid JSON mode |
| **OpenRouter** | OpenAI-Compatible Preset | `google/gemini-2.5-flash` | `https://openrouter.ai/api/v1` — unified multi-model gateway |
| **Ollama (Local)** | OpenAI-Compatible Preset | `qwen2.5:7b` | `http://127.0.0.1:11434/v1` — 100% offline & free |

**Optional Enhancers**:
- `GITHUB_TOKEN`: A standard GitHub Personal Access Token (no special scopes needed) raises the rate limit from 60 req/h to **5,000 req/h** and enables exact 24h GraphQL star deltas.
- `proxy_url`: Optional HTTP/SOCKS5 proxy (falls back to OS `HTTPS_PROXY` / `HTTP_PROXY` automatically).

---

## Running Tests

AI Pulse ships with **144 automated tests** covering ingestion, Union-Find canonicalization, dual-track scoring, on-demand Deep Dive, instant retranslation, custom sources, DPAPI key encryption, guided onboarding, weekly briefings, and security/fuzzing checks:

```bash
python -m pytest -q
```

---

## What's New

### `v0.2.2` — Native Theme Titlebar, 8-Step Spotlight Tour & Upgraded Update Checker
- **Native Windows Titlebar Theme Sync**: Uses Win32 DWM attributes to sync the OS window titlebar seamlessly with *Obsidian Ink* (`#0A0B0F`) and *Warm Ivory Print* (`#F5F1E8`) in real time, overriding system accent color bleed.
- **8-Step Interactive Spotlight Tour**: Automatically guides first-time users through core buttons without cluttering the main workspace; Step 8 navigates directly into *Sources & Settings* and highlights the **Replay Guided Tour** button before persisting completion so it never auto-pops again.
- **Upgraded In-App Update Checker**: Expanded GitHub Releases timeout to `10s`, added 30-minute background re-checks, one-time session Toast notifications, and a manual **Version & Updates · Check for Updates** card inside Settings.
- **Desktop Polish**: Fixed search bar text wrapping on unmaximized windows (single-line ellipsis + responsive shortcut badge hiding) and added `Cache-Control: no-store` on `index.html` to eliminate stale WebView2 cache across upgrades.

### `v0.2.1` — DeepSeek & Stage-2 Pipeline Resilience
- **Live Batch Progress (`72% → 89%`)**: Merged Pass-1 triage batches (~33% faster) and added batch-by-batch progress updates so Stage-2 scoring never appears frozen.
- **Fast-Fail Circuit Breaker & Clear Warnings**: Immediately short-circuits on `HTTP 401/402 (Insufficient Balance)/403/404` or 3 consecutive timeouts, smoothly falling back to local heuristic summaries while surfacing the exact reason in the UI.
- **Automatic Direct-Connect Fallback**: Retries Mainland China LLM endpoints (e.g. `api.deepseek.com`) directly when a local proxy causes connection/read timeouts, plus `deepseek-reasoner` compatibility.

---

## Roadmap

- [x] 7-source async ingestion, bounded Union-Find deduplication & hub-key circuit breaker
- [x] Dual-track scoring engine & two-pass quota-saving LLM funnel
- [x] One-click multi-provider presets (Gemini / DeepSeek / OpenAI / OpenRouter / Ollama) & zero-key fallback
- [x] 5-minute Morning Triage Deck, dual editorial themes (with native Windows titlebar sync), `Ctrl+K` Command Palette
- [x] Built-in daily auto-sync scheduler, Monday Weekly Briefing & SQLite FTS5 Vault + Markdown export
- [x] Instant bilingual UI (`中 / EN`) + ~5s in-place edition retranslation
- [x] Single-card on-demand Deep Dive & visual custom RSS / GitHub Watchlist manager
- [x] Windows DPAPI local key encryption, 8-step first-time spotlight tour & in-app GitHub Release update checks
- [ ] Native Tauri v2 cross-platform installers (Windows / macOS / Linux)

---

## Contributing & License

Contributions are welcome! Please check [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on adding new ingestion adapters, running tests, and keeping PRs secret-free.

Licensed under the [MIT License](LICENSE).
