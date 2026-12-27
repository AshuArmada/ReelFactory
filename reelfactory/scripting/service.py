"""Provider-agnostic script drafting and variant generation."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
import dataclasses
from pathlib import Path
from uuid import uuid4
import zlib

from ..observability import telemetry
from ..providers.llm import inception as hosted_script
from ..providers.llm.base import LLMResult
from ..observability import evals
from . import ai_script, brief, inception_script, local_script, template_writer as copywriter
from ..domain import fact_check
from ..domain.models import Brand, Product
from ..domain.script_rules import Segment

LANGS = copywriter.LANGS
SCRIPT_CHOICES = ["template", "ai", "local", "inception"]
_session = ContextVar("reelfactory_script_session", default=None)


@contextmanager
def draft_session():
    token = _session.set(_session.get() or uuid4().hex)
    try:
        yield
    finally:
        _session.reset(token)


class ScriptDraft(list):
    """Ordered draft rows carrying the trace across editor and render boundaries."""
    def __init__(self, rows, trace_id):
        super().__init__(rows)
        self.trace_id = trace_id


@telemetry.traced("Write script")
def build_segments(prod: Product, brand: Brand, lang: str, args=None, variant: int = 0, *, root: Path | None = None):
    """Build ordered segments for one product and language using the chosen writer."""
    root = root if root is not None else getattr(args, "root", None)
    intent = getattr(args, "intent", None) or prod.resolve_intent(brand)
    source = getattr(args, "script", "template")
    with telemetry.workspace(root), telemetry.private_content(
        brand.address, brand.city, brand.phone, brand.whatsapp, prod.cta_detail, prod.cta_detail_hi,
    ), telemetry.trace("script.write", product_slug=prod.slug, language=lang, writer=source,
                       intent=intent, script_session_id=_session.get()) as span:
        segments = _build_segments(prod, brand, lang, args, variant, root=root)
        with telemetry.span("fact_check"):
            # Evaluation is advisory. It cannot stop a working writer.
            try:
                scores = evals.script_scores(prod, brand, segments, lang)
            except Exception:
                scores = {}
            for name, value in scores.items():
                if value is not None:
                    telemetry.score(name, value)
        telemetry.score("repairs_used", span.details.get("repairs_used", 0))
        return ScriptDraft(segments, span.trace_id)


def _build_segments(prod, brand, lang, args, variant, *, root):
    source = getattr(args, "script", "template")
    telemetry.event(
        "Script configuration",
        writer=source,
        language=lang,
        product=prod.slug,
        photos=len(prod.photos),
        products=len(prod.collection_members) or 1,
        explicit_override=bool(prod.script_override(lang)),
    )
    if source not in SCRIPT_CHOICES:
        raise ValueError("Choose an available script writer: template, Gemini, Local model, Inception.")
    intent = getattr(args, "intent", None)
    steer = (getattr(args, "steer", "") or "").strip()
    if intent:
        # Every writer reads the intent off the product, so overriding it here
        # keeps one code path for "what is this video for".
        prod = dataclasses.replace(prod, intent=intent)
    if source == "ai":
        return ai_script.build(
            prod, brand, lang,
            model=brand.gemini_script_model or ai_script.DEFAULT_MODEL,
            api_key=getattr(args, "gemini_key", None),
            backup_key=getattr(args, "gemini_backup_key", None),
            steer=steer, root=root,
        )
    if source == "local":
        return local_script.build(
            prod, brand, lang,
            model=getattr(args, "local_model", None)
            or brand.local_script_model or local_script.DEFAULT_MODEL,
            base_url=getattr(args, "local_url", None)
            or brand.local_base_url or None,
            api_key=getattr(args, "local_key", None),
            steer=steer, root=root,
        )
    if source in hosted_script.PROVIDERS:
        return inception_script.build(prod, brand, lang, source, steer=steer, root=root)
    # The template writer has no model to steer; it picks a fresh hook each
    # time, so asking again is still how you get a different opening line.
    return copywriter.build(prod, brand, lang, variant)


@draft_session()
def build_segment_variants(prod: Product, brand: Brand, lang: str, args=None, n: int = 3, *, root: Path | None = None):
    """Return up to ``n`` distinct script drafts for the same product and language."""
    if prod.script_override(lang):
        return [build_segments(prod, brand, lang, args, root=root)]

    source = getattr(args, "script", "template")
    drafts = []
    for i in range(n):
        if source == "template":
            seed = zlib.crc32(f"{prod.slug}-variant-{i}".encode("utf-8"))
            drafts.append(build_segments(dataclasses.replace(prod, seed=seed), brand, lang, args, root=root))
        else:
            drafts.append(build_segments(prod, brand, lang, args, root=root))

    seen, unique = set(), []
    for segs in drafts:
        key = tuple((s.role, s.vo, s.overlay) for s in segs)
        if key not in seen:
            seen.add(key)
            unique.append(segs)
    return unique


@dataclasses.dataclass(frozen=True)
class SceneRewrite:
    """One replacement scene, the completion behind it (``None`` for the
    offline writer) and the advisory claim check of the resulting script."""
    segment: Segment
    result: LLMResult | None
    fact_check: dict
    trace_id: str | None = None


@telemetry.traced("Rewrite line")
def rewrite_scene(prod: Product, brand: Brand, lang: str, segments: list[Segment], scene_index: int,
                  args=None, *, steer: str = "", root: Path | None = None) -> SceneRewrite:
    """Write a new version of ``segments[scene_index]`` and touch nothing else.

    ``segments`` is never modified, so a provider failure leaves the caller's
    script exactly as it was. Surrounding scenes go to the writer as locked
    context; the claim check covers the script as it would read afterwards.
    """
    if lang not in LANGS:
        raise ValueError("Choose a valid language: hi or en.")
    if type(scene_index) is not int or not 0 <= scene_index < len(segments):
        raise ValueError(f"Choose a scene between 1 and {len(segments)} to rewrite." if segments
                         else "Write a script before rewriting a line.")
    source = getattr(args, "script", "template")
    if source not in SCRIPT_CHOICES:
        raise ValueError("Choose an available script writer: template, Gemini, Local model, Inception.")
    root = root if root is not None else getattr(args, "root", None)
    steer = (steer or getattr(args, "steer", "") or "").strip()
    if intent := getattr(args, "intent", None):
        prod = dataclasses.replace(prod, intent=intent)
    with telemetry.workspace(root), telemetry.private_content(
        brand.address, brand.city, brand.phone, brand.whatsapp, prod.cta_detail, prod.cta_detail_hi,
    ), telemetry.trace("script.rewrite_line", product_slug=prod.slug, language=lang, writer=source,
                       intent=prod.resolve_intent(brand), scene_index=scene_index + 1,
                       script_session_id=_session.get()) as span:
        segment, result = _rewrite_scene(prod, brand, lang, segments, scene_index, args, source, steer, root)
        with telemetry.span("fact_check"):
            facts = fact_check.check_script(
                prod, brand, [*segments[:scene_index], segment, *segments[scene_index + 1:]], lang)
        telemetry.score("ungrounded_claims", facts["summary"]["ungrounded"])
        return SceneRewrite(segment, result, facts, span.trace_id)


def _rewrite_scene(prod, brand, lang, segments, index, args, source, steer, root):
    if source == "ai":
        return ai_script.rewrite_scene(
            prod, brand, lang, segments, index,
            model=brand.gemini_script_model or ai_script.DEFAULT_MODEL,
            api_key=getattr(args, "gemini_key", None), backup_key=getattr(args, "gemini_backup_key", None),
            steer=steer, root=root,
        )
    if source == "local":
        return local_script.rewrite_scene(
            prod, brand, lang, segments, index,
            model=getattr(args, "local_model", None) or brand.local_script_model or local_script.DEFAULT_MODEL,
            base_url=getattr(args, "local_url", None) or brand.local_base_url or None,
            api_key=getattr(args, "local_key", None), steer=steer, root=root,
        )
    if source in hosted_script.PROVIDERS:
        return inception_script.rewrite_scene(prod, brand, lang, segments, index, steer=steer, root=root)
    if steer:
        raise ValueError("The built-in writer cannot follow a note. Choose Gemini, Inception or Local model, "
                         "or clear the note. Your line is unchanged.")
    options = copywriter.alternates(prod, brand, lang, segments, index)
    # Start after the current wording, so pressing the button again moves on.
    start = next((i + 1 for i, option in enumerate(options) if option.vo == segments[index].vo), 0)
    for option in options[start:] + options[:start]:
        if not brief.scene_problems(option, prod, lang, segments, index):
            return option, None
    raise ValueError("The built-in writer has no other wording for this line. Choose Gemini, Inception or "
                     "Local model, or edit it yourself. Your line is unchanged.")
