"""Typed options dataclasses for script drafting and video builds."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable


@dataclass
class WriterOptions:
    """Explicit parameters accepted by script drafting and variant generation."""

    script: str = "template"
    intent: str | None = None
    steer: str = ""
    gemini_key: str | None = None
    gemini_backup_key: str | None = None
    local_url: str | None = None
    local_model: str | None = None
    local_key: str | None = None
    root: Path | None = None

    @classmethod
    def from_args(cls, args: Any) -> "WriterOptions":
        if isinstance(args, cls):
            return args
        return cls(
            root=getattr(args, "root", None),
            script=getattr(args, "script", "template"),
            intent=getattr(args, "intent", None),
            steer=(getattr(args, "steer", "") or ""),
            gemini_key=getattr(args, "gemini_key", None),
            gemini_backup_key=getattr(args, "gemini_backup_key", None),
            local_url=getattr(args, "local_url", None),
            local_model=getattr(args, "local_model", None),
            local_key=getattr(args, "local_key", None),
        )


@dataclass
class RenderOptions:
    """Explicit parameters accepted by ``build_one`` and render queueing."""

    tts: str = "edge"
    preset: str = "medium"
    script: str = "template"
    intent: str | None = None
    steer: str = ""
    template: str | None = None
    voice_rate: str = ""
    voice_delivery: str = ""
    no_music: bool = False
    visual_effects: str = "none"
    effect_strength: float = 0.7
    whatsapp_safe: bool = False
    variants: int = 1
    crf: int | None = None
    keep_temp: bool = False
    preview: bool = False
    gemini_key: str | None = None
    gemini_backup_key: str | None = None
    local_url: str | None = None
    local_model: str | None = None
    local_key: str | None = None
    render_template: Any = None
    warnings: list[str] | None = None
    preview_results: list[dict] | None = None
    cancelled: Callable[[], bool] | None = None
    on_video_start: Callable[[], None] | None = None
    root: Path | None = None
    run_id: str | None = None
