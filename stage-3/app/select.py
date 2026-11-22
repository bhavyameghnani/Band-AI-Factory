"""Stage 2: page kind / publication time, candidates, selection rule and field status."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

KINDS = ("own", "filing", "news", "aggregator")
AUTHORITY = {"own": 0, "filing": 0, "news": 1, "aggregator": 2}
PROVIDER_ORDER = {"nimble": 0, "tavily": 1, "kernel": 2, "browserbase": 3}
_RFC3339 = re.compile(r"^\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(\.\d+)?([Zz]|[+-]\d\d:\d\d)$")


def host_domain(url: str) -> str:
    try:
        h = (urlparse(url).hostname or "").strip().lower()
    except ValueError:
        return ""
    if h.endswith("."):
        h = h[:-1]
    if h.startswith("www."):
        h = h[4:]
    return h


def page_kind(header: dict, url: str, domain: str) -> str:
    v = (header.get("Kind") or "").strip()
    if v in KINDS:
        return v
    return "own" if host_domain(url) == domain else "aggregator"


def parse_published(v) -> datetime | None:
    if not isinstance(v, str):
        return None
    v = v.strip()
    if not _RFC3339.match(v):
        return None
    try:
        d = datetime.fromisoformat(v.replace("z", "Z").replace("t", "T").replace("Z", "+00:00"))
    except ValueError:
        return None
    return d if d.tzinfo is not None else None


def published_out(v) -> str | None:
    d = parse_published(v)
    return d.isoformat() if d else None


def _vkey(v):
    return v if isinstance(v, int) and not isinstance(v, bool) else str(v)


def rank_key(c: dict):
    kind = c.get("kind") if c.get("kind") in AUTHORITY else "aggregator"
    d = parse_published(c.get("published_at"))
    return (AUTHORITY[kind], 0 if d else 1, -d.timestamp() if d else 0.0, c["url"],
            PROVIDER_ORDER.get(c["provider"], 99), _vkey(c["value"]))


def build_field(cands: list[dict]) -> dict:
    """Candidates (any order) -> the API field object."""
    if not cands:
        return {"value": None, "status": "unknown", "citations": [], "candidates": []}
    ordered = sorted((dict(c) for c in cands), key=rank_key)
    for i, c in enumerate(ordered):
        c["selected"] = i == 0
    val = ordered[0]["value"]
    distinct = {repr(_vkey(c["value"])) for c in ordered}
    cites = [{"url": c["url"], "excerpt": c["excerpt"], "provider": c["provider"]}
             for c in ordered if c["value"] == val]
    return {"value": val, "status": "contested" if len(distinct) > 1 else "known", "citations": cites,
            "candidates": [{k: c.get(k) for k in ("value", "url", "excerpt", "provider", "kind", "published_at",
                                                   "retrieved_at", "selected")} for c in ordered]}


def from_stage1_field(f: dict, researched_at, domain: str, field: str) -> dict:
    """Candidates derived from a stage-1 field's stored citations (served page texts are not retained)."""
    if f.get("value") is None or not f.get("citations"):
        return build_field([])
    from .support import supported_value
    seen, cands = set(), []
    for c in f["citations"]:
        if c["url"] in seen:
            continue
        if supported_value(c["excerpt"], domain, field) != f["value"]:
            continue  # R26: skip any excerpt that fails Appendix A for its value; never invent
        seen.add(c["url"])
        cands.append({"value": f["value"], "url": c["url"], "excerpt": c["excerpt"], "provider": c["provider"],
                      "kind": None, "published_at": None, "retrieved_at": researched_at})
    return build_field(cands)
