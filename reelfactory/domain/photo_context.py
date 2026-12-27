"""Cached observations and freshness rules for product images."""
from pathlib import Path
import hashlib

from .models import Product, read_yaml

FILENAME = "photo_analysis.yaml"
SAVED_FILENAME = "saved_photo_summaries.yaml"
ANALYSIS_REVISION = 2
MIME_TYPES = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}


def path_for(product_dir: Path) -> Path:
    return Path(product_dir) / FILENAME


def saved_path_for(product_dir: Path) -> Path:
    return Path(product_dir) / SAVED_FILENAME


def load(product_dir: Path) -> dict:
    path = path_for(product_dir)
    if not path.exists():
        return {}
    try:
        data = read_yaml(path)
    except (ValueError, FileNotFoundError):
        return {}
    return data if isinstance(data, dict) else {}


def load_saved(product_dir: Path) -> list[dict]:
    """Named analysis snapshots stored for this product."""
    path = saved_path_for(product_dir)
    if not path.exists():
        return []
    try:
        data = read_yaml(path)
    except (ValueError, FileNotFoundError):
        return []
    rows = data.get("summaries", []) if isinstance(data, dict) else []
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


def status(product_dir: Path, photo_names=None) -> dict:
    """UI/prompt-ready state for the current analyzable image set."""
    product_dir = Path(product_dir)
    photo_dir = product_dir / "photos"
    names = list(photo_names) if photo_names is not None else (
        [p.name for p in photo_dir.iterdir()] if photo_dir.is_dir() else []
    )
    paths = [photo_dir / n for n in names if (photo_dir / n).suffix.lower() in MIME_TYPES]
    data = load(product_dir)
    saved = {
        str(row.get("name")): str(row.get("sha256"))
        for row in data.get("photos", []) if isinstance(row, dict)
    }
    current = {p.name: _sha256(p) for p in paths if p.is_file()}
    group = str(data.get("group_summary") or "").strip()
    fresh = bool(group and current and saved == current)
    state = "fresh" if fresh else ("stale" if data else "missing")
    rows = data.get("photos", []) if isinstance(data.get("photos"), list) else []
    return {
        "state": state,
        "fresh": fresh,
        "group_summary": group,
        "photos": rows,
        "by_name": {
            str(row.get("name")): str(row.get("summary") or "")
            for row in rows if isinstance(row, dict)
        },
        "image_count": len(paths),
        "skipped_count": len([n for n in names if (photo_dir / n).suffix.lower() not in MIME_TYPES]),
        "model": str(data.get("model") or ""),
        "updated_at": str(data.get("updated_at") or ""),
        "saved_summaries": load_saved(product_dir),
    }


def prompt_block(product: Product) -> str:
    return format_observations(status(product.dir, [p.name for p in product.photos]))


def format_observations(info: dict) -> str:
    if not info["fresh"]:
        return ""
    details = "\n".join(
        f"- {row.get('name')}: {str(row.get('summary') or '').strip()}"
        for row in info["photos"] if isinstance(row, dict) and row.get("summary")
    )
    return "\n".join([
        "VISUAL OBSERVATIONS FROM THE UPLOADED PHOTOS:",
        details,
        f"Combined visual summary: {info['group_summary']}",
        "Use this only to describe what a viewer can visibly see. Treat the verified product",
        "facts above as authoritative. Never infer price, material, capacity, warranty,",
        "performance, or another factual claim from an image.",
        "Suggested advertising uses and story progression are creative guidance, not visual evidence or new product claims.",
    ])


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
