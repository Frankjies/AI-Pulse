"""Stage 2 Structured LLM Evaluator (Gemini 2.5 Flash default + OpenAI-compat + Local Heuristic Fallback)."""

from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from backend.config import AppSettings, is_loopback_url, redact_secrets
from backend.ingest.base import USER_AGENT, build_async_client, request_with_retry
from backend.pipeline.canonicalizer import CanonicalEntity
from backend.storage.repository import ALLOWED_ART_SEEDS

logger = logging.getLogger("ai_pulse.pipeline.stage2")

# Approximate CNY pricing per 1M tokens (USD->CNY ~7.25)
# Gemini 2.5 Flash: ~$0.15/1M input, ~$0.60/1M output
GEMINI_IN_CNY_PER_M = 1.10
GEMINI_OUT_CNY_PER_M = 4.35
OPENAI_IN_CNY_PER_M = 1.50
OPENAI_OUT_CNY_PER_M = 6.00

SYSTEM_PROMPT = """你是 AI Pulse（每日 AI 灵感雷达）的首席技术评审与中文科学编辑。
你的任务是对一批 AI / 科研 / 创意应用候选条目进行客观打分与高信息密度的中文精炼总结。

### 跨批次统一评分锚点（严格对齐此标尺，防止漂移）：
1. 【9.5 分标杆神作】：如 DeepSeek-R1 / FlashAttention-3 / Prompt2World（提出全新架构或核心推理内核，或用 3DGS+物理引擎实时生成可玩 3D 关卡，带开源代码与可验证 Demo）。algorithmic_depth=9.2~9.6 或 creative_fun_factor=9.2~9.6, slop_penalty=0。
2. 【7.2 分扎实良作】：如一个设计精巧的本地 MCP 工具、某细分领域提升 15% 的模型微调方法或实用的开源小工具。algorithmic_depth=6.8~7.5 或 creative_fun_factor=7.0~7.8, slop_penalty=0。
3. 【3.0 分营销套壳/低质】：如第 1000 个纯 API 套壳聊天框、标题党无实质技术细节、纯提示词合集。algorithmic_depth<=3.0, creative_fun_factor<=3.5, slop_penalty=30~45。

### 输出要求（严格返回 JSON 对象 {"items": [...]}）：
对输入的每一条，必须原样保留 `canonical_id`，**所有展示文本字段必须使用自然流畅的简体中文**（绝不能原样照抄整句英文标题或英文摘要），并输出以下字段：
- `canonical_id`: string
- `title_zh`: 精炼吸睛但不标题党的**中文标题**（18~36字；若有简短项目代号/缩写可放在中文冒号前，如 `Prompt2World：一句话实时生成可交互 3D 关卡`，禁止输出纯英文标题）
- `one_liner`: **纯中文**一句话核心看点（30~65字，讲清做了什么、强在哪里，绝不直接粘贴英文摘要）
- `why_it_matters`: 长度为 3 的**中文**字符串数组（每条 20~45字，分别点出技术/创意突破、实证/社区信号、实用或启发价值）
- `mechanism_note`: **纯中文**核心机制或玩法拆解（40~90字，说明架构/关键技术或交互设计原理）
- `track`: `"algorithmic"`（硬核算法/架构/科研突破）、`"creative"`（创意应用/3D/游戏/Agent/极客工具）或 `"hybrid"`（两者兼备）
- `sub_tags`: 2~4 个中文或标准技术短标签（如 ["3D生成", "WebGPU", "推理加速"]）
- `repro_difficulty`: 1~5 整数（1=在线即点即玩，2=单机消费卡/CPU可跑，3=需中等显存或配置，4=多卡/工程复杂，5=纯论文或大规模训练级）
- `repro_note`: 一句话说明上手或复现门槛
- `read_time_min`: 2~6 整数
- `art_seed`: 必须从以下枚举中选 1 个最贴合主题的词：
  "3dgs" | "game" | "blender" | "shader" | "voxel" | "sparse" | "world" | "mcts" | "kernel" | "agent" | "render" | "graph"
- `algorithmic_depth`: 0.0~10.0 浮点数
- `creative_fun_factor`: 0.0~10.0 浮点数
- `slop_penalty`: 0.0~50.0 浮点数（正常优质项目为 0）
"""


SYSTEM_PROMPT_EN = """You are the Chief Technical Reviewer and Science Editor of AI Pulse (Daily AI Signal Radar).
Your job is to evaluate a batch of AI, research, and creative-engineering candidates objectively and synthesize crisp, natural, magazine-grade English editorial copy.

### Cross-Batch Scoring Anchors (stay strictly calibrated across batches):
1. [9.5 Benchmark Breakthrough]: e.g., DeepSeek-R1 / FlashAttention-3 / Prompt2World (novel architecture or inference kernel, or real-time playable 3D levels via 3DGS + physics with open-source code and verifiable demo). algorithmic_depth=9.2~9.6 or creative_fun_factor=9.2~9.6, slop_penalty=0.
2. [7.2 Solid Build]: e.g., a well-crafted local MCP tool, a focused +15% fine-tuning improvement, or a genuinely useful open-source developer utility. algorithmic_depth=6.8~7.5 or creative_fun_factor=7.0~7.8, slop_penalty=0.
3. [3.0 Wrapper / Low-Signal Slop]: e.g., the 1000th thin API chat wrapper, clickbait with no technical substance, or a bare prompt dump. algorithmic_depth<=3.0, creative_fun_factor<=3.5, slop_penalty=30~45.

### Output Requirements (strictly return JSON object {"items": [...]}):
Preserve each item's `canonical_id` verbatim. **ALL display text fields MUST be written in crisp, natural, magazine-grade English** (NEVER translate English project names or summaries into Chinese!). Output these fields:
- `canonical_id`: string
- `title_zh`: Crisp, engaging, non-clickbait **English display title** (6~14 words; keep concise project names before a colon when applicable, e.g., `Prompt2World: Playable 3D Levels from a Single Prompt`)
- `one_liner`: Crisp **English** one-sentence takeaway (15~32 words explaining what it does and why it stands out)
- `why_it_matters`: Array of 3 **English** strings (12~28 words each covering technical/creative breakthrough, empirical/community traction, and practical or inspirational value)
- `mechanism_note`: Concise **English** architectural or interaction breakdown (25~55 words explaining core technical or design principles)
- `track`: `"algorithmic"` (hardcore algorithms/architecture/research), `"creative"` (creative apps/3D/games/agents/indie tools), or `"hybrid"` (both)
- `sub_tags`: 2~4 concise **English** technical tags (e.g. `["3D Generation", "WebGPU", "Inference"]`)
- `repro_difficulty`: integer 1~5 (1=instant web demo, 2=runs on consumer GPU/CPU, 3=moderate GPU/setup, 4=multi-GPU/complex engineering, 5=paper-only or cluster-scale training)
- `repro_note`: One short **English** sentence explaining setup or reproduction requirements
- `read_time_min`: integer 2~6
- `art_seed`: Pick 1 best-fitting value from:
  "3dgs" | "game" | "blender" | "shader" | "voxel" | "sparse" | "world" | "mcts" | "kernel" | "agent" | "render" | "graph"
- `algorithmic_depth`: float 0.0~10.0
- `creative_fun_factor`: float 0.0~10.0
- `slop_penalty`: float 0.0~50.0 (0 for legitimate high-signal projects)
"""


TRIAGE_SYSTEM_PROMPT = """你是 AI Pulse（每日 AI 灵感雷达）的高级初筛评委。
你需要快速浏览一批多源 AI 候选条目（GitHub / arXiv / HF / Hacker News / X / Lab 博客），剔除套壳、纯排行榜、水贴与空壳演示，精准打分选出最值得进入深度中文精编的高价值项目。

### 评分标尺（0.0~10.0）：
- 【9.0+】：顶级实验室里程碑论文、全新核心架构/推理内核，或极具创意/惊艳视觉的 AI 应用（如 LLM 生成可玩 3D 场景/游戏引擎/黑科技工具）。
- 【7.0~8.5】：扎实开源工具、有清晰实证的新方法或有趣的独立开发者 Demo。
- 【<=4.0 或 slop_penalty=30~50】：纯套壳聊天框、纯静态排行榜页面、无实质内容水贴、标题党。

### 严格返回紧凑 JSON 对象 `{"items": [...]}`：
每条仅输出：
- `canonical_id`: string
- `track`: `"algorithmic"` | `"creative"` | `"hybrid"`
- `algorithmic_depth`: 0.0~10.0
- `creative_fun_factor`: 0.0~10.0
- `slop_penalty`: 0.0~50.0
"""


TRIAGE_SYSTEM_PROMPT_EN = """You are a Senior Triage Judge for AI Pulse (Daily AI Signal Radar).
Rapidly screen a batch of multi-source AI candidates (GitHub / arXiv / HF / Hacker News / X / Lab blogs), filter out thin API wrappers, static leaderboards, fluff, and empty demos, and score them accurately to shortlist the highest-value projects for deep English editorial synthesis.

### Scoring Anchors (0.0~10.0):
- [9.0+]: Tier-1 lab milestone papers, novel core architectures/inference kernels, or visually striking/genuinely fun AI builds (e.g., playable 3D worlds, game engines, indie developer tools).
- [7.0~8.5]: Solid open-source tools, well-evidenced new methods, or compelling indie demos.
- [<=4.0 or slop_penalty=30~50]: Thin chat wrappers, static leaderboard pages, fluff posts, clickbait.

### Strictly return compact JSON `{"items": [...]}`:
For each item output ONLY:
- `canonical_id`: string
- `track`: `"algorithmic"` | `"creative"` | `"hybrid"`
- `algorithmic_depth`: 0.0~10.0
- `creative_fun_factor`: 0.0~10.0
- `slop_penalty`: 0.0~50.0
"""


class LLMTriageScore(BaseModel):
    canonical_id: str
    track: str = "creative"
    algorithmic_depth: float = Field(default=6.0, ge=0.0, le=10.0)
    creative_fun_factor: float = Field(default=6.0, ge=0.0, le=10.0)
    slop_penalty: float = Field(default=0.0, ge=0.0, le=50.0)


class LLMItemEvaluation(BaseModel):
    canonical_id: str
    title_zh: str = ""
    display_title: str = ""
    one_liner: str = ""
    why_it_matters: list[str] = Field(default_factory=list)
    mechanism_note: str = ""
    track: str = "creative"
    sub_tags: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    repro_difficulty: int = Field(default=3, ge=1, le=5)
    repro_note: str = ""
    read_time_min: int = Field(default=3, ge=1, le=15)
    art_seed: str = "agent"
    algorithmic_depth: float = Field(default=6.0, ge=0.0, le=10.0)
    creative_fun_factor: float = Field(default=6.0, ge=0.0, le=10.0)
    slop_penalty: float = Field(default=0.0, ge=0.0, le=50.0)


@dataclass
class Stage2Metrics:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    est_cost_cny: float = 0.0
    model_used: str = "local-heuristic-fallback"
    batches_ok: int = 0
    batches_fallback: int = 0
    warning_message: str = ""


TRIAGE_BATCH_SIZE = 15
_CONSECUTIVE_FAILURE_LIMIT = 3
_DIRECT_CN_LLM_HOSTS: tuple[str, ...] = (
    "api.deepseek.com",
    "api.siliconflow.cn",
    "open.bigmodel.cn",
    "dashscope.aliyuncs.com",
    "api.moonshot.cn",
    "ark.cn-beijing.volces.com",
)


def is_direct_cn_llm_host(url: str) -> bool:
    """Return True if url targets a Mainland China LLM host that may fail through outbound proxies."""
    v = (url or "").strip()
    if not v:
        return False
    try:
        host = (urlparse(v).hostname or "").strip().lower().rstrip(".")
        return any(host == h or host.endswith("." + h) for h in _DIRECT_CN_LLM_HOSTS)
    except Exception:
        return False


def _build_direct_async_client(timeout: float) -> httpx.AsyncClient:
    """Create a non-proxied direct httpx.AsyncClient (trust_env=False) for CN LLM fallback."""
    return httpx.AsyncClient(
        timeout=httpx.Timeout(timeout, connect=min(10.0, timeout)),
        headers={"User-Agent": USER_AGENT, "Accept": "application/json, text/html, */*"},
        follow_redirects=True,
        trust_env=False,
    )


class _FatalLLMError(RuntimeError):
    """Unrecoverable LLM HTTP error (401/402/403/404) that immediately trips the Stage-2 circuit breaker."""

    def __init__(self, status_code: int, raw_detail: str, user_reason: str) -> None:
        super().__init__(raw_detail)
        self.status_code = status_code
        self.user_reason = user_reason


def _provider_display_label(use_gemini: bool, base_url: str = "", model: str = "") -> str:
    if use_gemini:
        return "Gemini API"
    low = f"{base_url} {model}".lower()
    if "deepseek" in low:
        return "DeepSeek/API"
    return "OpenAI-Compat API"


def _format_fatal_llm_reason(status_code: int, provider_label: str, output_lang: str) -> str:
    is_en = (output_lang or "zh").strip().lower() == "en"
    if status_code == 401:
        return (
            f"{provider_label} returned HTTP 401 (Invalid API Key); switched to local fallback"
            if is_en
            else f"{provider_label} 返回 401（API Key 无效或未授权），已自动切换本地规则摘要"
        )
    if status_code == 402:
        return (
            f"{provider_label} returned HTTP 402 (Insufficient Balance); switched to local fallback"
            if is_en
            else f"{provider_label} 返回 402（账户余额不足），已自动切换本地规则摘要"
        )
    if status_code == 403:
        return (
            f"{provider_label} returned HTTP 403 (Access Forbidden); switched to local fallback"
            if is_en
            else f"{provider_label} 返回 403（访问被拒绝或权限不足），已自动切换本地规则摘要"
        )
    if status_code == 404:
        return (
            f"{provider_label} returned HTTP 404 (Invalid model or endpoint); switched to local fallback"
            if is_en
            else f"{provider_label} 返回 404（模型名称或 API 地址无效），已自动切换本地规则摘要"
        )
    return (
        f"{provider_label} returned HTTP {status_code}; switched to local fallback"
        if is_en
        else f"{provider_label} 返回 HTTP {status_code}，已自动切换本地规则摘要"
    )


def _format_consecutive_failure_reason(output_lang: str) -> str:
    is_en = (output_lang or "zh").strip().lower() == "en"
    if is_en:
        return "LLM timed out 3 batches in a row; switched to local fallback (check network/proxy/API status)"
    return "LLM 连续 3 批请求超时或连接失败，已自动降级为本地摘要（请检查网络/代理或 API 状态）"


def _infer_art_seed(text: str) -> str:
    low = text.lower()
    mapping = [
        ("3dgs", ("3dgs", "gaussian", "splat", "nerf")),
        ("game", ("game", "playable", "npc", "godot", "unity", "level", "rpg", "arcade")),
        ("blender", ("blender", "mesh", "cad", "sculpt", "rigging", "3d model")),
        ("shader", ("shader", "glsl", "wgsl", "webgpu", "webgl", "raymarch", "threejs", "three.js")),
        ("voxel", ("voxel", "minecraft", "block", "3d grid")),
        ("world", ("world model", "world", "environment", "simulation", "embodied", "robotics", "video")),
        ("sparse", ("sparse", "kv cache", "kv-cache", "pruning", "moe", "mixture of experts", "long context")),
        ("mcts", ("mcts", "reasoning", "search", "rlhf", "grpo", "tree", "math", "theorem", "plan")),
        ("kernel", ("cuda", "triton", "kernel", "flashattention", "fp4", "fp8", "quantiz", "vllm", "inference", "compiler")),
        ("render", ("render", "diffusion", "image", "flux", "comfyui", "vision", "dit")),
        ("graph", ("graph", "knowledge", "rag", "memory", "retrieval", "benchmark", "dataset")),
        ("agent", ("agent", "mcp", "cli", "coding", "workflow", "tool", "browser", "assistant")),
    ]
    for seed, kws in mapping:
        if any(kw in low for kw in kws):
            return seed
    return "agent"


def _infer_sub_tags(text: str, source_types: list[str], output_language: str = "zh") -> list[str]:
    low = text.lower()
    is_en = (output_language or "zh").strip().lower() == "en"
    if is_en:
        tag_rules = [
            ("3D Generation", ("3dgs", "gaussian", "3d", "nerf", "mesh", "voxel")),
            ("Game AI", ("game", "playable", "physics", "godot", "unity")),
            ("WebGPU/Shader", ("webgpu", "webgl", "shader", "glsl", "threejs", "three.js")),
            ("World Models", ("world model", "video generation", "embodied", "robotics")),
            ("Inference", ("cuda", "triton", "kernel", "vllm", "sglang", "kv cache", "fp4", "fp8", "quantiz", "speculative")),
            ("Reasoning", ("reasoning", "grpo", "rlhf", "mcts", "chain of thought", "math")),
            ("Architecture", ("transformer", "attention", "moe", "sparse", "mamba", "diffusion", "flow matching")),
            ("Agent/MCP", ("agent", "mcp", "workflow", "autonomous", "coding", "tool use")),
            ("Multimodal", ("multimodal", "vision", "vlm", "audio", "speech", "tts", "video")),
            ("Open Source", ("open-source", "open source", "open weights", "local", "ollama", "gguf")),
        ]
    else:
        tag_rules = [
            ("3D生成", ("3dgs", "gaussian", "3d", "nerf", "mesh", "voxel")),
            ("游戏AI", ("game", "playable", "physics", "godot", "unity")),
            ("WebGPU/Shader", ("webgpu", "webgl", "shader", "glsl", "threejs", "three.js")),
            ("世界模型", ("world model", "video generation", "embodied", "robotics")),
            ("推理加速", ("cuda", "triton", "kernel", "vllm", "sglang", "kv cache", "fp4", "fp8", "quantiz", "speculative")),
            ("深度推理", ("reasoning", "grpo", "rlhf", "mcts", "chain of thought", "math")),
            ("架构创新", ("transformer", "attention", "moe", "sparse", "mamba", "diffusion", "flow matching")),
            ("Agent/MCP", ("agent", "mcp", "workflow", "autonomous", "coding", "tool use")),
            ("多模态", ("multimodal", "vision", "vlm", "audio", "speech", "tts", "video")),
            ("开源生态", ("open-source", "open source", "open weights", "local", "ollama", "gguf")),
        ]
    tags: list[str] = []
    for label, kws in tag_rules:
        if any(kw in low for kw in kws):
            tags.append(label)
        if len(tags) >= 3:
            break
    if not tags:
        if "hf_space" in source_types:
            tags = ["Live Demo", "Creative AI"] if is_en else ["在线Demo", "创意应用"]
        elif "arxiv" in source_types or "hf_paper" in source_types:
            tags = ["Frontier Paper", "Research"] if is_en else ["前沿论文", "算法研究"]
        else:
            tags = ["Open Source", "AI Engineering"] if is_en else ["开源项目", "AI工程"]
    return tags[:4]


def _local_heuristic_evaluate(entity: CanonicalEntity, output_language: str = "zh") -> LLMItemEvaluation:
    """Deterministic, high-quality local fallback when Gemini/OpenAI key is absent or unavailable."""
    is_en = (output_language or "zh").strip().lower() == "en"
    blob = f"{entity.primary_title} {entity.subtitle} {entity.summary_combined}"
    art_seed = _infer_art_seed(blob)
    sub_tags = _infer_sub_tags(blob, entity.source_types, output_language=output_language)

    # Clean English title for crisp display
    clean_title = re.sub(r"\s+", " ", entity.primary_title).strip()
    if len(clean_title) > 78:
        clean_title = clean_title[:75].rstrip() + "..."

    has_demo = "demo" in entity.links or "hf_space" in entity.source_types
    has_code = "github" in entity.links or "github" in entity.source_types
    has_paper = "arxiv" in entity.links or "arxiv" in entity.source_types or "hf_paper" in entity.source_types

    # Calibrated scores based on Stage-1 signals and domain keywords
    low = blob.lower()
    algo_signal = sum(
        1
        for kw in (
            "transformer",
            "attention",
            "kernel",
            "cuda",
            "triton",
            "sparse",
            "reasoning",
            "diffusion",
            "rlhf",
            "grpo",
            "moe",
            "quantiz",
            "benchmark",
            "architecture",
            "training",
            "inference",
        )
        if kw in low
    )
    creative_signal = sum(
        1
        for kw in (
            "3d",
            "3dgs",
            "gaussian",
            "game",
            "shader",
            "webgpu",
            "webgl",
            "interactive",
            "demo",
            "agent",
            "mcp",
            "world",
            "blender",
            "voxel",
            "audio",
            "video",
            "cli",
            "local",
        )
        if kw in low
    )

    algo_score = min(
        9.4,
        5.0
        + algo_signal * 0.55
        + (1.2 if has_paper else 0.0)
        + (entity.score_pedigree / 100.0) * 1.4
        + (0.5 if entity.resonance_count >= 2 else 0.0),
    )
    creative_score = min(
        9.4,
        5.0
        + creative_signal * 0.55
        + (1.4 if has_demo else 0.0)
        + (0.8 if has_code else 0.0)
        + (entity.score_velocity / 100.0) * 1.3,
    )

    if algo_score >= 7.5 and creative_score >= 7.5:
        track = "hybrid"
    elif entity.track_hint == "algorithmic" or (algo_score > creative_score + 0.5):
        track = "algorithmic"
    else:
        track = "creative"

    # Build concise summary & bullets from available metadata
    raw_snippet = re.sub(r"\[[^\]]+\]\s*", "", entity.summary_combined or "").strip()
    raw_snippet = re.sub(r"\s+", " ", raw_snippet)
    first_sentence = re.split(r"(?<=[.!?。！？])\s+", raw_snippet)[0] if raw_snippet else ""
    if len(first_sentence) > 130:
        first_sentence = first_sentence[:127].rstrip() + "..."

    title_zh = clean_title

    if is_en:
        if first_sentence:
            one_liner = first_sentence
        elif entity.stars > 0:
            one_liner = (
                f"Open-source project {entity.subtitle} surging +{entity.star_delta_24h} stars in 24h, "
                f"focused on {' / '.join(sub_tags[:2])}."
            )
        else:
            one_liner = (
                f"Frontier signal from {' / '.join(entity.source_types)}, "
                f"focused on {' / '.join(sub_tags[:2])}."
            )

        bullets: list[str] = []
        if entity.resonance_count >= 2:
            bullets.append(
                f"Cross-platform resonance: trending simultaneously across {entity.resonance_count} platforms "
                f"({', '.join(entity.source_types)})."
            )
        elif entity.star_delta_24h >= 30:
            bullets.append(
                f"Breakout community velocity: +{entity.star_delta_24h} GitHub stars in 24h ({entity.stars} total)."
            )
        else:
            bullets.append(
                f"Frontier signal from {', '.join(entity.source_types)}, focused on {', '.join(sub_tags[:2])}."
            )

        if has_paper and has_code:
            bullets.append("Published with both a technical paper and open-source code for direct verification.")
        elif has_demo:
            bullets.append("Includes an interactive online Demo/Space playable directly in the browser with zero setup.")
        elif has_code:
            bullets.append("Published with open-source code ready to inspect, benchmark, or integrate locally.")
        else:
            bullets.append("High algorithmic or engineering inspiration for tracking frontier developments.")

        if entity.score_pedigree >= 84:
            bullets.append(
                f"Strong research/lab pedigree (Pedigree {entity.score_pedigree:.0f}) signaling high industry relevance."
            )
        elif entity.is_wildcard:
            bullets.append("Wildcard breakout pick: rising on organic community velocity without major-lab backing.")
        else:
            bullets.append(
                f"Distinct dual-track profile (Algo {algo_score:.1f} / Creative {creative_score:.1f}) selected for today's edition."
            )

        if has_demo:
            repro_diff = 1
            repro_note = "Interactive online demo available — try directly in the browser"
        elif has_code and not has_paper:
            repro_diff = 2
            repro_note = "Open-source repository — follow README to install dependencies and run locally"
        elif has_code and has_paper:
            repro_diff = 3
            repro_note = "Includes paper and official code — dedicated GPU recommended for reproduction"
        else:
            repro_diff = 4
            repro_note = "Paper or technical blog — ideal for architectural study and experimental inspiration"

        mechanism_note = (
            f"Core focus: {' / '.join(sub_tags[:3])}. "
            + (
                f"Key summary: {raw_snippet[:180]}"
                if raw_snippet
                else "Open the direct links to inspect the full implementation or paper."
            )
        )
    else:
        if first_sentence:
            one_liner = first_sentence
        elif entity.stars > 0:
            one_liner = f"开源项目 {entity.subtitle}，社区 24h 飙升 +{entity.star_delta_24h} Stars，聚焦 {'/'.join(sub_tags[:2])} 方向。"
        else:
            one_liner = f"来自 {'/'.join(entity.source_types)} 的热门信号，聚焦 {'/'.join(sub_tags[:2])} 前沿实践。"

        bullets = []
        if entity.resonance_count >= 2:
            bullets.append(f"多源共振信号：已在 {entity.resonance_count} 个平台（{', '.join(entity.source_types)}）同步引发讨论")
        elif entity.star_delta_24h >= 30:
            bullets.append(f"社区黑马动能：GitHub 24h 新增 +{entity.star_delta_24h} ★（总星标 {entity.stars}）")
        else:
            bullets.append(f"前沿信号捕获：来源于 {', '.join(entity.source_types)}，领域聚焦 {'、'.join(sub_tags[:2])}")

        if has_paper and has_code:
            bullets.append("兼具论文/技术说明与开源代码仓库，便于快速验证核心方法")
        elif has_demo:
            bullets.append("提供在线可交互 Demo/Space，无需繁琐环境配置即可直接体验")
        elif has_code:
            bullets.append("完整代码已开源，可直接阅读实现细节并集成到个人工作流")
        else:
            bullets.append("具备较高算法或工程启发价值，适合关注该赛道的最新演化趋势")

        if entity.score_pedigree >= 84:
            bullets.append(f"高含金量团队背书（Pedigree {entity.score_pedigree:.0f}），具备强行业风向标意义")
        elif entity.is_wildcard:
            bullets.append("草根黑马野卡入选：不依赖大厂光环，凭借社区高增速脱颖而出")
        else:
            bullets.append(f"双轨特征鲜明（算法分 {algo_score:.1f} / 创意分 {creative_score:.1f}），值得列入今日精选")

        if has_demo:
            repro_diff = 1
            repro_note = "提供在线交互 Demo（浏览器即点即玩）"
        elif has_code and not has_paper:
            repro_diff = 2
            repro_note = "提供开源代码仓库，本地按 README 配置依赖即可运行"
        elif has_code and has_paper:
            repro_diff = 3
            repro_note = "含论文与官方代码实现，本地复现建议配置独立 GPU 环境"
        else:
            repro_diff = 4
            repro_note = "以论文/技术博客为主，适合作为架构设计与实验灵感参考"

        mechanism_note = (
            f"核心聚焦 {' / '.join(sub_tags[:3])}。"
            + (f"摘要要点：{raw_snippet[:150]}" if raw_snippet else "可结合传送门直达源码或原文查看完整实现。")
        )

    return LLMItemEvaluation(
        canonical_id=entity.canonical_id,
        title_zh=title_zh,
        one_liner=one_liner,
        why_it_matters=bullets[:3],
        mechanism_note=mechanism_note,
        track=track,
        sub_tags=sub_tags,
        repro_difficulty=repro_diff,
        repro_note=repro_note,
        read_time_min=3 if len(raw_snippet) < 600 else 4,
        art_seed=art_seed,
        algorithmic_depth=round(algo_score, 1),
        creative_fun_factor=round(creative_score, 1),
        slop_penalty=entity.rule_penalty,
    )


def _build_triage_prompt(
    batch: list[CanonicalEntity],
    user_focus_topics: str = "",
    output_language: str = "zh",
) -> str:
    is_en = (output_language or "zh").strip().lower() == "en"
    payload = []
    for ent in batch:
        payload.append(
            {
                "canonical_id": ent.canonical_id,
                "title": ent.primary_title,
                "sources": ent.source_types,
                "stars": ent.stars,
                "delta_24h": ent.star_delta_24h,
                "snippet": (ent.summary_combined or "")[:360],
            }
        )
    focus_clause = ""
    if (user_focus_topics or "").strip():
        if is_en:
            focus_clause = (
                f"\n[User-specified focus topics]: {user_focus_topics.strip()}. "
                "Strong projects matching these topics may receive a +0.5 to +1.0 boost, "
                "but keep at least 40% cross-domain serendipity to prevent filter bubbles.\n"
            )
        else:
            focus_clause = (
                f"\n【用户主动指定的本期加权方向】：{user_focus_topics.strip()}。"
                "符合这些方向的优质项目可适当加 0.5~1.0 分，但请保持至少 40% 的跨领域惊喜发现，绝不制造信息茧房。\n"
            )
    if is_en:
        return (
            focus_clause
            + 'Run rapid triage scoring on the following candidates and return compact JSON `{"items": [...]}`:\n'
            + json.dumps(payload, ensure_ascii=False)
        )
    return (
        focus_clause
        + "请对以下候选条目做快速初筛打分，输出紧凑 JSON `{\"items\": [...]}`：\n"
        + json.dumps(payload, ensure_ascii=False)
    )


_GEMINI_FAILOVER_STATUSES = (429, 503, 504)
_GEMINI_FALLBACK_MODELS = ("gemini-3.5-flash-lite", "gemini-2.5-flash")


def _should_gemini_failover(status_code: int, current_model: str) -> bool:
    if status_code in _GEMINI_FAILOVER_STATUSES:
        return True
    low = (current_model or "").lower()
    if status_code == 404 and ("preview" in low or "3.5" in low):
        return True
    return False


async def _post_gemini_with_failover(
    client: httpx.AsyncClient,
    base: str,
    model: str,
    api_key: str,
    body: dict[str, Any],
    *,
    stage_label: str,
) -> httpx.Response:
    url = f"{base}/v1beta/models/{model}:generateContent"
    resp = await request_with_retry(
        client,
        "POST",
        url,
        headers={"x-goog-api-key": api_key},
        json=body,
        retries=2,
        backoff_base=1.5,
    )
    current_model = model
    if _should_gemini_failover(resp.status_code, current_model):
        for fb_model in _GEMINI_FALLBACK_MODELS:
            if fb_model == model:
                continue
            logger.warning(
                "Model %s hit HTTP %d in %s; falling back to %s",
                current_model,
                resp.status_code,
                stage_label,
                fb_model,
            )
            current_model = fb_model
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
            if resp.status_code == 200 or not _should_gemini_failover(resp.status_code, current_model):
                break
    return resp


async def _post_openai_chat_completions(
    client: httpx.AsyncClient,
    base_url: str,
    headers: dict[str, str],
    body: dict[str, Any],
    *,
    settings: AppSettings | None = None,
    timeout: float = 45.0,
) -> httpx.Response:
    url = f"{base_url}/chat/completions"
    model_lower = str(body.get("model") or "").lower()
    is_reasoner = "reasoner" in model_lower
    can_direct_fallback = bool(
        settings is not None
        and settings.effective_proxy_url()
        and is_direct_cn_llm_host(base_url)
    )

    async def _post_with_retry(
        active_client: httpx.AsyncClient,
        payload: dict[str, Any],
        *,
        retries: int,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(retries):
            try:
                resp = await active_client.post(url, headers=headers, json=payload)
                if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                    retry_after = resp.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        delay = min(10.0, float(retry_after))
                    else:
                        delay = 1.5 * (2 ** attempt)
                    await asyncio.sleep(delay)
                    continue
                return resp
            except httpx.ReadTimeout:
                # Never double-retry a full read timeout on the same client
                raise
            except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout) as exc:
                # For Mainland China LLM hosts behind a proxy, fail over to direct connect immediately
                if can_direct_fallback and active_client is client:
                    raise
                last_exc = exc
                if attempt < retries - 1:
                    await asyncio.sleep(1.5 * (2 ** attempt))
                else:
                    raise
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_exc = exc
                if attempt < retries - 1:
                    await asyncio.sleep(1.5 * (2 ** attempt))
                else:
                    raise
        if last_exc:
            raise last_exc
        raise RuntimeError(f"HTTP request failed for {url}")

    async def _post_with_compat_retry(active_client: httpx.AsyncClient) -> httpx.Response:
        resp = await _post_with_retry(active_client, body, retries=2)
        can_strip_rf = "response_format" in body
        can_strip_temp = is_reasoner and "temperature" in body
        if resp.status_code in (400, 422) and (can_strip_rf or can_strip_temp):
            logger.info(
                "OpenAI-compat endpoint returned HTTP %d; retrying once without response_format%s",
                resp.status_code,
                "/temperature" if can_strip_temp else "",
            )
            strip_keys = {"response_format"}
            if is_reasoner:
                strip_keys.add("temperature")
            fallback_body = {k: v for k, v in body.items() if k not in strip_keys}
            resp = await _post_with_retry(active_client, fallback_body, retries=1)
        return resp

    try:
        return await _post_with_compat_retry(client)
    except (httpx.ProxyError, httpx.ConnectError, httpx.ConnectTimeout, httpx.ReadTimeout) as exc:
        if not can_direct_fallback:
            raise
        logger.warning(
            "Proxied request to CN LLM host %s failed (%s); retrying once via direct connection (no proxy)",
            base_url,
            type(exc).__name__,
        )
        async with _build_direct_async_client(timeout) as direct_client:
            return await _post_with_compat_retry(direct_client)


async def _call_triage_batch(
    client: httpx.AsyncClient,
    settings: AppSettings,
    batch: list[CanonicalEntity],
    use_gemini: bool,
    *,
    timeout: float = 45.0,
) -> tuple[dict[str, LLMTriageScore], int, int]:
    """Pass 1 compact triage call (15 items/batch, ~35 output tokens/item)."""
    output_lang = getattr(settings, "output_language", "zh") or "zh"
    triage_sys_prompt = TRIAGE_SYSTEM_PROMPT_EN if output_lang == "en" else TRIAGE_SYSTEM_PROMPT
    user_prompt = _build_triage_prompt(batch, settings.user_focus_topics, output_language=output_lang)
    if use_gemini:
        api_key = settings.effective_gemini_key()
        model = (settings.gemini_model or "gemini-3-flash-preview").strip()
        base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
        body = {
            "systemInstruction": {"parts": [{"text": triage_sys_prompt}]},
            "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
            "generationConfig": {"temperature": 0.2, "responseMimeType": "application/json"},
        }
        resp = await _post_gemini_with_failover(
            client, base, model, api_key, body, stage_label="triage"
        )
        if resp.status_code in (401, 403, 404):
            raw_detail = redact_secrets(f"Gemini Triage HTTP {resp.status_code}: {resp.text[:240]}")
            raise _FatalLLMError(
                resp.status_code,
                raw_detail,
                _format_fatal_llm_reason(resp.status_code, "Gemini API", output_lang),
            )
        if resp.status_code != 200:
            raise RuntimeError(redact_secrets(f"Gemini Triage HTTP {resp.status_code}: {resp.text[:240]}"))
        data = resp.json()
        usage = data.get("usageMetadata") or {}
        p_tok = int(usage.get("promptTokenCount") or 0)
        c_tok = int(usage.get("candidatesTokenCount") or 0)
        parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
        text = "".join(str(p.get("text") or "") for p in parts)
    else:
        base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
        model = (settings.openai_model or "gpt-4o-mini").strip()
        headers = {"Content-Type": "application/json"}
        if settings.effective_openai_key():
            headers["Authorization"] = f"Bearer {settings.effective_openai_key()}"
        body: dict[str, Any] = {
            "model": model,
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": triage_sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        if "reasoner" not in model.lower():
            body["max_tokens"] = 1200
        resp = await _post_openai_chat_completions(
            client, base_url, headers, body, settings=settings, timeout=timeout
        )
        if resp.status_code in (401, 402, 403, 404):
            raw_detail = redact_secrets(f"OpenAI Triage HTTP {resp.status_code}: {resp.text[:240]}")
            provider_label = _provider_display_label(False, base_url=base_url, model=model)
            raise _FatalLLMError(
                resp.status_code,
                raw_detail,
                _format_fatal_llm_reason(resp.status_code, provider_label, output_lang),
            )
        if resp.status_code != 200:
            raise RuntimeError(redact_secrets(f"OpenAI Triage HTTP {resp.status_code}: {resp.text[:240]}"))
        data = resp.json()
        usage = data.get("usage") or {}
        p_tok = int(usage.get("prompt_tokens") or 0)
        c_tok = int(usage.get("completion_tokens") or 0)
        text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")

    parsed = _extract_json_object(text)
    out: dict[str, LLMTriageScore] = {}
    for entry in parsed.get("items") or []:
        if not isinstance(entry, dict) or not entry.get("canonical_id"):
            continue
        try:
            ts = LLMTriageScore(**entry)
            out[ts.canonical_id] = ts
        except Exception:
            continue
    return out, p_tok, c_tok


def _build_batch_user_prompt(batch: list[CanonicalEntity], output_language: str = "zh") -> str:
    is_en = (output_language or "zh").strip().lower() == "en"
    payload = []
    for ent in batch:
        payload.append(
            {
                "canonical_id": ent.canonical_id,
                "title": ent.primary_title,
                "subtitle": ent.subtitle,
                "sources": ent.source_types,
                "resonance_count": ent.resonance_count,
                "stars": ent.stars,
                "star_delta_24h": ent.star_delta_24h,
                "links": ent.links,
                "stage1_signals": {
                    "velocity": ent.score_velocity,
                    "pedigree": ent.score_pedigree,
                    "resonance": ent.score_resonance,
                    "track_hint": ent.track_hint,
                },
                "context": (ent.summary_combined or "")[:900],
            }
        )
    if is_en:
        return (
            'Evaluate each candidate AI project/paper below in crisp English and return strict JSON `{"items": [...]}`:\n'
            + json.dumps(payload, ensure_ascii=False, indent=1)
        )
    return (
        "请对以下候选 AI 项目/论文逐一评分并输出严格 JSON 对象 `{\"items\": [...]}`：\n"
        + json.dumps(payload, ensure_ascii=False, indent=1)
    )


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
        if isinstance(parsed, list):
            return {"items": parsed}
    except Exception:
        pass
    # Salvage outermost JSON object
    m = re.search(r"\{[\s\S]*\}", text)
    if m:
        parsed = json.loads(m.group(0))
        if isinstance(parsed, dict):
            return parsed
    raise ValueError("Failed to parse JSON object from LLM response")


async def _call_gemini_batch(
    client: httpx.AsyncClient,
    settings: AppSettings,
    batch: list[CanonicalEntity],
) -> tuple[dict[str, LLMItemEvaluation], int, int]:
    """Call Google Gemini REST API generateContent with responseMimeType=application/json."""
    api_key = settings.effective_gemini_key()
    model = (settings.gemini_model or "gemini-3-flash-preview").strip()
    base = (settings.gemini_base_url or "https://generativelanguage.googleapis.com").rstrip("/")
    output_lang = getattr(settings, "output_language", "zh") or "zh"
    sys_prompt = SYSTEM_PROMPT_EN if output_lang == "en" else SYSTEM_PROMPT

    body = {
        "systemInstruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": _build_batch_user_prompt(batch, output_language=output_lang)}]}],
        "generationConfig": {
            "temperature": 0.25,
            "responseMimeType": "application/json",
        },
    }

    resp = await _post_gemini_with_failover(
        client, base, model, api_key, body, stage_label="synthesis"
    )
    if resp.status_code in (401, 403, 404):
        raw_detail = redact_secrets(f"Gemini API HTTP {resp.status_code}: {resp.text[:300]}")
        raise _FatalLLMError(
            resp.status_code,
            raw_detail,
            _format_fatal_llm_reason(resp.status_code, "Gemini API", output_lang),
        )
    if resp.status_code != 200:
        raise RuntimeError(redact_secrets(f"Gemini API HTTP {resp.status_code}: {resp.text[:300]}"))

    data = resp.json()
    usage = data.get("usageMetadata") or {}
    p_tok = int(usage.get("promptTokenCount") or 0)
    c_tok = int(usage.get("candidatesTokenCount") or 0)

    candidates = data.get("candidates") or []
    if not candidates:
        raise RuntimeError("Gemini returned empty candidates")
    parts = (candidates[0].get("content") or {}).get("parts") or []
    text = "".join(str(p.get("text") or "") for p in parts)

    parsed = _extract_json_object(text)
    raw_items = parsed.get("items") or []
    eval_map: dict[str, LLMItemEvaluation] = {}
    for entry in raw_items:
        if not isinstance(entry, dict) or not entry.get("canonical_id"):
            continue
        try:
            ev = LLMItemEvaluation(**entry)
            eval_map[ev.canonical_id] = ev
        except Exception:
            continue
    return eval_map, p_tok, c_tok


async def _call_openai_compat_batch(
    client: httpx.AsyncClient,
    settings: AppSettings,
    batch: list[CanonicalEntity],
    *,
    timeout: float = 45.0,
) -> tuple[dict[str, LLMItemEvaluation], int, int]:
    """Call an OpenAI-compatible chat/completions endpoint (DeepSeek / Ollama / OpenAI / Qwen)."""
    base_url = (settings.openai_base_url or "https://api.openai.com/v1").rstrip("/")
    model = (settings.openai_model or "gpt-4o-mini").strip()
    api_key = settings.effective_openai_key()

    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    output_lang = getattr(settings, "output_language", "zh") or "zh"
    sys_prompt = SYSTEM_PROMPT_EN if output_lang == "en" else SYSTEM_PROMPT

    body: dict[str, Any] = {
        "model": model,
        "temperature": 0.25,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": _build_batch_user_prompt(batch, output_language=output_lang)},
        ],
    }
    if "reasoner" not in model.lower():
        body["max_tokens"] = 3200

    resp = await _post_openai_chat_completions(
        client, base_url, headers, body, settings=settings, timeout=timeout
    )
    if resp.status_code in (401, 402, 403, 404):
        raw_detail = redact_secrets(f"OpenAI-compat API HTTP {resp.status_code}: {resp.text[:300]}")
        provider_label = _provider_display_label(False, base_url=base_url, model=model)
        raise _FatalLLMError(
            resp.status_code,
            raw_detail,
            _format_fatal_llm_reason(resp.status_code, provider_label, output_lang),
        )
    if resp.status_code != 200:
        raise RuntimeError(redact_secrets(f"OpenAI-compat API HTTP {resp.status_code}: {resp.text[:300]}"))

    data = resp.json()
    usage = data.get("usage") or {}
    p_tok = int(usage.get("prompt_tokens") or 0)
    c_tok = int(usage.get("completion_tokens") or 0)

    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError("OpenAI-compat returned empty choices")
    content = str((choices[0].get("message") or {}).get("content") or "")
    parsed = _extract_json_object(content)
    raw_items = parsed.get("items") or []

    eval_map: dict[str, LLMItemEvaluation] = {}
    for entry in raw_items:
        if not isinstance(entry, dict) or not entry.get("canonical_id"):
            continue
        try:
            ev = LLMItemEvaluation(**entry)
            eval_map[ev.canonical_id] = ev
        except Exception:
            continue
    return eval_map, p_tok, c_tok


def _apply_evaluation(entity: CanonicalEntity, ev: LLMItemEvaluation, model_used: str) -> None:
    """Apply Stage 2 evaluation and compute exact Dual-Track final scores per DESIGN_SPEC.md."""
    raw_title = (ev.title_zh or ev.display_title or "").strip()
    entity.title_zh = raw_title or entity.primary_title
    entity.one_liner = ev.one_liner.strip() or entity.primary_title
    entity.why_it_matters = [str(b).strip() for b in ev.why_it_matters if str(b).strip()][:3]
    entity.mechanism_note = ev.mechanism_note.strip()
    raw_tags = ev.sub_tags or ev.tags
    entity.sub_tags = [str(t).strip().lstrip("#") for t in raw_tags if str(t).strip()][:5]
    entity.repro_difficulty = max(1, min(5, int(ev.repro_difficulty)))
    entity.repro_note = ev.repro_note.strip()
    entity.read_time_min = max(1, min(15, int(ev.read_time_min)))

    seed = (ev.art_seed or "").strip().lower()
    entity.art_seed = seed if seed in ALLOWED_ART_SEEDS else _infer_art_seed(entity.primary_title + " " + entity.summary_combined)

    l_algo = round(max(0.0, min(100.0, float(ev.algorithmic_depth) * 10.0)), 1)
    l_creative = round(max(0.0, min(100.0, float(ev.creative_fun_factor) * 10.0)), 1)
    penalty = round(max(entity.rule_penalty, float(ev.slop_penalty)), 1)

    entity.score_llm_algo = l_algo
    entity.score_llm_creative = l_creative
    entity.score_novelty = round(max(l_algo, l_creative), 1)
    entity.slop_penalty = penalty
    entity.llm_model_used = model_used

    v = entity.score_velocity
    p = entity.score_pedigree
    r = entity.score_resonance

    s_a = 0.20 * v + 0.25 * p + 0.15 * r + 0.40 * l_algo - penalty
    s_b = 0.25 * v + 0.10 * p + 0.20 * r + 0.45 * l_creative - penalty

    # Hybrid breakthrough rule from DESIGN_SPEC.md: L_algo >= 75 AND L_creative >= 75 => hybrid +8 bonus
    if l_algo >= 75.0 and l_creative >= 75.0:
        entity.track = "hybrid"
        entity.score_final = round(min(100.0, max(0.0, max(s_a, s_b) + 8.0)), 1)
    elif ev.track in ("algorithmic", "creative", "hybrid"):
        entity.track = ev.track
        base_score = s_a if ev.track == "algorithmic" else (s_b if ev.track == "creative" else max(s_a, s_b))
        entity.score_final = round(min(100.0, max(0.0, base_score)), 1)
    else:
        entity.track = "algorithmic" if s_a >= s_b else "creative"
        entity.score_final = round(min(100.0, max(0.0, max(s_a, s_b))), 1)


async def run_stage2_scoring(
    candidates: list[CanonicalEntity],
    settings: AppSettings,
    batch_size: int = 5,
    on_progress: Callable[[int, str], None] | None = None,
) -> Stage2Metrics:
    """Evaluate Stage-1 candidates via Pass-1 triage (15/batch) + Pass-2 synthesis (5/batch) with circuit breakers."""
    metrics = Stage2Metrics()
    if not candidates:
        return metrics

    provider = (settings.llm_provider or "gemini").strip().lower()
    output_lang = getattr(settings, "output_language", "zh") or "zh"
    is_en = output_lang == "en"
    llm_ready = settings.is_llm_configured()
    use_gemini = llm_ready and provider == "gemini"
    use_openai = llm_ready and provider == "openai"

    if not use_gemini and not use_openai:
        logger.info("No LLM API key configured; running Local Heuristic Fallback for %d candidates", len(candidates))
        for ent in candidates:
            ev = _local_heuristic_evaluate(ent, output_language=output_lang)
            _apply_evaluation(ent, ev, "local-heuristic-fallback")
        metrics.model_used = "local-heuristic-fallback"
        metrics.batches_fallback = max(1, (len(candidates) + batch_size - 1) // batch_size)
        return metrics

    active_model = settings.gemini_model if use_gemini else (settings.openai_model or "openai-compat")
    metrics.model_used = active_model
    is_local_openai = use_openai and is_loopback_url(settings.openai_base_url)
    model_lower = (active_model or "").lower()
    sem = asyncio.Semaphore(1 if is_local_openai else 4)
    if is_local_openai:
        client_timeout = 120.0
    elif "reasoner" in model_lower or "r1" in model_lower:
        client_timeout = 90.0
    else:
        client_timeout = 45.0

    abort_reason = ""
    consecutive_failures = 0
    last_error_summary = ""
    last_pct = 72

    def _emit_progress(pct: int, label: str) -> None:
        nonlocal last_pct
        if on_progress is None:
            return
        clamped = max(last_pct, min(89, int(pct)))
        last_pct = clamped
        try:
            on_progress(clamped, label)
        except Exception:
            pass

    client_ctx = (
        build_async_client(settings, timeout=client_timeout, target_url=settings.openai_base_url)
        if use_openai
        else build_async_client(settings, timeout=client_timeout)
    )
    async with client_ctx as client:
        # Two-Pass Quota-Saving Funnel: when candidate pool > 32, run Pass 1 compact triage (15/batch)
        # to let LLM scan 100-150 items cheaply, then run Pass 2 deep synthesis ONLY on Top N!
        deep_candidates = list(candidates)
        ran_triage = len(candidates) > 32
        if ran_triage:
            triage_batches = [
                candidates[i : i + TRIAGE_BATCH_SIZE]
                for i in range(0, len(candidates), TRIAGE_BATCH_SIZE)
            ]
            triage_results: dict[str, LLMTriageScore] = {}
            total_triage = len(triage_batches)
            done_triage = 0

            _emit_progress(
                72,
                f"Triaging candidates with {active_model} (0/{total_triage})..."
                if is_en
                else f"正在使用 {active_model} 初筛候选 (0/{total_triage} 批)...",
            )

            async def _run_triage(tb: list[CanonicalEntity]) -> None:
                nonlocal abort_reason, consecutive_failures, last_error_summary, done_triage
                if abort_reason:
                    done_triage += 1
                    pct = 72 + round((done_triage / total_triage) * 9)
                    _emit_progress(
                        min(81, pct),
                        f"Triaging candidates with {active_model} ({done_triage}/{total_triage})..."
                        if is_en
                        else f"正在使用 {active_model} 初筛候选 ({done_triage}/{total_triage} 批)...",
                    )
                    return

                async with sem:
                    if not abort_reason:
                        try:
                            t_map, p_tok, c_tok = await _call_triage_batch(
                                client, settings, tb, use_gemini, timeout=client_timeout
                            )
                            consecutive_failures = 0
                            metrics.prompt_tokens += p_tok
                            metrics.completion_tokens += c_tok
                            if not is_local_openai:
                                rate_in = GEMINI_IN_CNY_PER_M if use_gemini else OPENAI_IN_CNY_PER_M
                                rate_out = GEMINI_OUT_CNY_PER_M if use_gemini else OPENAI_OUT_CNY_PER_M
                                metrics.est_cost_cny += (p_tok / 1_000_000.0) * rate_in + (c_tok / 1_000_000.0) * rate_out
                            triage_results.update(t_map)
                        except _FatalLLMError as exc:
                            logger.warning(
                                "Stage 2 Pass-1 fatal LLM error (%s); tripping circuit breaker",
                                redact_secrets(exc),
                            )
                            if not abort_reason:
                                abort_reason = exc.user_reason
                            last_error_summary = redact_secrets(str(exc))[:120]
                        except Exception as exc:
                            safe_exc = redact_secrets(exc)
                            logger.warning("Stage 2 Pass-1 triage batch failed (%s); keeping Stage-1 rank", safe_exc)
                            last_error_summary = safe_exc[:120]
                            consecutive_failures += 1
                            if consecutive_failures >= _CONSECUTIVE_FAILURE_LIMIT and not abort_reason:
                                abort_reason = _format_consecutive_failure_reason(output_lang)
                                logger.warning(
                                    "Stage 2 consecutive failure circuit breaker tripped after %d failures",
                                    consecutive_failures,
                                )

                    done_triage += 1
                    pct = 72 + round((done_triage / total_triage) * 9)
                    _emit_progress(
                        min(81, pct),
                        f"Triaging candidates with {active_model} ({done_triage}/{total_triage})..."
                        if is_en
                        else f"正在使用 {active_model} 初筛候选 ({done_triage}/{total_triage} 批)...",
                    )

            await asyncio.gather(*(_run_triage(tb) for tb in triage_batches))

            # Rank all candidates using Pass-1 LLM triage + Stage-1 signals and keep Top N for Pass 2
            for ent in candidates:
                ts = triage_results.get(ent.canonical_id)
                if ts is not None:
                    l_a = ts.algorithmic_depth * 10.0
                    l_c = ts.creative_fun_factor * 10.0
                    pen = max(ent.rule_penalty, ts.slop_penalty)
                    ent.track = ts.track if ts.track in ("algorithmic", "creative", "hybrid") else ent.track_hint
                    s_a = 0.20 * ent.score_velocity + 0.25 * ent.score_pedigree + 0.15 * ent.score_resonance + 0.40 * l_a - pen
                    s_b = 0.25 * ent.score_velocity + 0.10 * ent.score_pedigree + 0.20 * ent.score_resonance + 0.45 * l_c - pen
                    ent.score_final = round(max(0.0, max(s_a, s_b) + (8.0 if l_a >= 75 and l_c >= 75 else 0.0)), 1)
                    ent.slop_penalty = pen
                else:
                    _apply_evaluation(
                        ent,
                        _local_heuristic_evaluate(ent, output_language=output_lang),
                        "local-heuristic-fallback",
                    )

            candidates.sort(key=lambda e: (e.score_final, e.resonance_count, e.score_velocity), reverse=True)
            deep_cap = max(24, int(settings.daily_limit) + 10)
            deep_candidates = candidates[:deep_cap]
            # Fill lightweight fallback metadata on non-shortlisted rows so DB rows stay consistent
            for ent in candidates[deep_cap:]:
                if not ent.title_zh:
                    _apply_evaluation(
                        ent,
                        _local_heuristic_evaluate(ent, output_language=output_lang),
                        "triage-only",
                    )

        batches = [deep_candidates[i : i + batch_size] for i in range(0, len(deep_candidates), batch_size)]
        total_synth = max(1, len(batches))
        done_synth = 0
        synth_start = 82 if ran_triage else 72
        synth_span = 89 - synth_start

        _emit_progress(
            synth_start,
            f"Synthesizing top picks with {active_model} (0/{total_synth})..."
            if is_en
            else f"正在使用 {active_model} 深度精编精选 (0/{total_synth} 批)...",
        )

        def _apply_local_batch_fallback(batch: list[CanonicalEntity]) -> None:
            metrics.batches_fallback += 1
            for ent in batch:
                _apply_evaluation(
                    ent,
                    _local_heuristic_evaluate(ent, output_language=output_lang),
                    "local-heuristic-fallback",
                )

        async def _eval_batch(batch: list[CanonicalEntity]) -> None:
            nonlocal abort_reason, consecutive_failures, last_error_summary, done_synth
            if abort_reason:
                _apply_local_batch_fallback(batch)
                done_synth += 1
                pct = synth_start + round((done_synth / total_synth) * synth_span)
                _emit_progress(
                    min(89, pct),
                    f"Synthesizing top picks with {active_model} ({done_synth}/{total_synth})..."
                    if is_en
                    else f"正在使用 {active_model} 深度精编精选 ({done_synth}/{total_synth} 批)...",
                )
                return

            async with sem:
                if abort_reason:
                    _apply_local_batch_fallback(batch)
                else:
                    try:
                        if use_gemini:
                            eval_map, p_tok, c_tok = await _call_gemini_batch(client, settings, batch)
                            metrics.prompt_tokens += p_tok
                            metrics.completion_tokens += c_tok
                            metrics.est_cost_cny += (
                                (p_tok / 1_000_000.0) * GEMINI_IN_CNY_PER_M
                                + (c_tok / 1_000_000.0) * GEMINI_OUT_CNY_PER_M
                            )
                        else:
                            eval_map, p_tok, c_tok = await _call_openai_compat_batch(
                                client, settings, batch, timeout=client_timeout
                            )
                            metrics.prompt_tokens += p_tok
                            metrics.completion_tokens += c_tok
                            if not is_local_openai:
                                metrics.est_cost_cny += (
                                    (p_tok / 1_000_000.0) * OPENAI_IN_CNY_PER_M
                                    + (c_tok / 1_000_000.0) * OPENAI_OUT_CNY_PER_M
                                )

                        consecutive_failures = 0
                        metrics.batches_ok += 1
                        for ent in batch:
                            ev = eval_map.get(ent.canonical_id)
                            if ev is not None:
                                _apply_evaluation(ent, ev, active_model)
                            else:
                                _apply_evaluation(
                                    ent,
                                    _local_heuristic_evaluate(ent, output_language=output_lang),
                                    "local-heuristic-fallback",
                                )
                    except _FatalLLMError as exc:
                        logger.warning(
                            "Stage 2 fatal LLM error (%s); tripping circuit breaker and applying local heuristic fallback",
                            redact_secrets(exc),
                        )
                        if not abort_reason:
                            abort_reason = exc.user_reason
                        last_error_summary = redact_secrets(str(exc))[:120]
                        _apply_local_batch_fallback(batch)
                    except Exception as exc:
                        safe_exc = redact_secrets(exc)
                        logger.warning("Stage 2 batch failed (%s); applying local heuristic fallback", safe_exc)
                        last_error_summary = safe_exc[:120]
                        consecutive_failures += 1
                        if consecutive_failures >= _CONSECUTIVE_FAILURE_LIMIT and not abort_reason:
                            abort_reason = _format_consecutive_failure_reason(output_lang)
                            logger.warning(
                                "Stage 2 consecutive failure circuit breaker tripped after %d failures",
                                consecutive_failures,
                            )
                        _apply_local_batch_fallback(batch)

                done_synth += 1
                pct = synth_start + round((done_synth / total_synth) * synth_span)
                _emit_progress(
                    min(89, pct),
                    f"Synthesizing top picks with {active_model} ({done_synth}/{total_synth})..."
                    if is_en
                    else f"正在使用 {active_model} 深度精编精选 ({done_synth}/{total_synth} 批)...",
                )

        await asyncio.gather(*(_eval_batch(b) for b in batches))

    if abort_reason:
        metrics.warning_message = abort_reason
    elif metrics.batches_ok == 0 and metrics.batches_fallback > 0 and last_error_summary:
        metrics.warning_message = (
            f"{active_model} failed ({last_error_summary}); switched to local fallback"
            if is_en
            else f"{active_model} 调用失败（{last_error_summary}），已自动切换本地规则摘要"
        )

    if metrics.batches_ok == 0:
        metrics.model_used = "local-heuristic-fallback"

    metrics.est_cost_cny = round(metrics.est_cost_cny, 4)
    logger.info(
        "Stage 2 complete: model=%s ok=%d fallback=%d tokens=(%d/%d) est_cny=%.4f warning=%r",
        metrics.model_used,
        metrics.batches_ok,
        metrics.batches_fallback,
        metrics.prompt_tokens,
        metrics.completion_tokens,
        metrics.est_cost_cny,
        metrics.warning_message,
    )
    return metrics


def _cjk_ratio(text: str) -> float:
    if not text:
        return 0.0
    non_space = [ch for ch in text if not ch.isspace()]
    if not non_space:
        return 0.0
    cjk = sum(1 for ch in non_space if "\u4e00" <= ch <= "\u9fff")
    return cjk / len(non_space)


def _polish_zh_tech_text(text: str, is_title: bool = False) -> str:
    """Clean up common AI-domain machine translation artifacts and CJK-Latin spacing."""
    s = re.sub(r"\s+", " ", (text or "").strip())
    if not s:
        return s
    # Domain terminology fixes for AI/ML papers & repos
    replacements = [
        ("线束", "评测框架"),
        ("AI 代理", "AI 智能体"),
        ("代理能否", "智能体能否"),
        ("人工智能系统", "AI 系统"),
        ("标记偏差", "Token 偏差"),
        ("大语言模型 (LLM)", "LLM"),
        ("大型语言模型", "大语言模型"),
        ("大型推理模型", "大推理模型"),
        ("强化学习 (RL)", "强化学习"),
        ("推理和Servin", "推理与服务引擎"),
        ("推理和Serving", "推理与服务"),
        ("的数据中", "数据中"),
    ]
    for old, new in replacements:
        s = s.replace(old, new)
    # Clean CJK-Latin spacing (add crisp space between CJK and alphanumeric words)
    s = re.sub(r"([\u4e00-\u9fff])([A-Za-z0-9])", r"\1 \2", s)
    s = re.sub(r"([A-Za-z0-9])([\u4e00-\u9fff])", r"\1 \2", s)
    # Normalize Chinese punctuation spacing
    s = re.sub(r"\s*([，。：；！？、（）])\s*", r"\1", s)
    if is_title:
        # Strip raw "owner/" prefix before repo name if followed by colon (e.g., erfanzar/inferrax： -> inferrax：)
        s = re.sub(r"^[A-Za-z0-9_.-]+/([A-Za-z0-9_.-]+)：", r"\1：", s)
        # Clean ugly trailing truncation ellipses on titles
        s = re.sub(r"[…\.]{2,}$", "", s).rstrip("，,、：: ")
    else:
        # Clean ugly pipe-cut endings
        s = re.sub(r"\s*\|\s*[^|]{0,8}[…\.]+$", "。", s)
    return s.strip()


async def _translate_en_to_zh(client: httpx.AsyncClient, text: str) -> str | None:
    """Zero-key EN->ZH translation helper via MyMemory (with Google Translate fallback)."""
    cleaned = re.sub(r"\s+", " ", (text or "").strip())
    if not cleaned or _cjk_ratio(cleaned) >= 0.28:
        return _polish_zh_tech_text(cleaned)
    # MyMemory caps single query at ~500 chars
    query_text = cleaned[:450]

    # Primary: MyMemory free public API
    try:
        resp = await client.get(
            "https://api.mymemory.translated.net/get",
            params={"q": query_text, "langpair": "en|zh-CN"},
            timeout=10.0,
        )
        if resp.status_code == 200:
            data = resp.json()
            translated = str((data.get("responseData") or {}).get("translatedText") or "").strip()
            if translated and "MYMEMORY WARNING" not in translated.upper() and _cjk_ratio(translated) >= 0.15:
                return _polish_zh_tech_text(translated)
    except Exception as exc:
        logger.debug("MyMemory translate failed: %s", exc)

    # Secondary: Google public translate endpoint
    try:
        resp = await client.get(
            "https://translate.googleapis.com/translate_a/single",
            params={"client": "gtx", "sl": "auto", "tl": "zh-CN", "dt": "t", "q": query_text},
            timeout=8.0,
        )
        if resp.status_code == 200:
            arr = resp.json()
            if isinstance(arr, list) and arr and isinstance(arr[0], list):
                translated = "".join(str(seg[0]) for seg in arr[0] if isinstance(seg, list) and seg and seg[0]).strip()
                if translated and _cjk_ratio(translated) >= 0.15:
                    return _polish_zh_tech_text(translated)
    except Exception as exc:
        logger.debug("Google translate fallback failed: %s", exc)

    return None


async def _translate_title_smart(client: httpx.AsyncClient, raw_title: str) -> str | None:
    """Preserve concise project code names before ':' while translating the English title naturally."""
    title = re.sub(r"^【[^】]{1,4}】\s*", "", (raw_title or "").strip())
    if not title or _cjk_ratio(title) >= 0.25:
        return title

    # Strip "Show HN: " prefix if present
    title = re.sub(r"^Show HN:\s*", "", title, flags=re.IGNORECASE).strip()

    # Pattern "ProjectName: English subtitle" -> keep short brand name + Chinese colon + translated subtitle
    m = re.match(r"^([A-Za-z0-9][A-Za-z0-9._/\- ]{1,26}):\s+(.+)$", title)
    if m and len(m.group(1).split()) <= 3:
        brand, rest = m.group(1).strip(), m.group(2).strip()
        zh_rest = await _translate_en_to_zh(client, rest)
        if zh_rest:
            return _polish_zh_tech_text(f"{brand}：{zh_rest}", is_title=True)

    # GitHub "owner/repo" style title without description
    if "/" in title and " " not in title:
        return title

    zh = await _translate_en_to_zh(client, title)
    return _polish_zh_tech_text(zh, is_title=True) if zh else None


async def ensure_chinese_translations(
    entities: list[CanonicalEntity],
    settings: AppSettings,
) -> int:
    """Ensure every selected item has natural Chinese title_zh, one_liner, and mechanism_note."""
    need_work = [
        ent
        for ent in entities
        if _cjk_ratio(re.sub(r"^【[^】]{1,4}】", "", ent.title_zh or "")) < 0.22
        or _cjk_ratio(ent.one_liner or "") < 0.22
    ]
    if not need_work:
        return 0

    sem = asyncio.Semaphore(5)
    translated_count = 0

    async with build_async_client(settings, timeout=12.0) as client:

        async def _translate_entity(ent: CanonicalEntity) -> None:
            nonlocal translated_count
            async with sem:
                changed = False
                # 1. Translate title_zh (always strip legacy 【xxx】 bracket prefix)
                raw_t = re.sub(r"^【[^】]{1,4}】\s*", "", ent.title_zh or ent.primary_title or "").strip()
                if raw_t != ent.title_zh:
                    ent.title_zh = raw_t
                    changed = True
                if _cjk_ratio(raw_t) < 0.22:
                    zh_t = await _translate_title_smart(client, raw_t)
                    if zh_t and zh_t != ent.title_zh:
                        ent.title_zh = zh_t
                        changed = True

                # 2. Translate one_liner & mechanism_note
                raw_summary = re.sub(r"\[[^\]]+\]\s*", "", ent.summary_combined or "").strip()
                raw_summary = re.sub(r"\s+", " ", raw_summary)
                base_one_liner = (ent.one_liner or "").strip()
                if _cjk_ratio(base_one_liner) < 0.22:
                    m_hf = re.match(r"^Interactive Hugging Face Space \(([^)]+)\) by ([^.]+)\.?$", base_one_liner)
                    if m_hf:
                        zh_sum = f"{m_hf.group(2).strip()} 打造的在线可交互 Hugging Face Space（{m_hf.group(1).strip()}），浏览器即点即玩。"
                    else:
                        src_for_summary = raw_summary[:340] if len(raw_summary) > len(base_one_liner) else base_one_liner
                        zh_sum = await _translate_en_to_zh(client, src_for_summary)
                    if zh_sum:
                        # First sentence for crisp one_liner, full translated snippet for mechanism_note
                        first_zh = re.split(r"(?<=[。！？!?])\s*", zh_sum)[0].strip()
                        ent.one_liner = (first_zh[:92].rstrip("，, ") + "…") if len(first_zh) > 95 else (first_zh or zh_sum[:90])
                        tags_str = " / ".join((ent.sub_tags or [])[:3])
                        ent.mechanism_note = (
                            f"核心聚焦 {tags_str}。{zh_sum}"
                            if tags_str
                            else zh_sum
                        )
                        changed = True

                # 3. If title is still bare "owner/repo" (GitHub repo name) and we have zh one_liner, enrich title_zh
                if "/" in (ent.title_zh or "") and " " not in (ent.title_zh or "") and _cjk_ratio(ent.one_liner or "") >= 0.25:
                    short_repo = ent.title_zh.split("/")[-1]
                    short_desc = ent.one_liner.split("。")[0].split("，")[0][:24]
                    ent.title_zh = f"{short_repo}：{short_desc}"
                    changed = True

                if changed:
                    translated_count += 1

        await asyncio.gather(*(_translate_entity(e) for e in need_work))

    logger.info("Zero-key Chinese translation completed for %d/%d selected items", translated_count, len(need_work))
    return translated_count
