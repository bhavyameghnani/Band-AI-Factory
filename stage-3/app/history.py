"""Stage 3: assemble a completed build into fields, history entries and feed entries."""
from __future__ import annotations

import copy
import json

from .select import build_exec, build_field, classify_change
from .support import FIELDS

FIELD7 = FIELDS + ["executives"]


def blank_field7() -> dict:
    return {f: (build_exec([]) if f == "executives" else build_field([])) for f in FIELD7}


def new_dossier_extras() -> dict:
    return {"builds": [], "history": {f: [] for f in FIELD7}, "seen": {}}


def _key(c: dict) -> str:
    return json.dumps([c["field"], c.get("title"), c["value"], c["url"], c["provider"]], ensure_ascii=True)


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
    first_ready = not any(b["outcome"] == "ready" for b in d["builds"])
    feed = []
    for f in FIELD7:
        new, old = fields[f], d["fields"].get(f) or (build_exec([]) if f == "executives" else build_field([]))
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
    return fields, feed
