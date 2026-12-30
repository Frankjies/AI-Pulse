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
  <img src="https://img.shields.io/badge/Tests-100%2B%20Passing-3CC496?style=flat-square" alt="100+ Tests" />
  <img src="https://img.shields.io/badge/License-MIT-E0B863?style=flat-square" alt="MIT License" />
</p>

</div>

---

<p align="center">
  <img src="docs/screenshots/daily-dark.png" alt="AI Pulse Daily Radar — Obsidian Ink Dark Theme" width="100%" />
</p>

> **Why AI Pulse?**
> Keeping up with AI usually forces an ugly trade-off: reading raw paper dumps feels dry, while scrolling social feeds buries real breakthroughs under reposts and wrapper hype. **AI Pulse** runs locally on your machine, concurrently crawls 7 high-signal sources, merges duplicate mentions of the same project across arXiv / GitHub / Hugging Face / HN / Bluesky, filters low-effort slop, and delivers a balanced **Dual-Track Daily Radar** (Hardcore Research × Creative & Playable Builds) plus an automated **Monday Weekly Briefing**. Everything lives in your local SQLite database — try it immediately with **zero API keys**, or plug in Gemini, DeepSeek, OpenAI, OpenRouter, or local Ollama for rich editorial summaries.

---

## Showcase

| Curated Signal Grid & 7-Day Star Sparklines | Automated Monday Weekly AI Briefing |
| :---: | :---: |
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
- **Monday Weekly AI Briefing & Obsidian Vault Export**
  Automatically compiles the past 7 days into key trend insights and a **Top 10 Milestones** edition every Monday, with one-click UTF-8 Markdown export for both the Weekly Briefing and your local **SQLite FTS5 Inspiration Vault**.
- **Local-First Privacy & Security Hardening**
  Binds to `127.0.0.1` by default, enforces Host header validation, protects thumbnail downloads against SSRF and oversized responses, strictly validates external URLs and escapes rendered content in the UI, and keeps secrets strictly inside your local git-ignored `config/settings.yaml` or environment variables (see [SECURITY.md](SECURITY.md)).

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

AI Pulse ships with **100+ automated tests** covering ingestion, Union-Find canonicalization, dual-track scoring, weekly briefings, end-to-end API routes, and security/fuzzing checks:

```bash
python -m pytest -q
```

---

## Roadmap

- [x] 7-source async ingestion, bounded Union-Find deduplication & hub-key circuit breaker
- [x] Dual-track scoring engine & two-pass quota-saving LLM funnel
- [x] One-click multi-provider presets (Gemini / DeepSeek / OpenAI / OpenRouter / Ollama) & zero-key fallback
- [x] 5-minute Morning Triage Deck, dual editorial themes, `Ctrl+K` Command Palette
- [x] Automated Monday Weekly Briefing + SQLite FTS5 Vault & Obsidian Markdown export
- [ ] Bilingual UI switcher (English / Chinese in-app toggle)
- [ ] Pluggable community adapters & custom RSS / Subreddit feed manager
- [ ] Native Tauri v2 cross-platform installers (Windows / macOS / Linux)

---

## Contributing & License

Contributions are welcome! Please check [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines on adding new ingestion adapters, running tests, and keeping PRs secret-free.

Licensed under the [MIT License](LICENSE).
