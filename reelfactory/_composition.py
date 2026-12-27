"""Applications wired by the package composition root."""

from functools import cache
from types import SimpleNamespace


def activate_workspace(workspace):
    from .domain import looks
    from .providers.llm import gemini, local
    from .providers.stock import stock
    from .runtime.paths import bundle_root

    gemini.ROOT = workspace
    local.ROOT = workspace
    stock.ROOT = workspace
    looks.ROOT = workspace
    templates = workspace / "templates"
    looks.TEMPLATE_DIR = templates if templates.is_dir() else bundle_root() / "templates"


def script_writer():
    from .workflows import load_script_writer

    return load_script_writer()


@cache
def preflight_dependencies():
    from .pipeline import subtitles
    from .providers.llm import gemini, inception
    from .providers.stock import stock
    from .providers.tts import elevenlabs

    return SimpleNamespace(
        subtitles=subtitles, gemini=gemini, inception=inception,
        elevenlabs=elevenlabs, stock=stock,
    )


def inception_writer(*args, **kwargs):
    from .scripting.inception_script import build

    return build(*args, **kwargs)


def configure():
    from . import _bindings
    from .domain import looks
    from .runtime.paths import bundle_root, default_workspace
    from .runtime.settings import langfuse_config

    _bindings.activate_workspace = activate_workspace
    _bindings.script_writer = script_writer
    _bindings.preflight_dependencies = preflight_dependencies
    _bindings.langfuse_config = langfuse_config
    _bindings.inception_writer = inception_writer
    looks.ROOT = default_workspace()
    workspace_templates = looks.ROOT / "templates"
    looks.TEMPLATE_DIR = workspace_templates if workspace_templates.is_dir() else bundle_root() / "templates"
