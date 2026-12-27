"""Shared media aspect, sharpness, crop policy constants, and ASS timestamp helpers."""
from __future__ import annotations

from dataclasses import dataclass

OVERSAMPLE = 2
MAX_ZOOM = 1.30
PAN_ZOOM = 1.18
MIN_KEPT = 0.68
MAX_UPSCALE = 1.15

ASPECTS = {
    "9:16": (1080, 1920),
    "1:1": (1080, 1080),
    "4:5": (1080, 1350),
    "16:9": (1920, 1080),
}


class RenderError(RuntimeError):
    pass


def _t(seconds: float) -> str:
    seconds = max(0.0, seconds)
    h = int(seconds // 3600)
    m = int(seconds % 3600 // 60)
    s = seconds % 60
    return f"{h}:{m:02d}:{s:05.2f}"


@dataclass
class PhotoNote:
    """What a photo will look like once the render has had it."""
    name: str
    width: int
    height: int
    upscale: float
    kept: float
    problems: list

    @property
    def ok(self) -> bool:
        return not self.problems


def photo_notes(sizes: dict, size=(1080, 1920), min_kept: float = MIN_KEPT,
                max_upscale: float = MAX_UPSCALE) -> list:
    """Judge each photo against the shape and size the render actually needs."""
    w_out, h_out = size
    target_ar = w_out / h_out
    notes = []
    for path, (w, h) in sizes.items():
        upscale = max(w_out / w, h_out / h) * MAX_ZOOM
        source_ar = w / h
        kept = (target_ar / source_ar) if source_ar > target_ar else (source_ar / target_ar)

        problems = []
        if kept < min_kept:
            side = "sides" if source_ar > target_ar else "top and bottom"
            problems.append(
                f"Only {kept * 100:.0f}% of it fits this shape — the {side} get cut off. "
                f"Crop it yourself first if something important is there."
            )
        if upscale > max_upscale:
            need_w, need_h = int(w_out * MAX_ZOOM), int(h_out * MAX_ZOOM)
            problems.append(
                f"It has to be blown up {upscale:.1f}× to fill the frame, which looks "
                f"soft. {need_w}×{need_h} or bigger stays sharp."
            )
        notes.append(PhotoNote(path.name, w, h, round(upscale, 2), round(kept, 3), problems))
    return notes
