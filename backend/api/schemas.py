"""Pydantic request schemas for AI Pulse FastAPI routes."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from backend.config import normalize_output_language, validate_gemini_model_name, validate_llm_base_url


class SyncRequest(BaseModel):
    force: bool = True


class WeeklyGenerateRequest(BaseModel):
    force: bool = True
    days: int = Field(default=7, ge=1, le=30)


class UserActionUpdate(BaseModel):
    is_read: bool | None = None
    is_bookmarked: bool | None = None
    repro_status: str | None = None
    feedback: int | None = Field(default=None, ge=-1, le=1)
    user_note: str | None = None


class SettingsUpdate(BaseModel):
    llm_provider: str | None = None
    gemini_model: str | None = None
    gemini_base_url: str | None = None
    gemini_api_key: str | None = None
    openai_base_url: str | None = None
    openai_model: str | None = None
    openai_api_key: str | None = None
    github_token: str | None = None
    x_tier: int | None = Field(default=None, ge=0, le=2)
    x_api_key: str | None = None
    track_a_ratio: int | None = Field(default=None, ge=0, le=100)
    daily_limit: int | None = Field(default=None, ge=4, le=40)
    llm_candidate_pool: int | None = Field(default=None, ge=30, le=200)
    user_focus_topics: str | None = None
    output_language: Literal["zh", "en"] | None = None
    proxy_url: str | None = None
    schedule_time: str | None = None

    @field_validator("output_language", mode="before")
    @classmethod
    def _check_output_language(cls, v: Any) -> Literal["zh", "en"] | None:
        if v is None:
            return None
        return normalize_output_language(v)

    @field_validator("gemini_model")
    @classmethod
    def _check_gemini_model(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return validate_gemini_model_name(v)

    @field_validator("gemini_base_url", "openai_base_url")
    @classmethod
    def _check_base_urls(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return validate_llm_base_url(v)
