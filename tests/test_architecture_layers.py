"""Architecture boundary checks for canonical modules and compatibility aliases."""
from __future__ import annotations

import ast
import importlib
from pathlib import Path
import subprocess
import sys

import pytest

from reelfactory.pipeline.options import RenderOptions, WriterOptions


PKG_ROOT = Path(__file__).resolve().parents[1] / "reelfactory"

_SUPPORT = {"domain", "runtime", "storage", "observability"}
_FEATURES = _SUPPORT | {"providers", "scripting", "pipeline", "jobs", "workflows", "growth"}

# Sibling feature packages at the same level may not depend on each other.
# Pipeline composes scripting, and the entry points may launch the web app.
_ALLOWED = {
    "domain": set(),
    "runtime": {"domain", "_bindings"},
    "storage": {"domain"},
    "observability": {"domain", "_bindings"},
    "providers": _SUPPORT | {"_bindings"},
    "scripting": _SUPPORT | {"providers", "_bindings"},
    "pipeline": _SUPPORT | {"providers", "scripting"},
    "jobs": _SUPPORT | {"providers", "scripting", "pipeline"},
    "workflows": _SUPPORT | {"providers", "scripting", "pipeline"},
    "growth": _SUPPORT | {"providers", "scripting", "pipeline"},
    "web": _FEATURES,
    "desktop": _FEATURES | {"web"},
    "cli": _FEATURES | {"web", "desktop"},
    "__main__": {"cli", "runtime"},
    "__init__": {"_composition"},
    "_bindings": set(),
    "_composition": _FEATURES | {"_bindings"},
}

_EXTERNAL = {
    "domain": {"yaml"},
    "storage": {"yaml"},
    "observability": {"langfuse", "opentelemetry"},
    "providers": {"edge_tts", "gtts", "requests", "langchain_core", "langsmith", "pydantic"},
    "jobs": {"yaml"},
    "workflows": {"langgraph", "langchain_core"},
    "web": {"flask", "requests", "werkzeug", "yaml"},
    "desktop": {"webview", "werkzeug"},
}

_LEGACY = """
ad_prompt ai_script ai_video calendar collections config effects elevenlabs
evals fact_check frame_editor gemini hosted_script importer langchain_adapter
langfuse_sink llm local_llm local_script paths photo_analysis preflight publish
redaction render render_jobs research runner script script_graph script_runs
settings social stock subtitles telemetry templates voice
""".split()


def _imported_modules(path: Path):
    package = ("reelfactory", *path.relative_to(PKG_ROOT).parts[:-1])
    tree = ast.parse(path.read_text(encoding="utf-8-sig"), filename=str(path))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from ((alias.name, node.lineno) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - node.level + 1] if node.level else ()
            prefix = ".".join((*base, node.module) if node.module else base)
            if prefix == "reelfactory":
                yield from ((f"{prefix}.{alias.name}", node.lineno) for alias in node.names)
            elif prefix:
                yield prefix, node.lineno


def test_canonical_imports_only_point_downward():
    violations = []
    for path in sorted(PKG_ROOT.rglob("*.py")):
        relative = path.relative_to(PKG_ROOT)
        if len(relative.parts) == 1 and path.stem in _LEGACY:
            continue
        layer = relative.parts[0] if len(relative.parts) > 1 else path.stem
        if layer not in _ALLOWED:
            violations.append(f"{relative} has no declared layer")
            continue
        for module, line in _imported_modules(path):
            top, _, remaining = module.partition(".")
            if top == "reelfactory":
                target = remaining.partition(".")[0]
                if not target or target == layer or target in _ALLOWED[layer]:
                    continue
            elif top in sys.stdlib_module_names or top in _EXTERNAL.get(layer, set()):
                continue
            violations.append(f"{relative}:{line} imports {module}")
    assert not violations, "\n".join(violations)


@pytest.mark.parametrize("name", _LEGACY)
def test_legacy_modules_are_silent_aliases(name):
    path = PKG_ROOT / f"{name}.py"
    contents = path.read_text(encoding="utf-8-sig")
    nodes = ast.parse(contents).body
    assert len(nodes) == 3
    target = nodes[1]
    assert isinstance(target, ast.ImportFrom) and target.level == 1
    assert target.module.split(".")[0] in _FEATURES
    (alias,) = target.names
    assert contents.splitlines() == [
        "import sys",
        f"from .{target.module} import {alias.name} as _module",
        "sys.modules[__name__] = _module",
    ]


def test_relocated_aliases_share_module_state():
    for legacy, canonical in (
        ("collections", "domain.product_sets"),
        ("evals", "observability.evals"),
        ("gemini", "providers.llm.gemini"),
        ("paths", "runtime.paths"),
        ("preflight", "runtime.preflight"),
        ("render", "pipeline.render"),
        ("storage", "storage.files"),
        ("templates", "domain.looks"),
    ):
        assert importlib.import_module(f"reelfactory.{legacy}") is importlib.import_module(f"reelfactory.{canonical}")


def test_desktop_packaging_asset_directories_stay_in_place(monkeypatch, tmp_path):
    from reelfactory.runtime.paths import bundle_root

    assert bundle_root() == PKG_ROOT.parent
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", str(tmp_path), raising=False)
    assert bundle_root() == tmp_path
    assert (PKG_ROOT / "web" / "templates").is_dir()
    assert (PKG_ROOT / "web" / "static").is_dir()


def test_importing_cli_does_not_load_web_or_desktop_frameworks():
    proc = subprocess.run(
        [sys.executable, "-c",
         "import sys, reelfactory.cli; "
         "bad = [m for m in ('werkzeug', 'flask', 'webview', 'langgraph', 'langchain_core') if m in sys.modules]; "
         "assert not bad, f'Unexpected modules on CLI import: {bad}'"],
        capture_output=True, text=True, check=False,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout


def test_typed_writer_and_render_options_preserve_defaults():
    opts = WriterOptions.from_args(None)
    assert opts.script == "template"
    assert opts.steer == ""
    render_opts = RenderOptions()
    assert render_opts.tts == "edge"
    assert render_opts.preset == "medium"
    assert render_opts.whatsapp_safe is False
