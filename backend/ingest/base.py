"""Shared RawItem model, proxy-aware httpx factory, retry helper, and thumbnail cache."""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import os
import re
import socket
import uuid
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel, Field

from backend.config import AppSettings, THUMBS_DIR, ensure_runtime_dirs, is_loopback_url, sanitize_http_url

logger = logging.getLogger("ai_pulse.ingest")

MAX_THUMBNAIL_BYTES = 5 * 1024 * 1024
MIN_THUMBNAIL_BYTES = 2048

_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".lan", ".home.arpa")
_FAKE_IP_BENCHMARK_NET = ipaddress.ip_network("198.18.0.0/15")
_BLOCKED_V4_NETS = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)
_BLOCKED_V6_NETS = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)


def _is_public_ip(
    ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address,
    *,
    allow_tun_fake_ip: bool = False,
) -> bool:
    """Return True for public IPs (blocking loopback/private/link-local/metadata/multicast/unspecified).

    When allow_tun_fake_ip=True (only for DNS-resolved external domain names), permits RFC 2544
    198.18.0.0/15 used by local Clash/Mihomo/Sing-box TUN Fake-IP proxies.
    """
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        ip_obj = ip_obj.ipv4_mapped
    if isinstance(ip_obj, ipaddress.IPv4Address):
        if allow_tun_fake_ip and ip_obj in _FAKE_IP_BENCHMARK_NET:
            return True
        if any(ip_obj in net for net in _BLOCKED_V4_NETS):
            return False
    else:
        if any(ip_obj in net for net in _BLOCKED_V6_NETS):
            return False
    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        return False
    return bool(ip_obj.is_global)


def is_safe_public_url(url: str) -> bool:
    """SSRF guard: allow only http(s) URLs targeting public (non-loopback/private/link-local) hosts."""
    safe = sanitize_http_url(url)
    if not safe:
        return False
    parsed = urlparse(safe)
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    if host == "localhost" or host.endswith(_BLOCKED_HOST_SUFFIXES):
        return False

    # 1. Direct IP literal check (IPv4 or IPv6) — never allow Fake-IP or any non-public IP literal
    try:
        ip_literal = ipaddress.ip_address(host)
        return _is_public_ip(ip_literal, allow_tun_fake_ip=False)
    except ValueError:
        pass

    # 2. Catch shorthand/octal/decimal IPv4 forms (e.g. 127.1, 2130706433) via inet_aton
    try:
        packed = socket.inet_aton(host)
        return _is_public_ip(ipaddress.IPv4Address(packed), allow_tun_fake_ip=False)
    except OSError:
        pass

    # Reject single-label hostnames (e.g., intranet, metadata)
    if "." not in host:
        return False

    # 3. DNS resolution check: if hostname resolves, EVERY resolved IP must be public (or TUN Fake-IP)
    try:
        infos = socket.getaddrinfo(host, None, proto=socket.IPPROTO_TCP)
        resolved_ips: set[str] = set()
        for info in infos:
            sockaddr = info[4]
            if sockaddr and sockaddr[0]:
                resolved_ips.add(sockaddr[0])
        for ip_str in resolved_ips:
            # Strip IPv6 scope ID if present
            clean_ip = ip_str.split("%", 1)[0]
            try:
                if not _is_public_ip(ipaddress.ip_address(clean_ip), allow_tun_fake_ip=True):
                    return False
            except ValueError:
                return False
    except socket.gaierror:
        # Unresolvable locally (e.g. offline test MockTransport or proxy-resolved DNS):
        # safe because loopback/private/local suffixes & IP literals were already rejected above.
        return True
    except Exception:
        return False

    return True


def _detect_image_ext(data: bytes) -> str | None:
    """Validate real image magic bytes (PNG, JPEG, GIF, WebP) instead of trusting Content-Type."""
    if len(data) < 12:
        return None
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    return None

USER_AGENT = "AI-Pulse/0.1.0 (+https://github.com/local/ai-pulse; local-first research radar)"

# Common URL pattern for extracting embedded links from text/summaries/tweets
URL_REGEX = re.compile(r"https?://[^\s<>\"'()\[\]{}]+", re.IGNORECASE)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class RawItem(BaseModel):
    """Normalized record produced by every ingestion adapter."""

    source_type: str  # 'github' | 'arxiv' | 'hf_paper' | 'hf_space' | 'hn' | 'rss' | 'x'
    source_item_id: str
    url: str
    canonical_url: str | None = None
    title: str
    summary_raw: str = ""
    author: str = ""
    author_handle: str = ""
    published_at: str = Field(default_factory=utc_now_iso)
    fetched_at: str = Field(default_factory=utc_now_iso)
    metrics: dict[str, Any] = Field(default_factory=dict)
    extracted_urls: list[str] = Field(default_factory=list)
    extracted_keys: list[str] = Field(default_factory=list)
    media_thumb_path: str | None = None
    extra: dict[str, Any] = Field(default_factory=dict)

    def to_db_dict(self, canonical_id: str | None = None) -> dict[str, Any]:
        return {
            "source_type": self.source_type,
            "source_item_id": self.source_item_id,
            "url": self.url,
            "canonical_url": self.canonical_url or self.url,
            "title": self.title[:400],
            "summary_raw": (self.summary_raw or "")[:4000],
            "author": (self.author or "")[:200],
            "author_handle": (self.author_handle or "")[:120],
            "published_at": self.published_at,
            "fetched_at": self.fetched_at,
            "metrics_json": json.dumps(self.metrics, ensure_ascii=False),
            "extracted_keys": json.dumps(self.extracted_keys, ensure_ascii=False),
            "canonical_id": canonical_id,
        }


def extract_urls_from_text(text: str) -> list[str]:
    """Extract cleaned HTTP(S) URLs from arbitrary text."""
    if not text:
        return []
    found = URL_REGEX.findall(text)
    cleaned: list[str] = []
    seen: set[str] = set()
    for u in found:
        u = u.rstrip(".,;:!?)\"'`")
        if u and u not in seen:
            seen.add(u)
            cleaned.append(u)
    return cleaned


def build_async_client(
    settings: AppSettings,
    timeout: float = 15.0,
    headers: dict[str, str] | None = None,
    target_url: str | None = None,
) -> httpx.AsyncClient:
    """Create a proxy-aware httpx.AsyncClient with safe defaults.

    When `target_url` targets a loopback host (127.0.0.1 / localhost / ::1), proxy
    settings and env proxies are bypassed (`trust_env=False`) so local Ollama/vLLM
    endpoints work seamlessly alongside a configured outbound proxy.
    """
    merged_headers = {"User-Agent": USER_AGENT, "Accept": "application/json, text/html, */*"}
    if headers:
        merged_headers.update(headers)

    bypass_proxy = bool(target_url and is_loopback_url(target_url))
    kwargs: dict[str, Any] = {
        "timeout": httpx.Timeout(timeout, connect=min(10.0, timeout)),
        "headers": merged_headers,
        "follow_redirects": True,
        "trust_env": not bypass_proxy,
    }
    if not bypass_proxy:
        proxy_url = settings.effective_proxy_url()
        if proxy_url:
            kwargs["proxy"] = proxy_url

    return httpx.AsyncClient(**kwargs)


async def request_with_retry(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    retries: int = 3,
    backoff_base: float = 1.0,
    **kwargs: Any,
) -> httpx.Response:
    """Execute HTTP request with exponential backoff on 429/5xx and transient network errors."""
    last_exc: Exception | None = None
    for attempt in range(retries):
        try:
            resp = await client.request(method, url, **kwargs)
            if resp.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
                retry_after = resp.headers.get("Retry-After")
                if retry_after and retry_after.isdigit():
                    delay = min(10.0, float(retry_after))
                else:
                    delay = backoff_base * (2 ** attempt)
                await asyncio.sleep(delay)
                continue
            return resp
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt < retries - 1:
                await asyncio.sleep(backoff_base * (2 ** attempt))
            else:
                raise
    if last_exc:
        raise last_exc
    raise RuntimeError(f"HTTP request failed for {url}")


async def download_thumbnail(
    client: httpx.AsyncClient,
    image_url: str,
    slug: str,
    timeout: float = 5.0,
) -> str | None:
    """Download and cache a thumbnail image locally under data/thumbs/ with SSRF, size & magic-byte guards."""
    if not is_safe_public_url(image_url):
        return None
    ensure_runtime_dirs()
    safe_slug = re.sub(r"[^a-zA-Z0-9_-]", "_", slug)[:48]
    digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:8]

    # Check if already cached with any supported extension
    for ext in (".jpg", ".png", ".webp", ".gif"):
        existing = THUMBS_DIR / f"{safe_slug}_{digest}{ext}"
        if existing.exists() and existing.stat().st_size > 1024:
            return existing.name

    tmp_path: Path | None = None
    try:
        async with client.stream("GET", image_url, timeout=timeout, follow_redirects=True) as resp:
            if resp.status_code != 200:
                return None
            # Re-verify final URL after redirects against SSRF
            if not is_safe_public_url(str(resp.url)):
                return None
            ctype = (resp.headers.get("content-type") or "").lower()
            if not any(t in ctype for t in ("image/png", "image/webp", "image/jpeg", "image/jpg", "image/gif")):
                # Skip SVG/HTML/non-image responses
                return None
            cl_header = (resp.headers.get("content-length") or "").strip()
            if cl_header.isdigit() and int(cl_header) > MAX_THUMBNAIL_BYTES:
                return None

            buf = bytearray()
            async for chunk in resp.aiter_bytes(chunk_size=65536):
                if not chunk:
                    continue
                buf.extend(chunk)
                if len(buf) > MAX_THUMBNAIL_BYTES:
                    return None

        content = bytes(buf)
        if len(content) < MIN_THUMBNAIL_BYTES or len(content) > MAX_THUMBNAIL_BYTES:
            return None

        # Validate real image magic bytes (never trust Content-Type alone)
        ext = _detect_image_ext(content)
        if ext is None:
            return None

        target: Path = THUMBS_DIR / f"{safe_slug}_{digest}{ext}"
        tmp_path = THUMBS_DIR / f".{target.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp"
        tmp_path.write_bytes(content)
        os.replace(tmp_path, target)
        tmp_path = None
        return target.name
    except Exception:
        return None
    finally:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass


class BaseAdapter(ABC):
    """Base interface for all ingestion adapters."""

    adapter_key: str = "base"
    display_name: str = "Base Adapter"

    def __init__(self, settings: AppSettings) -> None:
        self.settings = settings

    @abstractmethod
    async def fetch(self) -> list[RawItem]:
        """Fetch raw items from the source. Raise on fatal adapter failure."""
        raise NotImplementedError
