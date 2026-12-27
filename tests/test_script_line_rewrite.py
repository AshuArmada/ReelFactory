"""Rewriting one line: the chosen scene changes and nothing else does."""
from __future__ import annotations

import copy
import json
import re

from flask.testing import FlaskClient
import pytest

from conftest import field_values, form, make_product, read_yaml, selected_photos, textarea_values, write_yaml
from reelfactory.domain.models import Brand, Product
from reelfactory.domain.script_rules import Segment
from reelfactory.observability import telemetry
from reelfactory.pipeline.options import WriterOptions
from reelfactory.providers.llm import gemini, inception, local
from reelfactory.providers.llm.base import LLMResult, Usage
from reelfactory.scripting import service, template_writer

URL = "/products/test-rack/script/rewrite-line"
CLIENTS = {"ai": gemini.GeminiClient, "local": local.LocalLLMClient, "inception": inception.InceptionClient}
ERRORS = {"ai": gemini.GeminiError, "local": local.LocalLLMError, "inception": inception.HostedScriptError}


def answer(vo, overlay="Strong shelves", role="usp"):
    return json.dumps({"segments": [{"role": role, "vo": vo, "overlay": overlay}]}, ensure_ascii=False)


@pytest.fixture
def model(monkeypatch):
    """Replace every provider's transport with queued answers; records requests."""
    calls, answers = [], []
    monkeypatch.setenv("GEMINI_API_KEY", "test-only")

    def complete(self, request):
        calls.append(request)
        reply = answers.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return LLMResult(reply, "fake", "fake-model", Usage(11, 7), 5, "stop")

    for client in CLIENTS.values():
        monkeypatch.setattr(client, "complete", complete)
    return calls, answers


@pytest.fixture
def no_network(monkeypatch):
    import requests
    monkeypatch.setattr(requests.Session, "request", lambda *a, **k: pytest.fail("no network call expected"))


def load(project, slug="test-rack", **changes):
    path = project / "products" / slug / "product.yaml"
    if changes:
        write_yaml(path, {**read_yaml(path), **changes})
    return Product.load(path.parent), Brand.load(project / "brand.yaml")


def rewrite(project, lang="en", index=2, writer="ai", steer="", segments=None, **changes):
    prod, brand = load(project, **changes)
    segments = segments or template_writer.build(prod, brand, lang)
    before = copy.deepcopy(segments)
    try:
        return segments, service.rewrite_scene(
            prod, brand, lang, segments, index, WriterOptions(script=writer, root=project), steer=steer)
    finally:
        assert segments == before, "the caller's script must never be modified"


# ------------------------------------------------------------------- service


@pytest.mark.parametrize("writer", ["ai", "local", "inception"])
def test_ai_writers_return_one_english_scene(project, model, writer):
    calls, answers = model
    answers.append(answer("Each shelf takes 150 kilos.\n Load it up."))
    segments, done = rewrite(project, writer=writer)
    assert done.segment == Segment("usp", "Each shelf takes 150 kilos. Load it up.", "Strong shelves")
    assert done.result.usage == Usage(11, 7)
    assert done.fact_check["issues"] == []
    assert len(calls) == 1


@pytest.mark.parametrize("writer", ["ai", "local"])
def test_hindi_scene(project, model, writer):
    model[1].append(answer("हर शेल्फ़ 150 किलो तक संभालती है।", "150 किलो प्रति शेल्फ़"))
    _, done = rewrite(project, "hi", writer=writer)
    assert done.segment.vo == "हर शेल्फ़ 150 किलो तक संभालती है।"


def test_prompt_locks_neighbours_and_carries_facts_and_note(project, model):
    calls, answers = model
    answers.append(answer("Each shelf carries 150 kilos."))
    segments, _ = rewrite(project, steer="make it warmer", avoid=["cheapest"])
    prompt = calls[0].prompt
    for i, segment in enumerate(segments):
        state = "REWRITE THIS SCENE" if i == 2 else "LOCKED, before" if i < 2 else "LOCKED, after"
        assert f"Scene {i + 1} [{state}]: " + json.dumps(vars(segment), ensure_ascii=False) in prompt
    assert "Rewrite only scene 3 (role: usp)" in prompt
    assert "- price: Rs 4,499" in prompt and "- selling point: Does not rust" in prompt
    assert "Never invent a price, discount, warranty, number" in prompt
    assert "- cheapest" in prompt and "at most 9 words" in prompt
    assert prompt.index("REWRITE REQUEST") < prompt.index("make it warmer")
    assert calls[0].schema["properties"]["segments"]["items"]["properties"]["role"]["enum"] == ["usp"]
    prod, brand = load(project)
    from reelfactory.scripting.brief import build_scene_prompt
    assert build_scene_prompt(prod, brand, "en", segments, 2, "make it warmer") == prompt


@pytest.mark.parametrize("lang, bad, reason", [
    ("en", answer("A fresh line.", "one two three four five six seven eight nine ten"), "exceeds nine words"),
    ("en", answer("", "Caption"), "spoken line is empty"),
    ("en", answer("A fresh line.", ""), "caption is empty"),
    ("en", answer("The cheapest rack around."), 'must never use "cheapest"'),
    ("en", answer("A fresh line.", "Cheapest rack"), 'must never use "cheapest"'),
    ("hi", answer("Har shelf par 150 kilo.", "150 किलो"), "no Devanagari"),
    ("en", json.dumps({"segments": [{"role": "usp", "vo": "a", "overlay": "b"}] * 2}), "expected one scene, got 2"),
    ("en", "not json", "not valid JSON"),
])
def test_broken_answers_get_one_correction_then_fail(project, model, lang, bad, reason):
    calls, answers = model
    good = answer("हर शेल्फ़ मज़बूत है।", "मज़बूत शेल्फ़") if lang == "hi" else answer("A sturdier line.")
    answers += [bad, good]
    rewrite(project, lang, avoid=["cheapest"])
    assert reason in calls[1].prompt and "CORRECTION" in calls[1].prompt

    answers += [bad, bad]
    with pytest.raises(gemini.GeminiError, match="existing line is unchanged") as failed:
        rewrite(project, lang)
    assert reason in str(failed.value)
    assert len(calls) == 4


def test_only_line_with_a_required_phrase_must_keep_it(project, model):
    calls, answers = model
    segments = [Segment("hook", "Need space?", "Space"), Segment("usp", "Made in Kanpur, for you.", "Kanpur"),
                Segment("cta", "Call us.", "Call")]
    answers += [answer("Built for you."), answer("It is made in Kanpur.")]
    _, done = rewrite(project, index=1, segments=segments, must_say=["made in Kanpur"])
    assert 'must keep the phrase "made in Kanpur"' in calls[1].prompt
    assert done.segment.vo == "It is made in Kanpur."


def test_unsupported_number_is_reported_not_blocked(project, model):
    model[1].append(answer("Backed by a 7 year warranty."))
    _, done = rewrite(project)
    issue = done.fact_check["issues"][0]
    assert (issue["kind"], issue["scene"], issue["field"]) == ("ungrounded", 3, "vo")


def test_role_stays_locked(project, model):
    model[1].append(answer("A different sentence.", role="price"))
    assert rewrite(project)[1].segment.role == "usp"


@pytest.mark.parametrize("writer", ["ai", "local", "inception"])
def test_provider_failure_is_raised_without_a_retry(project, model, writer):
    calls, answers = model
    answers.append(ERRORS[writer]("offline"))
    with pytest.raises(ERRORS[writer], match="^offline$"):
        rewrite(project, writer=writer)
    assert len(calls) == 1


def test_inception_blocks_hindi_before_any_call(project, model):
    with pytest.raises(inception.HostedScriptError, match="Choose Gemini"):
        rewrite(project, "hi", writer="inception")
    assert model[0] == []


@pytest.mark.parametrize("index", [-1, 99, True, "1", None])
def test_invalid_scene_index(project, index):
    with pytest.raises(ValueError, match="Choose a scene between 1 and"):
        rewrite(project, index=index, writer="template")


def test_invalid_language_writer_and_empty_script(project):
    prod, brand = load(project)
    line = [Segment("usp", "a", "b")]
    with pytest.raises(ValueError, match="valid language"):
        service.rewrite_scene(prod, brand, "fr", line, 0)
    with pytest.raises(ValueError, match="available script writer"):
        service.rewrite_scene(prod, brand, "en", line, 0, WriterOptions(script="nope"))
    with pytest.raises(ValueError, match="Write a script"):
        service.rewrite_scene(prod, brand, "en", [], 0)


FULL = dict(offer="Free fitting", offer_hi="मुफ़्त फिटिंग", offer_ends="Sunday", offer_ends_hi="रविवार",
            old_price="Rs 5,000", warranty="2 years", warranty_hi="2 साल")


@pytest.mark.parametrize("lang", ["en", "hi"])
@pytest.mark.parametrize("action", ["auto", "visit", "dm", "comment", "book", "call", "whatsapp"])
def test_template_rewrites_every_scene_offline(project, no_network, lang, action):
    prod, brand = load(project, cta_action=action, **FULL)
    script = template_writer.build(prod, brand, lang)
    assert {s.role for s in script} == {"hook", "reveal", "usp", "proof", "offer", "price", "urgency", "cta"}
    for index, old in enumerate(script):
        done = service.rewrite_scene(prod, brand, lang, script, index)
        assert done.result is None
        assert done.segment.role == old.role and done.segment.vo != old.vo
        assert 1 <= len(done.segment.overlay.split()) <= 9
        assert done.fact_check["issues"] == []
        assert "{" not in done.segment.vo


def test_template_moves_on_each_time_and_keeps_the_selling_point(project, no_network):
    prod, brand = load(project)
    script = template_writer.build(prod, brand, "en")
    seen = []
    for _ in range(3):
        script[3] = service.rewrite_scene(prod, brand, "en", script, 3).segment
        seen.append(script[3].vo)
    assert len(set(seen)) == 3
    assert all("does not rust" in vo.lower() for vo in seen)


def test_template_is_clear_when_it_cannot_help(project, no_network):
    with pytest.raises(ValueError, match="cannot follow a note"):
        rewrite(project, writer="template", steer="shorter")
    with pytest.raises(ValueError, match="no other wording"):
        rewrite(project, writer="template", index=0, segments=[Segment("custom", "My own words", "Mine")])


def test_collection_scene_keeps_naming_its_product(project, photos, model):
    from reelfactory.domain import product_sets
    make_product(project, "test-bin", {"name_en": "Steel Bin", "name_hi": "स्टील बिन", "usp_en": ["Holds grain"],
                                       "usp_hi": ["अनाज रखिए"]}, photos)
    rack, brand = load(project)
    folder = project / "products" / "range"
    folder.mkdir()
    product_sets.create_draft([rack, load(project, "test-bin")[0]], "Range", folder)
    prod = Product.load(folder)
    for lang in ("en", "hi"):
        script = template_writer.build(prod, brand, lang)
        for index in range(len(script)):
            done = service.rewrite_scene(prod, brand, lang, script, index)
            assert done.segment.vo != script[index].vo
        assert "Steel Bin" in service.rewrite_scene(prod, brand, "en", template_writer.build(prod, brand, "en"), 2).segment.vo
    calls, answers = model
    answers += [answer("It holds grain."), answer("The Steel Bin holds grain.")]
    script = template_writer.build(prod, brand, "en")
    done = service.rewrite_scene(prod, brand, "en", script, 2, WriterOptions(script="ai"))
    assert "must name Steel Bin exactly" in calls[1].prompt
    assert done.segment.vo == "The Steel Bin holds grain."


def test_telemetry_records_the_rewrite_without_its_words(project, monkeypatch):
    monkeypatch.setattr(inception, "completion", lambda *a, **k: answer("Each shelf carries 150 kilos."))
    records = []
    with telemetry.observe(lambda phase, name, details: records.append((phase, name, details))):
        _, done = rewrite(project, writer="inception", steer="private note")
    trace = next(d for p, n, d in records if (p, n) == ("start", "script.rewrite_line"))
    assert (trace["writer"], trace["language"], trace["scene_index"]) == ("inception", "en", 3)
    assert trace["trace_id"] == done.trace_id
    assert any((p, n) == ("start", "line_rewrite") and d["kind"] == "generation" for p, n, d in records)
    assert sum(n == "LLM completion" for _, n, _ in records) == 1
    assert "private note" not in repr(records) and "150 kilos" not in repr(records)


# ------------------------------------------------------------------ JSON route


def script_rows(*vos):
    return [{"role": "usp", "vo": vo, "overlay": f"Caption {i}", "photo": f"{i % 3 + 1}.jpg"}
            for i, vo in enumerate(vos)]


def post_json(client, **changes):
    body = {"lang": "en", "scene_index": 1, "writer": "ai", "steer": "",
            "segments": script_rows("First line", "Second line", "", "Last line"), **changes}
    return client.post(URL, json=body)


def disk(project):
    return {p.name: p.read_bytes() for p in (project / "products/test-rack").iterdir() if p.is_file()}


def test_json_returns_only_the_new_line(client, project, model):
    calls, answers = model
    answers.append(answer("Backed by a 7 year warranty.", "Warranty"))
    before = disk(project)
    response = post_json(client, steer="mention the warranty")
    assert response.status_code == 200
    data = response.json
    assert data.pop("fact_check")["issues"][0]["scene"] == 2
    assert data == {"ok": True, "index": 1, "role": "usp", "voice": "Backed by a 7 year warranty.",
                    "on_screen": "Warranty"}
    assert "mention the warranty" in calls[0].prompt
    assert disk(project) == before


@pytest.mark.parametrize("changes, message", [
    ({"scene_index": 9}, "between 1 and 4"), ({"scene_index": -1}, "between 1 and 4"),
    ({"scene_index": "1"}, "between 1 and 4"), ({"scene_index": None}, "between 1 and 4"),
    ({"lang": "fr"}, "valid language"), ({"lang": ["en"]}, "valid language"),
    ({"writer": "nope"}, "available script writer"), ({"writer": ["ai"]}, "available script writer"),
    ({"segments": []}, "script scenes"), ({"segments": "x"}, "script scenes"),
    ({"segments": [1]}, "script scenes"), ({"segments": [{"vo": 3}]}, "as text"),
    ({"steer": "x" * 501}, "under 500"), ({"steer": {"a": 1}}, "as text"),
])
def test_json_rejects_bad_input_before_any_model_call(client, model, changes, message):
    response = post_json(client, **changes)
    assert response.status_code == 400
    assert response.json["ok"] is False and message in response.json["error"]
    assert model[0] == []


def test_json_provider_failure_and_malformed_body(client, model):
    model[1].append(gemini.GeminiError("Quota reached."))
    response = post_json(client)
    assert response.status_code == 400 and response.json == {"ok": False, "error": "Quota reached."}
    response = client.post(URL, data="{", content_type="application/json")
    assert response.status_code == 400 and response.json["ok"] is False


@pytest.mark.parametrize("slug", ["missing", "Test-Rack", "..", "test-rack."])
def test_unknown_or_unsafe_product(client, slug):
    url = f"/products/{slug}/script/rewrite-line"
    assert client.post(url, json={}).status_code == 404
    assert client.post(url, data={}).status_code == 404


def test_csrf_is_required(app, model):
    client = FlaskClient(app, app.response_class)
    client.get("/products/test-rack/build")
    assert client.post(URL, json={}).status_code == 403
    assert client.post(URL, data={"rewrite_scene": "en:0"}).status_code == 403
    assert model[0] == []


# ------------------------------------------------------- form post (no JavaScript)


def editor(*extra, prefix="", target="en:1", script="ai"):
    pairs = []
    for lang, vos in (("en", ["First line", "Second line", "", "Last <b>line</b>"]), ("hi", ["पहली पंक्ति"])):
        for i, vo in enumerate(vos):
            pairs += [(f"{prefix}seg_role_{lang}", ["hook", "usp", "custom", "cta"][i]), (f"{prefix}seg_vo_{lang}", vo),
                      (f"{prefix}seg_overlay_{lang}", f"Caption {i}"), (f"{prefix}seg_photo_{lang}", ["3.jpg", "1.jpg", "3.jpg", "2.jpg"][i]),
                      (f"rewrite_note_{prefix}{lang}", f"note {i}" if lang == "en" else "")]
    return form(("lang", "hi"), ("lang", "en"), ("script", script), ("rewrite_scene", target), ("steer", "whole script note"),
                ("aspect", "1:1"), ("tts", "silent"), ("preset", "slow"), ("voice_delivery", "Calm and slow"),
                ("whatsapp_safe", "on"), ("no_music", "on"), ("save_name", "draft name"),
                ("script_trace_id_en", "a" * 32), *pairs, *extra)


def state(html, prefix=""):
    return {lang: (textarea_values(html, f"{prefix}seg_vo_{lang}"), field_values(html, f"{prefix}seg_overlay_{lang}"),
                   re.findall(r'<option value="(\w+)" selected>\1</option>', html)) for lang in ("en", "hi")}


def test_form_post_replaces_one_row_and_keeps_everything_else(client, project, model):
    calls, answers = model
    answers.append(answer("Each shelf carries 150 kilos."))
    before = disk(project)
    response = client.post(URL, data=editor())
    html = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "note 1" in calls[0].prompt and "whole script note" not in calls[0].prompt
    now = state(html)
    assert now["en"][0] == ["First line", "Each shelf carries 150 kilos.", "", "Last &lt;b&gt;line&lt;/b&gt;"]
    assert now["en"][1] == ["Caption 0", "Strong shelves", "Caption 2", "Caption 3"]
    assert now["hi"][:2] == (["पहली पंक्ति"], ["Caption 0"])
    assert selected_photos(html) == ["3.jpg", "3.jpg", "1.jpg", "3.jpg", "2.jpg"]
    # The note was used up; the other rows' notes are still there.
    assert field_values(html, "rewrite_note_en") == ["note 0", "", "note 2", "note 3"]
    assert "Line rewritten." in html and 'data-start-step="1"' in html
    for kept in ('name="aspect" value="1:1" checked', "Calm and slow", "whole script note", 'value="draft name"', "a" * 32):
        assert kept in re.sub(r"\s+", " ", html), kept
    for name, value in (("lang", "hi"), ("lang", "en"), ("script", "ai"), ("whatsapp_safe", "on"), ("no_music", "on")):
        assert re.search(rf'<input[^>]*name="{name}"[^>]*(value="{value}")?[^>]*checked', html), name
    assert disk(project) == before


def test_form_post_failure_keeps_the_line_and_its_note(client, model):
    model[1].append(gemini.GeminiError("Quota reached."))
    response = client.post(URL, data=editor())
    html = response.get_data(as_text=True)
    assert response.status_code == 400
    assert re.search(r'class="line-status"[^>]*data-state="error"[^>]*>Quota reached\.<', html)
    assert state(html)["en"][0][1] == "Second line"
    assert field_values(html, "rewrite_note_en")[1] == "note 1"
    assert selected_photos(html) == ["3.jpg", "3.jpg", "1.jpg", "3.jpg", "2.jpg"]


@pytest.mark.parametrize("target", ["en:9", "fr:0", "en", "", "en:-1", "ver1_en:0"])
def test_form_post_with_a_bad_target_keeps_the_draft(client, model, target):
    response = client.post(URL, data=editor(target=target))
    html = response.get_data(as_text=True)
    assert response.status_code == 400
    assert "line to rewrite" in html
    assert state(html)["en"][0][:2] == ["First line", "Second line"]
    assert model[0] == []


def test_form_post_rewrites_inside_a_picked_version(client, model):
    model[1].append(answer("Each shelf carries 150 kilos."))
    data = editor(("build_versions", "en:0"), ("build_versions", "hi:0"), prefix="ver0_", target="ver0_en:1")
    html = client.post(URL, data=data).get_data(as_text=True)
    assert state(html, "ver0_")["en"][0][:2] == ["First line", "Each shelf carries 150 kilos."]
    assert sorted(field_values(html, "build_versions")) == ["en:0", "hi:0"]


def test_every_row_offers_the_control(client):
    html = client.post("/products/test-rack/script", data={"lang": "en", "script": "template"}).get_data(as_text=True)
    live = re.sub(r"<template.*?</template>", "", html, flags=re.S)
    count = len(textarea_values(html, "seg_vo_en"))
    assert re.findall(r'name="rewrite_scene" value="(en:\d+)"', live) == [f"en:{i}" for i in range(count)]
    assert live.count(f'formaction="{URL}#scene-en-') == count
    assert f'data-rewrite-line-url="{URL}"' in html
    # The inert "Add a line" row has no index yet, so it must not submit one.
    assert html.count('name="rewrite_scene"') == count
