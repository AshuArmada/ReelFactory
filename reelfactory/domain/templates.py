"""Visual templates: the *look* of a video, kept as data instead of hardcoded.

A template decides how the camera moves over each photo, how shots cut into one
another, how the photos are graded and how strong the backdrop behind the text
is. They live in `templates/*.yaml` at the project root, so adding a new look is
adding a file -- no render code changes.

`classic` is special: it is the original hardcoded look, and it is built in, so
the tool still renders correctly even if the templates folder is missing.
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
from pathlib import Path

from .models import read_yaml
from ..runtime import paths
from . import effects

ROOT = paths.default_workspace()
TEMPLATE_DIR = (ROOT / "templates") if (ROOT / "templates").is_dir() else (paths.bundle_root() / "templates")
DEFAULT_NAME = "classic"

# Camera moves render._motion knows how to build.
MOVES = ["in_center", "out_center", "in_left", "pan_right", "in_right", "pan_left"]

# Every transition ffmpeg's xfade filter accepts.
TRANSITIONS = {
    "fade", "wipeleft", "wiperight", "wipeup", "wipedown", "slideleft", "slideright",
    "slideup", "slidedown", "circlecrop", "rectcrop", "distance", "fadeblack",
    "fadewhite", "radial", "smoothleft", "smoothright", "smoothup", "smoothdown",
    "circleopen", "circleclose", "vertopen", "vertclose", "horzopen", "horzclose",
    "dissolve", "pixelize", "diagtl", "diagtr", "diagbl", "diagbr", "hlslice",
    "hrslice", "vuslice", "vdslice", "hblur", "fadegrays", "wipetl", "wipetr",
    "wipebl", "wipebr", "squeezeh", "squeezev", "zoomin", "fadefast", "fadeslow",
    "hlwind", "hrwind", "vuwind", "vdwind", "coverleft", "coverright", "coverup",
    "coverdown", "revealleft", "revealright", "revealup", "revealdown",
}

VISUAL_EFFECTS = {"gold_sweep", "sparks", "glints"}


@dataclass
class Template:
    """Defaults here are the original look, so Template() == 'classic'."""

    name: str = DEFAULT_NAME
    description: str = ""
    moves: list = field(default_factory=lambda: list(MOVES))
    zoom: float = 0.30              # total Ken Burns travel, as a fraction
    transitions: list = field(default_factory=lambda: ["fade"])
    transition_seconds: float = 0.5
    grade: str = ""                 # an ffmpeg filter string, e.g. "eq=contrast=1.1"
    scrim: float = 0.78             # darkness of the gradient behind the text, 0 = off
    crop_budget: float = 0.35       # see render.MAX_CROP_LOSS
    end_card: bool = False          # close on a brand card instead of a photo
    whoosh: float = 0.0             # swish on each cut, 0 = silent
    accent_hit: float = 0.0         # soft thump on the price/offer beat, 0 = silent
    match: float = 0.6              # pull photos toward one another, 0 = leave alone
    effects: list = field(default_factory=list)
    effect_strength: float = 0.7    # opacity of decorative light effects, 0 = off

    def move_for(self, idx: int) -> str:
        return self.moves[idx % len(self.moves)]

    def transition_for(self, idx: int) -> str:
        return self.transitions[idx % len(self.transitions)]


def available(root: Path | None = None) -> list:
    """Every template that can be asked for, the built-in one included."""
    folder = root or TEMPLATE_DIR
    names = {DEFAULT_NAME}
    if folder.is_dir():
        names |= {p.stem for p in folder.glob("*.yaml")}
    return sorted(names)


def load(name: str = "", root: Path | None = None) -> Template:
    folder = root or TEMPLATE_DIR
    name = (name or DEFAULT_NAME).strip()
    path = folder / f"{name}.yaml"
    if not path.exists():
        if name == DEFAULT_NAME:
            return Template()       # built in; works with no templates folder
        raise ValueError(
            f"Unknown template {name!r}. Available: {', '.join(available(root))}."
        )
    data = read_yaml(path)
    known = set(Template.__dataclass_fields__) - {"name"}
    unknown = set(data) - known
    if unknown:
        raise ValueError(f"{path}: unknown setting(s) {sorted(unknown)}. Valid: {sorted(known)}")

    tpl = Template(name=name, **data)
    if not isinstance(tpl.effects, list) or any(
        not isinstance(effect, str) or effect not in VISUAL_EFFECTS for effect in tpl.effects
    ):
        raise ValueError(f"{path}: effects must be a list of: {', '.join(sorted(VISUAL_EFFECTS))}")
    tpl.effects = list(dict.fromkeys(tpl.effects))
    tpl.effect_strength = _clamp(tpl.effect_strength, 0.0, 1.0)
    tpl.moves = [m for m in tpl.moves if m in MOVES] or list(MOVES)
    bad = [t for t in tpl.transitions if t not in TRANSITIONS]
    if bad:
        raise ValueError(
            f"{path}: ffmpeg has no transition called {', '.join(bad)}. "
            f"Try one of: fade, dissolve, slideleft, smoothright, circleopen."
        )
    tpl.transitions = list(tpl.transitions) or ["fade"]
    tpl.zoom = _clamp(tpl.zoom, 0.0, 1.0)
    tpl.scrim = _clamp(tpl.scrim, 0.0, 1.0)
    tpl.crop_budget = _clamp(tpl.crop_budget, 0.0, 0.95)
    tpl.end_card = bool(tpl.end_card)
    tpl.whoosh = _clamp(tpl.whoosh, 0.0, 1.0)
    tpl.accent_hit = _clamp(tpl.accent_hit, 0.0, 1.0)
    tpl.match = _clamp(tpl.match, 0.0, 1.0)
    # A transition longer than the shortest shot would swallow it whole.
    tpl.transition_seconds = _clamp(tpl.transition_seconds, 0.05, 1.5)
    return tpl


def with_effects(tpl: Template, selection=None, strength=None) -> Template:
    """Apply build-only effects without changing the selected look's other settings."""
    if selection is None:
        return tpl
    if not isinstance(selection, str) or selection not in effects.PRESETS:
        raise ValueError("Choose a valid visual effects option.")
    return replace(tpl, effects=list(effects.PRESETS[selection][1]),
                   effect_strength=effects.parse_strength(tpl.effect_strength if strength is None else strength))


def _clamp(value, low: float, high: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        raise ValueError(f"expected a number between {low} and {high}, got {value!r}")
