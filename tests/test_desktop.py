"""Unit tests for desktop path isolation, embedded server, and PyWebView wrapper."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from types import SimpleNamespace
import urllib.request
from unittest.mock import MagicMock

import pytest

from conftest import form
from reelfactory import cli, desktop, gemini, local_llm, paths, stock, templates
from reelfactory.web import app as web_app
from reelfactory.web.app import create_app


def test_resolve_workspace_paths_prefers_explicit_then_env_then_frozen(monkeypatch, tmp_path):
    ws, brand, prods, out = paths.resolve_workspace_paths(workspace=tmp_path / "custom")
    assert ws == (tmp_path / "custom").resolve()
    assert brand == ws / "brand.yaml"
    assert prods == ws / "products"
    assert out == ws / "out"

    monkeypatch.setenv("REELFACTORY_WORKSPACE", str(tmp_path / "env_ws"))
    assert paths.default_workspace() == (tmp_path / "env_ws").resolve()

    monkeypatch.delenv("REELFACTORY_WORKSPACE", raising=False)
    monkeypatch.setattr(paths.sys, "frozen", True, raising=False)
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "localapp"))
    assert paths.default_workspace() == (tmp_path / "localapp" / "ReelFactory").resolve()


def test_ensure_and_activate_workspace_preserves_existing_brand(monkeypatch, tmp_path):
    ws = tmp_path / "desktop_ws"
    ws, brand, prods, out = paths.resolve_workspace_paths(workspace=ws)
    paths.ensure_workspace(ws, brand, prods, out)
    assert prods.is_dir()
    assert out.is_dir()
    assert (ws / "logs").is_dir()
    assert brand.is_file()
    assert (ws / "templates").is_dir()

    brand.write_text("name: My Desktop Brand\n", encoding="utf-8")
    paths.ensure_workspace(ws, brand, prods, out)
    assert "My Desktop Brand" in brand.read_text(encoding="utf-8")

    old_roots = (gemini.ROOT, local_llm.ROOT, stock.ROOT, templates.ROOT, templates.TEMPLATE_DIR)
    try:
        paths.activate_workspace(ws)
        assert gemini.ROOT == ws.resolve()
        assert local_llm.ROOT == ws.resolve()
        assert stock.ROOT == ws.resolve()
        assert templates.ROOT == ws.resolve()
        assert templates.TEMPLATE_DIR == (ws / "templates").resolve()
    finally:
        gemini.ROOT, local_llm.ROOT, stock.ROOT, templates.ROOT, templates.TEMPLATE_DIR = old_roots


def test_prepend_bundled_bin_is_idempotent(monkeypatch, tmp_path):
    fake_bundle = tmp_path / "bundle"
    (fake_bundle / "bin").mkdir(parents=True)
    monkeypatch.setattr(paths, "bundle_root", lambda: fake_bundle)
    monkeypatch.setenv("PATH", "C:\\Existing")
    paths.prepend_bundled_bin()
    paths.prepend_bundled_bin()
    parts = os.environ["PATH"].split(os.pathsep)
    assert parts.count(str(fake_bundle / "bin")) == 1
    assert parts[0] == str(fake_bundle / "bin")


def test_embedded_server_serves_app_and_static_assets(tmp_path):
    ws, brand, prods, out = paths.resolve_workspace_paths(workspace=tmp_path / "ws")
    paths.ensure_workspace(ws, brand, prods, out)
    app = create_app(brand, prods, out)
    app.config["DESKTOP_APP"] = True
    assert Path(app.config["API_ENV_PATH"]) == brand.parent / ".env"

    embedded = desktop.start_embedded_server(app)
    try:
        with urllib.request.urlopen(embedded.url, timeout=3) as resp:
            assert resp.status == 200
            html = resp.read().decode("utf-8")
            assert "Reel Factory" in html
        with urllib.request.urlopen(embedded.url + "static/guard.js", timeout=3) as resp:
            assert resp.status == 200
            assert "ReelGuard" in resp.read().decode("utf-8")
    finally:
        embedded.shutdown()


def test_desktop_api_validates_external_and_same_origin_urls(monkeypatch):
    opened = []
    monkeypatch.setattr(desktop.webbrowser, "open", lambda u: (opened.append(u), True)[1])

    api = desktop.DesktopApi(allowed_origin="http://127.0.0.1:51234")
    assert api.open_external("https://pexels.com/photos") is True
    assert opened == ["https://pexels.com/photos"]
    assert api.open_external("javascript:alert(1)") is False
    assert api.open_external("file:///C:/Windows/win.ini") is False

    # Same-origin only for companion popup windows.
    assert api.open_window("https://evil.example/brand") is False


def test_has_active_renders_checks_running_and_queued(client, monkeypatch):
    queue = client.application.extensions["render_queue"]
    monkeypatch.setattr(queue, "start", lambda: None)
    assert desktop.has_active_renders(client.application) is False

    client.post("/products/test-rack/queue", data=form(
        ("lang", "en"), ("tts", "silent"),
        ("seg_vo_en", "Desktop queue guard"), ("seg_photo_en", "1.jpg"),
    ))
    assert desktop.has_active_renders(client.application) is True


def test_cli_desktop_subcommand_forwards_workspace_flags(monkeypatch, tmp_path):
    captured = {}

    def fake_launch(**kwargs):
        captured.update(kwargs)
        return 0

    monkeypatch.setattr(desktop, "launch", fake_launch)
    rc = cli.main(["desktop", "--workspace", str(tmp_path), "--debug"])
    assert rc == 0
    assert captured["workspace"] == str(tmp_path)
    assert captured["debug"] is True


@pytest.mark.parametrize("has_ico", [True, False], ids=["ico", "svg-only"])
def test_windows_launch_uses_ico_or_omits_icon(monkeypatch, tmp_path, has_ico):
    bundle = tmp_path / "bundle"
    static_dir = bundle / "reelfactory" / "web" / "static"
    static_dir.mkdir(parents=True)
    source_assets = paths.bundle_root() / "reelfactory" / "web" / "static"
    shutil.copyfile(source_assets / "favicon.svg", static_dir / "favicon.svg")
    ico = static_dir / "favicon.ico"
    if has_ico:
        shutil.copyfile(source_assets / ico.name, ico)

    webview = MagicMock()
    embedded = MagicMock(url="http://127.0.0.1:51234/")
    monkeypatch.setitem(sys.modules, "webview", webview)
    monkeypatch.setattr(desktop, "sys", SimpleNamespace(platform="win32"))
    monkeypatch.setattr(paths, "bundle_root", lambda: bundle)
    monkeypatch.setattr(paths, "activate_workspace", lambda workspace: None)
    monkeypatch.setattr(web_app, "create_app", lambda **kwargs: SimpleNamespace(config={}))
    monkeypatch.setattr(desktop, "start_embedded_server", lambda *args, **kwargs: embedded)
    monkeypatch.setattr("reelfactory.observability.langfuse_sink.flush", lambda: None)

    assert desktop.launch(workspace=tmp_path / "workspace", debug=True) == 0
    if has_ico:
        webview.start.assert_called_once_with(debug=True, icon=str(ico))
    else:
        webview.start.assert_called_once_with(debug=True)
    embedded.shutdown.assert_called_once_with()


def test_windows_packaging_arguments(tmp_path):
    powershell = shutil.which("powershell.exe")
    if powershell is None:
        pytest.skip("Requires Windows PowerShell")

    root = tmp_path / "test bundle"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "build_desktop_exe.ps1"
    shutil.copyfile(Path(__file__).resolve().parents[1] / "scripts" / script.name, script)
    driver = tmp_path / "check-build.ps1"
    driver.write_text(
        r"""
$ErrorActionPreference = 'Stop'
$env:PATH = ''
$BuildScript = Join-Path $PSScriptRoot 'test bundle\scripts\build_desktop_exe.ps1'
$ParseErrors = $null
[System.Management.Automation.Language.Parser]::ParseFile($BuildScript, [ref]$null, [ref]$ParseErrors) | Out-Null
if ($ParseErrors) { throw ($ParseErrors | Out-String) }

$PythonCalls = [System.Collections.Generic.List[object]]::new()
function python {
    $PythonCalls.Add($args)
    $global:LASTEXITCODE = 0
    if ($args[0] -eq '-c') { $global:LASTEXITCODE = 1 }
}

& $BuildScript
ConvertTo-Json -InputObject $PythonCalls -Depth 4 |
    Set-Content (Join-Path $PSScriptRoot 'python-calls.json') -Encoding UTF8
""",
        encoding="utf-8",
    )

    result = subprocess.run(
        [powershell, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    probe, install, build = json.loads((tmp_path / "python-calls.json").read_text(encoding="utf-8-sig"))
    assert probe[0] == "-c"
    assert "find_spec('PyInstaller')" in probe[1]
    assert install == ["-m", "pip", "install", "pyinstaller"]
    assert build[:2] == ["-m", "PyInstaller"]
    assert build[build.index("--specpath") + 1] == "build"

    data = [build[i + 1] for i, flag in enumerate(build) if flag == "--add-data"]
    assert data == [
        f"{root / 'reelfactory' / 'web' / 'templates'};reelfactory\\web\\templates",
        f"{root / 'reelfactory' / 'web' / 'static'};reelfactory\\web\\static",
        f"{root / 'templates'};templates",
        f"{root / 'brand.example.yaml'};.",
    ]
    exclusions = {build[i + 1] for i, flag in enumerate(build) if flag == "--exclude-module"}
    assert {"langchain", "langchain_core", "langgraph", "langsmith", "langfuse", "opentelemetry"} <= exclusions
