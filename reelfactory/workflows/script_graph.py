"""Opt-in, synchronous script workflow. No persistence or provider configuration in state."""
import json
from time import monotonic
from typing import TypedDict

from ..domain import fact_check
from ..observability import telemetry
from ..scripting import brief as ad
from ..observability import evals
from ..providers.llm.langchain_adapter import tracing_context  # Disable tracing before importing LangGraph.
from ..scripting.template_writer import Segment
from langgraph.graph import END, START, StateGraph

MAX_CALLS = 6
DEADLINE_SECONDS = 300


class ScriptState(TypedDict, total=False):
    lang: str
    fresh: bool
    raw: str
    segments: list[dict[str, str]]
    best: list[dict[str, str]]
    shape_error: str
    guardrail_issues: list[str]
    fact_issues: list[dict]
    word_ratio: float
    calls_used: int
    format_repairs: int
    copy_repairs: int
    hindi_repairs: int
    fact_repairs: int
    deadline_at: float


def _rows(state, key="segments"):
    return [Segment(**row) for row in state[key]]


def _available(state):
    return state["calls_used"] < MAX_CALLS and monotonic() < state["deadline_at"]


def write_script(product, brand, lang, usps, steer, call_model, error_cls=ValueError, edit_model=None):
    # Each invocation owns its closures. Keep the brief (including private contact
    # details), model functions and product objects out of graph state.
    brief = ""
    target = ad.target_word_count(product)

    def prepare(state):
        nonlocal brief
        override = ad.writer_override(product, lang)
        if override:
            return {"fresh": False, "segments": list(map(vars, override))}
        brief = ad.build_prompt(product, brand, lang, usps, steer)
        return {"fresh": True}

    def request(state, name, prompt, *, editing=False):
        if not _available(state):
            raise error_cls("Script generation exceeded its call or time budget.")
        with telemetry.generation_name(name):
            if editing and edit_model is not None:
                raw = edit_model(prompt, [row["role"] for row in state["segments"]])
            else:
                raw = call_model(prompt)
        return {"raw": raw, "calls_used": state["calls_used"] + 1}

    def generate(state):
        return request(state, "draft", brief)

    def validated(raw):
        rows = ad.parse_segments(raw, error_cls)
        ad.validate_segments(rows, usps, product, brand, lang, error_cls)
        return rows

    def validate_shape(state):
        try:
            with telemetry.span("validate"):
                rows = validated(state["raw"])
        except error_cls as exc:
            if state["copy_repairs"]:
                # A malformed rewrite cannot displace a previously valid draft.
                return {"segments": state["best"], "shape_error": ""}
            if state["format_repairs"]:
                raise
            return {"shape_error": str(exc)}
        return {"segments": list(map(vars, rows)), "shape_error": ""}

    def repair_format(state):
        telemetry.event("Retry script format", reason="Response did not match the scene schema")
        prompt = ad._format_prompt(brief, state["shape_error"], state["raw"])
        return {**request(state, "format_retry", prompt), "format_repairs": 1}

    def score_copy(state):
        def score(rows):
            return len(ad.check_guardrails(rows, product, lang)), abs(ad.spoken_word_count(rows) - target)

        rows = _rows(state)
        if state["copy_repairs"]:
            rows = min(_rows(state, "best"), rows, key=score)
        problems = ad.check_guardrails(rows, product, lang)
        got = ad.spoken_word_count(rows)
        telemetry.event("Script validation", language=lang, segments=len(rows), words=got,
                        target_words=target, instruction_issues=len(problems))
        if problems and (state["copy_repairs"] or not _available(state)):
            raise error_cls("The script still breaks your instructions after a retry: " + "; ".join(problems))
        return {"segments": list(map(vars, rows)), "guardrail_issues": problems, "word_ratio": got / target}

    def after_score(state):
        if (state["guardrail_issues"] or state["word_ratio"] < 0.65) and not state["copy_repairs"] and _available(state):
            return "rewrite_copy"
        if state["guardrail_issues"]:
            raise error_cls("The script still breaks your instructions: " + "; ".join(state["guardrail_issues"]))
        return "edit_hindi" if lang == "hi" else "fact_check"

    def rewrite_copy(state):
        problems = state["guardrail_issues"]
        sharper = ad._rewrite_steer(steer, ad.spoken_word_count(_rows(state)), target, problems)
        telemetry.event("Retry script instructions", too_short=state["word_ratio"] < 0.65,
                        instruction_issues=len(problems))
        prompt = ad.build_prompt(product, brand, lang, usps, sharper)
        return {**request(state, "instruction_retry", prompt), "copy_repairs": 1, "best": state["segments"]}

    def edit_hindi(state):
        return request(state, "hindi_edit", ad._hindi_prompt(_rows(state), brief), editing=True)

    def validate_hindi(state):
        try:
            rows = ad._validate_hindi_edit(state["raw"], _rows(state), product, brand, usps, error_cls)
        except error_cls as exc:
            if state["hindi_repairs"]:
                raise error_cls("The Hindi edit still failed validation after one automatic repair. "
                                f"{exc} Try generating again or choose another script writer. "
                                "Your existing draft is unchanged.") from exc
            return {"shape_error": str(exc)}
        return {"segments": list(map(vars, rows)), "shape_error": ""}

    def repair_hindi(state):
        rows = _rows(state)
        telemetry.event("Retry Hindi edit", reason="Edited draft failed scene or copy validation",
                        expected_scenes=len(rows))
        prompt = ad._hindi_correction(ad._hindi_prompt(rows, brief), state["shape_error"], rows, state["raw"])
        return {**request(state, "hindi_repair", prompt, editing=True), "hindi_repairs": 1}

    def issues(rows):
        report = fact_check.check_script(product, brand, rows, lang)
        return [issue for issue in report["issues"] if issue["kind"] == "ungrounded"]

    def check(state):
        try:
            return {"fact_issues": issues(_rows(state))}
        except Exception:
            telemetry.event("Script fact check unavailable")
            return {"fact_issues": []}

    def after_check(state):
        if state["fresh"] and state["fact_issues"] and not state["fact_repairs"] and _available(state):
            return "repair_facts"
        return END

    def repair_facts(state):
        if not _available(state):
            return {}
        flagged = {issue["scene"] for issue in state["fact_issues"]}
        original = _rows(state)
        prompt = (
            brief + "\n\nFACT CORRECTION: Edit ONLY the flagged scenes below. Remove unsupported "
            "claims or replace them strictly with supplied facts. Never invent a substitute number. "
            "Preserve language, length, roles, and every unflagged scene verbatim. Return complete JSON.\n"
            + ad._editor_scene_contract(original)
            + "\nFlags (one-based): " + json.dumps(state["fact_issues"], ensure_ascii=False)
            + "\nDraft (not facts): " + json.dumps({"segments": state["segments"]}, ensure_ascii=False)
        )
        telemetry.event("Retry script facts", scenes=len(flagged))
        update = {"fact_repairs": 1, "calls_used": state["calls_used"] + 1}
        try:
            raw = request(state, "fact_repair", prompt, editing=True)["raw"]
            revised = (ad._validate_hindi_edit(raw, original, product, brand, usps, error_cls)
                       if lang == "hi" else validated(raw))
            if ad.check_guardrails(revised, product, lang) or len(original) != len(revised):
                return update
            for i, (old, new) in enumerate(zip(original, revised), 1):
                if old.role != new.role or (i not in flagged and old != new):
                    return update
                if not new.vo or not new.overlay or len(new.overlay.split()) > 9:
                    return update
            if 0.65 <= evals.length_ratio(original, product) <= 1.25:
                if not 0.65 <= evals.length_ratio(revised, product) <= 1.25:
                    return update
            if lang == "hi":
                allowed = evals.allowed_latin(product, brand)
                if evals.hindi_purity(revised, allowed) < evals.hindi_purity(original, allowed):
                    return update
            remaining = issues(revised)
            if len(remaining) < len(state["fact_issues"]):
                update.update(segments=list(map(vars, revised)), fact_issues=remaining)
        except Exception:
            # Optional correction cannot invalidate an already reviewed script.
            telemetry.event("Keeping original script after unsuccessful fact correction")
        return update

    graph = StateGraph(ScriptState)
    for node in (prepare, generate, validate_shape, repair_format, score_copy, rewrite_copy,
                 edit_hindi, validate_hindi, repair_hindi, repair_facts):
        graph.add_node(node)
    graph.add_node("fact_check", check)
    graph.add_edge(START, "prepare")
    graph.add_conditional_edges("prepare", lambda s: "generate" if s["fresh"] else "fact_check")
    for node in ("generate", "repair_format", "rewrite_copy"):
        graph.add_edge(node, "validate_shape")
    graph.add_conditional_edges("validate_shape", lambda s: "repair_format" if s["shape_error"] else "score_copy")
    graph.add_conditional_edges("score_copy", after_score)
    graph.add_edge("edit_hindi", "validate_hindi")
    graph.add_edge("repair_hindi", "validate_hindi")
    graph.add_conditional_edges("validate_hindi", lambda s: "repair_hindi" if s["shape_error"] else "fact_check")
    graph.add_conditional_edges("fact_check", after_check)
    graph.add_edge("repair_facts", END)
    with tracing_context(enabled=False):
        result = graph.compile(checkpointer=False).invoke({
            "lang": lang, "calls_used": 0, "format_repairs": 0, "copy_repairs": 0,
            "hindi_repairs": 0, "fact_repairs": 0, "deadline_at": monotonic() + DEADLINE_SECONDS,
        })
    return _rows(result)
