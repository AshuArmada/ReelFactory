"""Creative attribution: render-time tags travel from a video's
`.claims.json` sidecar onto its Growth post, feed a descriptive insight, and
show as a quiet chip. No network; Postiz is a fake throughout."""
from __future__ import annotations

import json
from unittest.mock import Mock

import pytest
import requests

from reelfactory import growth
from reelfactory.web import growth as web

from test_growth import ACCOUNTS, FakePostiz, draft_values, make_draft, workspace  # noqa: F401

CREATIVE = {"template": "bold", "writer": "ai", "lang": "en", "aspect": "9:16",
            "variant_tag": "_v2", "whatsapp_safe": True}


def sidecar(out, creative=CREATIVE, raw=None):
    path = out / "rack" / "rack_en_9x16.claims.json"
    path.write_text(raw if raw is not None else json.dumps(
        {"schema": 1, "runs": [{"lang": "en", "creative": creative, "claims": []}]}), encoding="utf-8")
    return path


def test_draft_picks_up_creative_tags_from_sidecar(workspace):
    _db, out = workspace
    sidecar(out)
    post = make_draft(workspace)
    assert post["creative"] == {"template": "bold", "writer": "ai", "variant_tag": "_v2", "lang": "en"}


@pytest.mark.parametrize("raw", [None, "{not json", json.dumps([1, 2]),
                                 json.dumps({"runs": [{"creative": "bold"}]}),
                                 json.dumps({"runs": [{"creative": {"template": "<script>", "writer": 5}}]})])
def test_missing_or_corrupt_sidecar_means_no_tags(workspace, raw):
    _db, out = workspace
    if raw is not None:
        sidecar(out, raw=raw)
    post = make_draft(workspace)
    assert post["creative"] == {}


def test_unknown_keys_never_reach_the_post(workspace):
    _db, out = workspace
    sidecar(out, creative=dict(CREATIVE, api_key="secret-key", endpoint="https://x"))
    assert "secret-key" not in json.dumps(make_draft(workspace))


def test_creative_label():
    assert growth.creative_label({"template": "bold", "writer": "ai", "variant_tag": "_v2"}) == "bold · gemini · _v2"
    assert growth.creative_label({"template": "classic", "writer": "template", "variant_tag": ""}) == "classic · template"
    assert growth.creative_label({}) == "" and growth.creative_label(None) == ""


def published(post, id, views, **creative):
    return dict(post, id=id, title=f"Reel {id}", status="published",
                metrics=[{"label": "Views", "value": views}], creative=creative)


def test_insights_name_the_leading_creative_choice_descriptively(workspace):
    base = make_draft(workspace)
    posts = [published(base, "a", 300, template="bold", writer="ai"),
             published(base, "b", 100, template="classic", writer="ai"),
             published(base, "c", 150, template="bold", writer="template")]
    insight = growth.insights(posts)[0]
    assert insight["title"] == "Reel a"
    leads = {lead["key"]: lead for lead in insight["creative_leads"]}
    assert leads["template"]["value"] == "bold" and leads["template"]["average"] == 225
    assert leads["template"]["others"][0]["value"] == "classic"
    assert leads["writer"]["label"] == "gemini"
    assert "variant_tag" not in leads                       # no tags to compare
    assert 'look "bold"' in insight["brief"] and "not a measure of cause" in insight["brief"]
    assert "predict" not in insight["brief"].lower() and "optimal" not in insight["brief"].lower()


def test_insights_without_comparable_tags_keep_the_old_brief(workspace):
    base = make_draft(workspace)
    posts = [published(base, "a", 300, template="bold"), published(base, "b", 100)]
    insight = growth.insights(posts)[0]
    assert insight["creative_leads"] == []
    assert "Among tagged reels" not in insight["brief"]
    tied = [published(base, "a", 100, template="bold"), published(base, "b", 100, template="classic")]
    assert growth.insights(tied)[0]["creative_leads"] == []


@pytest.fixture
def growth_client(client, project, monkeypatch):
    client.application.config["API_ENV_PATH"] = project / ".env"
    monkeypatch.setattr(web, "Postiz", lambda *_: FakePostiz())
    monkeypatch.setattr(requests, "request", Mock(side_effect=AssertionError("Unexpected network request")))
    return client


def test_growth_page_shows_creative_chip(growth_client, project):
    db = growth.Store(project)
    db.add("post", {"status": "draft", "account_id": "ig-1", "account_name": "Our shop",
                    "platform": "instagram", "title": "Tagged reel", "caption": "c",
                    "video": "test-rack/x.mp4", "scheduled_at": "2030-01-01T00:00:00+00:00",
                    "metrics": [], "creative": {"template": "bold", "writer": "ai", "variant_tag": "_v2"}})
    db.add("post", {"status": "draft", "account_id": "ig-1", "account_name": "Our shop",
                    "platform": "instagram", "title": "Untagged reel", "caption": "c",
                    "video": "test-rack/y.mp4", "scheduled_at": "2030-01-01T00:00:00+00:00", "metrics": []})
    html = growth_client.get("/growth").get_data(as_text=True)
    assert html.count("data-creative") == 1
    assert "bold · gemini · _v2" in html
