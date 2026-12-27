"""Architecture boundary checks enforcing clean dependency direction and lazy CLI startup."""
from __future__ import annotations

import ast
from pathlib import Path
import subprocess
import sys

from reelfactory.pipeline.options import RenderOptions, WriterOptions


PKG_ROOT = Path(__file__).resolve().parents[1] / "reelfactory"


def _imported_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8-sig"), filename=str(py_file))
    found = set()
    rel_parts = py_file.relative_to(PKG_ROOT.parent).parts[:-1]
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                found.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            mod = node.module or ""
            if node.level:
                base = rel_parts[:len(rel_parts) - node.level + 1]
                prefix = ".".join(base)
                full = f"{prefix}.{mod}" if (prefix and mod) else (prefix or mod)
            else:
                full = mod
            found.add(full)
            for alias in node.names:
                if full:
                    found.add(f"{full}.{alias.name}")
    return found


def test_web_and_render_jobs_do_not_import_cli():
    checked = [PKG_ROOT / "render_jobs.py", *sorted((PKG_ROOT / "web").glob("*.py"))]
    for path in checked:
        imports = _imported_modules(path)
        assert not any(
            mod == "reelfactory.cli" or mod.startswith("reelfactory.cli.")
            for mod in imports
        ), f"{path.relative_to(PKG_ROOT.parent)} must not depend on reelfactory.cli (found: {imports})"


def test_scripting_package_does_not_import_pipeline_or_interfaces():
    for path in sorted((PKG_ROOT / "scripting").glob("*.py")):
        imports = _imported_modules(path)
        forbidden = [
            m for m in imports
            if any(m.startswith(p) for p in ("reelfactory.pipeline", "reelfactory.web", "reelfactory.cli", "reelfactory.desktop"))
        ]
        assert not forbidden, f"{path.name} imported disallowed upper layer(s): {forbidden}"


def test_observability_and_core_do_not_import_interfaces():
    modules = (
        "ad_prompt", "ai_video", "evals", "fact_check", "gemini", "growth",
        "hosted_script", "langfuse_sink", "llm", "local_llm", "photo_analysis", "redaction",
        "render_jobs", "settings", "telemetry", "script_graph", "script_runs", "langchain_adapter",
    )
    checked = [*(PKG_ROOT / f"{name}.py" for name in modules),
               *(PKG_ROOT / "pipeline").glob("*.py")]
    for path in checked:
        for module in _imported_modules(path):
            assert not module.startswith(("reelfactory.cli", "reelfactory.desktop", "reelfactory.web")), path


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
