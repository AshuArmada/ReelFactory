"""PyWebView desktop window runner for Reel Factory."""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import sys
import threading
from urllib.parse import urlsplit
import webbrowser

from werkzeug.serving import make_server

from .runtime import paths


_EXTERNAL_LINK_JS = """
(function () {
  if (window.__reelDesktopLinksBound) return;
  window.__reelDesktopLinksBound = true;
  document.addEventListener('click', function (ev) {
    var link = ev.target && ev.target.closest ? ev.target.closest('a[href]') : null;
    if (!link) return;
    var raw = link.getAttribute('href') || '';
    if (!raw || raw.charAt(0) === '#') return;
    var url;
    try { url = new URL(link.href, location.href); } catch (_) { return; }
    if (url.protocol === 'http:' || url.protocol === 'https:') {
      if (url.origin !== location.origin) {
        ev.preventDefault();
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_external) {
          window.pywebview.api.open_external(url.href);
        }
      } else if (link.target === '_blank') {
        ev.preventDefault();
        if (window.pywebview && window.pywebview.api && window.pywebview.api.open_window) {
          window.pywebview.api.open_window(url.href);
        }
      }
    }
  }, true);
})();
"""


class DesktopApi:
    """Small Python bridge exposed to the embedded WebView UI."""

    def __init__(self, allowed_origin: str = "") -> None:
        self._allowed_origin = allowed_origin

    def open_external(self, url: str) -> bool:
        """Open verified http/https external links in the OS default browser."""
        if not isinstance(url, str):
            return False
        parsed = urlsplit(url.strip())
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return False
        return bool(webbrowser.open(url.strip()))

    def open_window(self, url: str) -> bool:
        """Open same-origin secondary views in a companion desktop window."""
        if not isinstance(url, str):
            return False
        parsed = urlsplit(url.strip())
        origin = f"{parsed.scheme}://{parsed.netloc}"
        if not self._allowed_origin or origin != self._allowed_origin:
            return False
        import webview
        webview.create_window("Reel Factory", url.strip(), width=1080, height=780, min_size=(760, 560), text_select=True)
        return True


@dataclass
class EmbeddedServer:
    """Background Werkzeug server hosting the Flask workspace on loopback."""

    server: object
    thread: threading.Thread
    url: str

    def shutdown(self) -> None:
        try:
            self.server.shutdown()
        finally:
            self.server.server_close()
            self.thread.join(timeout=3)


def start_embedded_server(app, host: str = "127.0.0.1", port: int = 0) -> EmbeddedServer:
    """Bind ``app`` on ``host:port`` in a daemon thread and return its handle."""
    server = make_server(host, port, app, threaded=True)
    thread = threading.Thread(target=server.serve_forever, name="reelfactory-desktop-http", daemon=True)
    thread.start()
    return EmbeddedServer(
        server=server,
        thread=thread,
        url=f"http://{host}:{server.server_port}/",
    )


def has_active_renders(app) -> bool:
    """Return True if any render job is currently running or waiting in the queue."""
    queue = app.extensions.get("render_queue")
    if queue is None:
        return False
    try:
        return any(job.get("status") in {"running", "queued"} for job in queue.jobs())
    except Exception:
        return False


def _window_icon(static_dir: Path, platform: str) -> Path | None:
    # WinForms loads the icon via System.Drawing.Icon, which requires ICO.
    icon = static_dir / ("favicon.ico" if platform == "win32" else "favicon.svg")
    return icon if icon.is_file() else None


def launch(
    workspace: str | Path | None = None,
    brand_path: str | Path | None = None,
    products_root: str | Path | None = None,
    out_root: str | Path | None = None,
    debug: bool = False,
) -> int:
    """Start the local workspace server and open it inside a native PyWebView window."""
    try:
        import webview
    except ImportError as exc:
        raise ValueError(
            "Desktop mode needs pywebview. Run:  pip install pywebview   (or pip install -r requirements.txt)"
        ) from exc

    from .web.app import create_app

    ws, b_path, p_root, o_root = paths.resolve_workspace_paths(
        workspace=workspace, brand=brand_path, products=products_root, out=out_root,
    )
    paths.prepend_bundled_bin()
    paths.ensure_workspace(ws, b_path, p_root, o_root)
    paths.activate_workspace(ws)

    app = create_app(brand_path=b_path, products_root=p_root, out_root=o_root)
    app.config["DESKTOP_APP"] = True
    app.config["WORKSPACE_ROOT"] = ws

    embedded = start_embedded_server(app, host="127.0.0.1", port=0)
    webview.settings["ALLOW_DOWNLOADS"] = True

    api = DesktopApi(allowed_origin=embedded.url.rstrip("/"))
    window = webview.create_window(
        "Reel Factory",
        embedded.url,
        js_api=api,
        width=1360,
        height=880,
        min_size=(960, 680),
        text_select=True,
    )

    def on_loaded() -> None:
        try:
            window.evaluate_js(_EXTERNAL_LINK_JS)
        except Exception:
            pass

    def on_closing():
        if not has_active_renders(app):
            return True
        if hasattr(window, "create_confirmation_dialog"):
            return bool(window.create_confirmation_dialog(
                "Render in progress",
                "A reel render is still running or queued. Closing now stops the queue until next launch.\n\nClose Reel Factory anyway?",
            ))
        return True

    window.events.loaded += on_loaded
    window.events.closing += on_closing

    try:
        start_kwargs = {"debug": debug}
        static_dir = paths.bundle_root() / "reelfactory" / "web" / "static"
        icon = _window_icon(static_dir, sys.platform)
        if icon is not None:
            start_kwargs["icon"] = str(icon)
        try:
            webview.start(**start_kwargs)
        except TypeError:
            webview.start(debug=debug)
    finally:
        try:
            embedded.shutdown()
        finally:
            from .observability.langfuse_sink import flush
            flush()
    return 0
