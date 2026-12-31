<div align="center">

<p>
  <img src="assets/ai_pulse_logo.png" width="96" height="96" alt="AI Pulse Logo" />
</p>

<h1>AI Pulse · 每日 AI 灵感雷达</h1>

<p><strong>本地优先的每日 AI 前沿与创意灵感桌面雷达 —— 每天 5 分钟刷完硬核科研突破 + 酷炫创意 AI 应用 + 每周一 AI 复盘周报</strong></p>

<p>
  <strong>简体中文</strong> · <a href="README_EN.md">English</a>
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
  <img src="docs/screenshots/demo.gif" alt="AI Pulse v0.2 10 秒全景演示 — 暗夜墨黑 / 暖纸期刊 / 中英瞬切 / 单卡深度拆解 / 牌组晨读 / 每周简报" width="100%" />
</p>

> **为什么做 AI Pulse？**
> 每天的 AI 信息流同时存在两种痛点：只刷论文太枯燥，只刷社交平台又全是重复搬运和套壳营销号。**AI Pulse** 在你的本机静默并发抓取 7 大高质量信源，自动跨源归并同一项目的论文 / GitHub / Demo / 讨论，过滤套壳噪音，并以 **双轨制（硬核科研 × 创意整活）** 输出每日高信噪比精选与 **每周一 AI 复盘简报**。数据 100% 留在你本地的 SQLite 数据库中，支持 **零 API Key 开箱体验**，也可接入 Gemini / DeepSeek / OpenAI / OpenRouter / Ollama 解锁深度精评与单卡深度拆解。

---

## 界面一览 · Showcase

| Obsidian Ink 暗夜墨黑 · 今日头版焦点 | 全量精选卡片流 & 7 日增速曲线 |
| :---: | :---: |
| <img src="docs/screenshots/daily-dark.png" alt="AI Pulse 今日雷达 — Obsidian Ink 暗夜墨黑主题" width="100%" /> | <img src="docs/screenshots/feed-cards.png" alt="精选卡片流与真实缩略图" width="100%" /> |
| **每周一 AI 复盘简报（自动聚合 Top 10 里程碑）** | **5 分钟晨读牌组模式（`S` 收藏 · `X` 跳过 · `O` 开原链）** |
| <img src="docs/screenshots/weekly-briefing.png" alt="每周 AI 复盘简报" width="100%" /> | <img src="docs/screenshots/morning-deck.png" alt="5 分钟晨读牌组模式" width="100%" /> |
| **Warm Ivory Print 暖纸期刊主题（按 `T` 一键切换）** | **原生英文模式 & 一键原地重译（`中 / EN`）** |
| <img src="docs/screenshots/warm-ivory.png" alt="Warm Ivory Print 暖纸印刷主题" width="100%" /> | <img src="docs/screenshots/daily-en.png" alt="AI Pulse English Mode" width="100%" /> |

---

## 核心亮点 · Key Features

- **7 大信源异步并发采集**
  同时抓取 **GitHub 飙升与 Trending**、**arXiv**、**Hugging Face Daily Papers**、**Hugging Face Spaces**、**Hacker News**、**顶级 Lab 官方 RSS** 与 **X / Bluesky（三档可切换，默认 Tier 0 零费用保底）**，支持真实封面图本地缓存与程序化 SVG 兜底。
- **受限并查集跨源归并 + 枢纽键熔断**
  自动将同一项目的 arXiv 论文、GitHub 仓库、HF Space 试玩与社区讨论归并为单一实体，展示跨平台共振雷达；内置 **Hub-Key 枢纽键熔断** 防止过度合并，并在详情抽屉中支持 **一键拆分误合并**。
- **双轨均衡输出 + 严防信息茧房**
  可在设置台自由拖拽 **Track A（硬核科研与算法）× Track B（创意应用与极客整活）** 输出配比，保留草根高增速黑马名额；不做暗中点击追踪，仅在你主动填写关注方向时给予轻度加权，防止算法信息茧房。
- **两段式省额度 LLM 精评漏斗（多模型通用）**
  - **Pass 1 紧凑初筛** → **Pass 2 深度中文精写**，大幅压缩 Token 与请求次数（免费 Gemini 额度日均消耗 `< 5%`）。
  - 原生支持 **Google Gemini**，并在 OpenAI 兼容模式内置 **4 个一键预设**：**DeepSeek**、**OpenAI**、**OpenRouter** 与 **Ollama 本地完全离线模型**。
  - **零 Key 友好**：未填写任何 API Key 时自动平滑降级为本地规则摘要模式，首次打开即可直接抓取体验。
- **5 分钟晨读牌组模式（Morning Triage Deck）**
  类似 Superhuman / Readwise 的单卡零干扰心流速刷：键盘 `J`/`K` 切换、`S` 收藏并下一张、`X` 标记已读跳过、`O` 新标签打开原链、`Enter` 展开深度拆解抽屉、`Ctrl+K` 全局命令面板、`T` 切换暗夜墨黑 / 暖纸期刊主题。
- **单卡按需深度拆解（Single-Card Deep Dive）**
  在详情抽屉一键触发实时原文拉取（GitHub README / arXiv 元数据 / 技术主页），结构化生成 **核心结论、技术架构拆解、关键创新点、局限与风险提示** 及 **可执行 Quick-Start 复现命令**，结果持久化缓存于本地 SQLite，并支持一键追加至个人笔记。
- **瞬切双语界面（`中 / EN`）+ ~5 秒原地重译**
  顶栏一键切换简体中文 / English 完整界面，点击 **「重译今日 (~5s)」** 即可在不重新抓取网页的前提下将当期精选卡片原地翻译至目标语言，100% 保留收藏、笔记、复现状态、评分与封面图。
- **可视化自定义信源管理器（Custom Source Manager）**
  在「信源监控台 & 设置」中直接增删与启停自定义 **RSS / Atom 订阅**、维护 **GitHub Watchlist 重点追踪仓库** 与 **个人关注主题词**，实时校验防 SSRF 与仓库格式，原子写回配置文件。
- **内置每日定时自动同步 & 每周一 AI 复盘简报**
  无需额外配置系统计划任务，应用常驻后台即按设定时间（默认 `07:30`）静默完成每日增量同步与每周一自动复盘；汇总过去 7 天高信噪比突破生成 **Top 10 里程碑精选榜单**，支持一键导出 UTF-8 Obsidian Markdown 周报与灵感库。
- **本地优先、Windows DPAPI 密钥加密与应用内更新提醒**
  全部抓取记录、个人收藏、复现状态与笔记均存储在本地 SQLite（支持 FTS5 秒级全文检索）；在 Windows 上自动使用系统级 **DPAPI（CurrentUser）** 加密本地 `config/settings.yaml` 中的 API Key 与 Token（零明文落盘），后端默认绑定 `127.0.0.1`、实施 `Host` / CSRF / SSRF 纵深校验，并内置轻量化 **应用内新版本提醒**（每 6 小时静默检查一次，离线自动跳过，详见 [SECURITY.md](SECURITY.md)）。

---

## 快速上手 · Quick Start

### 方式一：下载桌面免安装版（Windows 推荐）

1. 前往 GitHub **[Releases](https://github.com/Frankjies/AI-Pulse/releases)** 页面下载最新的 `AI-Pulse-win-x64.zip`。
2. 解压到任意目录，双击运行 `AI-Pulse.exe`。
3. 首次启动会自动打开桌面窗口 / 本地页面 `http://127.0.0.1:8765`，按页面内的 **2 步引导** 选择「配置模型」或「零 Key 直接试用」，点击 **「立即首次抓取今日真实 AI 信号」** 即可体验！

### 方式二：源码运行（3 行命令）

环境要求：**Python 3.11+**

```bash
git clone https://github.com/Frankjies/AI-Pulse.git && cd AI-Pulse
python -m venv .venv && .\.venv\Scripts\pip install -r requirements.txt
.\.venv\Scripts\python backend/main.py --port 8765
```

> macOS / Linux 用户只需将 `.venv\Scripts\` 替换为 `.venv/bin/` 即可：
> ```bash
> python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
> .venv/bin/python backend/main.py --port 8765
> ```
> 启动后在浏览器访问 `http://127.0.0.1:8765`；Windows 用户也可直接加上 `--desktop` 参数以独立桌面窗体 + 系统托盘模式运行，或运行 `scripts/register_task.ps1` 注册每日 07:30 静默抓取任务。

---

## 模型配置与多服务商指南 · Configuration & Multi-LLM

所有配置均可在界面右上角 / 左侧栏的 **「信源监控台 & 设置」** 中可视化修改并实时测试连通性，无需手写 YAML；如需无界面配置，也可复制 `config/settings.example.yaml` 为 `config/settings.yaml`（已被 `.gitignore` 忽略）或配置环境变量：

| 引擎 / 预设 | 配置入口 | 推荐模型 | 说明 |
| :--- | :--- | :--- | :--- |
| **零 Key 规则模式** | 无需配置 | 本地规则引擎 | 零费用、零注册，开箱即用 |
| **Google Gemini**（默认推荐） | Gemini Tab / `GEMINI_API_KEY` | `gemini-2.5-flash` / `gemini-3-flash-preview` | Google AI Studio 免费额度即可覆盖日常两段漏斗 |
| **DeepSeek** | OpenAI 兼容 → 一键预设 | `deepseek-chat` | `https://api.deepseek.com/v1`，高性价比中文精评 |
| **OpenAI** | OpenAI 兼容 → 一键预设 | `gpt-4o-mini` | `https://api.openai.com/v1`，官方结构化 JSON 稳定 |
| **OpenRouter** | OpenAI 兼容 → 一键预设 | `google/gemini-2.5-flash` | `https://openrouter.ai/api/v1`，聚合多模型随时切换 |
| **Ollama 本地** | OpenAI 兼容 → 一键预设 | `qwen2.5:7b` | `http://127.0.0.1:11434/v1`，完全离线零费用 |

**可选加速项**：
- `GITHUB_TOKEN`：填入无特殊权限的免费 GitHub PAT，可将限额从 60 req/h 提升至 **5,000 req/h** 并解锁精确 24h Star 增量。
- `proxy_url`：支持 HTTP / SOCKS5 代理（留空时自动继承系统环境变量 `HTTPS_PROXY` / `HTTP_PROXY`）。

---

## 运行测试 · Testing

项目包含覆盖采集流水线、跨源并查集、双轨评分、单卡深度拆解、原地双语重译、自定义信源、DPAPI 加密、新手引导、每周简报与安全模糊测试的 **144 项自动化测试**：

```bash
.\.venv\Scripts\python -m pytest -q
```

---

## 更新日志 · Changelog

### `v0.2.2` — 原生主题标题栏、8 步交互式新手引导与更新体验升级
- **Windows 原生标题栏主题同步**：通过 Win32 DWM 接口实时接管窗口标题栏底色与文字颜色（暗夜曜石 `#0A0B0F` ↔ 暖纸象牙白 `#F5F1E8`），告别系统蓝色标题栏违和感，切换日间/夜间模式实时联动变色。
- **8 步交互式聚光灯新手引导**：首次打开自动弹出，逐一高亮指向核心功能按钮；第 8 步自动进入「信源监控台 & 设置」并框出「重看新手教程」入口，完成或跳过后永久不再打扰，主界面保持零多余按钮。
- **应用内更新检测升级**：GitHub Releases 检测超时放宽至 `10s`，托盘常驻每 30 分钟后台自动复查，发现新版弹出轻量 Toast 提示，并在设置页新增「版本与更新 · 手动检查更新」卡片。
- **桌面端细节修复**：修复未全屏窄窗口下顶栏搜索框文字换行溢出（单行平滑省略 + 窄屏自动隐藏冗余快捷键徽标）；为 `index.html` 增加 `Cache-Control: no-store`，彻底消除 WebView2 升级或热更新时的旧缓存问题。

### `v0.2.1` — DeepSeek 与精评流水线稳定性加固
- **实时批进度条（`72% → 89%`）**：初筛批次合并提速约 33%，每完成一批实时刷新进度与批号，告别精评阶段长时间定格。
- **快速熔断与明确原因提示**：遇 `HTTP 401/402（余额不足）/403/404` 或连续 3 批超时立即熔断并平滑切换本地规则摘要，同时在界面弹出清晰原因说明。
- **国内大模型 API 代理异常自动直连**：对 `api.deepseek.com` 等国内端点，若代理连接/超时失败自动切换无代理直连重试，并兼容 `deepseek-reasoner`。

---

## 路线图 · Roadmap

- [x] 7 大信源异步并发采集、受限并查集归并与枢纽键熔断
- [x] 双轨（硬核科研 × 创意整活）四维评分与两段式省额度 LLM 漏斗
- [x] 多服务商一键预设（Gemini / DeepSeek / OpenAI / OpenRouter / Ollama）与零 Key 降级
- [x] 5 分钟晨读牌组模式、Obsidian Ink / Warm Ivory Print 双主题（含 Windows 原生标题栏联动）、`Ctrl+K` 命令面板
- [x] 内置每日定时自动同步 & 每周一 AI 复盘简报 + SQLite FTS5 本地灵感库与 Markdown 导出
- [x] 双语界面瞬切（`中 / EN`）+ ~5 秒当期卡片原地重译
- [x] 单卡按需深度拆解（架构 + 风险 + 复现命令）与可视化自定义 RSS / GitHub Watchlist 管理器
- [x] Windows DPAPI 本地密钥加密保护、首次 8 步聚光灯新手引导与应用内 Release 更新检查
- [ ] Tauri v2 跨平台原生轻量安装包（Windows / macOS / Linux）

---

## 参与贡献与开源协议 · Contributing & License

欢迎提交 Issue 或 Pull Request！新增信源适配器与提交规范请阅读 [CONTRIBUTING.md](CONTRIBUTING.md)。

本项目基于 [MIT License](LICENSE) 开源。
