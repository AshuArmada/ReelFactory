"""Output selection and creative attribution carried by growth briefs."""
from pathlib import Path
import json

from ..domain.fact_check import clean_creative, clean_trace_id


def output_path(root, relative):
    root = Path(root).resolve()
    path = (root / relative).resolve()
    if (not path.is_relative_to(root) or path == root or len(path.relative_to(root).parts) != 2 or path.suffix.lower() != ".mp4"
            or not path.is_file() or not path.stat().st_size
            or any(p.startswith(".") for p in path.relative_to(root).parts)):
        raise ValueError("Choose a finished MP4 from the output library.")
    return path


# What a post carries forward from its video's ``.claims.json`` sidecar.
CREATIVE_KEYS = ("template", "writer", "variant_tag", "lang")
CREATIVE_DIMENSIONS = (("template", "look"), ("writer", "script writer"), ("variant_tag", "version"))
WRITER_LABELS = {"ai": "gemini", "local": "local model", "inception": "inception", "template": "template"}
_SIDECAR_LIMIT = 2 * 1024 * 1024


def _claims_sidecar(video, out_root):
    try:
        root = Path(out_root).resolve()
        sidecar = Path(video).with_suffix(".claims.json").resolve()
        if not sidecar.is_relative_to(root) or not sidecar.is_file() or sidecar.stat().st_size > _SIDECAR_LIMIT:
            return {}
        data = json.loads(sidecar.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return {}


def _creative(data):
    runs = data.get("runs")
    for run in runs if isinstance(runs, list) else []:
        tags = clean_creative(run.get("creative") if isinstance(run, dict) else None)
        tags = {key: tags[key] for key in CREATIVE_KEYS if key in tags}
        if tags:
            return tags
    return {}


def _linked_trace(data):
    if trace_id := clean_trace_id(data.get("trace_id")):
        return trace_id
    runs = data.get("runs")
    if isinstance(runs, list):
        for run in runs:
            if isinstance(run, dict) and (trace_id := clean_trace_id(run.get("trace_id"))):
                return trace_id
    return None


def creative_for(video, out_root):
    """Read the video's creative labels from its bounded, workspace-local sidecar."""
    return _creative(_claims_sidecar(video, out_root))


def creative_label(creative):
    """``bold · gemini · _v2`` -- the non-empty tags, for a quiet chip."""
    if not isinstance(creative, dict):
        return ""
    bits = [creative.get("template", ""),
            WRITER_LABELS.get(creative.get("writer", ""), creative.get("writer", "")),
            creative.get("variant_tag", "")]
    return " · ".join(str(b) for b in bits if b)
