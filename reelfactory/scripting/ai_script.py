"""Turns product facts into a spoken ad script using the Gemini API.

An alternative to script.py's offline templates. Same output shape (a list of
Segment) so it drops into the existing voice/subtitle/render pipeline
unchanged. Prompt-building and response validation are shared with
local_script.py via ad_prompt.py.
"""
from __future__ import annotations

from pathlib import Path

from . import brief as ad_prompt
from ..providers.llm import gemini
from ..providers.llm.base import LLMRequest
from ..domain.models import Brand, Product
from .template_writer import Segment

DEFAULT_MODEL = "gemini-2.5-flash"


def build(
    product: Product,
    brand: Brand,
    lang: str,
    model: str = DEFAULT_MODEL,
    api_key: str | None = None,
    backup_key: str | None = None,
    steer: str = "",
    root: Path | None = None,
) -> list[Segment]:
    """Return the ordered segments for one language, written by Gemini."""
    override = ad_prompt.writer_override(product, lang)
    if override:
        return override
    usps = ad_prompt.selling_points(product, lang)
    client = gemini.GeminiClient(model, api_key, backup_key, root)
    schema = ad_prompt.response_schema(product, brand, lang, usps)

    def call_model(prompt_text: str) -> str:
        return client.complete(LLMRequest(prompt_text, schema)).text

    return ad_prompt.write_with_length_retry(
        product, brand, lang, usps, steer, call_model, error_cls=gemini.GeminiError,
    )


def rewrite_scene(product, brand, lang, segments, index, model=DEFAULT_MODEL, api_key=None,
                  backup_key=None, steer="", root: Path | None = None):
    """Return one replacement scene and its completion, written by Gemini."""
    client = gemini.GeminiClient(model, api_key, backup_key, root)
    schema = ad_prompt.segments_schema([segments[index].role])
    return ad_prompt.rewrite_scene_with_retry(
        product, brand, lang, segments, index, steer,
        lambda prompt: client.complete(LLMRequest(prompt, schema)), error_cls=gemini.GeminiError,
    )
