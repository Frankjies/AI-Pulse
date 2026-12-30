# Contributing to AI Pulse

Thank you for your interest in contributing to **AI Pulse**! Whether you're adding a new ingestion adapter, improving scoring heuristics, polishing the UI, or tightening tests, we appreciate your help.

---

## 1. Local Development Setup

```bash
git clone https://github.com/Frankjies/AI-Pulse.git
cd AI-Pulse
python -m venv .venv

# Windows
.\.venv\Scripts\pip install -r requirements.txt
# macOS / Linux
.venv/bin/pip install -r requirements.txt
```

Copy `config/settings.example.yaml` to `config/settings.yaml` (git-ignored) if you want custom local settings, or use environment variables (`GEMINI_API_KEY`, `OPENAI_API_KEY`, `GITHUB_TOKEN`, `X_API_KEY`).

Run the local server:

```bash
# Windows
.\.venv\Scripts\python backend/main.py --port 8765
# macOS / Linux
.venv/bin/python backend/main.py --port 8765
```

---

## 2. Adding a New Ingestion Adapter

All source adapters live under `backend/ingest/` and share the base structures in `backend/ingest/base.py`:

1. **Create your adapter module** in `backend/ingest/<source>_adapter.py`.
2. **Use async HTTP with safe timeouts** (`httpx.AsyncClient`), respecting `proxy_url` from settings and handling network failures gracefully without crashing the pipeline.
3. **Return normalized raw item records** compatible with `backend/ingest/base.py` (canonical URLs, title, excerpt/abstract, timestamps, source metadata, and optional thumbnail URL).
4. **Register the adapter** in `backend/pipeline/runner.py` so it runs concurrently with existing sources and reports per-source health telemetry (`status`, `items_count`, `duration_ms`, `error`).
5. **Preserve security & anti-slop invariants**:
   - Never bypass CAPTCHAs, login walls, or rate limits.
   - Validate external URLs (`http://` / `https://` only) and avoid leaking local filesystem paths.
6. **Add unit tests** with mocked HTTP responses (no live network required during `pytest`) under `tests/`.

---

## 3. Running Tests & Verification

Before opening a pull request, make sure the full test suite passes:

```bash
# Backend unit, pipeline, weekly, E2E, and security/fuzz tests
python -m pytest -q
```

If you edited `backend/static/index.html`, also verify zero JavaScript syntax errors and DOM ID completeness:

- Extract the `<script>` block and run `node --check`.
- Confirm all `document.getElementById(...)` calls reference existing IDs in `index.html`.
- Keep all external links routed through `safeExternalUrl()`, thumbnail URLs through `safeThumbUrl()`, and dynamic strings escaped with `escHtml()` / `escAttr()`.

---

## 4. Keep Pull Requests Clean & Secret-Free

**NEVER commit secrets, personal data, or local runtime state:**

- Do **not** commit `config/settings.yaml`, `.env`, API keys (`AIza...`, `sk-...`, `ghp_...`), cookies, or local proxy credentials.
- Do **not** commit `data/ai_pulse.db`, cached thumbnails under `data/`, or personal screenshots containing tokens or local user paths.
- Keep commits focused, concise, and clearly described.

---

## 5. Pull Request Checklist

- [ ] `pytest -q` passes locally with zero failures.
- [ ] Any UI changes pass `node --check` with zero missing DOM IDs.
- [ ] `git diff` / `git status` verified free of API keys, `config/settings.yaml`, and `data/ai_pulse.db`.
- [ ] Docs (`README.md` / `README_EN.md`) updated if user-facing behavior or config keys changed.
