# AI Pulse（每日 AI 灵感雷达）产品与技术架构蓝图

> **文档状态**：Architecture Baseline v1.1（已合入独立首席架构与体验评审的全部关键修正）  
> **运行环境**：Windows 10 / 11（本地优先，单机部署）  
> **工程目录**：仓库根目录（`<repo-root>/`）  
> **核心目标**：每天后台静默完成多源抓取、跨平台归并、双轨打分与结构化精炼，让你每天花 **5 分钟** 刷完当天最硬核的算法突破与最好玩的创意 AI 应用。

---

## 1. 产品定位与核心体验设计

### 1.1 为什么现有信息获取方式让人疲惫？

当前追踪 AI 前沿通常面临四重困境：**信息过载、跨平台重复搬运、内容两极化、黑马漏抓**。AI Pulse 不是另一个“把所有网页塞进列表的 RSS 阅读器”，而是一台**本地运行的 AI 信号精炼引擎**。

| 维度 | 传统方式（刷 X / 看 Trending / 订 RSS） | AI Pulse（每日 AI 灵感雷达） |
| :--- | :--- | :--- |
| **去重与视角** | 同一个项目在 X、HN、GitHub、公众号刷到 4 遍，信息支离破碎 | **跨源共振合并**：自动将多平台线索聚合成 1 张「跨平台共振卡」，并用“多源同时爆发”作为高权重信号 |
| **内容平衡** | 刷论文太枯燥，刷 X/Trending 又全是套壳营销号和“震撼发布” | **硬核算法 × 创意整活双轨制**：显式划分双赛道、独立配额，既抓顶级实验室核心突破，也抓用 LLM 做 3D 场景/小游戏/Shader 的酷炫整活 |
| **黑马发现** | 只看 `stars:>1000` 时项目早已过气，早期爆发项目淹没在海量新库中 | **Star 增速（Velocity）+ 建库天数加权**：通过每日本地快照差分，精准捕捉发布 24–72 小时内陡峭飙升的早期黑马 |
| **每日耗时** | 碎片化刷 40–60 分钟，看完记不住重点，也懒得整理 | **5 分钟晨间仪式感**：早 07:30 静默跑完，托盘弹窗直达 Top 15–20 中文精评卡片（含看点、门槛评级、直达链接） |
| **知识沉淀** | 浏览器收藏夹吃灰、推特书签难搜索、容易失效 | **本地灵感库（Local-First Vault）**：全量落盘 SQLite + FTS5 毫秒检索，支持复现笔记、负反馈调优与一键导出 Obsidian Markdown |

### 1.2 核心体验支柱

1. **跨源共振卡（Cross-Source Resonance Card）**  
   当某项成果上午发 arXiv、中午冲上 Hugging Face Daily Papers、下午放出 GitHub 源码、晚上被技术大牛在 X 演示时，AI Pulse 不会推送 4 条重复卡片，而是合并为 **1 张聚合卡**，直观标注 `4 源共振 · 含论文/代码/在线Demo`，并集中展示所有关键入口。
2. **双轨配比与反噪音机制（Dual-Track + Anti-Slop）**  
   - **Track A · 硬核算法与前沿科研（Algorithmic & Research）**：新架构、推理/训练系统算法、多模态与推理范式突破、顶级实验室里程碑工作。
   - **Track B · 创意整活与工程应用（Creative & Applied）**：用 LLM/视觉模型构建交互式 3D 场景、可玩小游戏、生成式 Shader、高巧思 Agent 工作流与极客独立工具。
   - 默认按 **50% / 50%** 配额输出每日精选（支持 UI 滑块随时调节，例如 70/30），并通过规则与 LLM 联合剔除 `awesome-*` 列表、纯 API 套壳聊天框和刷星营销仓。
3. **零摩擦日常流（Zero-Friction Daily Driver）**  
   开机自动在 Windows 系统托盘静默待命，定时任务完成后弹出轻量 Toast 提示。点击托盘图标即刻拉起独立应用窗口，浏览、收藏、标已读或点“不感兴趣”均在本地毫秒响应，无登录墙、无订阅制 SaaS 绑定。

### 1.3 核心信息界面布局规划

```text
+-----------------------------------------------------------------------------------+
| [AI Pulse]  2026-12-29 今日雷达 (18条)   [搜索项目/论文/标签 (Ctrl+K)]   [刷新] [设置] |
+-----------------+-----------------------------------------------------------------+
| 导航栏          | 赛道筛选: [全部 18] [硬核算法 9] [创意应用 9] [多源共振 🔥]       |
|                 | 排序: [综合有趣度 ▼]  [GitHub 飙升速度]  [上手门槛最低]          |
| > 今日雷达      |-----------------------------------------------------------------|
|   飙升黑马榜    | +-------------------------------------------------------------+ |
|   灵感收藏库    | | [Track B · 创意应用] [🔥 3源共振: X + GitHub + HF Space]     | |
|   历史归档      | | 中文标题：Prompt2World — 一句话实时生成可游玩 3D 物理关卡    | |
|   数据源与调优  | | 一句话看点：结合 3DGS 与轻量物理引擎，在单卡 4060 上 12 秒生成 | |
|                 | | 标签: #3D生成 #游戏AI #WebGL   门槛: ★★☆☆☆(在线Demo/本地可跑) | |
| ----------------| | 得分: 91.4 (增速 88 | 创意 96 | 共振 85)   [GitHub][Demo][X] | |
| 今日运行状态    | |                                      [★ 收藏] [已读] [降权] | |
| 源健康: 6/6 OK  | +-------------------------------------------------------------+ |
| 今日耗费: ¥0.09 | +-------------------------------------------------------------+ |
| 上次同步: 07:32 | | [Track A · 硬核算法] [🔥 4源共振: arXiv + HF + GitHub + X]   | |
|                 | | 中文标题：FlashKV-Sparse — 长上下文推理显存直降 78% 的新内核 | |
|                 | | ...                                                         | |
+-----------------+-----------------------------------------------------------------+
```

---

## 2. 整体系统架构设计

### 2.1 分层系统架构图

```mermaid
flowchart TD
    subgraph S1["1. 多源采集层 (Pluggable Ingestion Adapters)"]
        A1["X / Twitter 适配器 (Tier 0 / Tier 1 / Tier 2 可切换)"]
        A2["GitHub 采集器 (Breakout Search + Trending + Star 快照)"]
        A3["arXiv + HF Daily Papers + HF Spaces 采集器"]
        A4["补充源 (Hacker News Algolia + Lab RSS + Reddit)"]
    end

    subgraph S2["2. 规范化与跨源实体归并层 (Canonicalization & Fusion)"]
        B1["URL 展开清洗与强键提取 (github / arxiv / hf / url)"]
        B2["Union-Find 并查集归并 + 双向外链打通"]
        B3["7 天窗口语义相似度去重 + Anti-Slop 噪音过滤"]
    end

    subgraph S3["3. 双阶段漏斗评分与摘要层 (Two-Stage Scoring Funnel)"]
        C1["Stage 1 零成本规则初筛 (约 500 -> Track A 25 + Track B 25)"]
        C2["Stage 2 结构化 LLM 精评摘要 (50 -> Top 15-20)"]
        C3["MMR 多样性重排与每日配额平衡"]
    end

    subgraph S4["4. 本地存储与检索引擎 (Local-First Storage)"]
        D1[("SQLite WAL 核心库 (raw / canonical / snapshots / actions)")]
        D2[("SQLite FTS5 全文检索索引")]
        D3["本地配置 YAML (Watchlist / Tier1 Labs / 权重配置)"]
    end

    subgraph S5["5. 本地服务与 Windows 桌面交互层"]
        E1["FastAPI 本地服务 (127.0.0.1:8765)"]
        E2["现代 Web UI (React + Vite 静态托管)"]
        E3["Windows 桌面壳 (MVP: pystray 托盘 + Edge App模式 / v2: Tauri v2)"]
        E4["调度与通知 (Windows Task Scheduler + APScheduler + Win Toast)"]
    end

    A1 --> B1
    A2 --> B1
    A3 --> B1
    A4 --> B1
    B1 --> B2
    B2 --> B3
    B3 --> D1
    D1 --> C1
    D3 -.-> C1
    C1 --> C2
    C2 --> C3
    C3 --> D1
    D1 --> D2
    D1 <--> E1
    D2 <--> E1
    E1 --> E2
    E2 --> E3
    E4 -.->|"每日 07:30 定时触发"| S1
    E4 -.->|"晨报完成弹窗"| E3
```

### 2.2 每日流水线调度与容错设计

- **幂等、单实例锁与断点续跑**：每次执行生成 `run_id` 记录在 `source_runs` 表中。**Windows Task Scheduler 与托盘内 APScheduler 共享本地进程互斥锁（`data/.pipeline.lock` / Windows Named Mutex）与 `digest_date` 幂等锁**，彻底杜绝开机补跑与托盘定时双重触发。所有采集器独立异步并发运行（`asyncio.gather(..., return_exceptions=True)`），**单源失败完全隔离**（例如 X API 触发限流或 Reddit 临时超时，记录 `WARNING` 并在 UI 状态栏提示，但其余源照常入库并生成当日日报）。
- **网络代理自动感知**：考虑到 Windows 本地开发环境访问 GitHub/X/HF/arXiv 常需代理，`httpx.AsyncClient` 默认读取 `config/settings.yaml` 中的 `proxy_url` 或系统环境变量 `HTTP_PROXY`/`HTTPS_PROXY`，并配置统一重试退避（3 次指数退避，处理 HTTP 429/502/503）。
- **arXiv 周末空窗期平滑处理**：arXiv 周六/周日通常不发布新论文，采集器默认使用 **48h 滑动窗口**（周一早晨自动扩展至 **72h**），通过本地去重表剔除已推送条目，防止周末或周一出现空白。

### 2.3 核心数据库 Schema（SQLite WAL + FTS5）

数据库文件位于 `data/ai_pulse.db`，开启 `PRAGMA journal_mode=WAL;` 与 `PRAGMA foreign_keys=ON;`。

```sql
-- 1. 原始采集明细表（每个源抓到的每一条记录）
CREATE TABLE IF NOT EXISTS raw_items (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    source_type     TEXT NOT NULL,          -- 'x' | 'github' | 'arxiv' | 'hf_paper' | 'hf_space' | 'hn' | 'rss' | 'reddit'
    source_item_id  TEXT NOT NULL,          -- 平台内唯一ID（tweet_id / owner/repo / arxiv_id / hn_id 等）
    url             TEXT NOT NULL,
    canonical_url   TEXT,                   -- 清洗展开后的规范URL
    title           TEXT NOT NULL,
    summary_raw     TEXT,                   -- 摘要 / 推文正文 / README前3KB
    author          TEXT,
    author_handle   TEXT,
    published_at    TEXT NOT NULL,          -- ISO-8601 UTC
    fetched_at      TEXT NOT NULL,
    metrics_json    TEXT NOT NULL,          -- {"stars": 420, "likes": 1200, "upvotes": 85, "comments": 42}
    extracted_keys  TEXT NOT NULL,          -- JSON数组: ["github:foo/bar", "arxiv:2612.12345"]
    canonical_id    TEXT,                   -- 关联归并后的主实体ID
    UNIQUE(source_type, source_item_id)
);

-- 2. 跨源归并后的主项目/论文实体表（UI直接渲染的核心表）
CREATE TABLE IF NOT EXISTS canonical_items (
    canonical_id        TEXT PRIMARY KEY,   -- UUID 或主强键哈希
    digest_date         TEXT NOT NULL,      -- 所属日报日期 YYYY-MM-DD
    primary_title       TEXT NOT NULL,
    title_zh            TEXT,               -- LLM 生成中文标题
    one_liner           TEXT,               -- 一句话看点
    why_it_matters_json TEXT,               -- JSON数组: 2~3条核心价值点
    track               TEXT NOT NULL,      -- 'algorithmic' | 'creative' | 'hybrid'
    sub_tags_json       TEXT,               -- JSON数组: ["3D生成", "推理加速", "Agent"]
    repro_difficulty    INTEGER,            -- 1(即点即玩) ~ 5(多卡科研级)
    repro_note          TEXT,               -- 如 "提供在线 HF Space / 需单卡 16GB 显存"
    read_time_min       INTEGER DEFAULT 3,
    links_json          TEXT NOT NULL,      -- {"github": "...", "arxiv": "...", "demo": "...", "x": "...", "hn": "..."}
    source_types_json   TEXT NOT NULL,      -- ["github", "arxiv", "hf_paper", "x"]
    resonance_count     INTEGER NOT NULL DEFAULT 1,
    -- 四维得分拆解
    score_velocity      REAL DEFAULT 0,
    score_pedigree      REAL DEFAULT 0,
    score_resonance     REAL DEFAULT 0,
    score_llm_algo      REAL DEFAULT 0,
    score_llm_creative  REAL DEFAULT 0,
    slop_penalty        REAL DEFAULT 0,
    score_stage1        REAL DEFAULT 0,
    score_final         REAL DEFAULT 0,
    is_selected         INTEGER DEFAULT 0,  -- 1 表示入选当日 Top 15-20
    llm_model_used      TEXT,
    media_thumb_path    TEXT,               -- 本地缓存的预览缩略图路径（og:image / README首图 / Space封面 / X视频封面）
    merge_audit_json    TEXT,               -- 跨源归并来源与匹配键日志（支持 UI 一键“拆分误合并”）
    created_at          TEXT NOT NULL,
    updated_at          TEXT NOT NULL
);

-- 3. GitHub 仓库每日 Star 快照表（驱动 Velocity 黑马增速计算）
CREATE TABLE IF NOT EXISTS repo_star_snapshots (
    repo_full_name  TEXT NOT NULL,          -- owner/repo (lowercase)
    snapshot_date   TEXT NOT NULL,          -- YYYY-MM-DD
    stars           INTEGER NOT NULL,
    forks           INTEGER NOT NULL,
    open_issues     INTEGER NOT NULL,
    repo_created_at TEXT NOT NULL,
    primary_lang    TEXT,
    PRIMARY KEY (repo_full_name, snapshot_date)
);

-- 4. 用户交互与灵感库状态表（驱动收藏、笔记与 Phase 3 个性化）
CREATE TABLE IF NOT EXISTS user_actions (
    canonical_id    TEXT PRIMARY KEY REFERENCES canonical_items(canonical_id) ON DELETE CASCADE,
    is_read         INTEGER DEFAULT 0,
    is_bookmarked   INTEGER DEFAULT 0,
    repro_status    TEXT DEFAULT 'none',    -- 'none' | 'want_to_try' | 'reproduced'
    feedback        INTEGER DEFAULT 0,      -- +1 喜欢 / 0 无 / -1 不感兴趣(降权同类)
    user_note       TEXT DEFAULT '',
    updated_at      TEXT NOT NULL
);

-- 5. 采集与评估任务运行审计表（成本与健康监控）
CREATE TABLE IF NOT EXISTS source_runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id          TEXT NOT NULL,
    stage           TEXT NOT NULL,          -- 'fetch_github' | 'fetch_x' | 'stage2_llm' 等
    status          TEXT NOT NULL,          -- 'ok' | 'degraded' | 'failed'
    items_count     INTEGER DEFAULT 0,
    duration_ms     INTEGER DEFAULT 0,
    prompt_tokens   INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    est_cost_cny    REAL DEFAULT 0.0,
    error_message   TEXT,
    started_at      TEXT NOT NULL
);

-- 6. SQLite FTS5 全文检索虚拟表（毫秒搜索灵感库与历史日报）
CREATE VIRTUAL TABLE IF NOT EXISTS canonical_items_fts USING fts5(
    canonical_id UNINDEXED,
    primary_title,
    title_zh,
    one_liner,
    sub_tags_text,
    user_note,
    tokenize='unicode61'
);

CREATE INDEX IF NOT EXISTS idx_raw_canonical ON raw_items(canonical_id);
CREATE INDEX IF NOT EXISTS idx_canon_date_selected ON canonical_items(digest_date, is_selected, score_final DESC);
CREATE INDEX IF NOT EXISTS idx_snapshot_date ON repo_star_snapshots(snapshot_date);
```

---

## 3. 多源采集详细实现方案

### 3.1 X (Twitter) 采集的现实难题与三档可切换方案

**工程现实直面**：X 官方 API 的 Free 档几乎无读取能力，Basic 档高达 **$200/月**，完全不适合个人桌面应用；而依赖公开免费 Nitter 镜像的传统方案已大面积失效，高频无头爬虫又面临严厉反爬与账号风控。  
因此，AI Pulse 将 X 采集抽象为统一接口 `BaseSocialAdapter`，提供 **三档可在配置中一键切换的务实方案**：

| 方案档位 | 核心实现机制 | 月费用 | 稳定性 | 账号风险 | 维护成本 | 适用人群 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Tier 0（零费用保底）** | Bluesky 公开 ATProto API（大量 AI 学者同步发帖）+ 精选 AI 周报/博客 RSS + HN/HF 中反向关联的 X 讨论帖 | **$0** | ⭐⭐⭐⭐ | 零风险 | 极低 | MVP 首周零门槛开箱即用 |
| **Tier 1（主力推荐）** | 第三方合规按量读取 API（**TwitterAPI.io** 约 $0.15/1k 推文，或 **Apify** Tweet Scraper Actor），每日定时仅拉取精选 Watchlist 过去 24h 原创帖 | **$1–$5/月** | ⭐⭐⭐⭐⭐ | 零风险（无需个人 Cookie） | 极低 | 日常主力用户（最省心高性价比） |
| **Tier 2（本地会话可选）** | Playwright 复用本地用户登录态的持久 Profile，**严格限频为每日 1–2 次、仅打开 2–3 个预建 X Lists** 读取 DOM；遇到任何验证/风控弹窗立即中止并自动回退 Tier 0 | **$0** | ⭐⭐⭐ | 中（需用非主力观察号，存在触发风控与 ToS 风险） | 中（需适配 X 前端 DOM 变动） | 极客用户、不愿付 API 费且接受偶发降级 |

> **Tier 1 成本核算细节**：维护约 80 个高信噪比 AI 账号（或 3 个 X Lists），每人日均发原创帖约 2–4 条，每日仅需拉取 **~300–600 条** 推文（过滤掉纯 `@reply` 水贴）。按月计算约 **12,000–18,000 条推文**，以 TwitterAPI.io `$0.15 / 1k tweets` 计费，**全月开销约 $1.8–$2.7（约人民币 13–20 元）**，换来完全稳定的结构化 JSON（含展开后的真实外链、点赞/转发/书签数、媒体视频封面图）。

#### 首批建议追踪的 Seed Watchlist（写入 `config/watchlist.yaml`）

| 分类 | 建议账号（Handle） | 捕获价值 |
| :--- | :--- | :--- |
| **科研大牛与前沿学者** | `@karpathy`, `@ylecun`, `@fchollet`, `@DrJimFan`, `@ilyasut`, `@tri_dao`, `@hwchung27`, `@rasbt`, `@emollick`, `@goodfellow_ian`, `@_akhaliq`（每日论文搬运风向标）, `@hardmaru`, `@natolambert`, `@sainingxie` | 第一时间捕捉范式级论文、架构洞察、系统/推理优化突破与高质量论文推荐 |
| **创意应用与独立黑客** | `@simonw`, `@levelsio`, `@goodside`, `@yoheinakajima`, `@swyx`, `@mattshumer_`, `@mckaywrigley`, `@rowancheung`, `@linusekenstam`, `@emilwallner`, `@threejs` 生态及 AI+Shader/Game 活跃独立构建者 | 捕捉用 LLM 生成 3D 世界、可玩小游戏、创意 Agent、极客本地工具与惊艳视觉 Demo |
| **顶级实验室与开源组织** | `@OpenAI`, `@AnthropicAI`, `@GoogleDeepMind`, `@AIatMeta`, `@deepseek_ai`, `@Alibaba_Qwen`, `@huggingface`, `@MistralAI`, `@NVIDIAAI`, `@stanfordnlp`, `@BAIR_Lab`, `@xai`, `@allen_ai` | 权重开源发布、旗舰模型技术报告、官方博客与重磅基准工具一手消息 |

### 3.2 GitHub 飙升与黑马项目捕获方案

**为什么只搜 `stars:>1000` 会错过最有趣的仓库？**  
大量惊艳的创意项目（如单文件 WebGL AI 游戏引擎、全新推理 Kernel、小众神级 MCP/Agent 工具）在爆火前 24–72 小时通常只有 **60–600 stars**；等到破千甚至破万时，往往已被营销号洗过三轮。同时，很多老牌项目发布重大里程碑版本时也会突然单日暴涨 500 stars。

AI Pulse 采用 **「四路捕获 + 本地快照差分 + 反噪音过滤」** 机制：

1. **GitHub REST/GraphQL API（配置免费 Personal Access Token，限额 5,000 req/h）**：
   - **新库黑马探测**：查询 `created:>=<7天前> stars:>=35` 结合领域切片（`topic:llm OR topic:ai OR topic:3d OR topic:diffusion OR topic:agent OR topic:game OR topic:shader OR topic:cuda OR topic:pytorch`）。
   - **近期活跃飙升探测**：查询 `pushed:>=<2天前> stars:150..50000` 按近期更新排序，捕捉发布大版本更新的潜力库。
2. **GitHub Trending 辅助采集**：每日抓取 `github.com/trending`（`since=daily`，覆盖全语言及 Python / TypeScript / Rust / C++ / GLSL），补全未打标准 Topic 的跨界爆款。
3. **本地 Star 快照差分 + GraphQL `starredAt` 精准增量引擎**：
   - 每日将候选池仓库的 `stars`, `forks`, `open_issues` 落库至 `repo_star_snapshots`。
   - **已有昨日快照**：直接精确计算 `delta_24h = stars_today - stars_yesterday`。
   - **首次进入候选池的 Top 候选（无昨日快照，不仅限于第一天，每天都有新发现仓库）**：不再粗暴依赖 `stars / age_days`（否则一周前爆过现已冷却的老库会严重虚高），而是批量调用 **GitHub GraphQL `stargazers(last: 100) { edges { starredAt } }`** 精确回溯过去 24 小时内的真实新增星标数；仅对低优先级候选降级使用估算值。
4. **Anti-Slop 硬规则与反误杀刷星过滤（Stage 1 执行，零 Token 成本）**：
   - **目录/合集过滤**：仓库名或描述命中 `awesome-`, `curated list`, `roadmap`, `interview-questions`, `prompts-list` 且代码文件占比极低（无核心语言 `language IS NULL`）→ 直接剔除。
   - **防误杀刷星识别**：废弃“低 fork/star 比 + 0 issues 即判刷星”的粗暴规则（该规则会精准误杀刚发布 48 小时内的真黑马！）。改为仅对异常暴涨的 Top 候选抽样其最近 30 位 Stargazer 账号画像：**若“注册不满 30 天且公开仓库数为 0”的异常账号占比 ≥ 45%**，才判定为疑似刷星并施加 `-40` 罚分。
   - **空壳与推广号过滤**：拉取 README 前 3KB，若内容少于 150 字符、或包含大量公众号引流/付费课关键词而无技术架构说明 → 直接降权或过滤；同时自动提取并本地缓存 **README 首图 / `og:image` 预览图**供 UI 媒体优先渲染。

### 3.3 arXiv + Hugging Face Daily Papers + 顶级科研实验室方案

1. **Hugging Face Daily Papers（黄金信号源，免费无需 Key）**：
   - 调用 `GET https://huggingface.co/api/daily_papers`，直接拿到当日及近期社区票选最热论文、真实 `upvotes`、关联的 `arXiv ID`、以及作者提交的 GitHub Repo 与在线试玩 Space 链接。
2. **Hugging Face Trending Spaces（Track B 创意宝库）**：
   - 调用 `GET https://huggingface.co/api/spaces?sort=trendingScore&direction=-1&limit=40`，专门捕获可在线直接玩的 3D/音频/视频/交互式小游戏 Demo。
3. **arXiv API（免费公开，礼貌间隔 3 秒/请求）**：
   - 每日查询 `cat:cs.AI OR cat:cs.LG OR cat:cs.CL OR cat:cs.CV OR cat:cs.GR OR cat:cs.RO`（特别纳入 **`cs.GR` 计算机图形学**，极易产出 3D 场景生成、神经渲染、游戏资产生成等兼具硬核算法与视觉震撼的跨界佳作）。
   - 每日原始抓取约 200–350 篇，通过关键词 + 机构/作者白名单 + HF 共振迅速压缩，绝不直接全量丢给 LLM。
4. **重量级团队与机构精准识别（Team Pedigree Resolver）**：
   - arXiv 原生 Atom XML 缺少统一机构字段，采用**三步精准补全**：
     1. 正则扫描摘要/Comment/项目主页 URL（例如包含 `research.google`, `anthropic.com`, `deepseek`, `qwen`, `nvidia`, `meta.com`, `mit.edu`, `stanford.edu`, `berkeley.edu`, `cmu.edu` 或顶级实验室常见作者署名模式）；
     2. 仅对初筛 Top 80 的 arXiv 论文调用 **Semantic Scholar Batch API**（`POST /graph/v1/paper/batch`，免费，单次可查最多 500 篇）或 **OpenAlex API**，获取规范化作者机构（`affiliations`）与通讯作者历史影响力（`hIndex`）；
     3. 匹配 `config/tier1_labs.yaml`（分为 S 级顶尖实验室与 A 级顶校课题组/知名一线学者）给出精确背书分。

### 3.4 其他高信噪比补充源与采集总览

| 数据源 | 接入方式 | 认证/限流 | 每日原始量 | 核心贡献轨道 | 失败降级策略 |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **X / Twitter** | Tier 1 (TwitterAPI.io/Apify) / Tier 0 / Tier 2 | API Key 或免认证 | 300–600 条 | Track A + B（前沿快讯与炫酷演示视频） | 自动切回 Tier 0（Bluesky + RSS） |
| **GitHub** | REST/GraphQL API + Trending 抓取 | 免费 PAT（5000 req/h） | 150–250 仓 | Track B 为主 + Track A 开源实现 | 仅使用 Trending + 本地快照缓存 |
| **HF Daily Papers & Spaces** | 官方公开 REST JSON API | 免认证（建议带免费 HF Token） | 40–80 条 | Track A（高热论文）+ Track B（可玩 Space） | 退回纯 arXiv + GitHub |
| **arXiv** | 官方 Atom Query API | 免认证（3s/req 间隔） | 200–350 篇 | Track A（核心算法突破） | 延迟 1 小时重试或沿用 72h 窗口 |
| **Hacker News** | Algolia Search API (`hn.algolia.com/api/v1`) | 完全免费、免认证 | 30–60 贴 | Track B（重点抓 **`Show HN:`** 与 `points>=60`） | 跳过不阻塞主流程 |
| **顶级 Lab 官方博客** | 标准 RSS / Atom（`feedparser`） | 免认证 | 5–20 篇 | Track A（Anthropic/DeepMind/OpenAI/FAIR/DeepSeek 等一手发布） | 跳过失败单源，保留其余源 |
| **Reddit** | `.rss` 或 OAuth Read-Only API（`r/LocalLLaMA`, `r/MachineLearning`, `r/StableDiffusion`） | 免费 Read-Only | 30–50 贴 | Track A + B（本地模型实测、开源生态一线口碑） | 跳过不阻塞主流程 |

---

## 4. 跨源实体归并、去重与四维「有趣度」评分算法

### 4.1 跨源实体归并引擎（Entity Resolution）

将散落在 X、GitHub、arXiv、HF、HN、Reddit 的同一项目融合成 1 张「跨平台共振卡」，采用**三级归并管道**：

1. **Level 1 · URL 规范化与强键提取（100% 精准）**
   - 对所有外链执行短链展开（如 `t.co` → 真实链接，带本地缓存避免重复请求）、去除跟踪参数（`utm_*`, `ref`, `s`, `t`）、统一小写域名。
   - 提取四类规范化强键（Canonical Keys）：
     - `github:<owner>/<repo>`（剥离 `/blob/main/...`, `/releases`, `.git`）
     - `arxiv:<yymm.nnnnn>`（剥离版本号 `v1`/`v2` 与 `/pdf/` `/abs/` 差异）
     - `hf_space:<owner>/<space>` 与 `hf_model:<owner>/<model>`
     - `web:<host>/<normalized_path>`（针对 `.github.io` 项目主页与顶级 Lab 博客文章页）
2. **Level 2 · 防过度合并的受限并查集（Bounded Union-Find + 枢纽键熔断）**
   - **防“巨型连通分量”铁律**：禁止拿 README/推文里出现的全部外链无差别做传递合并（否则一个引用了十篇论文的框架库、或一条同时链接 `transformers` 与新论文的推文会把十几个不相关项目粘在一起）。
   - **精准建边规则**：每条 `raw_item` 仅允许贡献 **「自身身份键（Self Identity Key）」+「最多 1 条主目标键（Primary Target Key，如推文/HN 首链、论文官方代码仓、仓库顶部显式声明的自身 arXiv 论文）」** 作为合并边。
   - **枢纽键熔断（Hub-Key Circuit Breaker）**：任意强键若在当日出现在 **超过 3 个独立实体** 中（如 `github:huggingface/transformers`、`github:pytorch/pytorch`），自动判定为公共基础设施枢纽键，**严禁参与并查集合并**。
   - **可审计与可撤回**：所有合并边与触发键完整写入 `merge_audit_json`，UI 详情抽屉提供 **「拆分误合并」** 一键回退按钮。
3. **Level 3 · 7 天滑动窗口模糊语义去重**
   - 针对“X 上只贴了录屏视频没放链接，但和某篇论文/开源项目讲的是同一件事”的场景：对剩余独立实体计算标题标准化字符 3-gram Jaccard 相似度 + 关键专有名词（如驼峰词 `FlashKV`, `Prompt2World`）交集；若相似度 `>= 0.85` 或共享罕见项目专有名词且发布时间差 `<= 72h`，合并为同一实体（或在 UI 底部折叠为关联讨论）。

### 4.2 双阶段漏斗架构（Stage 1 规则初筛 → Stage 2 LLM 精评）

```text
每日多源原始采集 (~900–1,400 条)
       │  [URL 清洗 + 三级跨源归并 + 历史已推送去重]
       ▼
候选独立实体池 (~450–650 个)
       │  [Stage 1: 零成本启发式初筛 + Anti-Slop 硬过滤，耗时 < 1 秒，成本 ¥0]
       │  ├── Track A（硬核科研/算法池）：常规 Top 20 + 5 个「野卡名额」（低团队背书 P、高增速 V 的草根黑马）
       │  └── Track B（创意应用/工程池）：常规 Top 20 + 5 个「野卡名额」（低团队背书 P、高增速/创意 V 的独立黑客）
       ▼
高质量候选池 (精确 50 个，双轨各 25 个互不挤压，野卡防止草根神作被第一层误杀)
       │  [Stage 2: 带锚定样例（Anchor Few-Shot）的结构化 LLM 批量精评，每次 5 条共 10 次并发请求，耗时 ~25 秒]
       │  └── 输出: 中文标题 + 一句话看点 + 为什么值得关注 + 创意/算法分 + 套壳罚分 + 复现门槛
       ▼
综合四维总分 + MMR 多样性重排（同实验室/同子标签单日 <= 3 条）
       │
       ▼
今日 AI Pulse 精选日报 (Top 15–20 条：Track A 8–10 条 + Track B 8–10 条)
```

### 4.3 四维「有趣度」具体数学评分公式

所有子维度统一归一化至 $[0, 100]$，确保权重直观且易于在设置页微调。

#### 维度 1：社区动能与增速分 $V \in [0, 100]$（Velocity & Buzz）
- **GitHub 增速子分**（显式奖励年轻黑马仓库，避免被老牌高星库垄断）：
  $$V_{\text{gh}} = \min\!\left(100,\; 11 \cdot \ln(1 + \Delta S_{24h}) + 8 \cdot \ln\!\left(1 + \frac{\Delta S_{24h}}{\max(1,\; \text{age\_days}^{0.6})}\right)\right)$$
  *数值验算*：发布 2 天单日涨 200 星的新黑马 $\rightarrow V_{\text{gh}} = 97.4$；发布 1 天涨 60 星的早期潜力库 $\rightarrow V_{\text{gh}} = 78.1$；发布 3 年（1095 天）的老库单日涨 200 星 $\rightarrow V_{\text{gh}} = 69.4$；老库单日仅涨 5 星 $\rightarrow V_{\text{gh}} = 20.3$。梯度清晰，且后续受 Stage 2 内容质量把关。
- **HF Daily Papers 热度子分**：$V_{\text{hf}} = \min(100,\; 22 \cdot \ln(1 + \text{upvotes}))$（10 赞 ≈ 53 分，40 赞 ≈ 82 分，90+ 赞满分）。
- **X / HN / Reddit 互动子分（含作者基线归一化）**：对 X 推文先计算互动当量 $E_x = \text{likes} + 2.5\cdot\text{retweets} + 3\cdot\text{bookmarks}$，再**按该作者过去 30 天发帖互动中位数 $M_{\text{author}}$ 做基线归一化**（避免大 V 随手一条日常吐槽也拿高分）：
  $$V_x = \min\!\left(100,\; 28 \cdot \ln\!\left(1 + \frac{E_x}{\max(30,\; M_{\text{author}})}\right) + 5.5 \cdot \ln(1 + E_x)\right)$$
  HN 为 $V_{\text{hn}} = \min(100,\; 16 \cdot \ln(1 + \text{points}))$（60 分贴 ≈ 66 分，200 分贴 ≈ 85 分）。
- **多源动能取峰值（避免与跨源共振重复计分）**：因维度 3（$R$）已独立奖励多平台共振，此处直接取各平台动能最大值：
  $$V = \max_i v_i$$

#### 维度 2：团队含金量与背书分 $P \in [0, 100]$（Team Pedigree）
- `95–100`：S 级顶级实验室官方发布或核心论文（OpenAI, Anthropic, DeepMind, Meta FAIR, DeepSeek, Qwen, NVIDIA Research, Mistral, xAI 等）。
- `80–90`：A 级顶校明星实验室（Stanford, MIT, Berkeley BAIR, CMU, ETH, 清华/北大知名 AI 组）或 Seed Watchlist 科研大牛原创/强推。
- `55–75`：知名独立黑客或具备完整评测基准 + 可复现代码 + 在线 Demo 的开源团队。
- `35–50`：匿名/新晋个人开发者（**关键设计**：Track B 中 $P$ 权重仅占 10%，确保绝不因“没有大厂背景”而埋没草根神级创意项目）。

#### 维度 3：跨源共振分 $R \in [0, 100]$（Cross-Source Resonance）
设去重后的独立信息源种类数为 $k$（`x`, `github`, `arxiv`, `hf_paper`, `hf_space`, `hn`, `rss`, `reddit`）：
$$R_{\text{base}} = \begin{cases} 20 & k = 1 \\ 60 & k = 2 \\ 85 & k = 3 \\ 100 & k \ge 4 \end{cases}, \qquad R = \min\!\left(100,\; R_{\text{base}} + 15 \cdot \mathbb{I}[\text{同时含论文/技术报告 + 开源代码 + 可交互Demo}]\right)$$

#### 维度 4：LLM 深度内容分 $L \in [0, 100]$（Stage 2 精评）
LLM 依据严格 Rubric 独立输出 3 个标量（0–10 分制，乘以 10 映射至 0–100）：
- $L_{\text{algo}}$：**算法/系统深度分**（是否提出实质性的新模型架构、训练/推理算法、显存/速度突破或颠覆性实验结论）。
- $L_{\text{creative}}$：**创意与工程好玩度分**（是否具有“哇塞”的跨界脑洞，如用 AI 生成 3D 世界/小游戏/实时交互艺术、极巧思的 Agent 工程、解决真实痛点的绝佳设计）。
- $\text{Penalty} \in [0, 50]$：**反套壳/反炒作罚分**（纯 Prompt 拼接、第 1000 个套壳聊天 UI、标题党营销无实质细节直接扣 30–50 分）。

- **LLM 跨批次打分防漂移（Anchor Calibration）**：Stage 2 的 System Prompt 中固定附带 **3 个标定锚点样例**（9.5 分标杆神作、7.0 分扎实良作、3.0 分营销套壳），保证 10 个并发批次输出分数处于同一标尺。

#### Stage 1 初筛公式与最终双轨合成公式
- **Stage 1 零成本初筛分**（无 LLM 参与，双轨各选 Top 20 + **5 个低 $P$ 高 $V$ 野卡名额**，避免无大厂背书的草根黑马论文/工具在漏斗第一层被卡掉）：
  - Track A 初筛：$S_{\text{pre}, A} = 0.35 V + 0.40 P + 0.25 R - \text{RulePenalty}$
  - Track B 初筛：$S_{\text{pre}, B} = 0.50 V + 0.15 P + 0.35 R + \text{CreativeKeywordBonus} - \text{RulePenalty}$
- **Stage 2 最终双轨综合得分**：
  - **Track A（硬核算法与科研突破）**：
    $$S_{\text{final}, A} = 0.20 V + 0.25 P + 0.15 R + 0.40 L_{\text{algo}} - \text{Penalty}$$
  - **Track B（创意整活与工程应用）**：
    $$S_{\text{final}, B} = 0.25 V + 0.10 P + 0.20 R + 0.45 L_{\text{creative}} - \text{Penalty}$$
  - **跨界神作加成**：若一个项目同时满足 $L_{\text{algo}} \ge 75$ 且 $L_{\text{creative}} \ge 75$（例如“既发了顶会算法又能实时生成可玩 3D 世界”），标记为 `hybrid` 并给予 `+8` 额外奖励分，置顶展示。

### 4.4 单条项目的结构化输出 JSON Schema

使用 Pydantic v2 定义并配合 LLM Structured Output / JSON Mode 严格校验：

```json
{
  "canonical_id": "gh_prompt2world_3d",
  "title_orig": "Prompt2World: Real-Time Interactive 3D Game Levels via Sparse Gaussian Physics",
  "title_zh": "Prompt2World：一句话实时生成可交互物理 3D 游戏关卡",
  "one_liner": "将稀疏 3D 高斯泼溅与可微物理引擎融合，消费级单卡 12 秒内生成可直接操控游玩的 3D 场景。",
  "why_it_matters": [
    "打破传统 Text-to-3D 只能看不能碰的局限，自动解算碰撞体与刚体物理属性",
    "开源推理代码并附带 WebGPU 浏览器在线试玩 Demo，社区 24 小时 Star 暴涨 640+",
    "兼顾算法创新（稀疏物理绑定）与极高的游戏原型开发实用价值"
  ],
  "track": "hybrid",
  "sub_tags": ["3D生成", "游戏AI", "3DGS", "物理引擎", "WebGPU"],
  "repro_difficulty": 2,
  "repro_note": "提供零配置 HF Space 在线试玩；本地运行需单卡 12GB+ 显存（支持 PyTorch 2.4）",
  "read_time_min": 4,
  "llm_scores": {
    "algorithmic_depth": 8.2,
    "creative_fun_factor": 9.5,
    "slop_penalty": 0.0,
    "rationale": "兼具真实物理交互的算法突破与极强演示效果，非简单 API 封装。"
  },
  "links": {
    "github": "https://github.com/example-lab/prompt2world",
    "arxiv": "https://arxiv.org/abs/2612.09876",
    "demo": "https://huggingface.co/spaces/example-lab/prompt2world",
    "x": "https://x.com/example_researcher/status/1234567890",
    "hn": "https://news.ycombinator.com/item?id=42001234"
  }
}
```

### 4.5 每日 LLM Token 成本精准核算

采用 **5 条候选打包为 1 次 Batch Prompt**（共 10 次并发请求，复用相同的 System Prompt 评分标准以命中云端 Prefix Cache）：

- **输入 Token**：System Rubric（~700 tokens）+ 每条精炼上下文（标题 + 摘要/README 前 600 tokens + 指标元数据 ≈ 850 tokens）× 50 条 $\approx$ **50,000 input tokens / 天**。
- **输出 Token**：每条严格 JSON（~380 tokens）× 50 条 $\approx$ **19,000 output tokens / 天**。

| LLM 推理后端（统一 OpenAI 兼容接口） | 输入/输出单价参考 | 每日成本 | 每月成本（30天） | 工程评价 |
| :--- | :--- | :--- | :--- | :--- |
| **DeepSeek-V3 (`deepseek-chat`)** | ¥0.5~2 / 1M in · ¥8 / 1M out（命中缓存更低） | **约 ¥0.18–¥0.22** | **约 ¥5–¥7** | 中文总结极自然、技术理解强、国内直连极快（推荐首选） |
| **Gemini 2.5 Flash / 2.0 Flash** | $0.10–$0.30 / 1M in · $0.40–$2.50 / 1M out | **约 ¥0.09–¥0.35** | **约 ¥3–¥10** | 极快、结构化 JSON 极稳、长上下文容错好 |
| **Qwen-Turbo / Qwen-Plus（百炼）** | ¥0.3–0.8 / 1M in · ¥0.6–2 / 1M out | **约 ¥0.04–¥0.08** | **约 ¥1.2–¥2.5** | 极致性价比、国内免代理稳定 |
| **OpenAI `gpt-4o-mini`** | $0.15 / 1M in · $0.60 / 1M out | **约 ¥0.14** | **约 ¥4.2** | Structured Outputs 100% 遵循 Schema |
| **本地 Ollama (`qwen2.5:7b` / `qwen3:8b`)** | 本地 GPU 推理 | **¥0.00** | **¥0.00** | 完全离线隐私、零 API 账单（RTX 3060/4060 约 2 分钟跑完 50 条） |

> **结论**：即便每天全量精评 50 个候选项目，使用云端高性价比模型**每天只需 1–2 毛钱人民币**；若切至本地 Ollama 则彻底零成本。

---

## 5. 桌面应用形态与技术栈对比推荐

### 5.1 三种 Windows 落地形态深度对比

| 评估维度 | 方案 ①：FastAPI + React SPA + `pystray` 托盘 + Edge App 模式（**MVP / v1 推荐**） | 方案 ②：Tauri v2 + React/Vite + Python Sidecar（**v2 原生升级路线**） | 方案 ③：Electron + Python 后端（**不推荐**） |
| :--- | :--- | :--- | :--- |
| **安装包与磁盘占用** | 无打包体积（纯源码 + venv） | 极轻量化，EXE/MSI **< 15MB**（复用系统 WebView2） | 臃肿，空壳安装包 **150MB+** |
| **常驻内存占用** | 后台仅 Python 托盘+FastAPI，约 **40–65MB** | 空闲约 **50–80MB** | 动辄 **250–450MB**（内置完整 Chromium） |
| **开发效率与调试** | **极快**，单仓开发、热更新顺畅，1 周即可出日用 MVP | 中等，需额外处理 Rust 桥接与 Sidecar 生命周期打包 | 慢，Node + Python 双运行时通信维护成本高 |
| **原生桌面体验** | 托盘驻留 + Windows 原生 Toast 通知 + `msedge --app=http://127.0.0.1:8765` 无地址栏独立窗口（观感 95% 等同原生应用） | **100% 原生桌面 App**（自定义无边框标题栏、全局快捷键、开机自启内置） | 原生体验好，但性能与资源性价比最低 |
| **演进平滑度** | 前端 React 代码与 FastAPI 接口 **100% 复用**，随时零重写套上 Tauri v2 壳 | 终态发行形态，适合分享给朋友或开源分发 | 难以回退减重 |

**架构决策（含 Windows 独立体验防踩坑方案）**：  
- **MVP & v1.0** 采用 **方案 ①（单进程本地架构）**：FastAPI 直接托管构建好的 React/Vite 静态产物，配合 `pystray` 驻留系统托盘。
  - **关键体验修正（规避默认 `msedge --app` 混入浏览器进程的坑）**：直接裸跑 `msedge --app` 会复用主 Edge Profile、任务栏图标变成 Edge 且 Toast 点击无响应。因此默认提供两条干净的独立窗口实现：
    1. **首选 `pywebview`（基于 Windows 原生 WebView2）**：零额外浏览器体积、独立任务栏图标、完整记忆窗口位置大小、与 Python 托盘/Toast 同进程无缝回调；
    2. **备选独立 Profile Edge 模式**：启动参数强制带 `--user-data-dir=data/edge`，并通过带自定义图标与 `AppUserModelID (AUMID)` 的 `.lnk` 快捷方式注册 Windows 通知协议，保证点击 Toast 精准拉起 AI Pulse 窗口。
- **v2.0** 仅需在既有 React 前端外层套上 **Tauri v2**，将 Python 后端作为 Sidecar 托管，零废弃代码即可获得 `<15MB` 独立原生 EXE。

### 5.2.1 高质感 UI 与 5 分钟晨读流核心规范（CodePen 级工艺）
- **媒体先于文字（Media-First Bento）**：特别是 Track B（创意应用）卡片绝不退化为纯文字 RSS，自动本地缓存 `og:image` / README 首图 / HF Space 封面 / X 视频缩略图；Bento 首屏以 1 张大尺寸主卡（当日 `hybrid` 或最高共振）领衔；轨道色（Track A 冷蓝、Track B 暖琥珀）克制用作细边强调色；光标追踪聚光边框仅在悬停/聚焦激活，并严格遵守 `prefers-reduced-motion`。
- **5 分钟「晨读牌组」模式（Morning Triage Deck）**：除经典 Bento 信息流外，提供一键切换的逐卡处理模式——顶部实时显示剩余进度 `12 → 0`，卡面极简聚焦「一句话看点 + 3 条要点」（深度拆解进抽屉），支持全键盘极速流转（`J/K` 切卡、`S` 收藏、`X` 已读跳过、`O` 打开链接），清零后弹出极具仪式感的「今日信号已清空」收官页。

### 5.2 推荐技术栈清单

- **后端核心**：Python 3.11+、`FastAPI` + `Uvicorn`、`httpx` (async HTTP/2 + 自动代理)、`Pydantic v2`、`sqlite3` (WAL + FTS5)、`feedparser`、`beautifulsoup4`、`APScheduler`。
- **LLM 接入**：官方 `openai` Python SDK（通过 `base_url` 统一兼容 DeepSeek / Gemini OpenAI-compat / 阿里云百炼 / OpenAI / 本地 Ollama），配合 `tenacity` 自动重试。
- **Windows 桌面集成**：`pystray` + `Pillow`（托盘图标与右键菜单）、`winotify`（Windows 10/11 原生 Toast 通知）、PowerShell 脚本一键注册 Windows Task Scheduler 开机自启与每日 `07:30` 唤醒任务（勾选 `StartWhenAvailable=true`，睡懒觉晚开机也能自动补跑）。
- **前端 UI**：React 19 + TypeScript + Vite + Tailwind CSS + Lucide Icons + TanStack Query（暗色/亮色极简杂志卡片风，键盘快捷键 `J/K` 上下切换、`S` 收藏、`O` 打开主链接）。

### 5.3 项目目录结构规划

```text
AI-Pulse/
├── docs\
│   └── DESIGN_SPEC.md              # 本产品与技术架构蓝图
├── design\                         # UI 原型稿、配色规范与图标素材
├── config\
│   ├── settings.yaml               # 模型配置、代理地址、定时时间、双轨配比、X 档位开关
│   ├── settings.example.yaml       # 无密钥模板（入 Git）
│   ├── watchlist.yaml              # X / Bluesky 精选大牛与实验室追踪名单
│   ├── tier1_labs.yaml             # 顶级科研机构与顶校课题组背书评分字典
│   └── feeds.yaml                  # 顶级 AI Lab 博客 RSS、HN/Reddit 规则配置
├── backend\
│   ├── main.py                     # 应用入口（启动 FastAPI + 系统托盘 + 调度器）
│   ├── api\
│   │   ├── routes_digest.py        # 日报列表、双轨筛选、飙升榜接口
│   │   ├── routes_vault.py         # 收藏、笔记、FTS5 搜索、Markdown 导出接口
│   │   └── routes_system.py        # 手动触发同步、源健康监控、配置热更新接口
│   ├── ingest\
│   │   ├── base.py                 # RawItem 统一模型与 BaseAdapter 抽象基类
│   │   ├── x_adapter.py            # Tier 0 / Tier 1 / Tier 2 可切换 X 适配器
│   │   ├── github_adapter.py       # Breakout Search + Trending + Star 快照差分
│   │   ├── arxiv_hf_adapter.py     # arXiv + HF Daily Papers + HF Spaces + S2 机构补全
│   │   └── community_adapter.py    # Hacker News Algolia + Lab RSS + Reddit
│   ├── pipeline\
│   │   ├── canonicalizer.py        # URL 清洗、强键提取、Union-Find 跨源归并、模糊去重
│   │   ├── scorer_stage1.py        # Anti-Slop 硬过滤 + Velocity/Pedigree/Resonance 初筛
│   │   ├── scorer_stage2.py        # 批量结构化 LLM 精评摘要 + Pydantic 校验 + 成本记录
│   │   └── runner.py               # 每日端到端流水线编排与故障隔离
│   ├── storage\
│   │   ├── db.py                   # SQLite 连接池、WAL 初始化、建表迁移
│   │   └── repository.py           # CRUD、快照差分查询、FTS5 检索封装
│   └── desktop\
│       ├── tray.py                 # pystray Windows 系统托盘与 Edge App 窗口唤起
│       └── notifier.py             # Windows Toast 晨报推送
├── frontend\
│   ├── package.json
│   ├── vite.config.ts              # 构建产物输出至 backend/static/ 供单进程托管
│   └── src\
│       ├── pages\                  # DailyFeed / BreakoutRadar / Vault / Settings
│       ├── components\             # ResonanceCard / TrackFilter / DetailDrawer / CostBadge
│       └── api\                    # TanStack Query API 客户端
├── scripts\
│   ├── start_ai_pulse.bat          # 一键启动（无黑窗 pythonw 模式）
│   └── register_task.ps1           # 注册 Windows 定时任务（每日 07:30 + 错峰补跑）
└── data\                           # 运行时数据目录（.gitignore，100% 本地隐私）
    ├── ai_pulse.db                 # SQLite 主库
    ├── logs\                       # 按日轮转运行日志
    └── exports\                    # 一键导出的 Obsidian / Markdown 灵感笔记
```

---

## 6. 分阶段迭代路线图

```mermaid
flowchart LR
    P1["Phase 1: MVP 闭环 (第 1 周 / 3-5天)"] --> P2["Phase 2: 完整日用桌面版 v1.0 (第 2-3 周 / 5-7天)"]
    P2 --> P3["Phase 3: 个性化进化与原生打包 v2.0 (第 4 周+)"]
```

| 阶段 | 核心交付范围 | 预计工作量 | 可验收里程碑（Definition of Done） |
| :--- | :--- | :--- | :--- |
| **Phase 1：MVP 跑通核心闭环** | 1. SQLite 核心表与快照表初始化<br>2. 采集源：GitHub（Search+Trending+快照）、arXiv、HF Daily Papers、HN、Lab RSS（X 先启用 Tier 0 保底）<br>3. Level 1 强键跨源归并 + Stage 1 规则漏斗 + Stage 2 LLM 精评（DeepSeek/Gemini/Ollama 任选）<br>4. FastAPI + 极简今日雷达 Web UI（双轨筛选、共振徽章、一键收藏） | **3–5 天** | 运行单条 CLI/脚本，3 分钟内自动产出 **15–20 条** 中英结构化精选；实测至少成功合并 2 个跨源项目（如 arXiv+GitHub+HF）；单次 LLM 费用 **< ¥0.25**；UI 在本地浏览器流畅打开。 |
| **Phase 2：完整日用版 v1.0** | 1. X 升级接入 **Tier 1（TwitterAPI.io/Apify）** 并预留 Tier 2 开关；补齐 HF Spaces、Reddit 与 Semantic Scholar 机构补全<br>2. 桌面化体验：`pystray` 托盘常驻、Edge `--app` 独立窗口、Windows Task Scheduler 每日 `07:30` 自动执行与 Toast 弹窗<br>3. 灵感库增强：FTS5 全文搜索、复现状态流转、Obsidian Markdown 导出、数据源健康度与月度 Token 账单仪表盘 | **5–7 天** | 连续 **7 天** 无人值守每天早 07:30 自动产出日报并弹 Toast 通知；人为断网或禁用任意 1 个采集源，其余源照常降级产出且状态页清晰告警；搜索任意历史项目响应 **< 50ms**。 |
| **Phase 3：个性化与原生封装 v2.0** | 1. 个人口味学习：基于 `user_actions` 的正/负反馈自动调整子标签与来源权重（轻量贝叶斯或本地向量相似度重排）<br>2. 单卡深度研读助手：点击「深度拆解」按需抓取完整 README / arXiv PDF 关键章节，一键生成架构拆解与本地复现命令清单<br>3. 每周精选自动汇总（Weekly Digest）；可选使用 **Tauri v2** 编译为 `<15MB` 独立 Windows 安装包 | **按需迭代** | 连续标注 20 条喜欢/不感兴趣后，用户偏好细分方向（如 3D 生成或推理优化）在 Top 15 中的占比可观测提升；单篇论文/仓库可在 30 秒内生成可保存的深度复现笔记。 |

---

## 7. 关键工程防踩坑清单

| 风险场景 | 后果 | 落地规避策略 |
| :--- | :--- | :--- |
| **LLM 偶发返回非法 JSON 或漏字段** | 整个批处理崩溃，当日无日报 | 强制 `response_format={"type": "json_object"}` + Pydantic 校验；单批失败时自动降级为单条重试 1 次，仍失败则回退展示规则摘要，绝不丢数据 |
| **多源并查集因公共库/综述外链误合并** | 十几个无关项目粘成巨型假共振卡 | 严格限定「自身身份键 + 最多 1 条主目标键」建边；当日出现在 `>3` 个实体的枢纽键自动熔断；UI 抽屉提供一键“拆分误合并” |
| **GitHub 首次入池无快照 & 刷星误杀新黑马** | 新爆黑马被误判刷星或老冷库虚高 | Top 候选走 GraphQL `starredAt` 算精确 24h 增量；刷星改为抽样检查低龄零仓账号占比，不以低 fork/issues 一刀切 |
| **Task Scheduler 与 APScheduler 双重触发** | 早晨同时跑两次采集与重复扣 LLM 费 | 加进程级互斥锁（`data/.pipeline.lock`）+ 按 `digest_date` 幂等保护，确保每日主抓取严格只跑一次 |
| **默认 `msedge --app` 混入主浏览器且 Toast 无响应** | 任务栏变 Edge 图标、通知点击失灵 | 优先用 `pywebview`（原生 WebView2）独立窗口，或为 Edge 独立分配 `--user-data-dir=data/edge` + 注册带 `AUMID` 的 `.lnk` 快捷方式 |
| **X 短链 `t.co` 导致无法跨源归并** | X 推文与 GitHub/arXiv 无法合并，出现重复卡片 | 采集 X 推文时优先读取 API 返回的 `entities.urls[].expanded_url`；缺失时异步执行轻量 `HEAD` 请求（5 秒超时 + 本地缓存）还原真实目标 URL |
| **SQLite 定时写入与前端并发读冲突** | 出现 `database is locked` 报错 | 初始化开启 `WAL` 模式 + `busy_timeout=5000`，所有写操作经由单协程队列串行提交，读请求无锁并发 |
| **系统休眠错过 07:30 定时抓取** | 早晨打开电脑发现今日无更新 | Windows Task Scheduler 开启 `StartWhenAvailable=true`（唤醒后自动补跑），同时托盘进程开机检测“今日是否已生成日报”，未生成则静默补跑 |
