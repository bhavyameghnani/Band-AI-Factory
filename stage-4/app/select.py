"""Stage 2: page kind / publication time, candidates, selection rule and field status."""
from __future__ import annotations

import re
from datetime import datetime
from urllib.parse import urlparse

KINDS = ("own", "filing", "news", "aggregator")
AUTHORITY = {"own": 0, "filing": 0, "news": 1, "aggregator": 2}
CAND_KEYS = ("value", "url", "excerpt", "provider", "kind", "published_at", "retrieved_at", "true_from",
             "learned_at", "origin", "selected")
CORR_DEFAULT = {"origins": [], "corroborated": False, "corroborated_since": None}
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
    """Stage 4 (M4-03/R36): own only when the page's registrant is the company domain (see lineage.py)."""
    from .lineage import page_kind as _kind
    return _kind(header, url, domain)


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
        return {"value": None, "status": "unknown", "citations": [], "candidates": [], "true_from": None,
                "learned_at": None, **CORR_DEFAULT}
    ordered = sorted((dict(c) for c in cands), key=rank_key)
    for i, c in enumerate(ordered):
        c["selected"] = i == 0
    val = ordered[0]["value"]
    distinct = {repr(_vkey(c["value"])) for c in ordered}
    cites = [{"url": c["url"], "excerpt": c["excerpt"], "provider": c["provider"]}
             for c in ordered if c["value"] == val]
    return {"value": val, "status": "contested" if len(distinct) > 1 else "known", "citations": cites,
            "candidates": [{k: c.get(k) for k in CAND_KEYS} for c in ordered],
            "true_from": ordered[0].get("true_from"), "learned_at": None, **CORR_DEFAULT}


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


TITLES = ("cfo", "coo", "cto")
_DATE = re.compile(r"^\d{4}-\d\d-\d\d$")


def valid_date(v) -> str | None:
    """YYYY-MM-DD that is a real calendar date, else None."""
    if not isinstance(v, str) or not _DATE.match(v):
        return None
    try:
        datetime.strptime(v, "%Y-%m-%d")
    except ValueError:
        return None
    return v


def page_true_from(header: dict) -> str | None:
    """Effective (valid date), else the UTC date of Published, else None (R27)."""
    eff = valid_date((header.get("Effective") or "").strip())
    if eff:
        return eff
    d = parse_published(header.get("Published"))
    if d is None:
        return None
    from datetime import timezone
    return d.astimezone(timezone.utc).strftime("%Y-%m-%d")


def build_exec(cands: list[dict]) -> dict:
    """Executives field from title candidates (each has 'title', value = name)."""
    by = {t: sorted((dict(c) for c in cands if c.get("title") == t), key=rank_key) for t in TITLES}
    members, ordered, contested, cites, tfs = [], [], False, [], []
    for t in TITLES:
        lst = by[t]
        if not lst:
            continue
        for i, c in enumerate(lst):
            c["selected"] = i == 0
            ordered.append(c)
        if len({c["value"] for c in lst}) > 1:
            contested = True
        members.append({"title": t, "name": lst[0]["value"]})
        tfs.append(lst[0].get("true_from"))
        cites += [{"url": c["url"], "excerpt": c["excerpt"], "provider": c["provider"]}
                  for c in lst if c["value"] == lst[0]["value"]]
    if not members:
        return {"value": None, "status": "unknown", "citations": [], "candidates": [], "true_from": None,
                "learned_at": None, **CORR_DEFAULT}
    tf = None if any(x is None for x in tfs) else max(tfs)
    return {"value": members, "status": "contested" if contested else "known", "citations": cites,
            "candidates": [{**{k: c.get(k) for k in CAND_KEYS}, "title": c["title"]} for c in ordered],
            "true_from": tf, "learned_at": None, **CORR_DEFAULT}


def member_true_from(field: dict) -> dict:
    """title -> selected candidate's true_from, for an executives field object."""
    return {c["title"]: c.get("true_from") for c in field.get("candidates", []) if c.get("selected")}


def classify_change(name: str, before: dict | None, after: dict) -> str | None:
    """None when equal, else 'change' | 'correction' (M3-20 / M3-17 / M4-25). before/after are field objects."""
    bv, av = (before or {}).get("value"), after.get("value")
    if name == "investors":
        bn, an = set(bv or []), set(av or [])
        if bn == an:
            return None
        if bn - an:
            return "change"  # R41: a removal never counts as a correction
        btf = (before or {}).get("true_from")
        for n in an - bn:
            ntf = _inv_member_tf(after, n)
            if not (ntf and btf and ntf <= btf):
                return "change"
        return "correction"
    if name == "executives":
        bm = {m["title"]: m["name"] for m in (bv or [])}
        am = {m["title"]: m["name"] for m in (av or [])}
        differing = [t for t in TITLES if (t in bm) != (t in am) or (t in bm and bm[t] != am[t])]
        if not differing:
            return None
        btf, atf = member_true_from(before or {}), member_true_from(after)
        for t in differing:
            if not (t in bm and t in am and btf.get(t) and atf.get(t) and atf[t] <= btf[t]):
                return "change"
        return "correction"
    if bv == av and type(bv) is type(av):
        return None
    btf, atf = (before or {}).get("true_from"), after.get("true_from")
    if bv is not None and av is not None and btf and atf and atf <= btf:
        return "correction"
    return "change"


def holding_candidates(versions_by_url: dict[str, list[tuple]], date: str) -> list[dict]:
    """versions_by_url: url -> [(true_from|None, candidates)] in build order. R31 interval algorithm."""
    out = []
    for url, versions in versions_by_url.items():
        active: list[dict] = []
        for tf, cands in versions:
            if tf is None:
                active = []
                continue
            active = [v for v in active if v["from"] < tf]
            if active:
                max(active, key=lambda v: v["from"])["to"] = tf
            active.append({"from": tf, "to": None, "cands": cands})
        for v in active:
            if v["from"] <= date and (v["to"] is None or date < v["to"]):
                out.extend(v["cands"])
    return out


def build_investors(cands: list[dict]) -> dict:
    """Investors field (M4-22/23): members = names with an own/filing candidate or >=2 distinct origins."""
    blank = {"value": None, "status": "unknown", "citations": [], "candidates": [], "true_from": None,
             "learned_at": None, **CORR_DEFAULT}
    if not cands:
        return blank
    ordered = sorted((dict(c) for c in cands), key=rank_key)
    names = sorted({c["value"] for c in ordered})
    members = []
    for n in names:
        mine = [c for c in ordered if c["value"] == n]
        if any(c.get("kind") in ("own", "filing") for c in mine) or len({c.get("origin") for c in mine}) >= 2:
            members.append(n)
    for c in ordered:
        c["selected"] = c["value"] in members
    out_c = [{k: c.get(k) for k in CAND_KEYS} for c in ordered]
    if not members:
        return {**blank, "candidates": out_c}
    cites, tfs = [], []
    for n in members:
        mine = [c for c in ordered if c["value"] == n]
        cites += [{"url": c["url"], "excerpt": c["excerpt"], "provider": c["provider"]} for c in mine]
        dated = [c["true_from"] for c in mine if c.get("true_from")]
        tfs.append(min(dated) if dated else None)
    tf = None if any(x is None for x in tfs) else max(tfs)
    return {"value": members, "status": "known", "citations": cites, "candidates": out_c, "true_from": tf,
            "learned_at": None, **CORR_DEFAULT}


def _inv_member_tf(fo: dict, name: str):
    dated = [c.get("true_from") for c in fo.get("candidates", []) if c["value"] == name and c.get("true_from")]
    return min(dated) if dated else None
