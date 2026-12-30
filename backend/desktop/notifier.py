"""Graceful Windows 10/11 native Toast notifications via winotify."""

from __future__ import annotations

import logging

from backend.config import read_active_url

logger = logging.getLogger("ai_pulse.desktop.notifier")

APP_ID = "AI Pulse (每日 AI 灵感雷达)"
APP_URL = "http://127.0.0.1:8765"


def get_active_app_url() -> str:
    """Resolve active local AI Pulse URL from DATA_DIR/.active_port (falling back to 8765)."""
    return read_active_url(default_host="127.0.0.1", default_port=8765)


def notify_digest_ready(
    selected_count: int,
    digest_date: str,
    *,
    active_url: str | None = None,
) -> bool:
    """Display a Windows Toast notification when the daily digest is ready."""
    launch_url = (active_url or "").strip() or get_active_app_url()
    try:
        from winotify import Notification, audio

        toast = Notification(
            app_id=APP_ID,
            title=f"AI Pulse 晨报已就绪 ({digest_date})",
            msg=f"今日已精炼 {selected_count} 条硬核算法与创意应用信号，点击即刻开启 5 分钟晨读。",
            duration="short",
        )
        toast.set_audio(audio.Default, loop=False)
        toast.add_actions(label="打开 AI Pulse", launch=launch_url)
        toast.show()
        return True
    except ImportError:
        logger.debug("winotify not installed; skipping Windows Toast notification")
        return False
    except Exception as exc:
        logger.warning("Failed to send Windows Toast notification: %s", exc)
        return False
