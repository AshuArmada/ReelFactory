"""Descriptive comparisons of published posts."""
from .briefs import CREATIVE_DIMENSIONS, WRITER_LABELS


def insights(posts):
    """Descriptive comparisons within a channel; never infer optimal times."""
    groups = {}
    for post in posts:
        if post["status"] != "published":
            continue
        views = next((m["value"] for m in post.get("metrics", []) if m["label"].lower() == "views"), None)
        if views is not None:
            groups.setdefault(post["account_id"], []).append((views, post))
    result = []
    for rows in groups.values():
        if len(rows) < 2:
            continue
        rows.sort(key=lambda row: row[0], reverse=True)
        views, winner = rows[0]
        leads = creative_leads(rows)
        observed = "".join(
            f' Among tagged reels, the {lead["dimension"]} "{lead["label"]}" had the highest average '
            f'latest views ({lead["average"]:g} across {lead["count"]}), ahead of '
            + ", ".join(f'"{o["label"]}" ({o["average"]:g} across {o["count"]})' for o in lead["others"]) + "."
            for lead in leads)
        if leads:
            observed += (" These are past results on a handful of posts, not a measure of cause; "
                         "posting time, topic and audience differ between them.")
        result.append({"title": winner["title"], "views": views, "count": len(rows),
            "account": winner["account_name"], "post_id": winner["id"],
            "creative": winner.get("creative") or {}, "creative_leads": leads,
            "brief": f'Test a new opening inspired by "{winner["title"]}" on {winner["account_name"]}. '
                     f'It has the highest latest reported views ({views:g}) among {len(rows)} tracked reels on this account.'
                     + observed + ' Compare at the same age after publishing before deciding which approach works. '
                     'Keep product facts accurate; change one creative element at a time.'})
    return result


def creative_leads(rows):
    """Per creative dimension, which tagged value has the highest average
    views among ``rows`` ((views, post) pairs on one account). A dimension is
    reported only when at least two tagged posts show at least two different
    values -- otherwise there is nothing to compare. Purely descriptive."""
    leads = []
    for key, dimension in CREATIVE_DIMENSIONS:
        buckets = {}
        for views, post in rows:
            value = (post.get("creative") or {}).get(key) if isinstance(post.get("creative"), dict) else None
            if isinstance(value, str) and value:
                buckets.setdefault(value, []).append(views)
        if len(buckets) < 2 or sum(len(v) for v in buckets.values()) < 2:
            continue
        ranked = sorted(((sum(v) / len(v), len(v), value) for value, v in buckets.items()),
                        key=lambda item: (-item[0], item[2]))
        if ranked[0][0] == ranked[1][0]:
            continue    # a tie leads nowhere
        label = (lambda value: WRITER_LABELS.get(value, value)) if key == "writer" else (lambda value: value)
        top = ranked[0]
        leads.append({"key": key, "dimension": dimension, "value": top[2], "label": label(top[2]),
                      "average": round(top[0], 1), "count": top[1],
                      "others": [{"value": v, "label": label(v), "average": round(a, 1), "count": n}
                                 for a, n, v in ranked[1:]]})
    return leads
