"""Review, submit, and reconcile local publishing drafts."""
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .. import growth
from ..domain.fact_check import clean_trace_id
from ..observability import telemetry
from ..providers.social.social import SocialError, metric_snapshot, safe_url
from ..runtime import settings


def schedule_time(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        raise ValueError("Enter a valid date and time with a UTC offset.") from None
    if date.tzinfo is None:
        raise ValueError("Scheduled times must include a UTC offset.")
    date = date.astimezone(timezone.utc)
    if date <= datetime.now(timezone.utc) + timedelta(minutes=2):
        raise ValueError("Schedule at least two minutes in the future.")
    return date.isoformat(timespec="seconds")


def create_draft(store, out_root, values, accounts):
    account = next((x for x in accounts if x["id"] == values.get("account_id")), None)
    if not account:
        raise ValueError("Refresh accounts and choose a connected Instagram, Facebook or YouTube account.")
    video = growth.output_path(out_root, values.get("video", ""))
    title, caption = values.get("title", "").strip(), values.get("caption", "").strip()
    if not 2 <= len(title) <= 100:
        raise ValueError("Enter a title between 2 and 100 characters.")
    limit = 2200 if account["platform"].startswith("instagram") else 5000 if account["platform"] == "youtube" else 63206
    if not caption or len(caption) > limit:
        raise ValueError(f"Enter a caption of 1 to {limit} characters for this channel.")
    visibility, kids = values.get("visibility", "private"), values.get("made_for_kids", "no")
    if visibility not in {"public", "private", "unlisted"} or kids not in {"yes", "no"}:
        raise ValueError("Choose valid YouTube visibility and audience settings.")
    brief_id = values.get("brief_id", "")
    if brief_id:
        store.get(brief_id, "brief")
    sidecar = growth._claims_sidecar(video, out_root)
    trace_id = growth._linked_trace(sidecar)
    data = {"status": "draft", "account_id": account["id"],
        "account_name": account["name"], "platform": account["platform"], "title": title,
        "caption": caption, "video": video.relative_to(Path(out_root).resolve()).as_posix(),
        "sha256": growth.digest(video), "scheduled_at": growth.schedule_time(values.get("scheduled_at", "")),
        "display_offset": values.get("display_offset", "+05:30"),
        "scheduled_local": values.get("scheduled_at", ""),
        "visibility": visibility, "made_for_kids": kids, "brief_id": brief_id,
        "remote_id": "", "error": "", "metrics": [], "creative": growth._creative(sidecar)}
    if values.get("draft_id"):
        store.get(values["draft_id"], "post")
        data["trace_id"] = trace_id  # Clear old attribution if the edited draft uses another video.
        return store.update(values["draft_id"], data, states={"draft", "failed"})
    if trace_id:
        data["trace_id"] = trace_id
    return store.add("post", data)


def submit(store, id, out_root, client):
    draft = store.get(id, "post")
    # Preflight before claiming so configuration errors leave an editable draft.
    growth.schedule_time(draft["scheduled_at"])
    video = growth.output_path(out_root, draft["video"])
    if growth.digest(video) != draft["sha256"]:
        raise ValueError("The video changed since review. Create a fresh draft for the new file.")
    if not any(x["id"] == draft["account_id"] and x["platform"] == draft["platform"] for x in client.accounts()):
        raise ValueError("The selected account is disconnected. Reconnect it in Postiz.")
    draft = store.update(id, {"status": "uploading", "error": "", "submitted_at": growth.now(),
                              "provider_url": client.base}, states={"draft", "failed"},
                         expected_revision=draft.get("revision", 1))
    try:
        media = client.upload(video)
    except (SocialError, OSError):
        store.update(id, {"status": "failed", "error": "Video upload failed; no post was submitted. You can retry."}, states={"uploading"})
        raise ValueError("Video upload failed; no post was submitted. You can retry.") from None
    # Persist before the non-idempotent remote operation. A crash or timeout now
    # requires reconciliation, never an automatic second POST.
    store.update(id, {"status": "submitting", "media": media}, states={"uploading"})
    try:
        remote_id = client.schedule(draft, media)
    except SocialError as exc:
        store.update(id, {"status": "uncertain" if exc.uncertain else "failed", "error": str(exc)}, states={"submitting"})
        raise
    return store.update(id, {"status": "scheduled", "remote_id": remote_id, "error": ""}, states={"submitting"})


def remote_post(client, draft, remote_id):
    if draft.get("provider_url") and draft["provider_url"] != client.base:
        raise ValueError("Restore the Postiz server URL used for this post before syncing it.")
    date = datetime.fromisoformat(draft["scheduled_at"])
    rows = client.posts((date - timedelta(days=2)).isoformat(), (date + timedelta(days=2)).isoformat())
    remote = next((x for x in rows if str(x.get("id")) == remote_id), None)
    if not remote:
        raise ValueError("Post not found near the saved schedule. Check its ID and date in Postiz; no new post was sent.")
    if str((remote.get("integration") or {}).get("id")) != draft["account_id"]:
        raise ValueError("This remote post belongs to a different account.")
    return remote


def sync(store, id, client, remote_id=None):
    draft = store.get(id, "post")
    remote_id = (remote_id or draft.get("remote_id", "")).strip()
    if not remote_id or len(remote_id) > 200:
        raise ValueError("Enter the post ID from your Postiz calendar to reconcile this post.")
    if draft["status"] == "uploading":
        raise ValueError("Upload is in progress. If the app restarted, discard this local draft and create a new one; no schedule request was started.")
    remote = growth.remote_post(client, draft, remote_id)
    state = {"QUEUE": "scheduled", "PUBLISHED": "published", "ERROR": "publish_failed", "DRAFT": "remote_draft"}.get(remote.get("state"), "remote_unknown")
    # Record known delivery state even if the separate analytics call fails.
    result = store.update(id, {"remote_id": remote_id, "status": state,
        "release_url": safe_url(str(remote.get("releaseURL") or "")), "last_synced": growth.now(), "error": ""},
        states={"scheduled", "published", "publish_failed", "remote_draft", "remote_unknown", "uncertain", "submitting", "cancel_uncertain", "cancelling"})
    if state == "published":
        try:
            raw = client.analytics(remote_id)
            captured = growth.now()
            metrics = metric_snapshot(raw)
            store.add("snapshot", {"post_id": id, "captured_at": captured, "metrics": metrics, "raw": raw})
            result = store.update(id, {"metrics": metrics, "metrics_at": captured, "analytics_error": ""}, states={"published"})
            growth._score_views(store, result, metrics)
        except SocialError as exc:
            result = store.update(id, {"analytics_error": str(exc)}, states={"published"})
    return result


def _score_views(store, post, metrics):
    trace_id = clean_trace_id(post.get("trace_id"))
    if not trace_id:
        return
    views = max((item for item in metrics if item["label"].strip().casefold()
                 in {"views", "video views", "total views"}), key=lambda item: item["date"], default=None)
    if views is None:
        return
    root = store.path.parent.parent
    try:
        # Langfuse v5 uses the score date as part of its upsert key.
        timestamp = datetime.fromisoformat(post.get("created_at") or post["scheduled_at"])
        opted_in = all(settings.workspace_value(flag, root) == "1" for flag in
                       ("REELFACTORY_LANGFUSE", "REELFACTORY_LANGFUSE_GROWTH"))
    except (OSError, ValueError, TypeError, KeyError):
        return
    if opted_in and timestamp.tzinfo is not None:
        with telemetry.workspace(root):
            telemetry.score("views_latest", views["value"], id=f"growth:{post['id']}:views",
                            trace_id=trace_id, timestamp=timestamp)


def cancel(store, id, client):
    draft = store.get(id, "post")
    remote = growth.remote_post(client, draft, draft.get("remote_id", ""))
    if remote.get("state") != "QUEUE":
        raise ValueError("Only a queued post can be cancelled here. Refresh its status.")
    store.update(id, {"status": "cancelling"}, states={"scheduled"})
    try:
        client.cancel(draft["remote_id"])
    except SocialError as exc:
        store.update(id, {"status": "cancel_uncertain" if exc.uncertain else "scheduled", "error": str(exc)}, states={"cancelling"})
        raise
    store.update(id, {"status": "cancelled", "error": ""}, states={"cancelling"})
