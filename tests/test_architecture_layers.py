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


def _assert_no_forbidden(package_dir: Path, forbidden_prefixes: tuple[str, ...], *, allow: set[str] = frozenset()):
    for path in sorted(package_dir.rglob("*.py")):
        rel = path.relative_to(PKG_ROOT).as_posix()
        imports = _imported_modules(path)
        bad = sorted(
            mod for mod in imports
            if mod.startswith(forbidden_prefixes) and mod not in allow
        )
        assert not bad, f"{rel} imported forbidden upper-layer module(s): {bad}"


def test_web_and_jobs_do_not_import_cli():
    checked = [*(PKG_ROOT / "jobs").glob("*.py"), *(PKG_ROOT / "web").glob("*.py")]
    for path in checked:
        imports = _imported_modules(path)
        assert not any(
            mod == "reelfactory.cli" or mod.startswith("reelfactory.cli.")
            for mod in imports
        ), f"{path.relative_to(PKG_ROOT.parent)} must not depend on reelfactory.cli (found: {imports})"


def test_domain_and_observability_have_zero_upward_dependencies():
    upper = (
        "reelfactory.providers", "reelfactory.scripting", "reelfactory.pipeline",
        "reelfactory.workflows", "reelfactory.jobs", "reelfactory.growth",
        "reelfactory.web", "reelfactory.cli", "reelfactory.desktop",
    )
    _assert_no_forbidden(PKG_ROOT / "domain", upper)
    _assert_no_forbidden(PKG_ROOT / "observability", upper)
    # runtime.paths.activate_workspace intentionally points workspace globals at provider/domain modules.
    _assert_no_forbidden(
        PKG_ROOT / "runtime", upper,
        allow={
            "reelfactory.providers", "reelfactory.providers.llm", "reelfactory.providers.llm.gemini",
            "reelfactory.providers.llm.local", "reelfactory.providers.stock", "reelfactory.providers.stock.stock",
            "reelfactory.domain", "reelfactory.domain.templates",
        },
    )


def test_storage_does_not_import_providers_scripting_pipeline_or_interfaces():
    forbidden = (
        "reelfactory.providers", "reelfactory.scripting", "reelfactory.pipeline",
        "reelfactory.workflows", "reelfactory.jobs", "reelfactory.growth",
        "reelfactory.web", "reelfactory.cli", "reelfactory.desktop",
    )
    _assert_no_forbidden(PKG_ROOT / "storage", forbidden)


def test_providers_do_not_import_pipeline_scripting_or_interfaces():
    forbidden = (
        "reelfactory.scripting", "reelfactory.pipeline", "reelfactory.workflows",
        "reelfactory.jobs", "reelfactory.growth", "reelfactory.web",
        "reelfactory.cli", "reelfactory.desktop",
    )
    _assert_no_forbidden(PKG_ROOT / "providers", forbidden)


def test_scripting_package_does_not_import_pipeline_or_interfaces():
    forbidden = (
        "reelfactory.pipeline", "reelfactory.web", "reelfactory.cli", "reelfactory.desktop",
        "reelfactory.growth",
    )
    # ad_prompt optionally invokes script_graph behind REELFACTORY_SCRIPT_GRAPH=1;
    # collections/product_sets lives in jobs cleanly. Keep other upward layers forbidden.
    _assert_no_forbidden(
        PKG_ROOT / "scripting", forbidden,
        allow={"reelfactory.jobs.product_sets", "reelfactory.jobs.product_sets.prompt_block",
               "reelfactory.jobs.product_sets.member_product"},
    )


def test_pipeline_workflows_jobs_and_growth_do_not_import_interfaces():
    interfaces = ("reelfactory.cli", "reelfactory.desktop", "reelfactory.web")
    for sub in ("pipeline", "workflows", "jobs", "growth"):
        _assert_no_forbidden(PKG_ROOT / sub, interfaces)


def test_desktop_packaging_asset_directories_stay_in_place():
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
