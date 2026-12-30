# Security Policy

## Local-First Threat Model

**AI Pulse** (`https://github.com/Frankjies/AI-Pulse`) is designed as a **local-first, single-user desktop application**. All fetched signals, SQLite databases (`data/ai_pulse.db`), cached thumbnails, and personal notes remain on your machine with zero telemetry.

Because AI Pulse ingests untrusted external metadata (GitHub repositories, arXiv papers, Hugging Face pages, RSS feeds, and social posts) and serves a local HTTP dashboard, it applies defense-in-depth protections:

- **Loopback-Only Binding & Host Validation**: The FastAPI server binds to `127.0.0.1` by default and enforces `TrustedHostMiddleware` (`127.0.0.1`, `localhost`) to mitigate DNS rebinding.
- **API Key Protection & Log Redaction**:
  - Gemini requests pass keys via the `x-goog-api-key` HTTP header rather than URL query parameters (`?key=...`).
  - A logging redaction filter strips common API key/token patterns (`AIza...`, `sk-...`, `ghp_...`, `github_pat_...`, `Bearer ...`, `x-goog-api-key`, `?key=`) before logs are written to rotating log files.
  - Local secrets are stored in git-ignored `config/settings.yaml` or environment variables and are masked in API responses (`GET /api/system/settings`).
- **CSRF & Cross-Origin Protection**: Mutating `/api/*` endpoints (`POST`, `PUT`, `PATCH`, `DELETE`) verify `Sec-Fetch-Site`, `Origin`, and `Referer` against the active loopback host/port and restrict CORS origins to loopback. Standard defensive headers (`X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`) are attached to responses.
- **SSRF & Media Download Guardrails**: Outbound thumbnail fetching and link expansion validate `http://` / `https://` schemes, block private/loopback/link-local/reserved IP ranges, and enforce strict timeouts and response size limits.
- **XSS & URL Sanitization**: External links are validated on both backend and frontend (`http://` / `https://` only), and dynamic text/attributes in the UI are escaped via `escHtml()` / `escAttr()`.

## Reporting a Vulnerability

If you discover a security vulnerability in AI Pulse, please report it responsibly:

1. **Preferred (Private)**: Open a private report via **GitHub Security Advisories** at `https://github.com/Frankjies/AI-Pulse/security/advisories/new`.
2. **Alternative**: For non-sensitive hardening suggestions, open an issue at `https://github.com/Frankjies/AI-Pulse/issues`.

Please include reproduction steps, affected version or commit hash, and any suggested mitigation. Avoid posting live API keys, personal tokens, or private `config/settings.yaml` files in reports.

---

## 安全说明（中文简述）

**AI Pulse** 采用本地优先架构，默认仅监听 `127.0.0.1` 回环地址，所有数据保存在本地 `data/` 目录且无任何遥测上报。项目内置 `x-goog-api-key` 请求头传参、日志敏感信息自动脱敏、Host/CSRF 校验、缩略图抓取防 SSRF 与大小限制、以及前后端 URL 协议校验与 HTML 转义防护。如发现安全漏洞，请优先通过 [GitHub Security Advisories](https://github.com/Frankjies/AI-Pulse/security/advisories/new) 负责任地私密反馈，切勿在公开 Issue 中附带真实 API Key。
