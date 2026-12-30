"""Weekly AI Digest synthesis engine, ISO Monday week helpers, and Monday auto-refresh scheduler."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from backend.config import AppSettings, is_loopback_url, load_settings, redact_secrets
from backend.ingest.base import build_async_client, request_with_retry
from backend.pipeline.scorer_stage2 import (
    GEMINI_IN_CNY_PER_M,
    GEMINI_OUT_CNY_PER_M,
    OPENAI_IN_CNY_PER_M,
    OPENAI_OUT_CNY_PER_M,
    _extract_json_object,
)
from backend.storage.repository import Repository, local_now_iso

logger = logging.getLogger("ai_pulse.pipeline.weekly")

WEEKLY_SYSTEM_PROMPT = """你是 AI Pulse（每周 AI 简报）的主编与技术趋势分析师。
你的任务是将过去一周精选的 Top AI 开源项目、论文与创意应用（覆盖 Track A 硬核科研与 Track B 创意应用）凝练为一份高信息密度、结构清晰的中文周报。

### 严格输出 JSON 对象（不要输出任何额外说明或 Markdown 代码块）：
{
  "headline": "18~32字中文周报主标题，点出本周最具代表性的 1~2 条技术主线，克制高级、拒绝标题党",
  "executive_summary": "2~3 句流畅凝练的中文总览（90~180字），概括本周算法突破与创意落地的整体脉络与社区共识",
  "trends": [
    {
      "title": "8~16字趋势小标题",
      "detail": "35~75字中文趋势解读，结合具体项目或技术信号说明为何值得关注",
      "tag": "2~8字核心标签，如 Agent/MCP、推理加速、3D生成、世界模型"
    }
  ],
  "item_notes": {
    "<canonical_id>": "一句话中文里程碑评语（25~55字），说明它为何入选本周 Top 10 及其独特价值"
  }
}

### 约束：
1. `trends` 必须包含 3~4 条有区分度的趋势洞察。
2. `item_notes` 必须为输入列表中的每一个 `canonical_id` 提供一句中文评语（25~55字）。
3. 所有展示文本必须使用自然流畅的简体中文。
"""


WEEKLY_SYSTEM_PROMPT_EN = """You are the Editor-in-Chief and Technology Trend Analyst for AI Pulse (Weekly AI Briefing).
Your job is to distill the past week's top curated AI open-source projects, research papers, and creative builds (spanning Track A Research & Algorithms and Track B Creative & Applied) into a crisp, high-signal editorial weekly briefing in English.

### Strictly return a JSON object (no extra commentary or Markdown code fences):
{
  "headline": "Crisp 8~15 word English magazine headline capturing 1~2 defining technical themes of the week — editorial, restrained, zero clickbait",
  "executive_summary": "2~3 crisp, fluent English sentences (50~100 words) summarizing the week's algorithmic breakthroughs, creative builds, and developer consensus",
  "trends": [
    {
      "title": "4~9 word English trend title",
      "detail": "20~45 word English trend analysis referencing concrete projects or technical signals explaining why it matters",
      "tag": "1~3 word English topic tag, e.g. Agent/MCP, Inference, 3D Generation, World Models"
    }
  ],
  "item_notes": {
    "<canonical_id>": "One crisp English milestone blurb (15~32 words) explaining why it earned a spot in this week's Top 10 and its unique value"
  }
}

### Constraints:
1. `trends` must contain 3~4 distinct trend insights.
2. `item_notes` must provide one crisp English blurb (15~32 words) for EVERY `canonical_id` in the input list.
3. ALL display text MUST be written in natural, magazine-grade English (never Chinese).
"""


def _parse_schedule_hhmm(schedule_time: str = "07:30") -> tuple[int, int]:
    """Parse HH:MM schedule string cleanly, falling back to (7, 30)."""
    m = re.match(r"^\s*(\d{1,2})\s*:\s*(\d{1,2})\s*$", str(schedule_time or ""))
    if not m:
        return 7, 30
    hh = max(0, min(23, int(m.group(1))))
    mm = max(0, min(59, int(m.group(2))))
    return hh, mm


def _resolve_local_datetime(dt: datetime | None = None) -> datetime:
    """Return provided datetime (preserving its date/time) or current local timezone datetime."""
    if dt is not None:
        return dt
    return datetime.now().astimezone()


def get_iso_week_bounds(dt: datetime | None = None) -> tuple[str, str, str]:
    """Return (week_key, monday_str, sunday_str) for the ISO Monday-based week.

    Example: 2026-12-30 (Wed) -> ('2026-W53', '2026-12-28', '2027-01-03').
    """
    ref = _resolve_local_datetime(dt)
    d = ref.date()
    iso = d.isocalendar()
    week_key = f"{iso.year}-W{iso.week:02d}"
    monday = d - timedelta(days=d.weekday())
    sunday = monday + timedelta(days=6)
    return week_key, monday.strftime("%Y-%m-%d"), sunday.strftime("%Y-%m-%d")


def next_monday_refresh_str(schedule_time: str = "07:30", now: datetime | None = None) -> str:
    """Return human-readable next Monday refresh time, e.g. '2027-01-04（周一）07:30'."""
    ref = _resolve_local_datetime(now)
    hh, mm = _parse_schedule_hhmm(schedule_time)
    days_ahead = (7 - ref.weekday()) % 7
    if days_ahead == 0 and (ref.hour, ref.minute) >= (hh, mm):
        days_ahead = 7
    target_date = ref.date() + timedelta(days=days_ahead)
    return f"{target_date.strftime('%Y-%m-%d')}（周一）{hh:02d}:{mm:02d}"


def should_run_scheduled_monday_check(
    now: datetime | None = None,
    schedule_time: str = "07:30",
) -> bool:
    """Return True when local time is Monday at or past schedule_time."""
    ref = _resolve_local_datetime(now)
    if ref.weekday() != 0:
        return False
    hh, mm = _parse_schedule_hhmm(schedule_time)
    return (ref.hour, ref.minute) >= (hh, mm)


def _select_weekly_milestones(
    candidates: list[dict[str, Any]],
    max_items: int = 10,
) -> list[dict[str, Any]]:
    """Select up to `max_items` weekly milestones balancing Track A (algorithmic), Track B (creative),
    hybrid breakthroughs, cross-source resonance, and user bookmarks."""
    if not candidates:
        return []

    def _priority_key(it: dict[str, Any]) -> tuple[int, int, float, int, int]:
        bookmarked = 1 if (it.get("user_action") or {}).get("is_bookmarked") else 0
        resonant = 1 if int(it.get("resonance_count") or 1) >= 2 else 0
        score = float((it.get("scores") or {}).get("final") or 0.0)
        res_cnt = int(it.get("resonance_count") or 1)
        delta = int(it.get("star_delta_24h") or 0)
        return (bookmarked, resonant, score, res_cnt, delta)

    ordered = sorted(candidates, key=_priority_key, reverse=True)
    hybrids = [it for it in ordered if it.get("track") == "hybrid"]
    algos = [it for it in ordered if it.get("track") == "algorithmic"]
    creatives = [it for it in ordered if it.get("track") == "creative"]

    picked: list[dict[str, Any]] = []
    picked_ids: set[str] = set()

    def _add(it: dict[str, Any]) -> bool:
        cid = str(it.get("canonical_id") or "")
        if not cid or cid in picked_ids or len(picked) >= max_items:
            return False
        picked.append(it)
        picked_ids.add(cid)
        return True

    # 1. Lead with up to 2-3 top hybrid breakthroughs
    hybrid_cap = min(3, max(1, max_items // 4))
    for it in hybrids[:hybrid_cap]:
        _add(it)

    # 2. Balance Track A (hardcore research) and Track B (creative applications)
    remaining = max(0, max_items - len(picked))
    quota_a = remaining // 2
    quota_b = remaining - quota_a

    added_a = 0
    for it in algos:
        if added_a >= quota_a:
            break
        if _add(it):
            added_a += 1

    added_b = 0
    for it in creatives:
        if added_b >= quota_b:
            break
        if _add(it):
            added_b += 1

    # 3. Backfill from all remaining ordered candidates
    for it in ordered:
        if len(picked) >= max_items:
            break
        _add(it)

    # Final ordering for presentation: bookmarked first, then score_final & resonance
    picked.sort(
        key=lambda it: (
            1 if (it.get("user_action") or {}).get("is_bookmarked") else 0,
            float((it.get("scores") or {}).get("final") or 0.0),
            int(it.get("resonance_count") or 1),
        ),
        reverse=True,
    )
    return picked[:max_items]


def _make_local_item_note(item: dict[str, Any], output_language: str = "zh") -> str:
    """Build a crisp 1-sentence weekly takeaway for a milestone item in zh or en."""
    is_en = (output_language or "zh").strip().lower() == "en"
    res_cnt = int(item.get("resonance_count") or 1)
    delta = int(item.get("star_delta_24h") or 0)

    if is_en:
        track_label = {
            "algorithmic": "Research",
            "creative": "Creative",
            "hybrid": "Hybrid Breakthrough",
        }.get(str(item.get("track") or "creative"), "Curated Signal")
        one_liner = str(item.get("one_liner") or item.get("primary_title") or item.get("title_zh") or "").strip()
        one_liner = re.sub(r"\s+", " ", one_liner)
        prefix = track_label
        if res_cnt >= 2:
            prefix += f" · {res_cnt}-Source Resonance"
        elif delta >= 50:
            prefix += f" · +{delta}★ in 24h"
        max_tail = 96
        tail = one_liner[:max_tail].rstrip(",.;: ") + ("…" if len(one_liner) > max_tail else "")
        if not tail:
            tail = "Top AI community milestone of the week"
        return f"[{prefix}] {tail}"

    track_label = {
        "algorithmic": "硬核科研",
        "creative": "创意应用",
        "hybrid": "双轨突破",
    }.get(str(item.get("track") or "creative"), "精选信号")

    one_liner = str(item.get("one_liner") or item.get("title_zh") or item.get("primary_title") or "").strip()
    one_liner = re.sub(r"\s+", " ", one_liner)

    prefix = f"{track_label}"
    if res_cnt >= 2:
        prefix += f" · {res_cnt} 源共振"
    elif delta >= 50:
        prefix += f" · 24h +{delta}★"

    max_tail = 42
    tail = one_liner[:max_tail].rstrip("，。；,. ") + ("…" if len(one_liner) > max_tail else "")
    if not tail:
        tail = "本周高潜 AI 社区焦点项目"
    return f"【{prefix}】{tail}"


def _build_local_fallback_weekly(
    week_key: str,
    week_start: str,
    week_end: str,
    top_items: list[dict[str, Any]],
    stats: dict[str, Any],
    output_language: str = "zh",
) -> dict[str, Any]:
    """Deterministic weekly briefing generator (zh / en) when LLM key is absent or unavailable."""
    is_en = (output_language or "zh").strip().lower() == "en"

    if not top_items:
        if is_en:
            return {
                "headline": f"{week_key} Weekly AI Briefing: Awaiting First Curated Signals",
                "executive_summary": (
                    f"Not enough curated daily signals have been collected yet for {week_start} to {week_end}. "
                    "Click 'Sync Now' to ingest today's multi-source feed, or wait for the automatic Monday refresh to compile your Weekly AI Briefing."
                ),
                "trends": [
                    {
                        "title": "Multi-Source Signal Radar Ready",
                        "detail": "Connected to GitHub, arXiv, Hugging Face, Hacker News, and Tier-1 Lab RSS. Weekly trends will be distilled automatically after your first sync.",
                        "tag": "Standby",
                    }
                ],
                "item_notes": {},
            }
        return {
            "headline": f"{week_key} AI 周报：等待本周首批高潜信号入库",
            "executive_summary": (
                f"当前统计周期（{week_start} 至 {week_end}）尚未积累足够的每日精选信号。"
                "请先点击立即同步采集今日多源数据，或等待每周一自动刷新以生成完整的每周 AI 简报。"
            ),
            "trends": [
                {
                    "title": "多源信号雷达已就绪",
                    "detail": "系统已对接 GitHub、arXiv、Hugging Face、Hacker News 与顶级 Lab RSS，完成同步后将自动提炼每周趋势。",
                    "tag": "系统待命",
                }
            ],
            "item_notes": {},
        }

    top_tags = stats.get("top_tags") or []
    tag_names = [str(t[0]) for t in top_tags if isinstance(t, (list, tuple)) and t]

    algo_cnt = sum(1 for it in top_items if it.get("track") in ("algorithmic", "hybrid"))
    creative_cnt = sum(1 for it in top_items if it.get("track") in ("creative", "hybrid"))
    resonant_cnt = sum(1 for it in top_items if int(it.get("resonance_count") or 1) >= 2)
    star_delta = int(stats.get("total_star_delta") or 0)
    days_cov = max(1, int(stats.get("days_covered") or 1))

    if is_en:
        t1 = tag_names[0] if len(tag_names) >= 1 else "Frontier AI"
        t2 = tag_names[1] if len(tag_names) >= 2 else "Applied Builds"

        headline = f"{t1} & {t2}: Top {len(top_items)} AI Milestones This Week"
        if len(headline) > 76:
            headline = f"{t1} Leads This Week's Top {len(top_items)} AI Milestones"

        executive_summary = (
            f"Over the past {days_cov} day(s), AI Pulse tracked {int(stats.get('total_raw') or 0)} multi-source signals "
            f"and curated {len(top_items)} milestone highlights spanning {algo_cnt} research breakthroughs and {creative_cnt} creative builds. "
            f"Developer momentum centered on {t1} and {t2}, with {resonant_cnt} cross-platform resonant hits and +{star_delta} GitHub stars gained."
        )

        trends: list[dict[str, Any]] = []
        for tag_entry in top_tags[:3]:
            if not isinstance(tag_entry, (list, tuple)) or len(tag_entry) < 2:
                continue
            tag_name, tag_cnt = str(tag_entry[0]), int(tag_entry[1])
            matching = [
                it.get("primary_title") or it.get("title_zh") or ""
                for it in top_items
                if tag_name in (it.get("sub_tags") or [])
            ]
            sample_str = ", ".join(m[:34] for m in matching[:2] if m)
            detail = (
                f"{tag_cnt} high-scoring projects pushed forward in {tag_name} this week"
                + (f", led by {sample_str}." if sample_str else ", drawing strong attention across research and builder communities.")
            )
            trends.append(
                {
                    "title": f"Rising Momentum in {tag_name}",
                    "detail": detail,
                    "tag": tag_name,
                }
            )

        if len(trends) < 3:
            trends.append(
                {
                    "title": "Research Breakthroughs Meet Creative Builds",
                    "detail": f"This week's Top {len(top_items)} maintained a balanced dual-track mix, with open-source reproducibility and live interactive demos leading adoption.",
                    "tag": "Dual-Track",
                }
            )
        if len(trends) < 3:
            trends.append(
                {
                    "title": "Cross-Platform Resonance Accelerates Breakouts",
                    "detail": f"{resonant_cnt} milestone project(s) trended across GitHub, arXiv, Hugging Face, and community feeds simultaneously this week.",
                    "tag": "Resonance",
                }
            )

        item_notes = {str(it["canonical_id"]): _make_local_item_note(it, output_language="en") for it in top_items}
        return {
            "headline": headline,
            "executive_summary": executive_summary,
            "trends": trends[:4],
            "item_notes": item_notes,
        }

    t1 = tag_names[0] if len(tag_names) >= 1 else "前沿架构"
    t2 = tag_names[1] if len(tag_names) >= 2 else "创意应用"

    headline = f"{t1}与{t2}齐头并进：本周 {len(top_items)} 大 AI 里程碑复盘"
    if len(headline) > 32:
        headline = f"{t1}领衔本周 AI 里程碑复盘"

    executive_summary = (
        f"过去 {days_cov} 天共追踪 {int(stats.get('total_raw') or 0)} 条多源原始信号并精选出 {len(top_items)} 项里程碑项目，"
        f"涵盖 {algo_cnt} 项硬核科研突破与 {creative_cnt} 项高互动创意应用。"
        f"本周社区讨论高度聚焦 {t1} 与 {t2}，其中 {resonant_cnt} 个项目触发跨平台共振，累计 Star 增量达 +{star_delta}。"
    )

    # Build 3-4 trend summaries grouped by top tags or tracks
    trends = []
    used_tags: set[str] = set()
    for tag_entry in top_tags[:3]:
        if not isinstance(tag_entry, (list, tuple)) or len(tag_entry) < 2:
            continue
        tag_name, tag_cnt = str(tag_entry[0]), int(tag_entry[1])
        used_tags.add(tag_name)
        matching = [
            it.get("title_zh") or it.get("primary_title") or ""
            for it in top_items
            if tag_name in (it.get("sub_tags") or [])
        ]
        sample_str = "、".join(m[:18] for m in matching[:2] if m)
        detail = (
            f"本周共有 {tag_cnt} 个高分项目围绕「{tag_name}」展开突破"
            + (f"，代表作包括 {sample_str}。" if sample_str else "，成为开发者与研究者共同关注的热点主线。")
        )
        trends.append(
            {
                "title": f"{tag_name}热度持续攀升",
                "detail": detail,
                "tag": tag_name,
            }
        )

    if len(trends) < 3:
        trends.append(
            {
                "title": "硬核算法与创意应用双向奔赴",
                "detail": f"本周 Top {len(top_items)} 榜单中硬核科研与创意落地保持均衡分布，开源可复现与在线可体验成为核心竞争力。",
                "tag": "双轨生态",
            }
        )
    if len(trends) < 3:
        trends.append(
            {
                "title": "跨平台共振加速黑马项目出圈",
                "detail": f"本周共有 {resonant_cnt} 项里程碑在 GitHub、arXiv、HF 与社区同时引发关注，优质开源工具传播效率显著提升。",
                "tag": "跨源共振",
            }
        )

    item_notes = {str(it["canonical_id"]): _make_local_item_note(it, output_language="zh") for it in top_items}
    return {
        "headline": headline,
        "executive_summary": executive_summary,
        "trends": trends[:4],
        "item_notes": item_notes,
    }


def _build_weekly_user_prompt(
    week_key: str,
    week_start: str,
    week_end: str,
    top_items: list[dict[str, Any]],
    stats: dict[str, Any],
    output_language: str = "zh",
) -> str:
    is_en = (output_language or "zh").strip().lower() == "en"
    compact_items = []
    for idx, it in enumerate(top_items, start=1):
        compact_items.append(
            {
                "rank_hint": idx,
                "canonical_id": it["canonical_id"],
                "title_zh": it.get("title_zh") or it.get("primary_title"),
                "primary_title": it.get("primary_title"),
                "track": it.get("track"),
                "sub_tags": (it.get("sub_tags") or [])[:4],
                "one_liner": (it.get("one_liner") or "")[:180],
                "sources": it.get("source_types") or [],
                "resonance_count": int(it.get("resonance_count") or 1),
                "stars": int(it.get("stars") or 0),
                "star_delta_24h": int(it.get("star_delta_24h") or 0),
                "score_final": (it.get("scores") or {}).get("final", 0.0),
                "is_bookmarked": bool((it.get("user_action") or {}).get("is_bookmarked")),
            }
        )

    payload = {
        "week_key": week_key,
        "week_start": week_start,
        "week_end": week_end,
        "stats": stats,
        "top_items": compact_items,
    }
    if is_en:
        return (
            "Based on this week's AI Pulse stats and Top milestone items below, generate the strict English Weekly Briefing JSON:\n"
            + json.dumps(payload, ensure_ascii=False, indent=1)
        )
    return (
        "请基于以下本周 AI Pulse 统计与 Top 里程碑条目，生成严格符合约定结构的中文周报 JSON：\n"
        + json.dumps(payload, ensure_ascii=False, indent=1)
    )


async def _call_llm_weekly_synthesis(
    week_key: str,
    week_start: str,
    week_end: str,
    top_items: list[dict[str, Any]],
    stats: dict[str, Any],
    settings: AppSettings,
) -> tuple[dict[str, Any], str, int, int, float]:
    """Send 1 single structured JSON request to Gemini (with failover) or OpenAI-compat."""
    provider = (settings.llm_provider or "gemini").strip().lower()
    output_lang = getattr(settings, "output_language", "zh") or "zh"
    weekly_sys_prompt = WEEKLY_SYSTEM_PROMPT_EN if output_lang == "en" else WEEKLY_SYSTEM_PROMPT
    llm_ready = settings.is_llm_configured()
    use_gemini = llm_ready and provider == "gemini"
    use_openai = llm_ready and provider == "openai"

    user_prompt = _build_weekly_user_prompt(
        week_key, week_start, week_end, top_items, stats, output_language=output_lang
    )

    if use_gemini:
        async with build_async_client(settings, timeout=45.0) as client:
            api_key = settings.effective_gemini_key()
            model = (settings.gemini_model or "gemini-3-flash-preview").strip()
            base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
            url = f"{base}/v1beta/models/{model}:generateContent"
            body = {
                "systemInstruction": {"parts": [{"text": weekly_sys_prompt}]},
                "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
                "generationConfig": {
                    "temperature": 0.3,
                    "responseMimeType": "application/json",
                },
            }
            model_used = model
            resp = await request_with_retry(
                client,
                "POST",
                url,
                headers={"x-goog-api-key": api_key},
                json=body,
                retries=2,
                backoff_base=1.5,
            )
            if resp.status_code in (429, 503, 504) or (
                resp.status_code == 404 and ("preview" in model_used.lower() or "3.5" in model_used.lower())
            ):
                for fb_model in ("gemini-3.5-flash-lite", "gemini-2.5-flash"):
                    if fb_model == model:
                        continue
                    logger.warning(
                        "Weekly digest model %s hit HTTP %d; failing over to %s",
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
                    if resp.status_code == 200:
                        break
                    if resp.status_code not in (404, 429, 503, 504):
                        break
            if resp.status_code != 200:
                raise RuntimeError(redact_secrets(f"Gemini Weekly HTTP {resp.status_code}: {resp.text[:260]}"))

            data = resp.json()
            usage = data.get("usageMetadata") or {}
            p_tok = int(usage.get("promptTokenCount") or 0)
            c_tok = int(usage.get("candidatesTokenCount") or 0)
            est_cost = round(
                (p_tok / 1_000_000.0) * GEMINI_IN_CNY_PER_M + (c_tok / 1_000_000.0) * GEMINI_OUT_CNY_PER_M,
                4,
            )
            candidates = data.get("candidates") or []
            if not candidates:
                raise RuntimeError("Gemini Weekly returned empty candidates")
            parts = (candidates[0].get("content") or {}).get("parts") or []
            raw_text = "".join(str(p.get("text") or "") for p in parts)
            parsed = _extract_json_object(raw_text)
            return parsed, model_used, p_tok, c_tok, est_cost

    if use_openai:
        base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
        is_local = is_loopback_url(base_url)
        client_timeout = 120.0 if is_local else 45.0
        sem = asyncio.Semaphore(1) if is_local else None

        async def _invoke_openai() -> tuple[dict[str, Any], str, int, int, float]:
            async with build_async_client(settings, timeout=client_timeout, target_url=base_url) as client:
                model = (settings.openai_model or "gpt-4o-mini").strip()
                headers = {"Content-Type": "application/json"}
                if settings.effective_openai_key():
                    headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
                body = {
                    "model": model,
                    "temperature": 0.3,
                    "response_format": {"type": "json_object"},
                    "messages": [
                        {"role": "system", "content": weekly_sys_prompt},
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
                        "OpenAI-compat weekly endpoint returned HTTP %d with response_format; retrying without it",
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
                    raise RuntimeError(redact_secrets(f"OpenAI Weekly HTTP {resp.status_code}: {resp.text[:260]}"))
                data = resp.json()
                usage = data.get("usage") or {}
                p_tok = int(usage.get("prompt_tokens") or 0)
                c_tok = int(usage.get("completion_tokens") or 0)
                est_cost = (
                    0.0
                    if is_local
                    else round(
                        (p_tok / 1_000_000.0) * OPENAI_IN_CNY_PER_M + (c_tok / 1_000_000.0) * OPENAI_OUT_CNY_PER_M,
                        4,
                    )
                )
                choices = data.get("choices") or []
                if not choices:
                    raise RuntimeError("OpenAI Weekly returned empty choices")
                raw_text = str((choices[0].get("message") or {}).get("content") or "")
                parsed = _extract_json_object(raw_text)
                return parsed, model, p_tok, c_tok, est_cost

        if sem is not None:
            async with sem:
                return await _invoke_openai()
        return await _invoke_openai()

    raise RuntimeError("No LLM API key configured")


def _normalize_synthesis(
    parsed: dict[str, Any],
    fallback: dict[str, Any],
    top_items: list[dict[str, Any]],
    output_language: str = "zh",
) -> dict[str, Any]:
    """Validate and merge LLM weekly synthesis with deterministic fallback defaults."""
    is_en = (output_language or "zh").strip().lower() == "en"
    default_tag = "AI Trends" if is_en else "AI趋势"

    headline = str(parsed.get("headline") or "").strip() or fallback["headline"]
    executive_summary = (
        str(parsed.get("executive_summary") or parsed.get("macro_summary") or "").strip()
        or fallback["executive_summary"]
    )

    raw_trends = parsed.get("trends")
    trends: list[dict[str, str]] = []
    if isinstance(raw_trends, list):
        for tr in raw_trends:
            if not isinstance(tr, dict):
                continue
            title = str(tr.get("title") or "").strip()
            detail = str(tr.get("detail") or tr.get("summary") or "").strip()
            tag = str(tr.get("tag") or default_tag).strip().lstrip("#")
            if title and detail:
                trends.append({"title": title, "detail": detail, "tag": tag or default_tag})
            if len(trends) >= 4:
                break
    if not trends:
        trends = list(fallback["trends"])

    raw_notes = parsed.get("item_notes") or parsed.get("item_blurb")
    notes_map: dict[str, str] = {}
    if isinstance(raw_notes, dict):
        for k, v in raw_notes.items():
            val = str(v or "").strip()
            if val:
                notes_map[str(k)] = val

    merged_notes: dict[str, str] = {}
    fallback_notes = fallback.get("item_notes") or {}
    for it in top_items:
        cid = str(it["canonical_id"])
        merged_notes[cid] = (
            notes_map.get(cid)
            or fallback_notes.get(cid)
            or _make_local_item_note(it, output_language=output_language)
        )

    return {
        "headline": headline,
        "executive_summary": executive_summary,
        "trends": trends,
        "item_notes": merged_notes,
    }


async def generate_weekly_digest(
    force: bool = False,
    days: int = 7,
    *,
    repo: Repository | None = None,
    settings: AppSettings | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Generate (or return cached) ISO Monday-based weekly AI digest and persist to SQLite."""
    repo = repo or Repository()
    settings = settings or load_settings()
    ref = _resolve_local_datetime(now)
    week_key, week_start, week_end = get_iso_week_bounds(ref)

    if not force:
        existing = repo.get_weekly_digest(week_key)
        if existing is not None:
            return existing

    t0 = time.perf_counter()
    recent_items = repo.get_recent_selected_items(days=days, limit=40)
    top_items = _select_weekly_milestones(recent_items, max_items=10)
    raw_stats = repo.get_weekly_raw_stats(days=days)
    stats = {
        "days_covered": int(raw_stats.get("days_covered") or 0),
        "total_raw": int(raw_stats.get("total_raw") or 0),
        "total_canonical": int(raw_stats.get("total_canonical") or 0),
        "milestone_count": len(top_items),
        "total_star_delta": int(raw_stats.get("total_star_delta") or 0),
        "top_tags": raw_stats.get("top_tags") or [],
    }

    output_lang = getattr(settings, "output_language", "zh") or "zh"
    fallback = _build_local_fallback_weekly(
        week_key, week_start, week_end, top_items, stats, output_language=output_lang
    )
    synthesis = fallback
    model_used = "local-heuristic-fallback"
    p_tok = 0
    c_tok = 0
    est_cost = 0.0

    llm_configured = settings.is_llm_configured()

    if llm_configured and top_items:
        try:
            parsed, model_used, p_tok, c_tok, est_cost = await _call_llm_weekly_synthesis(
                week_key, week_start, week_end, top_items, stats, settings
            )
            synthesis = _normalize_synthesis(parsed, fallback, top_items, output_language=output_lang)
        except Exception as exc:
            safe_err = redact_secrets(str(exc))[:260]
            logger.warning("Weekly digest LLM synthesis failed; using local fallback: %s", safe_err)
            synthesis = fallback
            model_used = "local-heuristic-fallback"
            p_tok = 0
            c_tok = 0
            est_cost = 0.0

    top_items_payload = [
        {
            "canonical_id": str(it["canonical_id"]),
            "weekly_note": str(
                (synthesis.get("item_notes") or {}).get(str(it["canonical_id"]))
                or _make_local_item_note(it, output_language=output_lang)
            ),
            "rank": idx,
        }
        for idx, it in enumerate(top_items, start=1)
    ]

    generated_at = ref.isoformat(timespec="seconds") if now is not None else local_now_iso()
    record = {
        "week_key": week_key,
        "week_start": week_start,
        "week_end": week_end,
        "headline": synthesis["headline"],
        "executive_summary": synthesis["executive_summary"],
        "trends": synthesis["trends"],
        "top_items": top_items_payload,
        "stats": stats,
        "llm_model_used": model_used,
        "est_cost_cny": est_cost,
        "generated_at": generated_at,
    }
    repo.save_weekly_digest(record)

    dur_ms = int((time.perf_counter() - t0) * 1000)
    try:
        repo.record_source_run(
            run_id=f"weekly_{week_key}_{uuid.uuid4().hex[:6]}",
            stage="weekly_digest",
            status="ok",
            items_count=len(top_items),
            duration_ms=dur_ms,
            prompt_tokens=p_tok,
            completion_tokens=c_tok,
            est_cost_cny=est_cost,
        )
    except Exception:
        pass

    hydrated = repo.get_weekly_digest(week_key)
    if hydrated is not None:
        return hydrated

    # Fallback return if DB row somehow wasn't found (should never happen)
    return {
        "week_key": week_key,
        "week_start": week_start,
        "week_end": week_end,
        "headline": synthesis["headline"],
        "executive_summary": synthesis["executive_summary"],
        "trends": synthesis["trends"],
        "top_items": [
            {"rank": idx, "weekly_note": top_items_payload[idx - 1]["weekly_note"], "item": it}
            for idx, it in enumerate(top_items, start=1)
        ],
        "stats": stats,
        "llm_model_used": model_used,
        "est_cost_cny": est_cost,
        "generated_at": generated_at,
    }


def _is_weekly_populated(digest: dict[str, Any] | None) -> bool:
    """Return True only when a weekly digest contains real milestone items (not an empty placeholder)."""
    if not digest:
        return False
    top_items = digest.get("top_items") or []
    milestone_count = int((digest.get("stats") or {}).get("milestone_count") or 0)
    return len(top_items) > 0 and milestone_count > 0


async def maybe_auto_refresh_monday_weekly(
    *,
    repo: Repository | None = None,
    settings: AppSettings | None = None,
    now: datetime | None = None,
    allow_bootstrap: bool = False,
) -> bool:
    """Auto-generate this week's digest on Mondays (or initial bootstrap) once real items exist.

    Skips persistence when the DB has 0 items (preventing empty placeholder rows during auto runs),
    and treats any pre-existing empty placeholder digest (len(top_items) == 0 / milestone_count == 0)
    as not yet populated so it regenerates once real items exist.
    Returns True if a new weekly digest was generated, False if skipped.
    """
    repo = repo or Repository()
    settings = settings or load_settings()
    ref = _resolve_local_datetime(now)
    week_key, _, _ = get_iso_week_bounds(ref)

    if not repo.get_recent_selected_items(days=7, limit=1):
        logger.debug("Skipping weekly auto-refresh for %s: database has no items yet", week_key)
        return False

    existing = repo.get_weekly_digest(week_key)
    is_monday = ref.weekday() == 0
    if is_monday:
        if not _is_weekly_populated(existing):
            logger.info("Monday auto-refresh triggered for weekly digest %s", week_key)
            await generate_weekly_digest(force=True, repo=repo, settings=settings, now=ref)
            return True
        return False

    if allow_bootstrap:
        latest = repo.get_weekly_digest("latest")
        if not _is_weekly_populated(existing) and not _is_weekly_populated(latest):
            logger.info("Bootstrapping initial weekly digest %s after daily sync", week_key)
            await generate_weekly_digest(force=True, repo=repo, settings=settings, now=ref)
            return True

    return False


def start_monday_weekly_scheduler(
    stop_event: threading.Event,
    interval_seconds: int = 900,
) -> threading.Thread:
    """Start a lightweight background daemon thread checking every 15 min for Monday auto-refresh."""

    def _loop() -> None:
        # Short initial delay so startup finishes cleanly
        if stop_event.wait(5.0):
            return
        while not stop_event.is_set():
            try:
                settings = load_settings()
                now = datetime.now().astimezone()
                if should_run_scheduled_monday_check(now=now, schedule_time=settings.schedule_time):
                    asyncio.run(maybe_auto_refresh_monday_weekly(settings=settings, now=now))
            except Exception as exc:
                logger.warning("Background Monday weekly scheduler error: %s", redact_secrets(exc))
            if stop_event.wait(max(30, int(interval_seconds))):
                break

    thread = threading.Thread(target=_loop, name="ai-pulse-weekly-scheduler", daemon=True)
    thread.start()
    return thread
