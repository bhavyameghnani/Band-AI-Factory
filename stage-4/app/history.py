"""Stage 3: assemble a completed build into fields, history entries and feed entries."""
from __future__ import annotations

import copy
import json

from .select import build_exec, build_field, build_investors, classify_change
from .support import FIELDS

FIELD8 = FIELDS + ["executives", "investors"]
FIELD7 = FIELD8  # historical name: every field of a dossier (stage 4: eight)


def _blank(f: str) -> dict:
    return build_exec([]) if f == "executives" else build_investors([]) if f == "investors" else build_field([])


def blank_field7() -> dict:
    return {f: _blank(f) for f in FIELD8}


def new_dossier_extras() -> dict:
    return {"builds": [], "history": {f: [] for f in FIELD7}, "seen": {}}


def _key(c: dict) -> str:
    return json.dumps([c["field"], c.get("title"), c["value"], c["url"], c["provider"]], ensure_ascii=True)


def _keys(fname: str, fo: dict) -> list:
    """Members of a field: the selected value (six), (title, name) pairs (executives), names (investors)."""
    v = fo.get("value")
    if v is None:
        return []
    if fname == "executives":
        return [(m["title"], m["name"]) for m in v]
    if fname == "investors":
        return list(v)
    return [json.dumps(v)]


def _origins(fname: str, fo: dict, key) -> set:
    out = set()
    for c in fo.get("candidates", []):
        if fname == "executives":
            ck = (c.get("title"), c["value"])
        elif fname == "investors":
            ck = c["value"]
        else:
            ck = json.dumps(c["value"])
        if ck == key and c.get("origin"):
            out.add(c["origin"])
    return out


def corroboration(fname: str, fos: list[dict], times: list[str]) -> dict:
    """origins/corroborated/corroborated_since for the LAST of the ready builds' field objects (R40).

    Member standing = origins of every candidate of that member gathered since it last became a member."""
    standing: dict = {}
    ps: list[bool] = []
    for fo in fos:
        keys = _keys(fname, fo)
        standing = {k: standing.get(k, set()) | _origins(fname, fo, k) for k in keys}
        ps.append(bool(keys) and all(len(standing[k]) >= 2 for k in keys))
    last = fos[-1]
    keys = _keys(fname, last)
    origins = sorted(set().union(*[_origins(fname, last, k) for k in keys])) if keys else []
    corroborated = bool(keys) and all(len(_origins(fname, last, k)) >= 2 for k in keys)
    since = None
    if ps and ps[-1]:
        i = len(ps) - 1
        while i > 0 and ps[i - 1]:
            i -= 1
        since = times[i]
    return {"origins": origins, "corroborated": corroborated, "corroborated_since": since}


def apply_corroboration(fields: dict, prev_fields: list[dict], prev_times: list[str], t: str) -> None:
    """Set the three keys on every field of `fields` (the newest ready build) given earlier ready builds."""
    for f in fields:
        fos = [p[f] for p in prev_fields if f in p] + [fields[f]]
        fields[f].update(corroboration(f, fos, prev_times + [t]))


def assemble(d: dict, t: str, result: dict):
    """Returns (fields, feed_entries). Mutates d['seen'] and d['history'] (caller holds the store lock)."""
    seen = d["seen"]

    def stamp(c):
        k = _key(c)
        seen.setdefault(k, t)
        return {**c, "learned_at": seen[k]}
    fields: dict = {}
    for f in FIELDS:
        fields[f] = build_field([stamp(c) for c in result["six"][f]])
    fields["executives"] = build_exec([stamp(c) for c in result["execs"]])
    fields["investors"] = build_investors([stamp(c) for c in result["invs"]])
    first_ready = not any(b["outcome"] == "ready" for b in d["builds"])
    feed = []
    for f in FIELD7:
        new, old = fields[f], d["fields"].get(f) or _blank(f)
        typ = None
        if first_ready:
            if new["value"] is not None:
                typ = "initial"
        else:
            typ = classify_change(f, old, new)
        if typ:
            d["history"][f].append({"type": typ, "value": copy.deepcopy(new["value"]),
                                    "true_from": new["true_from"] if new["value"] is not None else None,
                                    "learned_at": t,
                                    "citations": copy.deepcopy(new["citations"]) if new["value"] is not None else []})
            if typ != "initial":
                feed.append({"domain": d["domain"], "field": f, "type": typ, "from": copy.deepcopy(old["value"]),
                             "to": copy.deepcopy(new["value"]),
                             "true_from": new["true_from"] if new["value"] is not None else None, "learned_at": t})
        hist = d["history"][f]
        new["learned_at"] = hist[-1]["learned_at"] if (hist and new["value"] is not None) else None
        if new["value"] is None:
            new["true_from"] = None
    ready = [b for b in d["builds"] if b["outcome"] == "ready"]
    apply_corroboration(fields, [b["fields"] for b in ready], [b["time"] for b in ready], t)
    return fields, feed


def upgrade_corroboration(rec: dict, url_host) -> None:
    """Imported state (R48/M4-61): candidates lacking an origin take the normalised host of their URL, then
    origins/corroborated/corroborated_since are derived build by build from the kept ready builds."""
    def fill(fields):
        for fo in fields.values():
            for c in fo.get("candidates", []):
                if not c.get("origin"):
                    c["origin"] = url_host(c["url"]) or ""
    fill(rec["fields"])
    ready = [b for b in rec["builds"] if b["outcome"] == "ready"]
    for b in ready:
        fill(b["fields"])
        for pg in b.get("pages", {}).values():
            for c in pg["cands"]:
                if not c.get("origin"):
                    c["origin"] = url_host(c["url"]) or ""
    for i, b in enumerate(ready):
        apply_corroboration(b["fields"], [x["fields"] for x in ready[:i]], [x["time"] for x in ready[:i]], b["time"])
    if ready:
        for f, fo in rec["fields"].items():
            src = ready[-1]["fields"].get(f)
            if src:
                fo.update({k: src[k] for k in ("origins", "corroborated", "corroborated_since")})
