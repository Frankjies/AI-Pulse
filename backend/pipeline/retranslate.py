"""Fast in-place retranslation of a single edition's already-selected cards (zero web scraping)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import uuid
from typing import Any

import httpx

from backend.config import AppSettings, is_loopback_url, redact_secrets
from backend.ingest.base import build_async_client, request_with_retry
from backend.pipeline.scorer_stage2 import (
    GEMINI_IN_CNY_PER_M,
    GEMINI_OUT_CNY_PER_M,
    OPENAI_IN_CNY_PER_M,
    OPENAI_OUT_CNY_PER_M,
    _cjk_ratio,
    _extract_json_object,
    _infer_sub_tags,
    _polish_zh_tech_text,
    _translate_en_to_zh,
    _translate_title_smart,
)
from backend.storage.repository import Repository

logger = logging.getLogger("ai_pulse.pipeline.retranslate")

_GEMINI_FAILOVER_STATUSES = (429, 503, 504)
_GEMINI_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash")

_ZH_TO_EN_TAGS: dict[str, str] = {
    "3D生成": "3D Generation",
    "游戏AI": "Game AI",
    "WebGPU/Shader": "WebGPU/Shader",
    "世界模型": "World Models",
    "推理加速": "Inference",
    "深度推理": "Reasoning",
    "架构创新": "Architecture",
    "Agent/MCP": "Agent/MCP",
    "多模态": "Multimodal",
    "开源生态": "Open Source",
    "在线Demo": "Live Demo",
    "创意应用": "Creative AI",
    "前沿论文": "Frontier Paper",
    "算法研究": "Research",
    "开源项目": "Open Source",
    "AI工程": "AI Engineering",
}
_EN_TO_ZH_TAGS: dict[str, str] = {v.lower(): k for k, v in _ZH_TO_EN_TAGS.items()}

RETRANSLATE_SYSTEM_PROMPT_EN = """You are the Senior Science Editor of AI Pulse.
Rewrite and translate the provided batch of curated AI digest cards into crisp, natural, magazine-grade English.

### Strictly return JSON `{"items": [...]}` (no extra commentary or Markdown fences):
For each input item, preserve `canonical_id` verbatim and output:
- `canonical_id`: string
- `title_display`: Crisp, engaging English display title (6~14 words; keep concise project names before a colon when applicable)
- `one_liner`: One natural English sentence (15~32 words) capturing what it does and why it stands out
- `why_it_matters`: Array of 3 crisp English bullet strings (12~28 words each)
- `mechanism_note`: Concise English technical/design breakdown (25~55 words)
- `sub_tags`: Array of 2~4 short English technical tags (e.g. ["3D Generation", "Inference", "Agent/MCP"])

### Rules:
1. ALL fields MUST be written in clean, natural English (zero leftover Chinese characters).
2. Preserve factual accuracy, technical terms, repo/paper names, and numbers.
"""

RETRANSLATE_SYSTEM_PROMPT_ZH = """你是 AI Pulse（每日 AI 灵感雷达）的首席中文科技编辑。
请将输入的精选 AI 卡片批次自然流畅地转写/翻译为高信息密度的简体中文杂志级文案。

### 严格返回 JSON `{"items": [...]}`（不要输出任何额外解释或 Markdown 代码块）：
对每条输入，原样保留 `canonical_id` 并输出：
- `canonical_id`: string
- `title_display`: 精炼吸睛但不标题党的中文标题（18~36字；若有简短项目代号/缩写可放在中文冒号前，如 `Prompt2World：一句话实时生成可交互 3D 关卡`）
- `one_liner`: 纯中文一句话核心看点（30~65字）
- `why_it_matters`: 长度为 3 的中文亮点数组（每条 20~45字）
- `mechanism_note`: 纯中文核心机制或架构拆解（40~90字）
- `sub_tags`: 2~4 个简短中文或标准技术标签（如 ["推理加速", "3D生成", "Agent/MCP"]）

### 铁律：
1. 所有展示文案必须为自然流畅的简体中文，准确保留专业术语与项目原名。
2. 严禁虚构未提供的数据指标。
"""


def _normalize_lang(target_lang: str | None) -> str:
    return "en" if str(target_lang or "zh").strip().lower() == "en" else "zh"


def _map_tags_to_lang(tags: list[str], blob: str, source_types: list[str], target_lang: str) -> list[str]:
    mapped: list[str] = []
    seen: set[str] = set()
    for raw_tag in tags or []:
        clean = str(raw_tag).strip().lstrip("#")
        if not clean:
            continue
        if target_lang == "en":
            val = _ZH_TO_EN_TAGS.get(clean, clean)
            if _cjk_ratio(val) > 0.1:
                continue
        else:
            val = _EN_TO_ZH_TAGS.get(clean.lower(), clean)
        if val not in seen:
            seen.add(val)
            mapped.append(val)
        if len(mapped) >= 4:
            break
    if not mapped:
        mapped = _infer_sub_tags(blob, source_types, output_language=target_lang)
    return mapped[:4]


def _deterministic_en_item(item: dict[str, Any], detail: dict[str, Any] | None) -> dict[str, Any]:
    """Deterministic zero-key EN retranslation restoring original English title & clean English copy."""
    primary_title = re.sub(r"^【[^】]{1,4}】\s*", "", str(item.get("primary_title") or "")).strip()
    primary_title = re.sub(r"\s+", " ", primary_title) or "Untitled AI Project"
    if len(primary_title) > 84:
        primary_title = primary_title[:81].rstrip() + "..."

    source_types = item.get("source_types") or []
    stars = int(item.get("stars") or 0)
    delta_24h = int(item.get("star_delta_24h") or 0)
    resonance = int(item.get("resonance_count") or 1)
    links = item.get("links") or {}
    raw_items = (detail or {}).get("raw_items") or []

    raw_summaries = [
        re.sub(r"\s+", " ", str(r.get("summary_raw") or "")).strip()
        for r in raw_items
        if isinstance(r, dict) and str(r.get("summary_raw") or "").strip()
    ]
    en_summary = next((s for s in raw_summaries if _cjk_ratio(s) < 0.15), "")

    blob = f"{primary_title} {item.get('subtitle') or ''} {en_summary}"
    sub_tags = _map_tags_to_lang(item.get("sub_tags") or [], blob, source_types, "en")

    existing_one_liner = str(item.get("one_liner") or "").strip()
    if existing_one_liner and _cjk_ratio(existing_one_liner) < 0.12:
        one_liner = existing_one_liner
    elif en_summary:
        first_sent = re.split(r"(?<=[.!?])\s+", en_summary)[0].strip()
        one_liner = (first_sent[:140].rstrip(",;: ") + "...") if len(first_sent) > 143 else first_sent
    elif stars > 0:
        one_liner = (
            f"Open-source build gaining +{delta_24h} GitHub stars in 24h ({stars} total), "
            f"focused on {' / '.join(sub_tags[:2])}."
        )
    else:
        one_liner = (
            f"Curated signal from {', '.join(source_types) or 'multi-source feeds'}, "
            f"focused on {' / '.join(sub_tags[:2])}."
        )

    existing_why = [
        str(b).strip()
        for b in (item.get("why_it_matters") or [])
        if str(b).strip() and _cjk_ratio(str(b)) < 0.12
    ]
    if len(existing_why) >= 2:
        why_it_matters = existing_why[:3]
    else:
        why_it_matters = []
        if resonance >= 2:
            why_it_matters.append(
                f"Cross-platform resonance across {resonance} sources ({', '.join(source_types)})."
            )
        elif delta_24h >= 30:
            why_it_matters.append(
                f"Strong breakout velocity: +{delta_24h} GitHub stars in 24h ({stars} total)."
            )
        else:
            why_it_matters.append(
                f"Frontier signal surfaced from {', '.join(source_types) or 'community feeds'} in {' / '.join(sub_tags[:2])}."
            )

        if "github" in links and "arxiv" in links:
            why_it_matters.append("Ships with both a technical paper and open-source code for direct verification.")
        elif "demo" in links or "hf_space" in source_types:
            why_it_matters.append("Includes an interactive online demo playable directly in the browser.")
        elif "github" in links:
            why_it_matters.append("Open-source repository ready to inspect, benchmark, or adapt locally.")
        else:
            why_it_matters.append("High technical signal worth tracking across frontier AI developments.")

        scores = item.get("scores") or {}
        why_it_matters.append(
            f"Curated for today's edition with final score {scores.get('final', 0.0)} "
            f"(Algo {scores.get('llm_algo', 0.0)} / Creative {scores.get('llm_creative', 0.0)})."
        )

    existing_mech = str(item.get("mechanism_note") or "").strip()
    if existing_mech and _cjk_ratio(existing_mech) < 0.12:
        mechanism_note = existing_mech
    elif en_summary:
        mechanism_note = f"Core focus: {' / '.join(sub_tags[:3])}. {en_summary[:220]}"
    else:
        mechanism_note = (
            f"Core focus: {' / '.join(sub_tags[:3])}. "
            "Open the attached repository, paper, or demo link to inspect the full implementation."
        )

    return {
        "title_display": primary_title,
        "one_liner": one_liner,
        "why_it_matters": why_it_matters[:3],
        "mechanism_note": mechanism_note,
        "sub_tags": sub_tags,
    }


async def _deterministic_zh_item(
    item: dict[str, Any],
    detail: dict[str, Any] | None,
    client: httpx.AsyncClient | None,
) -> dict[str, Any]:
    """Deterministic zero-key ZH retranslation using lightweight translation helper + clean structured fallback."""
    primary_title = str(item.get("primary_title") or "").strip()
    existing_title = re.sub(r"^【[^】]{1,4}】\s*", "", str(item.get("title_zh") or primary_title)).strip()
    existing_one = str(item.get("one_liner") or "").strip()
    existing_mech = str(item.get("mechanism_note") or "").strip()
    source_types = item.get("source_types") or []
    stars = int(item.get("stars") or 0)
    delta_24h = int(item.get("star_delta_24h") or 0)
    resonance = int(item.get("resonance_count") or 1)
    links = item.get("links") or {}
    raw_items = (detail or {}).get("raw_items") or []
    raw_summary = next(
        (
            re.sub(r"\s+", " ", str(r.get("summary_raw") or "")).strip()
            for r in raw_items
            if isinstance(r, dict) and str(r.get("summary_raw") or "").strip()
        ),
        "",
    )

    blob = f"{primary_title} {existing_one} {raw_summary}"
    sub_tags = _map_tags_to_lang(item.get("sub_tags") or [], blob, source_types, "zh")

    title_display = existing_title or primary_title or "未命名项目"
    if _cjk_ratio(title_display) < 0.22 and client is not None:
        try:
            zh_t = await asyncio.wait_for(_translate_title_smart(client, title_display), timeout=3.5)
            if zh_t:
                title_display = zh_t
        except Exception:
            pass
    title_display = _polish_zh_tech_text(title_display, is_title=True) or title_display

    one_liner = existing_one
    if _cjk_ratio(one_liner) < 0.22:
        zh_sum = None
        if client is not None and (one_liner or raw_summary):
            try:
                src_text = (one_liner or raw_summary)[:320]
                zh_sum = await asyncio.wait_for(_translate_en_to_zh(client, src_text), timeout=3.5)
            except Exception:
                zh_sum = None
        if zh_sum:
            first_zh = re.split(r"(?<=[。！？!?])\s*", zh_sum)[0].strip()
            one_liner = (first_zh[:92].rstrip("，, ") + "…") if len(first_zh) > 95 else (first_zh or zh_sum[:90])
        elif stars > 0:
            one_liner = f"热门开源项目，近 24h 新增 +{delta_24h} Stars（累计 {stars}），聚焦 {' / '.join(sub_tags[:2])} 方向。"
        else:
            one_liner = f"来自 {' / '.join(source_types) or '多源信号'} 的精选前沿项目，聚焦 {' / '.join(sub_tags[:2])}。"

    existing_why = [
        str(b).strip()
        for b in (item.get("why_it_matters") or [])
        if str(b).strip() and _cjk_ratio(str(b)) >= 0.20
    ]
    if len(existing_why) >= 2:
        why_it_matters = existing_why[:3]
    else:
        why_it_matters = []
        if resonance >= 2:
            why_it_matters.append(f"多源共振信号：已在 {resonance} 个平台（{', '.join(source_types)}）同步引发热议。")
        elif delta_24h >= 30:
            why_it_matters.append(f"社区黑马动能：GitHub 24h 飙升 +{delta_24h} ★（总星标 {stars}）。")
        else:
            why_it_matters.append(f"前沿信号捕获：来源于 {', '.join(source_types) or '精选信源'}，聚焦 {'、'.join(sub_tags[:2])}。")

        if "github" in links and "arxiv" in links:
            why_it_matters.append("同时提供技术论文与开源代码仓库，便于直接复现验证核心方法。")
        elif "demo" in links or "hf_space" in source_types:
            why_it_matters.append("附带在线可交互 Demo，浏览器即点即玩、上手门槛低。")
        elif "github" in links:
            why_it_matters.append("完整代码已开源，可直接阅读实现细节并集成至本地工作流。")
        else:
            why_it_matters.append("具备较高算法与工程参考价值，适合持续跟踪该方向演进。")

        scores = item.get("scores") or {}
        why_it_matters.append(
            f"入选本期精选（综合分 {scores.get('final', 0.0)}），算法/创意维度表现突出。"
        )

    mechanism_note = existing_mech
    if _cjk_ratio(mechanism_note) < 0.20:
        tags_str = " / ".join(sub_tags[:3])
        mechanism_note = f"核心聚焦 {tags_str}。{one_liner}" if tags_str else one_liner

    return {
        "title_display": title_display,
        "one_liner": one_liner,
        "why_it_matters": why_it_matters[:3],
        "mechanism_note": mechanism_note,
        "sub_tags": sub_tags,
    }


def _build_retranslate_prompt(
    batch: list[dict[str, Any]],
    details_map: dict[str, dict[str, Any] | None],
    target_lang: str,
) -> str:
    payload = []
    for item in batch:
        cid = str(item["canonical_id"])
        detail = details_map.get(cid)
        raw_snippets = []
        for r in ((detail or {}).get("raw_items") or [])[:2]:
            if isinstance(r, dict) and r.get("summary_raw"):
                raw_snippets.append(str(r["summary_raw"])[:320])
        payload.append(
            {
                "canonical_id": cid,
                "primary_title": item.get("primary_title"),
                "current_title": item.get("title_zh"),
                "one_liner": item.get("one_liner"),
                "why_it_matters": item.get("why_it_matters") or [],
                "mechanism_note": item.get("mechanism_note"),
                "sub_tags": item.get("sub_tags") or [],
                "track": item.get("track"),
                "stars": item.get("stars"),
                "star_delta_24h": item.get("star_delta_24h"),
                "raw_snippets": raw_snippets,
            }
        )
    if target_lang == "en":
        return (
            'Rewrite and translate the following curated AI cards into crisp editorial English and return strict JSON `{"items": [...]}`:\n'
            + json.dumps(payload, ensure_ascii=False)
        )
    return (
        '请将以下精选 AI 卡片自然转写/翻译为简体中文杂志级文案，并严格返回 JSON `{"items": [...]}`：\n'
        + json.dumps(payload, ensure_ascii=False)
    )


def _parse_batch_response(raw_text: str) -> dict[str, dict[str, Any]]:
    parsed = _extract_json_object(raw_text)
    entries = parsed.get("items") or []
    out: dict[str, dict[str, Any]] = {}
    if not isinstance(entries, list):
        return out
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get("canonical_id"):
            continue
        cid = str(entry["canonical_id"])
        title_display = str(entry.get("title_display") or entry.get("title_zh") or "").strip()
        one_liner = str(entry.get("one_liner") or "").strip()
        why_raw = entry.get("why_it_matters")
        why_list = (
            [str(b).strip() for b in why_raw if str(b).strip()][:4]
            if isinstance(why_raw, list)
            else []
        )
        mech = str(entry.get("mechanism_note") or "").strip()
        tags_raw = entry.get("sub_tags") or entry.get("tags")
        tags = (
            [str(t).strip().lstrip("#") for t in tags_raw if str(t).strip()][:5]
            if isinstance(tags_raw, list)
            else []
        )
        out[cid] = {
            "title_display": title_display,
            "one_liner": one_liner,
            "why_it_matters": why_list,
            "mechanism_note": mech,
            "sub_tags": tags,
        }
    return out


async def _call_retranslate_batch(
    client: httpx.AsyncClient,
    settings: AppSettings,
    batch: list[dict[str, Any]],
    details_map: dict[str, dict[str, Any] | None],
    target_lang: str,
    use_gemini: bool,
) -> tuple[dict[str, dict[str, Any]], str, int, int]:
    sys_prompt = RETRANSLATE_SYSTEM_PROMPT_EN if target_lang == "en" else RETRANSLATE_SYSTEM_PROMPT_ZH
    user_prompt = _build_retranslate_prompt(batch, details_map, target_lang)

    if use_gemini:
        api_key = settings.effective_gemini_key()
        model = (settings.gemini_model or "gemini-3-flash-preview").strip()
        base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        body = {
            "systemInstruction": {"parts": [{"text": sys_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {
                "temperature": 0.2,
                "responseMimeType": "application/json",
            },
        }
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
                    "Retranslate model %s hit HTTP %d; failing over to %s",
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
            raise RuntimeError(redact_secrets(f"Gemini Retranslate HTTP {resp.status_code}: {resp.text[:240]}"))
        data = resp.json()
        usage = data.get("usageMetadata") or {}
        p_tok = int(usage.get("promptTokenCount") or 0)
        c_tok = int(usage.get("candidatesTokenCount") or 0)
        candidates = data.get("candidates") or []
        if not candidates:
            raise RuntimeError("Gemini Retranslate returned empty candidates")
        parts = (candidates[0].get("content") or {}).get("parts") or []
        raw_text = "".join(str(p.get("text") or "") for p in parts)
        return _parse_batch_response(raw_text), model_used, p_tok, c_tok

    # OpenAI-compatible / Ollama
    base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    model = (settings.openai_model or "gpt-4o-mini").strip()
    headers = {"Content-Type": "application/json"}
    if settings.effective_openai_key():
        headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
    body = {
        "model": model,
        "temperature": 0.2,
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
            "OpenAI-compat retranslate hit HTTP %d with response_format; retrying without it",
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
        raise RuntimeError(redact_secrets(f"OpenAI Retranslate HTTP {resp.status_code}: {resp.text[:240]}"))
    data = resp.json()
    usage = data.get("usage") or {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("OpenAI Retranslate returned empty choices")
    raw_text = str((choices[0].get("message") or {}).get("content") or "")
    return _parse_batch_response(raw_text), model, p_tok, c_tok


async def retranslate_edition_items(
    repo: Repository,
    digest_date: str,
    target_lang: str,
    settings: AppSettings,
) -> dict[str, Any]:
    """Fast in-place retranslation of already-selected cards for `digest_date` (zero web scraping)."""
    norm_lang = _normalize_lang(target_lang)
    digest = repo.get_digest(date=digest_date)
    resolved_date = str(digest.get("digest_date") or digest_date)
    items = digest.get("items") or []

    if not items:
        return {
            "date": resolved_date,
            "target_lang": norm_lang,
            "updated_count": 0,
            "model_used": "none",
            "est_cost_cny": 0.0,
            "items": [],
        }

    t0 = time.perf_counter()
    details_map: dict[str, dict[str, Any] | None] = {
        str(it["canonical_id"]): repo.get_item_detail(str(it["canonical_id"]))
        for it in items
    }

    provider = (settings.llm_provider or "gemini").strip().lower()
    llm_ready = settings.is_llm_configured()
    use_gemini = llm_ready and provider == "gemini"
    use_openai = llm_ready and provider == "openai"
    is_local_openai = use_openai and is_loopback_url(settings.openai_base_url)

    localized_map: dict[str, dict[str, Any]] = {}
    total_p_tok = 0
    total_c_tok = 0
    total_cost_cny = 0.0
    model_used = "local-fallback"
    llm_ok_batches = 0

    if use_gemini or use_openai:
        batch_size = 8
        batches = [items[i : i + batch_size] for i in range(0, len(items), batch_size)]
        sem = asyncio.Semaphore(1 if is_local_openai else 2)
        client_timeout = 120.0 if is_local_openai else 60.0
        client_ctx = (
            build_async_client(settings, timeout=client_timeout, target_url=settings.openai_base_url)
            if use_openai
            else build_async_client(settings, timeout=client_timeout)
        )

        async with client_ctx as client:

            async def _run_batch(batch: list[dict[str, Any]]) -> None:
                nonlocal total_p_tok, total_c_tok, total_cost_cny, model_used, llm_ok_batches
                async with sem:
                    try:
                        parsed_map, used_m, p_tok, c_tok = await _call_retranslate_batch(
                            client, settings, batch, details_map, norm_lang, use_gemini
                        )
                        total_p_tok += p_tok
                        total_c_tok += c_tok
                        if use_gemini:
                            total_cost_cny += (
                                (p_tok / 1_000_000.0) * GEMINI_IN_CNY_PER_M
                                + (c_tok / 1_000_000.0) * GEMINI_OUT_CNY_PER_M
                            )
                        elif not is_local_openai:
                            total_cost_cny += (
                                (p_tok / 1_000_000.0) * OPENAI_IN_CNY_PER_M
                                + (c_tok / 1_000_000.0) * OPENAI_OUT_CNY_PER_M
                            )
                        model_used = used_m
                        llm_ok_batches += 1
                        localized_map.update(parsed_map)
                    except Exception as exc:
                        logger.warning(
                            "Retranslate batch failed (%s); falling back to deterministic localization",
                            redact_secrets(exc)[:260],
                        )

            await asyncio.gather(*(_run_batch(b) for b in batches))

        if llm_ok_batches == 0:
            model_used = "local-fallback"

    # Fill any items missing from LLM response (or all items in zero-key mode) via deterministic fallback
    missing_items = [it for it in items if str(it["canonical_id"]) not in localized_map]
    if missing_items:
        if norm_lang == "en":
            for it in missing_items:
                cid = str(it["canonical_id"])
                localized_map[cid] = _deterministic_en_item(it, details_map.get(cid))
        else:
            needs_net_zh = any(
                _cjk_ratio(str(it.get("title_zh") or it.get("primary_title") or "")) < 0.22
                or _cjk_ratio(str(it.get("one_liner") or "")) < 0.22
                for it in missing_items
            )
            if needs_net_zh:
                zh_sem = asyncio.Semaphore(5)
                async with build_async_client(settings, timeout=5.0) as zh_client:

                    async def _zh_one(it: dict[str, Any]) -> tuple[str, dict[str, Any]]:
                        async with zh_sem:
                            cid = str(it["canonical_id"])
                            return cid, await _deterministic_zh_item(it, details_map.get(cid), zh_client)

                    zh_results = await asyncio.gather(*(_zh_one(it) for it in missing_items))
                    for cid, loc in zh_results:
                        localized_map[cid] = loc
            else:
                for it in missing_items:
                    cid = str(it["canonical_id"])
                    localized_map[cid] = await _deterministic_zh_item(it, details_map.get(cid), None)

    updated_count = 0
    for it in items:
        cid = str(it["canonical_id"])
        loc = localized_map.get(cid)
        if not loc:
            continue
        fallback_it = (
            _deterministic_en_item(it, details_map.get(cid))
            if norm_lang == "en"
            else {
                "title_display": str(it.get("title_zh") or it.get("primary_title") or ""),
                "one_liner": str(it.get("one_liner") or ""),
                "why_it_matters": it.get("why_it_matters") or [],
                "mechanism_note": str(it.get("mechanism_note") or ""),
                "sub_tags": it.get("sub_tags") or [],
            }
        )
        title_display = str(loc.get("title_display") or "").strip() or fallback_it["title_display"]
        one_liner = str(loc.get("one_liner") or "").strip() or fallback_it["one_liner"]
        why_it_matters = loc.get("why_it_matters") or fallback_it["why_it_matters"]
        mechanism_note = str(loc.get("mechanism_note") or "").strip() or fallback_it["mechanism_note"]
        sub_tags = loc.get("sub_tags") or fallback_it["sub_tags"]

        if repo.update_item_localized_fields(
            cid,
            title_display=title_display,
            one_liner=one_liner,
            why_it_matters=why_it_matters,
            mechanism_note=mechanism_note,
            sub_tags=sub_tags,
        ):
            updated_count += 1

    est_cost_cny = round(total_cost_cny, 4)
    if total_p_tok > 0 or total_c_tok > 0:
        dur_ms = int((time.perf_counter() - t0) * 1000)
        try:
            repo.record_source_run(
                run_id=f"retranslate_{uuid.uuid4().hex[:8]}",
                stage="retranslate",
                status="ok",
                items_count=updated_count,
                duration_ms=dur_ms,
                prompt_tokens=total_p_tok,
                completion_tokens=total_c_tok,
                est_cost_cny=est_cost_cny,
            )
        except Exception:
            pass

    refreshed_items = repo.get_digest(date=resolved_date).get("items") or []
    return {
        "date": resolved_date,
        "target_lang": norm_lang,
        "updated_count": updated_count,
        "model_used": model_used,
        "est_cost_cny": est_cost_cny,
        "items": refreshed_items,
    }
