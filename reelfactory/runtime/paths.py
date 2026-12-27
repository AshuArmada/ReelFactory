"""Bundle and writable workspace path resolution for source and desktop runs."""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import sys


def is_frozen() -> bool:
    """Return True when running from a frozen desktop executable."""
    return bool(getattr(sys, "frozen", False))


def bundle_root() -> Path:
    """Return the root directory containing bundled code, templates, and static assets."""
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS).resolve()
    return Path(__file__).resolve().parents[2]


def default_workspace() -> Path:
    """Return the default writable directory for brand, products, keys, logs, and renders."""
    override = os.environ.get("REELFACTORY_WORKSPACE", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if is_frozen():
        if sys.platform == "win32":
            base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
            return (base / "ReelFactory").resolve()
        if sys.platform == "darwin":
            return (Path.home() / "Library" / "Application Support" / "ReelFactory").resolve()
        base = Path(os.environ.get("XDG_DATA_HOME") or (Path.home() / ".local" / "share"))
        return (base / "reelfactory").resolve()
    return bundle_root()


def resolve_workspace_paths(
    workspace: str | Path | None = None,
    brand: str | Path | None = None,
    products: str | Path | None = None,
    out: str | Path | None = None,
) -> tuple[Path, Path, Path, Path]:
    """Resolve ``(workspace_dir, brand_path, products_root, out_root)`` cleanly."""
    if workspace:
        ws = Path(workspace).expanduser().resolve()
    elif brand:
        ws = Path(brand).expanduser().resolve().parent
    else:
        ws = default_workspace()
    brand_path = Path(brand).expanduser().resolve() if brand else (ws / "brand.yaml")
    products_root = Path(products).expanduser().resolve() if products else (ws / "products")
    out_root = Path(out).expanduser().resolve() if out else (ws / "out")
    return ws, brand_path, products_root, out_root


def ensure_workspace(workspace: Path, brand_path: Path, products_root: Path, out_root: Path) -> None:
    """Create required workspace directories and seed initial config/templates if absent."""
    workspace.mkdir(parents=True, exist_ok=True)
    products_root.mkdir(parents=True, exist_ok=True)
    out_root.mkdir(parents=True, exist_ok=True)
    (workspace / "logs").mkdir(parents=True, exist_ok=True)
    if not brand_path.exists():
        example = bundle_root() / "brand.example.yaml"
        if example.is_file():
            brand_path.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(example, brand_path)
    ws_templates = workspace / "templates"
    bundled_templates = bundle_root() / "templates"
    if not ws_templates.exists() and bundled_templates.is_dir() and ws_templates.resolve() != bundled_templates.resolve():
        shutil.copytree(bundled_templates, ws_templates, dirs_exist_ok=True)


def prepend_bundled_bin() -> None:
    """Prepend bundled binaries (such as ffmpeg/ffprobe) onto PATH if present."""
    bin_dir = bundle_root() / "bin"
    if not bin_dir.is_dir():
        return
    current = os.environ.get("PATH", "")
    parts = current.split(os.pathsep) if current else []
    target = str(bin_dir)
    if target not in parts:
        os.environ["PATH"] = os.pathsep.join([target, *parts]) if parts else target


def activate_workspace(workspace: Path) -> None:
    """Point provider and template modules at ``workspace`` for desktop/custom roots."""
    from ..providers.llm import gemini, local as local_llm
    from ..providers.stock import stock
    from ..domain import templates

    resolved = Path(workspace).expanduser().resolve()
    gemini.ROOT = resolved
    local_llm.ROOT = resolved
    stock.ROOT = resolved
    templates.ROOT = resolved
    ws_templates = resolved / "templates"
    templates.TEMPLATE_DIR = ws_templates if ws_templates.is_dir() else (bundle_root() / "templates")
