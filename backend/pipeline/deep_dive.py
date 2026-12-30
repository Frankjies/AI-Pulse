"""On-demand single-card Deep Dive enrichment & structured synthesis engine."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any

import httpx
from bs4 import BeautifulSoup

from backend.config import AppSettings, is_loopback_url, redact_secrets, sanitize_http_url
from backend.ingest.base import build_async_client, is_safe_public_url, request_with_retry
from backend.pipeline.scorer_stage2 import (
    GEMINI_IN_CNY_PER_M,
    GEMINI_OUT_CNY_PER_M,
    OPENAI_IN_CNY_PER_M,
    OPENAI_OUT_CNY_PER_M,
    _extract_json_object,
)
from backend.storage.repository import Repository

logger = logging.getLogger("ai_pulse.pipeline.deep_dive")

MAX_README_BYTES = 256 * 1024  # 256 KB hard cap
MAX_README_CHARS = 12_000
MAX_WEB_BYTES = 100 * 1024  # 100 KB hard cap
MAX_WEB_CHARS = 8_000

_GITHUB_URL_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.IGNORECASE)
_ARXIV_URL_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf)/|huggingface\.co/papers/)(\d{4}\.\d{4,5}(?:v\d+)?)",
    re.IGNORECASE,
)
_FENCED_CODE_RE = re.compile(
    r"```([A-Za-z0-9_+-]*)\s*\n([\s\S]*?)```",
    re.MULTILINE,
)
_SHELL_LANGS = {"", "sh", "bash", "shell", "zsh", "console", "cmd", "powershell", "ps1"}
_COMMAND_PREFIXES = (
    "git clone",
    "pip install",
    "pip3 install",
    "uv ",
    "python ",
    "python3 ",
    "npm ",
    "npx ",
    "pnpm ",
    "yarn ",
    "cargo ",
    "docker ",
    "ollama ",
    "brew ",
    "conda ",
    "curl ",
    "wget ",
    "make",
    "cmake ",
    "go run",
    "go install",
    "huggingface-cli ",
    "hf ",
    "vllm ",
)

_GEMINI_FAILOVER_STATUSES = (429, 503, 504)
_GEMINI_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash")

_LOCAL_LLM_SEMAPHORE = asyncio.Semaphore(1)

DEEP_DIVE_SYSTEM_PROMPT_ZH = """你是 AI Pulse（每日 AI 灵感雷达）的首席技术架构师与深度研究编辑。
你需要基于项目元数据与实时拉取的 README / arXiv / 技术页面原文，为单个 AI 项目或论文撰写一份高信息密度、客观克制、可直接指导工程复现的中文深度拆解（Deep Dive）。

### 严格返回如下 JSON 对象（不要输出任何额外解释或 Markdown 代码块）：
{
  "verdict": "一句话核心结论（25~65字，直接点明其真实含金量、核心突破与适用边界）",
  "core_architecture": "2~4 句扎实的技术原理与架构拆解（90~220字，讲清关键模块、算法机制、数据流或系统设计，绝不空泛吹捧）",
  "key_innovations": [
    "3~4 条凝练的核心创新点（每条 20~55字，尽量结合具体机制、指标或工程特性）"
  ],
  "limitations_and_risks": [
    "2~3 条诚实的局限性、前置门槛或落地风险（如显存/硬件要求、早期稳定性、评测覆盖、依赖约束等）"
  ],
  "quick_start_commands": [
    "1~5 条真实可执行的 shell / git / pip / docker 命令（优先直接提取自 README 原文；若为纯论文无代码则输出空数组 []）"
  ],
  "recommended_for": "简短的目标受众标签（如：大模型推理工程师 / 3D 图形开发者 / Agent 工具作者）"
}

### 铁律：
1. 所有文本字段（除命令本身外）必须使用自然流畅的简体中文。
2. `quick_start_commands` 只能包含真实、干净的命令行指令，严禁捏造不存在的包名或仓库地址；无适用命令时返回 `[]`。
3. 如实反映原文信息，不要编造未提及的跑分数字。
"""

DEEP_DIVE_SYSTEM_PROMPT_EN = """You are the Principal Systems Architect and Technical Research Editor of AI Pulse.
Based on the project metadata and freshly fetched README / arXiv / web context, produce a high-signal, objective, engineering-grade Deep Dive breakdown for a single AI project or paper.

### Strictly return this exact JSON object (no extra prose or Markdown fences):
{
  "verdict": "One crisp executive takeaway sentence (15~38 words) capturing real substance, breakthrough value, and practical scope.",
  "core_architecture": "2~4 concrete technical sentences (60~140 words) explaining how it actually works: key components, algorithmic mechanism, data flow, or systems design.",
  "key_innovations": [
    "3~4 crisp bullet points highlighting concrete technical or design innovations."
  ],
  "limitations_and_risks": [
    "2~3 honest caveats, hardware/setup constraints, or adoption risks."
  ],
  "quick_start_commands": [
    "1~5 runnable shell/git/pip/docker commands extracted from the actual README or verification steps; return [] if none apply."
  ],
  "recommended_for": "Short target audience tag string (e.g., Inference Engineers / 3D Graphics Builders / Agent Developers)"
}

### Strict Rules:
1. Write ALL prose fields in natural, magazine-grade English (never Chinese).
2. `quick_start_commands` must contain only real, clean CLI commands (never invent fake package names or URLs); return `[]` if not applicable.
3. Stay strictly grounded in the provided metadata and source text; never fabricate benchmarks.
"""


def _normalize_lang(lang: str | None, fallback: str = "zh") -> str:
    raw = (lang or fallback or "zh").strip().lower()
    return "en" if raw == "en" else "zh"


async def _fetch_bounded_text(
    client: httpx.AsyncClient,
    url: str,
    *,
    max_bytes: int,
    timeout: float = 10.0,
    accept: str = "text/plain, text/markdown, text/html, application/xml, */*",
) -> str:
    """SSRF-safe streaming GET with strict hard byte cap and post-redirect validation."""
    safe_url = sanitize_http_url(url)
    if not safe_url or not is_safe_public_url(safe_url):
        return ""
    try:
        async with client.stream(
            "GET",
            safe_url,
            timeout=timeout,
            follow_redirects=True,
            headers={"Accept": accept},
        ) as resp:
            if resp.status_code != 200:
                return ""
            if not is_safe_public_url(str(resp.url)):
                return ""
            buf = bytearray()
            async for chunk in resp.aiter_bytes(chunk_size=16384):
                if not chunk:
                    continue
                remaining = max_bytes - len(buf)
                if remaining <= 0:
                    break
                buf.extend(chunk[:remaining])
                if len(buf) >= max_bytes:
                    break
        return bytes(buf).decode("utf-8", errors="ignore")
    except Exception as exc:
        logger.debug("Bounded fetch failed for %s: %s", safe_url, redact_secrets(exc))
        return ""


def _collect_source_targets(detail: dict[str, Any]) -> dict[str, Any]:
    """Extract GitHub (owner, repo), arXiv ID, and general web URLs from canonical + raw items."""
    urls: list[str] = []
    links = detail.get("links") or {}
    if isinstance(links, dict):
        for k in ("github", "arxiv", "web", "demo", "hn", "x"):
            u = sanitize_http_url(links.get(k))
            if u and u not in urls:
                urls.append(u)
        for v in links.values():
            u = sanitize_http_url(v)
            if u and u not in urls:
                urls.append(u)

    for raw in detail.get("raw_items") or []:
        if not isinstance(raw, dict):
            continue
        for key in ("canonical_url", "url"):
            u = sanitize_http_url(raw.get(key))
            if u and u not in urls:
                urls.append(u)

    github_repo: tuple[str, str] | None = None
    github_url = ""
    arxiv_id = ""
    web_url = ""

    for u in urls:
        if github_repo is None:
            m_gh = _GITHUB_URL_RE.search(u)
            if m_gh:
                owner = m_gh.group(1)
                repo_name = m_gh.group(2).removesuffix(".git")
                if owner.lower() not in ("topics", "trending", "search", "explore", "orgs", "users"):
                    github_repo = (owner, repo_name)
                    github_url = f"https://github.com/{owner}/{repo_name}"
        if not arxiv_id:
            m_ax = _ARXIV_URL_RE.search(u)
            if m_ax:
                arxiv_id = m_ax.group(1)
        if not web_url:
            low = u.lower()
            if (
                "github.com/" not in low
                and "arxiv.org/" not in low
                and "news.ycombinator.com/" not in low
                and "x.com/" not in low
                and "twitter.com/" not in low
            ):
                web_url = u

    return {
        "github_repo": github_repo,
        "github_url": github_url,
        "arxiv_id": arxiv_id,
        "web_url": web_url,
        "all_urls": urls,
    }


async def _fetch_github_readme(
    client: httpx.AsyncClient,
    owner: str,
    repo_name: str,
) -> str:
    """Fetch raw GitHub README via raw.githubusercontent.com with 256 KB streaming cap."""
    candidate_urls = (
        f"https://raw.githubusercontent.com/{owner}/{repo_name}/HEAD/README.md",
        f"https://raw.githubusercontent.com/{owner}/{repo_name}/main/README.md",
        f"https://raw.githubusercontent.com/{owner}/{repo_name}/master/README.md",
        f"https://raw.githubusercontent.com/{owner}/{repo_name}/HEAD/readme.md",
    )
    for url in candidate_urls:
        text = await _fetch_bounded_text(
            client,
            url,
            max_bytes=MAX_README_BYTES,
            timeout=10.0,
            accept="text/plain, text/markdown, */*",
        )
        cleaned = text.strip()
        if len(cleaned) >= 40:
            return cleaned[:MAX_README_CHARS]
    return ""


async def _fetch_arxiv_metadata(client: httpx.AsyncClient, arxiv_id: str) -> str:
    """Fetch arXiv API XML metadata cleanly using XXE-safe BeautifulSoup html.parser."""
    url = f"https://export.arxiv.org/api/query?id_list={arxiv_id}"
    xml_text = await _fetch_bounded_text(
        client,
        url,
        max_bytes=MAX_WEB_BYTES,
        timeout=10.0,
        accept="application/atom+xml, application/xml, text/xml, */*",
    )
    if not xml_text:
        return ""
    try:
        soup = BeautifulSoup(xml_text, "html.parser")
        entry = soup.find("entry")
        if not entry:
            return ""
        title_el = entry.find("title")
        summary_el = entry.find("summary")
        authors = [a.get_text(" ", strip=True) for a in entry.find_all("name")[:10] if a.get_text(strip=True)]
        cats = [str(c.get("term") or "").strip() for c in entry.find_all("category")[:6] if c.get("term")]
        parts: list[str] = []
        if title_el:
            parts.append("Title: " + re.sub(r"\s+", " ", title_el.get_text(" ", strip=True)))
        if authors:
            parts.append("Authors: " + ", ".join(authors))
        if cats:
            parts.append("Categories: " + ", ".join(cats))
        if summary_el:
            parts.append("Abstract: " + re.sub(r"\s+", " ", summary_el.get_text(" ", strip=True)))
        return "\n".join(parts)[:MAX_WEB_CHARS]
    except Exception:
        return ""


async def _fetch_web_snippet(client: httpx.AsyncClient, url: str) -> str:
    """Fetch a sanitized text snippet from a general public web page (100 KB / 8,000 chars cap)."""
    raw_html = await _fetch_bounded_text(
        client,
        url,
        max_bytes=MAX_WEB_BYTES,
        timeout=8.0,
        accept="text/html, text/plain, */*",
    )
    if not raw_html:
        return ""
    try:
        soup = BeautifulSoup(raw_html, "html.parser")
        for tag in soup(["script", "style", "noscript", "svg", "nav", "footer", "header"]):
            tag.decompose()
        main_node = soup.find("main") or soup.find("article") or soup.body or soup
        text = re.sub(r"\s+", " ", main_node.get_text(" ", strip=True)).strip()
        return text[:MAX_WEB_CHARS]
    except Exception:
        return re.sub(r"\s+", " ", raw_html).strip()[:MAX_WEB_CHARS]


async def _enrich_item_sources(
    detail: dict[str, Any],
    settings: AppSettings,
) -> dict[str, Any]:
    """Perform bounded, SSRF-safe on-demand source enrichment for Deep Dive synthesis."""
    targets = _collect_source_targets(detail)
    readme_text = ""
    arxiv_text = ""
    web_text = ""

    async with build_async_client(settings, timeout=12.0) as client:
        tasks: list[tuple[str, Any]] = []
        if targets["github_repo"]:
            owner, repo_name = targets["github_repo"]
            tasks.append(("readme", _fetch_github_readme(client, owner, repo_name)))
        if targets["arxiv_id"]:
            tasks.append(("arxiv", _fetch_arxiv_metadata(client, targets["arxiv_id"])))

        if tasks:
            results = await asyncio.gather(*(t[1] for t in tasks), return_exceptions=True)
            for (kind, _), res in zip(tasks, results):
                if isinstance(res, str) and res:
                    if kind == "readme":
                        readme_text = res
                    elif kind == "arxiv":
                        arxiv_text = res

        # Fetch web snippet only if we have a public web URL and limited primary context
        if targets["web_url"] and (len(readme_text) + len(arxiv_text)) < 1500:
            web_text = await _fetch_web_snippet(client, targets["web_url"])

    return {
        "github_url": targets["github_url"],
        "arxiv_id": targets["arxiv_id"],
        "web_url": targets["web_url"],
        "readme_text": readme_text,
        "arxiv_text": arxiv_text,
        "web_text": web_text,
    }


def _extract_quick_start_commands(readme_text: str, github_url: str = "") -> list[str]:
    """Extract 1-5 clean, runnable shell commands from README fenced code blocks."""
    commands: list[str] = []
    seen: set[str] = set()

    if readme_text:
        for match in _FENCED_CODE_RE.finditer(readme_text):
            lang = (match.group(1) or "").strip().lower()
            block = match.group(2) or ""
            if lang not in _SHELL_LANGS:
                continue
            for raw_line in block.splitlines():
                line = raw_line.strip()
                if not line or line.startswith("#") or line.startswith("//"):
                    continue
                if line.startswith("$ "):
                    line = line[2:].strip()
                elif line.startswith("> "):
                    line = line[2:].strip()
                if len(line) < 4 or len(line) > 200:
                    continue
                low = line.lower()
                if any(low.startswith(pref) for pref in _COMMAND_PREFIXES):
                    if line not in seen:
                        seen.add(line)
                        commands.append(line)
                        if len(commands) >= 5:
                            return commands

    if not commands and github_url:
        commands.append(f"git clone {github_url}.git")

    return commands[:5]


def _build_fallback_deep_dive(
    detail: dict[str, Any],
    enriched: dict[str, Any],
    target_lang: str,
) -> dict[str, Any]:
    """Deterministic structured Deep Dive when LLM is unconfigured or unavailable."""
    is_en = target_lang == "en"
    title = (
        detail.get("primary_title")
        if is_en
        else (detail.get("title_zh") or detail.get("primary_title"))
    ) or "Untitled"
    one_liner = str(detail.get("one_liner") or "").strip()
    mechanism = str(detail.get("mechanism_note") or "").strip()
    why_list = [str(x).strip() for x in (detail.get("why_it_matters") or []) if str(x).strip()]
    sub_tags = [str(t).strip() for t in (detail.get("sub_tags") or []) if str(t).strip()]
    repro_note = str(detail.get("repro_note") or "").strip()
    repro_diff = int(detail.get("repro_difficulty") or 3)
    stars = int(detail.get("stars") or 0)
    delta_24h = int(detail.get("star_delta_24h") or 0)
    resonance = int(detail.get("resonance_count") or 1)
    source_types = detail.get("source_types") or []
    track = str(detail.get("track") or "creative")

    readme_text = enriched.get("readme_text") or ""
    arxiv_text = enriched.get("arxiv_text") or ""
    web_text = enriched.get("web_text") or ""
    github_url = enriched.get("github_url") or ""

    commands = _extract_quick_start_commands(readme_text, github_url=github_url)

    # Extract a concise plain excerpt from README/arXiv/raw summaries when available
    raw_abstract = ""
    if arxiv_text:
        m_abs = re.search(r"Abstract:\s*(.+)", arxiv_text, flags=re.DOTALL)
        raw_abstract = (m_abs.group(1) if m_abs else arxiv_text).strip()
    elif readme_text:
        plain_lines = [
            re.sub(r"[#>*`\[\]]+", "", ln).strip()
            for ln in readme_text.splitlines()
            if ln.strip()
            and not ln.strip().startswith(("![", "<img", "<a ", "```", "|", "---", "[!["))
        ]
        raw_abstract = " ".join(plain_lines[:6]).strip()
    elif web_text:
        raw_abstract = web_text[:500].strip()
    else:
        for raw in detail.get("raw_items") or []:
            s = str(raw.get("summary_raw") or "").strip()
            if s:
                raw_abstract = s
                break
    raw_abstract = re.sub(r"\s+", " ", raw_abstract)[:420]

    tags_label = " / ".join(sub_tags[:3]) if sub_tags else ("AI Engineering" if is_en else "AI 工程")

    if is_en:
        verdict = (
            one_liner
            if one_liner
            else f"{title} is a high-signal {track} release focused on {tags_label}."
        )
        arch_parts: list[str] = []
        if mechanism:
            arch_parts.append(mechanism)
        if raw_abstract:
            arch_parts.append(f"Source context: {raw_abstract[:320]}")
        if not arch_parts:
            arch_parts.append(
                f"Focused on {tags_label} across {', '.join(source_types) or 'multi-source'} signals. "
                "Inspect the linked repository or paper for full implementation details."
            )
        core_architecture = " ".join(arch_parts)[:680]

        innovations = list(why_list[:3])
        if len(innovations) < 3:
            if resonance >= 2:
                innovations.append(
                    f"Validated by {resonance}-platform cross-source resonance ({', '.join(source_types)})."
                )
            if stars > 0:
                innovations.append(
                    f"Active open-source traction with {stars} GitHub stars (+{delta_24h} in 24h)."
                )
            if readme_text:
                innovations.append("Includes public repository documentation and runnable setup steps.")
            elif arxiv_text:
                innovations.append("Backed by full arXiv technical paper metadata and methodology.")
        if not innovations:
            innovations = [f"Focused technical contribution in {tags_label}."]

        limitations: list[str] = []
        if repro_diff >= 4:
            limitations.append(
                "Higher reproduction barrier (difficulty 4-5/5): may require dedicated GPU resources or paper-only implementation."
            )
        elif repro_note:
            limitations.append(f"Setup constraint: {repro_note}.")
        limitations.append(
            "Rapidly evolving release — verify license terms, dependency versions, and benchmark scope before production adoption."
        )
        if not readme_text and not arxiv_text:
            limitations.append(
                "Generated from stored digest metadata (external full text was unavailable or not applicable)."
            )

        rec_map = {
            "algorithmic": "ML Researchers & Systems / Inference Engineers",
            "creative": "AI Application Builders, Creative Technologists & Indie Hackers",
            "hybrid": "Applied AI Researchers & Full-Stack AI Engineers",
        }
        recommended_for = rec_map.get(track, "AI Engineers & Researchers")
        if sub_tags:
            recommended_for = f"{recommended_for} ({sub_tags[0]})"
    else:
        verdict = (
            one_liner
            if one_liner
            else f"《{title}》聚焦 {tags_label} 方向，是本期值得重点跟进的高潜 AI 项目。"
        )
        arch_parts = []
        if mechanism:
            arch_parts.append(mechanism)
        if raw_abstract:
            arch_parts.append(f"原文补充摘要：{raw_abstract[:280]}")
        if not arch_parts:
            arch_parts.append(
                f"核心围绕 {tags_label} 展开，已通过 {', '.join(source_types) or '多源信号'} 捕获，可结合传送门直达源码或论文核验细节。"
            )
        core_architecture = " ".join(arch_parts)[:640]

        innovations = list(why_list[:3])
        if len(innovations) < 3:
            if resonance >= 2:
                innovations.append(f"已触发 {resonance} 个平台（{', '.join(source_types)}）跨源共振，社区关注度高。")
            if stars > 0:
                innovations.append(f"开源社区动能显著：累计 {stars} Stars，近 24h 新增 +{delta_24h}。")
            if readme_text:
                innovations.append("已实时抓取官方 README 原文并提取可执行的本地验证命令。")
            elif arxiv_text:
                innovations.append("已拉取 arXiv 论文完整摘要与分类元数据，便于快速定位技术脉络。")
        if not innovations:
            innovations = [f"围绕 {tags_label} 提供了清晰的工程或算法参考路径。"]

        limitations = []
        if repro_diff >= 4:
            limitations.append("复现门槛较高（4~5 级），可能涉及较大显存/算力开销或需依据论文自行实现。")
        elif repro_note:
            limitations.append(f"上手与环境约束：{repro_note}")
        limitations.append("前沿项目迭代迅速，引入生产环境前建议核对开源协议、依赖版本及边界测试表现。")
        if not readme_text and not arxiv_text:
            limitations.append("本次基于本地摘要元数据生成（未配置 LLM 密钥或目标原文暂不可直连）。")

        rec_map = {
            "algorithmic": "算法研究员 / 推理与系统工程师",
            "creative": "AI 应用开发者 / 独立创客 / 交互工具作者",
            "hybrid": "应用算法工程师 / 全栈 AI 研发团队",
        }
        recommended_for = rec_map.get(track, "AI 研发与技术爱好者")
        if sub_tags:
            recommended_for = f"{recommended_for} · {sub_tags[0]}"

    return {
        "verdict": verdict,
        "core_architecture": core_architecture,
        "key_innovations": innovations[:4],
        "limitations_and_risks": limitations[:3],
        "quick_start_commands": commands,
        "recommended_for": recommended_for,
    }


def _normalize_deep_dive_content(
    parsed: dict[str, Any],
    fallback: dict[str, Any],
) -> dict[str, Any]:
    """Validate and normalize LLM JSON output against the strict 6-field Deep Dive schema."""
    verdict = str(parsed.get("verdict") or "").strip() or fallback["verdict"]
    core_arch = str(parsed.get("core_architecture") or "").strip() or fallback["core_architecture"]

    raw_innov = parsed.get("key_innovations")
    innovations = (
        [str(x).strip() for x in raw_innov if str(x).strip()][:4]
        if isinstance(raw_innov, list)
        else []
    ) or fallback["key_innovations"]

    raw_lims = parsed.get("limitations_and_risks")
    limitations = (
        [str(x).strip() for x in raw_lims if str(x).strip()][:3]
        if isinstance(raw_lims, list)
        else []
    ) or fallback["limitations_and_risks"]

    raw_cmds = parsed.get("quick_start_commands")
    if isinstance(raw_cmds, list):
        commands = [str(c).strip() for c in raw_cmds if str(c).strip()][:5]
    else:
        commands = list(fallback["quick_start_commands"])

    recommended_for = str(parsed.get("recommended_for") or "").strip() or fallback["recommended_for"]

    return {
        "verdict": verdict,
        "core_architecture": core_arch,
        "key_innovations": innovations,
        "limitations_and_risks": limitations,
        "quick_start_commands": commands,
        "recommended_for": recommended_for,
    }


def _build_deep_dive_user_prompt(
    detail: dict[str, Any],
    enriched: dict[str, Any],
    target_lang: str,
) -> str:
    raw_summaries = []
    for r in (detail.get("raw_items") or [])[:4]:
        if isinstance(r, dict) and r.get("summary_raw"):
            raw_summaries.append(f"[{r.get('source_type')}] {str(r.get('summary_raw'))[:600]}")

    payload = {
        "canonical_id": detail.get("canonical_id"),
        "primary_title": detail.get("primary_title"),
        "title_zh": detail.get("title_zh"),
        "track": detail.get("track"),
        "sub_tags": detail.get("sub_tags") or [],
        "one_liner": detail.get("one_liner"),
        "why_it_matters": detail.get("why_it_matters") or [],
        "mechanism_note": detail.get("mechanism_note"),
        "repro_difficulty": detail.get("repro_difficulty"),
        "repro_note": detail.get("repro_note"),
        "stars": detail.get("stars"),
        "star_delta_24h": detail.get("star_delta_24h"),
        "resonance_count": detail.get("resonance_count"),
        "source_types": detail.get("source_types") or [],
        "links": detail.get("links") or {},
        "raw_summaries": raw_summaries,
        "fetched_github_readme": (enriched.get("readme_text") or "")[:MAX_README_CHARS],
        "fetched_arxiv_metadata": (enriched.get("arxiv_text") or "")[:MAX_WEB_CHARS],
        "fetched_web_snippet": (enriched.get("web_text") or "")[:MAX_WEB_CHARS],
    }

    if target_lang == "en":
        return (
            "Synthesize a structured English engineering Deep Dive JSON for the following AI item:\n"
            + json.dumps(payload, ensure_ascii=False, indent=1)
        )
    return (
        "请基于以下项目元数据与实时拉取的源码/论文原文，输出严格符合规范的中文 Deep Dive JSON：\n"
        + json.dumps(payload, ensure_ascii=False, indent=1)
    )


async def _call_llm_deep_dive(
    detail: dict[str, Any],
    enriched: dict[str, Any],
    target_lang: str,
    settings: AppSettings,
) -> tuple[dict[str, Any], str, int, int, float]:
    """Call Gemini (with 429/503/504 failover) or OpenAI-compat/Ollama for structured Deep Dive JSON."""
    provider = (settings.llm_provider or "gemini").strip().lower()
    sys_prompt = DEEP_DIVE_SYSTEM_PROMPT_EN if target_lang == "en" else DEEP_DIVE_SYSTEM_PROMPT_ZH
    user_prompt = _build_deep_dive_user_prompt(detail, enriched, target_lang)

    if provider == "gemini" and settings.effective_gemini_key():
        api_key = settings.effective_gemini_key()
        model = (settings.gemini_model or "gemini-3-flash-preview").strip()
        base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        body = {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.25,
                "responseMimeType": "application/json",
            },
        }
        async with build_async_client(settings, timeout=60.0) as client:
            model_used = model
            url = f"{base}/v1beta/models/{model_used}:generateContent"
            resp = await request_with_retry(
                client,
                "POST",
                url,
                headers={"x-goog-api-key": api_key},
                json=body,
                retries=2,
                backoff_base=1.5,
            )
            if resp.status_code in _GEMINI_FAILOVER_STATUSES or (
                resp.status_code == 404 and ("preview" in model_used.lower() or "3.5" in model_used.lower())
            ):
                for fb_model in _GEMINI_FALLBACK_MODELS:
                    if fb_model == model:
                        continue
                    logger.warning(
                        "Deep Dive model %s hit HTTP %d; failing over to %s",
                        model_used,
                        resp.status_code,
                        fb_model,
                    )
                    model_used = fb_model
                    fb_url = f"{base}/v1beta/models/{fb_model}:generateContent"
                    resp = await request_with_retry(
                        client,
                        "POST",
                        fb_url,
                        headers={"x-goog-api-key": api_key},
                        json=body,
                        retries=1,
                        backoff_base=1.5,
                    )
                    if resp.status_code == 200 or resp.status_code not in (404, 429, 503, 504):
                        break

            if resp.status_code != 200:
                raise RuntimeError(redact_secrets(f"Gemini Deep Dive HTTP {resp.status_code}: {resp.text[:260]}"))

            data = resp.json()
            usage = data.get("usageMetadata") or {}
            p_tok = int(usage.get("promptTokenCount") or 0)
            c_tok = int(usage.get("candidatesTokenCount") or 0)
            est_cost = round(
                (p_tok / 1_000_000.0) * GEMINI_IN_CNY_PER_M
                + (c_tok / 1_000_000.0) * GEMINI_OUT_CNY_PER_M,
                4,
            )
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini Deep Dive returned empty candidates")
            parts = (candidates[0].get("content") or {}).get("parts") or []
            raw_text = "".join(str(p.get("text") or "") for p in parts)
            parsed = _extract_json_object(raw_text)
            return parsed, model_used, p_tok, c_tok, est_cost

    if provider == "openai" and (settings.effective_openai_key() or is_loopback_url(settings.openai_base_url)):
        base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
        is_local = is_loopback_url(base_url)
        client_timeout = 120.0 if is_local else 60.0

        async def _invoke_openai() -> tuple[dict[str, Any], str, int, int, float]:
            async with build_async_client(settings, timeout=client_timeout, target_url=base_url) as client:
                model = (settings.openai_model or "gpt-4o-mini").strip()
                headers = {"Content-Type": "application/json"}
                if settings.effective_openai_key():
                    headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
                body: dict[str, Any] = {
                    "model": model,
                    "temperature": 0.25,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_prompt},
                    ],
                }
                resp = await request_with_retry(
                    client,
                    "POST",
                    f"{base_url}/chat/completions",
                    headers=headers,
                    json=body,
                    retries=2,
                    backoff_base=1.5,
                )
                if resp.status_code in (400, 422) and "response_format" in body:
                    logger.info(
                        "OpenAI-compat deep dive hit HTTP %d with response_format; retrying without it",
                        resp.status_code,
                    )
                    fallback_body = {k: v for k, v in body.items() if k != "response_format"}
                    resp = await request_with_retry(
                        client,
                        "POST",
                        f"{base_url}/chat/completions",
                        headers=headers,
                        json=fallback_body,
                        retries=1,
                        backoff_base=1.5,
                    )
                if resp.status_code != 200:
                    raise RuntimeError(redact_secrets(f"OpenAI Deep Dive HTTP {resp.status_code}: {resp.text[:260]}"))
                data = resp.json()
                usage = data.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                est_cost = (
                    0.0
                    if is_local
                    else round(
                        (p_tok / 1_000_000.0) * OPENAI_IN_CNY_PER_M
                        + (c_tok / 1_000_000.0) * OPENAI_OUT_CNY_PER_M,
                        4,
                    )
                )
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("OpenAI Deep Dive returned empty choices")
                raw_text = str((choices[0].get("message") or {}).get("content") or "")
                parsed = _extract_json_object(raw_text)
                return parsed, model, p_tok, c_tok, est_cost

        if is_local:
            async with _LOCAL_LLM_SEMAPHORE:
                return await _invoke_openai()
        return await _invoke_openai()

    raise RuntimeError("No LLM provider configured")


async def generate_item_deep_dive(
    repo: Repository,
    canonical_id: str,
    settings: AppSettings,
    *,
    lang: str | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Generate (or return cached) structured Deep Dive analysis for a single canonical item."""
    target_lang = _normalize_lang(lang, fallback=getattr(settings, "output_language", "zh"))

    detail = repo.get_item_detail(canonical_id)
    if detail is None:
        raise KeyError(f"Canonical item not found: {canonical_id}")

    if not force:
        cached = repo.get_item_deep_dive(canonical_id, target_lang)
        if cached is not None:
            return cached

    t0 = time.perf_counter()
    enriched = await _enrich_item_sources(detail, settings)
    fallback_content = _build_fallback_deep_dive(detail, enriched, target_lang)

    content = fallback_content
    model_used = "local-fallback"
    est_cost_cny = 0.0
    p_tok = 0
    c_tok = 0

    if settings.is_llm_configured():
        try:
            parsed, model_used, p_tok, c_tok, est_cost_cny = await _call_llm_deep_dive(
                detail, enriched, target_lang, settings
            )
            content = _normalize_deep_dive_content(parsed, fallback_content)
        except Exception as exc:
            logger.warning(
                "Deep Dive LLM synthesis failed for %s (%s); using local fallback",
                canonical_id,
                redact_secrets(exc)[:260],
            )
            content = fallback_content
            model_used = "local-fallback"
            est_cost_cny = 0.0
            p_tok = 0
            c_tok = 0

    saved = repo.save_item_deep_dive(
        canonical_id=canonical_id,
        lang=target_lang,
        content=content,
        model_used=model_used,
        est_cost_cny=est_cost_cny,
    )

    if p_tok > 0 or c_tok > 0:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        try:
            repo.record_source_run(
                run_id=f"deep_dive_{uuid.uuid4().hex[:8]}",
                stage="deep_dive",
                status="ok",
                items_count=1,
                duration_ms=dur_ms,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                est_cost_cny=est_cost_cny,
            )
        except Exception:
            pass

    return saved
