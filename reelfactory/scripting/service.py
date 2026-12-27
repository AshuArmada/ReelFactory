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
from ..observability import evals
from . import ai_script, inception_script, local_script, template_writer as copywriter
from ..domain.models import Brand, Product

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
