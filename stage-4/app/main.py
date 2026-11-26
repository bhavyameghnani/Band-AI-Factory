import asyncio
import copy
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse, Response

from . import engine
from . import db as dbm
from .history import FIELD8, assemble, blank_field7, new_dossier_extras, upgrade_corroboration
from .lineage import url_host
from .select import page_true_from, TITLES, build_exec, build_field, build_investors, from_stage1_field, holding_candidates, valid_date
from .support import FIELDS

# An empty base URL counts as "set" for the SDK and breaks every call: never pass it empty.
for _v in ("NIMBLE_BASE_URL", "TAVILY_BASE_URL"):
    if _v in os.environ and not os.environ[_v].strip():
        del os.environ[_v]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str = ""):
        self.status, self.code, self.message = status, code, message or code


def err_response(status, code, message=""):
    return JSONResponse({"error": {"code": code, "message": message or code}}, status_code=status)


@app.exception_handler(ApiError)
async def _api_error(request: Request, exc: ApiError):
    return err_response(exc.status, exc.code, exc.message)


@app.exception_handler(404)
async def _nf(request: Request, exc):
    return err_response(404, "not_found", "no such route")


@app.exception_handler(405)
async def _mna(request: Request, exc):
    return err_response(405, "method_not_allowed", "method not allowed")


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    return err_response(500, "internal_error", "internal error")


# ------------------------------------------------------------------ domain
_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


def normalise_domain(raw: str) -> str:
    d = raw.strip().lower()
    if d.endswith("."):
        d = d[:-1]
    if d.startswith("www."):
        d = d[4:]
    if len(d) > 253:
        raise ApiError(422, "validation_failed", "invalid domain")
    labels = d.split(".")
    if len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        raise ApiError(422, "validation_failed", "invalid domain")
    return d


# ------------------------------------------------------------------ time
_RFC3339 = re.compile(r"^\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(\.\d+)?([Zz]|[+-]\d\d:\d\d)$")


def parse_rfc3339(v) -> datetime:
    if not isinstance(v, str) or not _RFC3339.match(v):
        raise ApiError(422, "validation_failed", "now must be RFC 3339 with an explicit offset")
    try:
        d = datetime.fromisoformat(v.replace("z", "Z").replace("t", "T").replace("Z", "+00:00"))
    except ValueError:
        raise ApiError(422, "validation_failed", "bad timestamp")
    if d.tzinfo is None:
        raise ApiError(422, "validation_failed", "bad timestamp")
    return d


# ------------------------------------------------------------------ store
def hash_pw(password: str, salt: bytes | None = None) -> dict:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, maxmem=64 * 1024 * 1024)
    return {"salt": salt.hex(), "hash": h.hex()}


def check_pw(password: str, rec: dict) -> bool:
    h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(rec["salt"]), n=2 ** 14, r=8, p=1,
                       maxmem=64 * 1024 * 1024)
    return hmac.compare_digest(h.hex(), rec["hash"])


def blank_fields():
    return blank_field7()


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.gen = 0
        self.active = 0  # builds currently running or queued in the pool
        self.clock = None
        self.pool = ThreadPoolExecutor(max_workers=64)  # up to 50 batch builds run concurrently (M4-35)
        data_dir = os.environ.get("DOSSIER_DATA_DIR", "/app/data")
        self.db = dbm.DB(os.path.join(data_dir, "state.db"))
        self.wal = dbm.WAL(os.path.join(data_dir, "inflight.db"))
        self.clear()
        self.load()

    def clear(self):
        self.users = {}
        self.emails = {}
        self.tokens = {}
        self.dossiers = {}
        self.idem = {}
        self.next_dossier = 1
        self.changes = []
        self.next_seq = 1
        self.batches = {}
        self.next_batch = 1

    def now(self) -> datetime:
        return self.clock if self.clock is not None else datetime.now(timezone.utc)

    # -------- durability (R34): call under self.lock, before answering
    def load(self):
        data = self.db.load()
        self.users = data["users"]
        self.emails = {u["email"].strip().lower(): uid for uid, u in self.users.items()}
        self.tokens = {k: v for k, v in data["tokens"].items()}
        for dom, d in data["dossiers"].items():
            d["spent_before"] = d["spent"]
            d["build_time"] = None
            d["state"] = d["last_state"] or "failed"  # a build killed mid-run reverts to the last completed build
            self.dossiers[dom] = d
        for k, v in data["idem"].items():
            u, m, p, key = json.loads(k)
            self.idem[(u, m, p, key)] = v
        self.changes = [c for _, c in sorted(data["changes"].items(), key=lambda kv: int(kv[0]))]
        for bid, b in data["batches"].items():
            b["running"], b["reserved"] = [], 0
            self.batches[bid] = b
        self.next_batch = data["meta"].get("next_batch", 1)
        meta = data["meta"]
        self.next_dossier = meta.get("next_dossier", 1)
        self.next_seq = meta.get("next_seq", 1)
        ck = meta.get("clock")
        self.clock = datetime.fromisoformat(ck) if ck else None
        self.recover_interrupted()

    def recover_interrupted(self):
        """R47: builds the previous process left running end FAILED now (fields/history/feed untouched). Every unit it
        reserved or billed counts (unfinished reservations at full cost): in the dossier and in its batch."""
        rows = self.wal.rows()
        touched_d, touched_b = [], {}
        for dom, r in rows.items():
            d = self.dossiers.get(dom)
            if d is not None and not any(b.get("bid") == r["bid"] for b in d["builds"]):  # not already finished
                spend = r["billed"] + r["reserved"]
                d["builds"].append({"time": r["time"], "outcome": "failed", "spend": spend, "bid": r["bid"]})
                d["spent"] += spend
                d["spent_before"] = d["spent"]
                d["state"] = d["last_state"] = "failed"
                touched_d.append(d)
                b = self.batches.get(r.get("batch") or "")
                if b is not None:
                    b["spent"] += spend
                    touched_b[b["id"]] = b
        if touched_d or touched_b:
            self.commit(dossiers=touched_d, batches=list(touched_b.values()))
        for dom in rows:
            self.wal.delete(dom)

    def save_all(self):
        """Replace the whole durable state with the in-memory state (reset / import), in one transaction."""
        self.wal.wipe()
        with self.db.tx():
            self.db.wipe()
            for uid, u in self.users.items():
                self.db.put("users", uid, u)
            for tok, uid in self.tokens.items():
                self.db.put("tokens", tok, uid)
            for dom, d in self.dossiers.items():
                self.db.put("dossiers", dom, dbm.dossier_blob(d))
            for k, v in self.idem.items():
                self.db.put("idem", json.dumps(list(k)), v)
            for c in self.changes:
                self.db.put("changes", str(c["seq"]), c)
            for bid, b in self.batches.items():
                self.db.put("batches", bid, dbm.batch_blob(b))
            self.save_meta()

    def commit(self, users=(), tokens=(), dossiers=(), idem=(), changes=(), meta=False, batches=()):
        """One durable transaction for a request's writes (under self.lock, before the 2xx response)."""
        with self.db.tx():
            for uid in users:
                self.db.put("users", uid, self.users[uid])
            for tok in tokens:
                self.db.put("tokens", tok, self.tokens[tok])
            for d in dossiers:
                self.db.put("dossiers", d["domain"], dbm.dossier_blob(d))
            for k in idem:
                self.db.put("idem", json.dumps(list(k)), self.idem[k])
            for c in changes:
                self.db.put("changes", str(c["seq"]), c)
            for b in batches:
                self.db.put("batches", b["id"], dbm.batch_blob(b))
            if meta:
                self.save_meta()

    def save_meta(self):
        self.db.put("meta", "next_dossier", self.next_dossier)
        self.db.put("meta", "next_seq", self.next_seq)
        self.db.put("meta", "next_batch", self.next_batch)
        self.db.put("meta", "clock", self.clock.isoformat() if self.clock is not None else None)

    # -------- builds
    def start_build(self, d: dict, batch: dict | None = None):
        d["state"] = "building"
        d["spent_before"] = d["spent"]
        d["build_time"] = self.now().isoformat()
        ctx = BuildCtx(self, d, self.gen, batch)
        self.wal.put(d["domain"], {"bid": ctx.bid, "batch": batch["id"] if batch else None,
                                   "spent_before": d["spent_before"], "billed": 0, "reserved": 0, "time": d["build_time"]})
        with self.lock:
            self.active += 1
        self.pool.submit(self._run, ctx)

    def _run(self, ctx):
        try:
            if ctx.cancelled():
                return
            engine.run_build(ctx)
        finally:
            with self.lock:
                self.active -= 1


class BuildCtx:
    def __init__(self, store: Store, d: dict, gen: int, batch: dict | None = None):
        self.store, self.d, self.gen, self.batch = store, d, gen, batch
        self.bid = secrets.token_hex(8)
        self.billed = 0
        self.reserved = 0
        self.domain = d["domain"]
        self.build_time = d["build_time"]

    def cancelled(self) -> bool:
        return self.store.gen != self.gen

    def _wal(self):
        if not self.cancelled():
            self.store.wal.put(self.domain, {"bid": self.bid, "batch": self.batch["id"] if self.batch else None,
                                             "spent_before": self.d["spent_before"], "billed": self.billed,
                                             "reserved": self.reserved, "time": self.build_time})

    def wal_reserve(self, units: int):
        with self.store.lock:
            self.reserved += units
            self._wal()

    def wal_release(self, units: int):
        with self.store.lock:
            self.reserved -= units
            self._wal()

    def charge(self, units: int):
        with self.store.lock:
            if not self.cancelled():
                self.reserved -= units
                self.billed += units
                self._wal()
                self.d["spent"] += units
                if self.batch is not None:
                    self.batch["spent"] += units
                    self.batch["reserved"] -= units

    def batch_reserve(self, units: int) -> bool:
        if self.batch is None:
            return True
        with self.store.lock:
            b = self.batch
            if b["spent"] + b["reserved"] + units > b["budget"]:
                return False
            b["reserved"] += units
            return True

    def batch_release(self, units: int):
        if self.batch is not None:
            with self.store.lock:
                self.batch["reserved"] -= units

    def finish(self, ready: bool, result):
        with self.store.lock:
            if self.cancelled():
                return
            d = self.d
            t = self.build_time
            spend = d["spent"] - d["spent_before"]
            if self.batch is not None and d["domain"] in self.batch["running"]:
                self.batch["running"].remove(d["domain"])
            bid = self.bid
            if ready and result is not None:
                fields, feed = assemble(d, t, result)  # mutates history/seen; all-or-nothing under the lock
                new_changes = []
                for e in feed:
                    c = {"seq": self.store.next_seq, **e}
                    self.store.changes.append(c)
                    new_changes.append(c)
                    self.store.next_seq += 1
                d["builds"].append({"time": t, "outcome": "ready", "spend": spend, "bid": bid,
                                    "fields": copy.deepcopy(fields), "pages": result["pages"]})
                d["fields"] = fields
                d["researched_at"] = t
                d["state"] = d["last_state"] = "ready"
                self.store.commit(dossiers=[d], changes=new_changes, meta=True,
                                  batches=[self.batch] if self.batch is not None else ())
            else:
                d["builds"].append({"time": t, "outcome": "failed", "spend": spend, "bid": bid})
                d["state"] = d["last_state"] = "failed"
                self.store.commit(dossiers=[d], batches=[self.batch] if self.batch is not None else ())
            self.store.wal.delete(self.domain)


store = Store()


# ------------------------------------------------------------------ helpers
async def read_json_object(request: Request):
    raw = await request.body()
    try:
        body = json.loads(raw.decode("utf-8")) if raw.strip() else None
    except (ValueError, UnicodeDecodeError):
        raise ApiError(400, "malformed_request", "unparseable body")
    if not isinstance(body, dict):
        raise ApiError(400, "malformed_request", "body must be a JSON object")
    return body


def auth(request: Request) -> str:
    h = request.headers.get("authorization", "")
    m = re.fullmatch(r"Bearer (\S+)", h)
    if not m:
        raise ApiError(401, "unauthenticated", "missing or malformed bearer token")
    with store.lock:
        uid = store.tokens.get(m.group(1))
    if uid is None:
        raise ApiError(401, "unauthenticated", "unknown token")
    return uid


def idem_key(request: Request) -> str:
    k = request.headers.get("idempotency-key")
    if k is None or k.strip() == "":
        raise ApiError(400, "missing_idempotency_key", "Idempotency-Key required")
    return k


def check_key_len(k: str):
    if not (1 <= len(k) <= 255):
        raise ApiError(422, "validation_failed", "Idempotency-Key must be 1..255 characters")


def canon(v) -> str:
    return json.dumps(v, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def dossier_view(d: dict) -> dict:
    return {"dossier_id": d["id"], "domain": d["domain"], "state": d["state"], "researched_at": d["researched_at"],
            "spent_units": d["spent"], "fields": copy.deepcopy(d["fields"])}


def new_token() -> str:
    return secrets.token_urlsafe(32)


# ------------------------------------------------------------------ health & control
@app.get("/health")
async def health():
    return {"status": "ok"}


def validate_fixture(fx):
    if not isinstance(fx, dict):
        raise ApiError(400, "malformed_request", "fixture must be an object")
    now = parse_rfc3339(fx.get("now"))
    users = fx.get("users", [])
    if users is None:
        users = []
    if not isinstance(users, list):
        raise ApiError(422, "validation_failed", "users must be a list")
    seen_email, seen_id, out = set(), set(), []
    for u in users:
        if not isinstance(u, dict):
            raise ApiError(422, "validation_failed", "bad user")
        for k in ("id", "email", "password", "display_name"):
            if not isinstance(u.get(k), str) or (k != "display_name" and not u[k]):
                raise ApiError(422, "validation_failed", f"bad user field {k}")
        e = u["email"].strip().lower()
        if e in seen_email or u["id"] in seen_id:
            raise ApiError(422, "validation_failed", "duplicate user")
        seen_email.add(e)
        seen_id.add(u["id"])
        out.append(u)
    return now, out


@app.post("/_test/reset")
async def reset(request: Request):
    fx = await read_json_object(request)
    now, users = validate_fixture(fx)
    hashed = await asyncio.to_thread(lambda: [(u, hash_pw(u["password"])) for u in users])
    with store.lock:
        store.gen += 1
        store.clear()
        store.clock = now
        for u, h in hashed:
            store.users[u["id"]] = {"id": u["id"], "email": u["email"].strip(), "display_name": u["display_name"],
                                    **h}
            store.emails[u["email"].strip().lower()] = u["id"]
        store.save_all()
    return Response(status_code=204)


@app.post("/_test/clock")
async def set_clock(request: Request):
    body = await read_json_object(request)
    now = parse_rfc3339(body.get("now"))
    with store.lock:
        if now < store.now():
            raise ApiError(422, "validation_failed", "clock cannot move backwards")
        store.clock = now
        store.commit(meta=True)
    return Response(status_code=204)


@app.get("/_test/export")
async def export_state():
    with store.lock:
        dossiers = []
        for d in store.dossiers.values():
            building = d["state"] == "building"
            dossiers.append({
                "id": d["id"], "domain": d["domain"],
                "state": (d["last_state"] or "failed") if building else d["state"],
                "researched_at": d["researched_at"],
                "spent": d["spent_before"] if building else d["spent"],
                "fields": copy.deepcopy(d["fields"]), "last_state": d["last_state"],
                "builds": copy.deepcopy(d["builds"]), "history": copy.deepcopy(d["history"]),
                "seen": dict(d["seen"]),
            })
        state = {
            "users": copy.deepcopy(list(store.users.values())),
            "tokens": dict(store.tokens),
            "dossiers": dossiers,
            "idempotency": [{"user": k[0], "method": k[1], "path": k[2], "key": k[3], "fp": v["fp"],
                             "body": copy.deepcopy(v["body"])} for k, v in store.idem.items()],
            "next_dossier": store.next_dossier,
            "changes": copy.deepcopy(store.changes), "next_seq": store.next_seq,
            "batches": [dbm.batch_blob(b) for b in store.batches.values()], "next_batch": store.next_batch,
            "schema": 4,
        }
        return {"track": "dossier", "format_version": 1, "state": json.loads(json.dumps(state))}


def _bad_state(msg="invalid state"):
    return ApiError(422, "validation_failed", msg)


def upgrade_history(rec: dict) -> dict:
    """Stage-1/2 export: one synthetic ready build at researched_at, initial history entries, learned_at = that time.
    Nothing is invented: candidates/pages come only from the stored candidates and citations."""
    t = rec["researched_at"]
    hist = {f: [] for f in FIELD8}
    out = {"builds": [], "history": hist, "seen": {}}
    if t is None:
        return out
    pages: dict = {}
    for f in FIELD8:
        fo = rec["fields"][f]
        fo["learned_at"] = t if fo["value"] is not None else None
        for c in fo["candidates"]:
            c["learned_at"] = c.get("learned_at") or c.get("retrieved_at") or t
            key = json.dumps([f, c.get("title"), c["value"], c["url"], c["provider"]], ensure_ascii=True)
            out["seen"][key] = t
            pg = pages.setdefault(c["url"], {"true_from": c.get("true_from"), "cands": []})
            pg["cands"].append({**{k: c.get(k) for k in ("value", "url", "excerpt", "provider", "kind",
                                                         "published_at", "retrieved_at", "true_from")},
                                "field": f, **({"title": c["title"]} if "title" in c else {})})
        if fo["value"] is not None:
            hist[f].append({"type": "initial", "value": copy.deepcopy(fo["value"]), "true_from": fo["true_from"],
                            "learned_at": t, "citations": copy.deepcopy(fo["citations"])})
    out["builds"].append({"time": t, "outcome": "ready", "spend": rec["spent"],
                          "fields": copy.deepcopy(rec["fields"]), "pages": pages})
    return out


def parse_state(st) -> dict:
    if not isinstance(st, dict):
        raise _bad_state()
    try:
        users, emails = {}, {}
        for u in st["users"]:
            for k in ("id", "email", "display_name", "salt", "hash"):
                if not isinstance(u[k], str):
                    raise _bad_state()
            bytes.fromhex(u["salt"])
            users[u["id"]] = {k: u[k] for k in ("id", "email", "display_name", "salt", "hash")}
            emails[u["email"].strip().lower()] = u["id"]
        tokens = st["tokens"]
        if not isinstance(tokens, dict) or any(not isinstance(k, str) or v not in users for k, v in tokens.items()):
            raise _bad_state()
        dossiers = {}
        for d in st["dossiers"]:
            if d["state"] not in ("ready", "failed") or not isinstance(d["id"], str) or len(d["id"]) > 64:
                raise _bad_state()
            if not isinstance(d["spent"], int) or set(d["fields"]) not in (set(FIELDS), set(FIELDS) | {"executives"}, set(FIELD8)):
                raise _bad_state()
            if d["researched_at"] is not None:
                parse_rfc3339(d["researched_at"])
            dom = normalise_domain(d["domain"])
            fields = {}
            for f in FIELD8:
                fv = d["fields"].get(f)
                if fv is None:  # executives absent in a stage-1/2 export
                    fields[f] = blank_field7()[f]
                    continue
                if fv["status"] not in ("known", "unknown", "contested") or not isinstance(fv["citations"], list):
                    raise _bad_state()
                if "candidates" in fv:  # stage-2 / stage-3 state
                    if not isinstance(fv["candidates"], list):
                        raise _bad_state()
                    for c in fv["candidates"]:
                        for k in ("value", "url", "excerpt", "provider", "kind", "published_at", "retrieved_at",
                                  "selected"):
                            if k not in c:
                                raise _bad_state()
                    fields[f] = copy.deepcopy(fv)
                    fields[f].setdefault("true_from", None)
                    fields[f].setdefault("learned_at", None)
                    for c in fields[f]["candidates"]:
                        if "true_from" not in c:  # stage-2 state: UTC date of published_at (M3-40), else null
                            c["true_from"] = page_true_from({"Published": c["published_at"]})
                        c.setdefault("learned_at", c["retrieved_at"])
                    sel = [c for c in fields[f]["candidates"] if c["selected"]]
                    if "true_from" not in fv:
                        fields[f]["true_from"] = sel[0]["true_from"] if sel else None
                else:  # stage-1 export: candidates derive from the stored citations
                    fields[f] = from_stage1_field(fv, d["researched_at"], dom, f)
            rec = {"id": d["id"], "domain": dom, "state": d["state"], "last_state": d.get("last_state"),
                   "researched_at": d["researched_at"], "spent": d["spent"], "spent_before": d["spent"],
                   "fields": fields, "build_time": None}
            if "builds" in d:  # stage-3 state
                for b in d["builds"]:
                    if b["outcome"] not in ("ready", "failed") or not isinstance(b["spend"], int):
                        raise _bad_state()
                    parse_rfc3339(b["time"])
                if set(d["history"]) not in (set(FIELD8), set(FIELD8) - {"investors"}):
                    raise _bad_state()
                rec.update(builds=copy.deepcopy(d["builds"]), history=copy.deepcopy(d["history"]),
                           seen=dict(d["seen"]))
                rec["history"].setdefault("investors", [])  # M4-62: no investors history in older exports
                for b in rec["builds"]:
                    if b["outcome"] == "ready":
                        b["fields"].setdefault("investors", blank_field7()["investors"])
            else:
                rec.update(upgrade_history(rec))
            upgrade_corroboration(rec, url_host)
            dossiers[dom] = rec
        idem = {}
        for r in st["idempotency"]:
            if r["user"] not in users:
                raise _bad_state()
            idem[(r["user"], r["method"], r["path"], r["key"])] = {"fp": r["fp"], "body": copy.deepcopy(r["body"])}
        nd = st["next_dossier"]
        if not isinstance(nd, int):
            raise _bad_state()
        changes = copy.deepcopy(st.get("changes", []))
        next_seq = st.get("next_seq", 1)
        if not isinstance(changes, list) or not isinstance(next_seq, int):
            raise _bad_state()
        for c in changes:
            if not isinstance(c.get("seq"), int) or c["seq"] >= next_seq:
                raise _bad_state()
    except ApiError:
        raise
    except Exception:
        raise _bad_state()
    batches = {}
    for b in st.get("batches", []):
        if not (isinstance(b.get("id"), str) and isinstance(b.get("budget"), int) and isinstance(b.get("spent"), int)
                and b.get("owner") in users and isinstance(b.get("domains"), list)):
            raise _bad_state()
        batches[b["id"]] = {**copy.deepcopy(b), "running": [], "reserved": 0}
    next_batch = st.get("next_batch", 1 + len(batches))
    if not isinstance(next_batch, int):
        raise _bad_state()
    return {"users": users, "emails": emails, "tokens": dict(tokens), "dossiers": dossiers, "idem": idem,
            "next_dossier": nd, "changes": changes, "next_seq": next_seq, "batches": batches,
            "next_batch": max(next_batch, 1 + len(batches))}


@app.post("/_test/import")
async def import_state(request: Request):
    body = await read_json_object(request)
    if body.get("track") != "dossier" or body.get("format_version") != 1 or "state" not in body:
        raise ApiError(422, "validation_failed", "wrong track/version or missing state")
    new = parse_state(body["state"])
    with store.lock:
        store.gen += 1
        store.clear()
        for k, v in new.items():
            setattr(store, k, v)
        store.save_all()
    return Response(status_code=204)


# ------------------------------------------------------------------ auth endpoints
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+$")


def _need_str(body: dict, key: str) -> str:
    if key not in body or body[key] is None:
        raise ApiError(422, "validation_failed", f"{key} is required")
    if not isinstance(body[key], str):
        raise ApiError(400, "malformed_request", f"{key} must be a string")
    return body[key]


@app.post("/auth/signup")
async def signup(request: Request):
    body = await read_json_object(request)
    for k in ("email", "password", "display_name"):
        if k in body and body[k] is not None and not isinstance(body[k], str):
            raise ApiError(400, "malformed_request", f"{k} must be a string")
    email, pw, name = _need_str(body, "email"), _need_str(body, "password"), _need_str(body, "display_name")
    if not _EMAIL.match(email.strip()):
        raise ApiError(422, "validation_failed", "invalid email")
    if len(pw) < 8:
        raise ApiError(422, "validation_failed", "password too short")
    if not (1 <= len(name) <= 100):
        raise ApiError(422, "validation_failed", "invalid display_name")
    e = email.strip().lower()
    with store.lock:
        if e in store.emails:
            raise ApiError(409, "email_taken", "email already registered")
    h = await asyncio.to_thread(hash_pw, pw)
    with store.lock:
        if e in store.emails:
            raise ApiError(409, "email_taken", "email already registered")
        uid = "u_" + secrets.token_hex(8)
        store.users[uid] = {"id": uid, "email": email.strip(), "display_name": name, **h}
        store.emails[e] = uid
        tok = new_token()
        store.tokens[tok] = uid
        store.commit(users=[uid], tokens=[tok])
    return JSONResponse({"user_id": uid, "display_name": name, "token": tok}, status_code=201)


@app.post("/auth/login")
async def login(request: Request):
    body = await read_json_object(request)
    for k in ("email", "password"):
        if k in body and body[k] is not None and not isinstance(body[k], str):
            raise ApiError(400, "malformed_request", f"{k} must be a string")
    email, pw = _need_str(body, "email"), _need_str(body, "password")
    with store.lock:
        uid = store.emails.get(email.strip().lower())
        rec = dict(store.users[uid]) if uid else None
    if rec is None or not await asyncio.to_thread(check_pw, pw, rec):
        raise ApiError(401, "unauthenticated", "invalid credentials")
    with store.lock:
        if uid not in store.users:
            raise ApiError(401, "unauthenticated", "invalid credentials")
        tok = new_token()
        store.tokens[tok] = uid
        store.commit(tokens=[tok])
    return {"user_id": uid, "display_name": rec["display_name"], "token": tok}


# ------------------------------------------------------------------ dossiers
def claim_lookup(uid, method, path, key, fp):
    rec = store.idem.get((uid, method, path, key))
    if rec is None:
        return None
    if rec["fp"] != fp:
        raise ApiError(409, "idempotency_key_reuse", "key already used with a different request")
    return JSONResponse(copy.deepcopy(rec["body"]), status_code=200)


def claim_store(uid, method, path, key, fp, body, dossiers=(), meta=False, batches=()):
    store.idem[(uid, method, path, key)] = {"fp": fp, "body": copy.deepcopy(body)}
    store.commit(idem=[(uid, method, path, key)], dossiers=dossiers, meta=meta, batches=batches)


@app.post("/dossiers")
async def create_dossier(request: Request):
    uid = auth(request)
    key = idem_key(request)
    body = await read_json_object(request)
    check_key_len(key)
    path = request.scope.get("raw_path", b"").decode() or request.url.path
    fp = canon({"domain": body.get("domain")} if "domain" in body else {})
    with store.lock:
        hit = claim_lookup(uid, "POST", path, key, fp)
        if hit is not None:
            return hit
        if "domain" not in body or body["domain"] is None:
            raise ApiError(422, "validation_failed", "domain is required")
        if not isinstance(body["domain"], str):
            raise ApiError(400, "malformed_request", "domain must be a string")
        dom = normalise_domain(body["domain"])
        d = store.dossiers.get(dom)
        if d is not None:
            resp, status = {"dossier_id": d["id"], "domain": dom, "state": d["state"]}, 200
        else:
            d = {"id": f"d_{store.next_dossier}", "domain": dom, "state": "building", "last_state": None,
                 "researched_at": None, "spent": 0, "spent_before": 0, "fields": blank_fields(),
                 "build_time": None, **new_dossier_extras()}
            store.next_dossier += 1
            store.dossiers[dom] = d
            store.start_build(d)
            resp, status = {"dossier_id": d["id"], "domain": dom, "state": "building"}, 202
        claim_store(uid, "POST", path, key, fp, resp, dossiers=[d], meta=True)
    return JSONResponse(resp, status_code=status)


def batch_view(b: dict) -> dict:
    return {"batch_id": b["id"], "state": "running" if b["running"] else "done", "budget_units": b["budget"],
            "spent_units": b["spent"],
            "dossiers": [{"domain": dom, "state": store.dossiers[dom]["state"]} for dom in b["domains"]]}


@app.post("/batches")
async def create_batch(request: Request):
    uid = auth(request)
    key = idem_key(request)
    body = await read_json_object(request)
    check_key_len(key)
    path = request.scope.get("raw_path", b"").decode() or request.url.path
    fp = canon({k: body[k] for k in ("domains", "budget_units") if k in body})
    with store.lock:
        hit = claim_lookup(uid, "POST", path, key, fp)
        if hit is not None:
            return hit
        doms = body.get("domains")
        if doms is None:
            raise ApiError(422, "validation_failed", "domains is required")
        if not isinstance(doms, list) or any(not isinstance(x, str) for x in doms):
            raise ApiError(400, "malformed_request", "domains must be an array of strings")  # R43
        if not 1 <= len(doms) <= 50:
            raise ApiError(422, "validation_failed", "domains must hold 1 to 50 entries")
        norm = [normalise_domain(x) for x in doms]
        if len(set(norm)) != len(norm):
            raise ApiError(422, "validation_failed", "duplicate domains")
        bu = body.get("budget_units")
        if bu is None or isinstance(bu, bool) or not isinstance(bu, int) or not 1 <= bu <= 100000:  # R42
            raise ApiError(422, "validation_failed", "budget_units must be an integer from 1 to 100000")
        b = {"id": f"b_{store.next_batch}", "owner": uid, "budget": bu, "spent": 0, "reserved": 0, "domains": norm,
             "running": []}
        store.next_batch += 1
        store.batches[b["id"]] = b
        created = []
        for dom in norm:
            if dom in store.dossiers:
                continue  # existing dossier: not researched by the batch, costs nothing
            d = {"id": f"d_{store.next_dossier}", "domain": dom, "state": "building", "last_state": None,
                 "researched_at": None, "spent": 0, "spent_before": 0, "fields": blank_fields(),
                 "build_time": None, **new_dossier_extras()}
            store.next_dossier += 1
            store.dossiers[dom] = d
            b["running"].append(dom)
            store.start_build(d, batch=b)
            created.append(d)
        resp = batch_view(b)
        claim_store(uid, "POST", path, key, fp, resp, dossiers=created, meta=True, batches=[b])
    return JSONResponse(resp, status_code=202)


@app.get("/batches/{batch_id}")
async def get_batch(batch_id: str, request: Request):
    uid = auth(request)
    with store.lock:
        b = store.batches.get(batch_id)
        if b is None or b["owner"] != uid:
            raise ApiError(404, "not_found", "no such batch")
        return batch_view(b)


@app.post("/dossiers/{domain}/refresh")
async def refresh(domain: str, request: Request):
    uid = auth(request)
    key = idem_key(request)
    check_key_len(key)
    path = request.scope.get("raw_path", b"").decode() or request.url.path
    with store.lock:
        hit = claim_lookup(uid, "POST", path, key, "")
        if hit is not None:
            return hit
        dom = normalise_domain(domain)
        d = store.dossiers.get(dom)
        if d is None:
            raise ApiError(404, "not_found", "no such dossier")
        if d["state"] != "building":
            store.start_build(d)
        resp = {"dossier_id": d["id"], "domain": dom, "state": "building"}
        claim_store(uid, "POST", path, key, "", resp)
    return JSONResponse(resp, status_code=202)


STATIC = os.path.join(os.path.dirname(__file__), "static")
_assets = {}


def _asset(name: str) -> bytes:
    if name not in _assets:
        with open(os.path.join(STATIC, name), "rb") as fh:
            _assets[name] = fh.read()
    return _assets[name]


def shell() -> Response:
    return Response(_asset("index.html"), media_type="text/html; charset=utf-8", headers={"Cache-Control": "no-cache"})


@app.get("/static/{name}")
async def static_file(name: str):
    if name not in ("app.js", "app.css"):
        raise ApiError(404, "not_found", "no such asset")
    mt = "text/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8"
    return Response(_asset(name), media_type=mt, headers={"Cache-Control": "no-cache"})


for _route in ("/", "/login", "/signup", "/contested"):
    app.add_api_route(_route, lambda: shell(), methods=["GET"], include_in_schema=False)


@app.get("/dossiers/{domain}/evidence")
async def evidence_page(domain: str):
    return shell()


def parse_as_of(raw: str) -> tuple[str, datetime]:
    """R30: an unencoded '+' arrives as a space exactly where '+' belongs before hh:mm."""
    v = re.sub(r"^(\d{4}-\d\d-\d\d[Tt]\d\d:\d\d:\d\d(?:\.\d+)?) (\d\d:\d\d)$", r"\1+\2", raw)
    return v, parse_rfc3339(v)


def _t(iso: str) -> datetime:
    return datetime.fromisoformat(iso)


def _ready_at(d: dict, as_of: datetime):
    pick = None
    for b in d["builds"]:  # build order; the last of equal instants wins
        if b["outcome"] == "ready" and _t(b["time"]) <= as_of:
            pick = b
    return pick


@app.get("/dossiers/{domain}")
async def get_dossier(domain: str, request: Request):
    if "text/html" in request.headers.get("accept", "").lower():
        return shell()  # browser route: the page itself authenticates against the JSON API
    auth(request)
    dom = normalise_domain(domain)
    raw = request.query_params.getlist("as_of")
    as_of = parse_as_of(raw[0])[1] if raw else None
    with store.lock:
        d = store.dossiers.get(dom)
        if d is None:
            raise ApiError(404, "not_found", "no such dossier")
        if as_of is None:
            return dossier_view(d)
        b = _ready_at(d, as_of)
        if b is None:
            raise ApiError(404, "not_found", "no ready build at that time")
        spent = sum(x["spend"] for x in d["builds"] if _t(x["time"]) <= as_of)
        return {"dossier_id": d["id"], "domain": d["domain"], "state": "ready", "researched_at": b["time"],
                "spent_units": spent, "fields": copy.deepcopy(b["fields"])}


@app.get("/dossiers/{domain}/values")
async def dossier_values(domain: str, request: Request):
    auth(request)
    dom = normalise_domain(domain)
    ta = request.query_params.getlist("true_at")
    true_at = valid_date(ta[0]) if ta else None
    if not true_at:
        raise ApiError(422, "validation_failed", "true_at must be a YYYY-MM-DD date")
    raw = request.query_params.getlist("as_of")
    if raw:
        as_of_s, as_of = parse_as_of(raw[0])
    else:
        as_of = store.now()
        as_of_s = as_of.astimezone(timezone.utc).isoformat()
    with store.lock:
        d = store.dossiers.get(dom)
        if d is None:
            raise ApiError(404, "not_found", "no such dossier")
        ready = [b for b in d["builds"] if b["outcome"] == "ready" and _t(b["time"]) <= as_of]
        if not ready:
            raise ApiError(404, "not_found", "no ready build at that time")
        versions: dict[str, list] = {}
        for b in ready:
            for url, pg in b["pages"].items():
                versions.setdefault(url, []).append((pg["true_from"], pg["cands"]))
        held = holding_candidates(versions, true_at)
    fields = {}
    for f in FIELD8:
        if f == "executives":
            fo = build_exec([c for c in held if c["field"] == "executives"])
        elif f == "investors":
            fo = build_investors([c for c in held if c["field"] == "investors"])
        else:
            fo = build_field([c for c in held if c["field"] == f])
        fields[f] = {"value": fo["value"], "true_from": fo["true_from"], "citations": fo["citations"]}
    return {"domain": dom, "true_at": true_at, "as_of": as_of_s, "fields": fields}


@app.get("/dossiers/{domain}/history")
async def dossier_history(domain: str, request: Request):
    auth(request)
    dom = normalise_domain(domain)
    with store.lock:
        d = store.dossiers.get(dom)
        if d is None:
            raise ApiError(404, "not_found", "no such dossier")
        return {"domain": dom, "fields": {f: copy.deepcopy(d["history"][f]) for f in FIELD8}}


@app.get("/changes")
async def changes_feed(request: Request):
    auth(request)
    since = _int_param(request, "since", 0, 0, None)
    limit = _int_param(request, "limit", 50, 1, 200)
    with store.lock:
        items = [copy.deepcopy(c) for c in store.changes if c["seq"] > since]
    return {"changes": items[:limit], "has_more": len(items) > limit}


def _int_param(request: Request, name: str, default: int, lo: int, hi: int | None) -> int:
    vals = request.query_params.getlist(name)
    if not vals:
        return default
    v = vals[0]
    if not re.fullmatch(r"[0-9]+", v, re.ASCII):
        raise ApiError(422, "validation_failed", f"{name} must be a decimal integer")
    n = int(v)
    if n < lo or (hi is not None and n > hi):
        raise ApiError(422, "validation_failed", f"{name} out of range")
    return n


@app.get("/dossiers")
async def list_dossiers(request: Request):
    auth(request)
    limit = _int_param(request, "limit", 50, 1, 200)
    offset = _int_param(request, "offset", 0, 0, None)
    qs = request.query_params.getlist("q")
    q = (qs[0] if qs else "").lower()
    with store.lock:
        items = []
        for dom in sorted(store.dossiers):
            d = store.dossiers[dom]
            ln = d["fields"]["legal_name"]["value"]
            if q and q not in dom.lower() and not (ln and q in ln.lower()):
                continue
            items.append({"dossier_id": d["id"], "domain": dom, "state": d["state"], "legal_name": ln,
                          "researched_at": d["researched_at"], "spent_units": d["spent"]})
    page = items[offset:offset + limit]
    return {"dossiers": page, "has_more": offset + limit < len(items)}
