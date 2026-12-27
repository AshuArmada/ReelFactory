"""Inception ad-script builder wrapping the Inception transport and shared brief."""
from __future__ import annotations

from pathlib import Path

from ..providers.llm.base import LLMRequest
from ..providers.llm.inception import HostedScriptError, InceptionClient, PROVIDERS
from . import brief as ad_prompt


def _require_english(lang):
    if lang == "hi":
        raise HostedScriptError(
            "Inception Hindi writing did not pass our language-quality checks. "
            "Choose Gemini or a Hindi-capable Local model for this script. "
            "Inception is available for English scripts. Your existing draft is unchanged."
        )


def build(product, brand, lang, provider, steer="", root: Path | None = None):
    override = ad_prompt.writer_override(product, lang)
    if override:
        return override
    if provider not in PROVIDERS:
        raise KeyError(provider)
    _require_english(lang)
    usps = ad_prompt.selling_points(product, lang)
    client = InceptionClient(root)
    return ad_prompt.write_with_length_retry(
        product, brand, lang, usps, steer,
        lambda prompt: client.complete(LLMRequest(prompt, temperature=0.75)).text, error_cls=HostedScriptError,
    )


def rewrite_scene(product, brand, lang, segments, index, steer="", root: Path | None = None):
    """Return one replacement English scene and its completion, written by Inception."""
    _require_english(lang)
    client = InceptionClient(root)
    return ad_prompt.rewrite_scene_with_retry(
        product, brand, lang, segments, index, steer,
        lambda prompt: client.complete(LLMRequest(prompt, temperature=0.75)), error_cls=HostedScriptError,
    )
