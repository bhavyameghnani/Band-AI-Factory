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
from .select import build_field, from_stage1_field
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
    return {f: build_field([]) for f in FIELDS}


class Store:
    def __init__(self):
        self.lock = threading.RLock()
        self.gen = 0
        self.active = 0  # builds currently running or queued in the pool
        self.clock = None
        self.pool = ThreadPoolExecutor(max_workers=8)
        self.clear()

    def clear(self):
        self.users = {}
        self.emails = {}
        self.tokens = {}
        self.dossiers = {}
        self.idem = {}
        self.next_dossier = 1

    def now(self) -> datetime:
        return self.clock if self.clock is not None else datetime.now(timezone.utc)

    # -------- builds
    def start_build(self, d: dict):
        d["state"] = "building"
        d["spent_before"] = d["spent"]
        d["build_time"] = self.now().isoformat()
        ctx = BuildCtx(self, d, self.gen)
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
    def __init__(self, store: Store, d: dict, gen: int):
        self.store, self.d, self.gen = store, d, gen
        self.domain = d["domain"]
        self.build_time = d["build_time"]

    def cancelled(self) -> bool:
        return self.store.gen != self.gen

    def charge(self, units: int):
        with self.store.lock:
            if not self.cancelled():
                self.d["spent"] += units

    def finish(self, ready: bool, fields):
        with self.store.lock:
            if self.cancelled():
                return
            d = self.d
            if ready and fields is not None:
                d["fields"] = fields
                d["researched_at"] = self.build_time
                d["state"] = d["last_state"] = "ready"
            else:
                d["state"] = d["last_state"] = "failed"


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
    return Response(status_code=204)


@app.post("/_test/clock")
async def set_clock(request: Request):
    body = await read_json_object(request)
    now = parse_rfc3339(body.get("now"))
    with store.lock:
        if now < store.now():
            raise ApiError(422, "validation_failed", "clock cannot move backwards")
        store.clock = now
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
            })
        state = {
            "users": copy.deepcopy(list(store.users.values())),
            "tokens": dict(store.tokens),
            "dossiers": dossiers,
            "idempotency": [{"user": k[0], "method": k[1], "path": k[2], "key": k[3], "fp": v["fp"],
                             "body": copy.deepcopy(v["body"])} for k, v in store.idem.items()],
            "next_dossier": store.next_dossier,
            "schema": 2,
        }
        return {"track": "dossier", "format_version": 1, "state": json.loads(json.dumps(state))}


def _bad_state(msg="invalid state"):
    return ApiError(422, "validation_failed", msg)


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
            if not isinstance(d["spent"], int) or set(d["fields"]) != set(FIELDS):
                raise _bad_state()
            if d["researched_at"] is not None:
                parse_rfc3339(d["researched_at"])
            dom = normalise_domain(d["domain"])
            fields = {}
            for f in FIELDS:
                fv = d["fields"][f]
                if fv["status"] not in ("known", "unknown", "contested") or not isinstance(fv["citations"], list):
                    raise _bad_state()
                if "candidates" in fv:  # stage-2 state
                    if not isinstance(fv["candidates"], list):
                        raise _bad_state()
                    for c in fv["candidates"]:
                        for k in ("value", "url", "excerpt", "provider", "kind", "published_at", "retrieved_at",
                                  "selected"):
                            if k not in c:
                                raise _bad_state()
                    fields[f] = copy.deepcopy(fv)
                else:  # stage-1 export: candidates derive from the stored citations
                    fields[f] = from_stage1_field(fv, d["researched_at"], dom, f)
            d = {**d, "fields": fields}
            dossiers[dom] = {"id": d["id"], "domain": dom, "state": d["state"], "last_state": d.get("last_state"),
                             "researched_at": d["researched_at"], "spent": d["spent"], "spent_before": d["spent"],
                             "fields": d["fields"], "build_time": None}
        idem = {}
        for r in st["idempotency"]:
            if r["user"] not in users:
                raise _bad_state()
            idem[(r["user"], r["method"], r["path"], r["key"])] = {"fp": r["fp"], "body": copy.deepcopy(r["body"])}
        nd = st["next_dossier"]
        if not isinstance(nd, int):
            raise _bad_state()
    except ApiError:
        raise
    except Exception:
        raise _bad_state()
    return {"users": users, "emails": emails, "tokens": dict(tokens), "dossiers": dossiers, "idem": idem,
            "next_dossier": nd}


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
    return {"user_id": uid, "display_name": rec["display_name"], "token": tok}


# ------------------------------------------------------------------ dossiers
def claim_lookup(uid, method, path, key, fp):
    rec = store.idem.get((uid, method, path, key))
    if rec is None:
        return None
    if rec["fp"] != fp:
        raise ApiError(409, "idempotency_key_reuse", "key already used with a different request")
    return JSONResponse(copy.deepcopy(rec["body"]), status_code=200)


def claim_store(uid, method, path, key, fp, body):
    store.idem[(uid, method, path, key)] = {"fp": fp, "body": copy.deepcopy(body)}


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
                 "build_time": None}
            store.next_dossier += 1
            store.dossiers[dom] = d
            store.start_build(d)
            resp, status = {"dossier_id": d["id"], "domain": dom, "state": "building"}, 202
        claim_store(uid, "POST", path, key, fp, resp)
    return JSONResponse(resp, status_code=status)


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


@app.get("/dossiers/{domain}")
async def get_dossier(domain: str, request: Request):
    if "text/html" in request.headers.get("accept", "").lower():
        return shell()  # browser route: the page itself authenticates against the JSON API
    auth(request)
    dom = normalise_domain(domain)
    with store.lock:
        d = store.dossiers.get(dom)
        if d is None:
            raise ApiError(404, "not_found", "no such dossier")
        return dossier_view(d)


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
