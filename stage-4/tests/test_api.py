"""API tests (ledger L10-L16, L40-L53, L60-L74). Needs the mock web at MOCK (default localhost:8090)."""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
os.environ.setdefault("NIMBLE_API_KEY", "x")
os.environ["NIMBLE_BASE_URL"] = MOCK + "/nimble"
import pytest
from fastapi.testclient import TestClient
from app.main import app

ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}


def mock(path, body=None, method=None):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode() if body is not None else None,
                               headers=ADMIN, method=method or ("POST" if body is not None else "GET"))
    with urllib.request.urlopen(r) as x:
        t = x.read()
        return json.loads(t) if t else None


try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
except Exception:
    pytest.skip("mock web not running", allow_module_level=True)

FX = {"now": "2026-03-01T09:00:00+00:00", "users": [
    {"id": "u_ada", "email": "ada@example.com", "password": "correct horse", "display_name": "Ada"},
    {"id": "u_bob", "email": "bob@example.com", "password": "correct horse", "display_name": "Bob"}]}
D = "halvorsen-robotics.test"


def _drain():
    """Wait until no build thread of the service is still running (no stray provider calls)."""
    from app.main import store
    end = time.time() + 30
    while time.time() < end:
        with store.lock:
            if store.active == 0:
                return
        time.sleep(0.1)


@pytest.fixture()
def c():
    _drain()
    mock("/_mock/reset", {"epoch": 0})
    cl = TestClient(app)
    assert cl.post("/_test/reset", json=FX).status_code == 204  # cancels running builds
    yield cl
    cl.post("/_test/reset", json=FX)
    _drain()
    mock("/_mock/reset", {"epoch": 0})  # clears faults


def login(c, who="ada"):
    r = c.post("/auth/login", json={"email": f"{who}@example.com", "password": "correct horse"})
    assert r.status_code == 200
    return {"Authorization": "Bearer " + r.json()["token"]}


def wait_ready(c, h, dom=D, t=20):
    end = time.time() + t
    while time.time() < end:
        r = c.get(f"/dossiers/{dom}", headers=h).json()
        if r["state"] != "building":
            return r
        time.sleep(0.2)
    raise AssertionError("build did not finish")


def err(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code


def test_health_and_unknown(c):
    assert c.get("/health").json() == {"status": "ok"}
    err(c.get("/nope"), 404, "not_found")


def test_auth(c):
    r = c.post("/auth/signup", json={"email": "n@x.co", "password": "longenough", "display_name": "N"})
    assert r.status_code == 201 and set(r.json()) == {"user_id", "display_name", "token"}
    err(c.post("/auth/signup", json={"email": "n@x.co", "password": "longenough", "display_name": "N"}), 409, "email_taken")
    err(c.post("/auth/signup", json={"email": "bad", "password": "longenough", "display_name": "N"}), 422, "validation_failed")
    err(c.post("/auth/signup", json={"email": "m@x.co", "password": "short", "display_name": "N"}), 422, "validation_failed")
    err(c.post("/auth/signup", json={"email": "m@x.co", "password": "longenough", "display_name": ""}), 422, "validation_failed")
    err(c.post("/auth/signup", json={"email": "m@x.co", "password": "longenough", "display_name": "x" * 101}), 422, "validation_failed")
    err(c.post("/auth/signup", content=b"{bad"), 400, "malformed_request")
    r = c.post("/auth/login", json={"email": "ada@example.com", "password": "correct horse"})
    assert r.status_code == 200 and r.json()["user_id"] == "u_ada"
    err(c.post("/auth/login", json={"email": "ada@example.com", "password": "nope nope"}), 401, "unauthenticated")
    err(c.post("/auth/login", json={"email": "who@example.com", "password": "nope nope"}), 401, "unauthenticated")
    err(c.get("/dossiers"), 401, "unauthenticated")
    err(c.get("/dossiers", headers={"Authorization": "bearer x"}), 401, "unauthenticated")
    err(c.post("/dossiers", json={"domain": D}), 401, "unauthenticated")  # 401 beats missing key


def test_reset_dup_email(c):
    fx = {**FX, "users": FX["users"] + [{"id": "u_x", "email": "ADA@example.com", "password": "correct horse", "display_name": "X"}]}
    err(c.post("/_test/reset", json=fx), 422, "validation_failed")
    h = login(c)  # state unchanged
    assert h


def test_clock(c):
    err(c.post("/_test/clock", json={"now": "2026-02-01T00:00:00+00:00"}), 422, "validation_failed")
    err(c.post("/_test/clock", json={"now": "2026-03-02T00:00:00"}), 422, "validation_failed")
    assert c.post("/_test/clock", json={"now": "2026-03-02T10:00:00+02:00"}).status_code == 204
    h = login(c)
    c.post("/dossiers", headers={**h, "Idempotency-Key": "a"}, json={"domain": D})
    assert wait_ready(c, h)["researched_at"] == "2026-03-02T10:00:00+02:00"


@pytest.mark.parametrize("raw,ok", [("Acme-Robotics.TEST.", True), (" WWW.Acme.TEST. ", True), ("www.www.x.test", True),
                                      ("a", False), ("-a.test", False), ("a" * 64 + ".test", False), ("http://a.test", False),
                                      ("a.test/x", False), ("a.test:80", False), ("a_b.test", False)])
def test_domain_validation(c, raw, ok):
    h = login(c)
    r = c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": raw})
    if ok:
        assert r.status_code == 202
    else:
        err(r, 422, "validation_failed")


def test_wrong_types_and_missing(c):
    h = login(c)
    k = {**h, "Idempotency-Key": "k"}
    err(c.post("/dossiers", headers=k, json={"domain": 5}), 400, "malformed_request")
    err(c.post("/dossiers", headers=k, content=b""), 400, "malformed_request")
    err(c.post("/dossiers", headers=k, json=[1]), 400, "malformed_request")
    err(c.post("/dossiers", headers=k, json={}), 422, "validation_failed")
    err(c.post("/dossiers", headers=h, json={"domain": D}), 400, "missing_idempotency_key")
    err(c.post("/dossiers", headers={**h, "Idempotency-Key": "x" * 256}, json={"domain": D}), 422, "validation_failed")


def test_build_idempotency_and_costs(c):
    h = login(c)
    k = {**h, "Idempotency-Key": "k1"}
    r = c.post("/dossiers", headers=k, json={"domain": "WWW." + D.upper() + "."})
    assert r.status_code == 202 and r.json()["domain"] == D and r.json()["state"] == "building"
    first = r.json()
    r2 = c.post("/dossiers", headers=k, json={"domain": "WWW." + D.upper() + ".", "extra": 1})
    assert r2.status_code == 200 and r2.json() == first
    err(c.post("/dossiers", headers=k, json={"domain": "other.test"}), 409, "idempotency_key_reuse")
    err(c.post("/dossiers", headers=k, json={"domain": 5}), 409, "idempotency_key_reuse")
    # different key, same domain: existing dossier -> 200, no build
    r3 = c.post("/dossiers", headers={**h, "Idempotency-Key": "k2"}, json={"domain": D})
    assert r3.status_code == 200 and r3.json()["dossier_id"] == first["dossier_id"]
    d = wait_ready(c, h)
    assert d["state"] == "ready" and d["researched_at"] == "2026-03-01T09:00:00+00:00"
    log = mock("/_mock/log")["calls"]
    assert sum(x["cost"] for x in log) == d["spent_units"] <= 80
    doms = [x for x in log if x["method"] == "search" and x["query"] == D]
    assert len(doms) == 1
    assert all(x["method"] != "search" or x["depth"] == "lite" for x in log)
    # replay after completion returns the original body, no provider calls
    n = len(log)
    r4 = c.post("/dossiers", headers=k, json={"domain": "WWW." + D.upper() + "."})
    assert r4.status_code == 200 and r4.json() == first
    assert len(mock("/_mock/log")["calls"]) == n
    # reads make no provider calls; all six fields present
    c.get(f"/dossiers/{D}", headers=h)
    c.get("/dossiers", headers=h)
    assert len(mock("/_mock/log")["calls"]) == n
    assert list(d["fields"]) == ["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total", "executives", "investors"]
    for f in d["fields"].values():
        assert (f["status"] in ("known", "contested")) == (f["value"] is not None) == bool(f["citations"])
    # other user sees the same dossier and may reuse the key string independently
    hb = login(c, "bob")
    assert c.get(f"/dossiers/{D}", headers=hb).status_code == 200


def test_refresh(c):
    h = login(c)
    err(c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "r"}), 404, "not_found")
    c.post("/dossiers", headers={**h, "Idempotency-Key": "a"}, json={"domain": D})
    d1 = wait_ready(c, h)
    err(c.post(f"/dossiers/{D}/refresh", headers=h), 400, "missing_idempotency_key")
    r = c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "a"}, json={"junk": 1})
    assert r.status_code == 202 and r.json()["state"] == "building"  # same key as POST /dossiers: a different request
    r2 = c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "b"})
    assert r2.status_code == 202 and r2.json() == r.json()  # while building: no second build
    r3 = c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "a"})
    assert r3.status_code == 200 and r3.json() == r.json()
    d2 = wait_ready(c, h)
    assert d2["spent_units"] > d1["spent_units"] and d2["spent_units"] <= 2 * 80
    assert d2["spent_units"] - d1["spent_units"] <= 80


def test_list(c):
    h = login(c)
    for i, d in enumerate(["quillmate.test", D, "windrush-bakery.test"]):
        c.post("/dossiers", headers={**h, "Idempotency-Key": f"k{i}"}, json={"domain": d})
    for d in ["quillmate.test", D, "windrush-bakery.test"]:
        wait_ready(c, h, d)
    r = c.get("/dossiers", headers=h).json()
    assert [x["domain"] for x in r["dossiers"]] == sorted(["quillmate.test", D, "windrush-bakery.test"]) and r["has_more"] is False
    assert set(r["dossiers"][0]) == {"dossier_id", "domain", "state", "legal_name", "researched_at", "spent_units"}
    r = c.get("/dossiers?limit=2", headers=h).json()
    assert len(r["dossiers"]) == 2 and r["has_more"] is True
    assert c.get("/dossiers?offset=9", headers=h).json() == {"dossiers": [], "has_more": False}
    assert [x["domain"] for x in c.get("/dossiers?q=HALVORSEN", headers=h).json()["dossiers"]] == [D]
    assert len(c.get("/dossiers?q=", headers=h).json()["dossiers"]) == 3
    for q in ["limit=0", "limit=201", "limit=abc", "limit=1e9", "limit=4.0", "limit=%2B4", "offset=-1", "limit="]:
        err(c.get("/dossiers?" + q, headers=h), 422, "validation_failed")
    err(c.get("/dossiers/not_a_domain", headers=h), 422, "validation_failed")
    err(c.get("/dossiers/unknown.test", headers=h), 404, "not_found")


def test_provider_failures(c):
    h = login(c)
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search", "extract", "research"], "mode": "error"})
    r = c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    assert r.status_code == 202
    d = wait_ready(c, h)
    assert d["state"] == "failed" and d["spent_units"] == 0
    assert all(f["status"] == "unknown" for f in d["fields"].values())
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search", "extract", "research"], "mode": "none"})
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search", "extract", "research"], "mode": "throttle"})
    c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "r"})
    d = wait_ready(c, h)
    assert d["state"] == "ready" and d["spent_units"] <= 80
    assert d["fields"]["ceo"]["status"] == "known"


def test_export_import(c):
    h = login(c)
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    d = wait_ready(c, h)
    ex = c.get("/_test/export").json()
    assert ex["track"] == "dossier" and ex["format_version"] == 1
    n = len(mock("/_mock/log")["calls"])
    c.post("/_test/reset", json=FX)
    err(c.get(f"/dossiers/{D}", headers=h), 401, "unauthenticated")
    assert c.post("/_test/import", json=ex).status_code == 204
    assert c.post("/_test/import", json=ex).status_code == 204
    assert c.get(f"/dossiers/{D}", headers=h).json() == d  # token still valid, data identical
    r = c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    assert r.status_code == 200 and r.json()["state"] == "building"
    assert len(mock("/_mock/log")["calls"]) == n
    assert c.get("/_test/export").json() == ex
    assert login(c)  # hashed-password login works after import
    for bad in ({**ex, "track": "x"}, {**ex, "format_version": 2}, {"track": "dossier", "format_version": 1}, {**ex, "state": {"x": 1}}):
        err(c.post("/_test/import", json=bad), 422, "validation_failed")
    err(c.post("/_test/import", content=b"{"), 400, "malformed_request")
    assert c.get(f"/dossiers/{D}", headers=h).status_code == 200


def test_reset_midbuild_and_export_midbuild(c):
    h = login(c)
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "delay", "seconds": 2})
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    ex = c.get("/_test/export").json()
    ds = ex["state"]["dossiers"][0]
    assert ds["state"] == "failed" and all(f["status"] == "unknown" for f in ds["fields"].values())
    c.post("/_test/reset", json=FX)
    time.sleep(5)
    h = login(c)
    err(c.get(f"/dossiers/{D}", headers=h), 404, "not_found")
    assert c.get("/dossiers", headers=h).json()["dossiers"] == []


def test_concurrent(c):
    from concurrent.futures import ThreadPoolExecutor
    h = login(c)
    def one(i):
        return c.post("/dossiers", headers={**h, "Idempotency-Key": f"k{i % 5}"}, json={"domain": D}).status_code
    with ThreadPoolExecutor(30) as ex:
        codes = list(ex.map(one, range(60)))
    assert codes.count(202) == 1 and set(codes) <= {200, 202}
    d = wait_ready(c, h)
    assert sum(x["cost"] for x in mock("/_mock/log")["calls"]) == d["spent_units"]


def test_build_deadline_slow_provider(c, monkeypatch):
    """L62: with a slow provider the build still ends by HARD_END (+ small slack), never hangs."""
    from app import engine
    monkeypatch.setattr(engine, "HARD_END", 4.0)
    monkeypatch.setattr(engine, "NO_NEW_CALLS", 3.0)
    monkeypatch.setattr(engine, "MIN_WAIT", 0.5)
    h = login(c)
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search", "research", "extract"], "mode": "delay", "seconds": 10})
    t0 = time.time()
    r = c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    assert r.status_code == 202
    d = wait_ready(c, h, t=30)
    assert time.time() - t0 < 12
    assert d["state"] in ("ready", "failed")
    assert d["spent_units"] <= 80


def test_extracts_run_in_parallel(c, monkeypatch):
    h = login(c)
    mock("/_mock/faults", {"provider": "nimble", "methods": ["extract"], "mode": "delay", "seconds": 1})
    t0 = time.time()
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    d = wait_ready(c, h)
    n = sum(1 for x in mock("/_mock/log")["calls"] if x["method"] == "extract")
    assert n >= 4 and time.time() - t0 < n  # sequential would take >= n seconds
    assert d["state"] == "ready"


# ---------------------------------------------------------------- stage 2: candidates, selection, upgrade
def test_candidates_shape_and_selection(c):
    from app.select import rank_key
    h = login(c)
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    d = wait_ready(c, h)
    retrieved = d["researched_at"]
    for name, f in d["fields"].items():
        if name in ("executives", "investors"):
            continue  # separate tests
        cands = f["candidates"]
        if not cands:
            assert f["status"] == "unknown" and f["value"] is None and f["citations"] == []
            continue
        assert [x["selected"] for x in cands] == [True] + [False] * (len(cands) - 1)
        assert cands == sorted(cands, key=rank_key)
        assert f["value"] == cands[0]["value"]
        assert f["citations"] == [{"url": x["url"], "excerpt": x["excerpt"], "provider": x["provider"]}
                                  for x in cands if x["value"] == f["value"]]
        assert f["status"] == ("contested" if len({repr(x["value"]) for x in cands}) > 1 else "known")
        assert len({(x["url"], repr(x["value"])) for x in cands}) == len(cands)
        for x in cands:
            assert x["kind"] in ("own", "filing", "news", "aggregator") and x["retrieved_at"] == retrieved
    # unchanged corpus -> identical candidates on rebuild
    c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "r"})
    d2 = wait_ready(c, h)
    assert d2["fields"] == d["fields"]


def test_select_rules():
    from app.select import build_field, page_kind, parse_published, published_out
    mk = lambda v, url, kind, pub=None, prov="nimble": dict(value=v, url=url, excerpt="e", provider=prov, kind=kind,
                                                            published_at=pub, retrieved_at="t")
    # authority beats recency; own/filing tie broken by recency
    f = build_field([mk("A", "https://x/1", "aggregator", "2030-01-01T00:00:00+00:00"),
                     mk("B", "https://x/2", "filing", "2020-01-01T00:00:00+00:00"),
                     mk("C", "https://x/3", "news", "2029-01-01T00:00:00+00:00")])
    assert f["value"] == "B" and f["status"] == "contested" and f["candidates"][0]["selected"]
    assert [x["value"] for x in f["candidates"]] == ["B", "C", "A"]
    # no publication time ranks below dated; instant comparison across offsets
    f = build_field([mk(1, "https://x/a", "news", None), mk(2, "https://x/b", "news", "2026-01-01T01:00:00+02:00"),
                     mk(3, "https://x/c", "news", "2025-12-31T23:30:00+00:00")])
    assert [x["value"] for x in f["candidates"]] == [3, 2, 1]
    # url by code point, then value numerically
    f = build_field([mk(10, "https://x/b", "own"), mk(9, "https://x/b", "own"), mk(5, "https://x/\U0001F600", "own"),
                     mk(7, "https://x/\uffff", "own")])
    assert [x["value"] for x in f["candidates"]] == [9, 10, 7, 5]
    assert build_field([])["status"] == "unknown"
    same = build_field([mk("V", "https://x/1", "own"), mk("V", "https://x/2", "news")])
    assert same["status"] == "known" and len(same["citations"]) == 2
    assert page_kind({}, "https://www.acme.test/x", "acme.test") == "own"
    assert page_kind({"Kind": "bogus"}, "https://wire.test/x", "acme.test") == "aggregator"
    assert page_kind({"Kind": " news "}, "https://acme.test/x", "acme.test") == "news"
    assert published_out("2026-02-20T00:00:00Z") == "2026-02-20T00:00:00+00:00"
    assert parse_published("2026-02-20") is None and parse_published("2026-02-30T00:00:00Z") is None
    assert parse_published("2026-02-20T00:00:00") is None


def test_upgrade_from_stage1_export(c):
    fx = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "stage1_export.json")))
    n = len(mock("/_mock/log")["calls"])
    assert c.post("/_test/import", json=fx["export"]).status_code == 204
    h = {"Authorization": "Bearer " + fx["token"]}  # pre-upgrade session survives
    r = c.get("/dossiers", headers=h).json()["dossiers"]
    assert [x["domain"] for x in r] == ["halvorsen-robotics.test", "pemberton-analytics.test"]
    d = c.get(f"/dossiers/{D}", headers=h).json()
    old = [x for x in fx["export"]["state"]["dossiers"] if x["domain"] == D][0]
    for name, f in d["fields"].items():
        if name in ("executives", "investors"):
            assert f["value"] is None and f["candidates"] == []
            continue
        o = old["fields"][name]
        assert f["value"] == o["value"] and f["status"] == o["status"]
        key = lambda x: x["url"]
        assert sorted(f["citations"], key=key) == sorted(o["citations"], key=key)
        assert [x["url"] for x in f["citations"]] == sorted(x["url"] for x in o["citations"])  # null kind ranks as aggregator: url order
        assert len(f["candidates"]) == len(o["citations"])
        for cd in f["candidates"]:
            assert cd["kind"] is None and cd["published_at"] is None and cd["retrieved_at"] == old["researched_at"]
    assert d["researched_at"] == old["researched_at"] and d["spent_units"] == old["spent"]
    assert len(mock("/_mock/log")["calls"]) == n  # no provider call
    # stored idempotent response replays after import
    r = c.post("/dossiers", headers={**h, "Idempotency-Key": "k0"}, json={"domain": D})
    assert r.status_code == 200
    # stage-2 round trip keeps candidates unchanged
    ex = c.get("/_test/export").json()
    c.post("/_test/reset", json=FX)
    assert c.post("/_test/import", json=ex).status_code == 204
    assert c.get(f"/dossiers/{D}", headers=h).json() == d
    assert c.get("/_test/export").json() == ex
    # next completed build replaces imported candidates
    c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "new"})
    d3 = wait_ready(c, h)
    assert all(cd["kind"] is not None for f in d3["fields"].values() for cd in f["candidates"])


def test_permanent_rate_limit_costs_only_served_calls(c):
    """M2-08/R17/I26: 429 costs 0 and is retried (4 attempts, >=1.1s apart); spent_units == mock cost."""
    h = login(c)
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search", "extract", "research"], "mode": "rate_limit"})
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    d = wait_ready(c, h, t=60)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == sum(x["cost"] for x in log) <= 80
    assert all(x["cost"] == 0 for x in log if x["status"] == 429)
    assert sum(1 for x in log if x["method"] == "search" and x["query"] == D and x["status"] == 200) == 1


def test_stage1_import_skips_unsupported_excerpts(c):
    fx = json.load(open(os.path.join(os.path.dirname(__file__), "fixtures", "stage1_export.json")))
    ex = json.loads(json.dumps(fx["export"]))
    dos = [x for x in ex["state"]["dossiers"] if x["domain"] == D][0]
    dos["fields"]["ceo"]["citations"].append({"url": "https://x.test/1", "excerpt": "Nothing about the chief here.", "provider": "nimble"})
    dos["fields"]["founded_year"]["citations"][0]["excerpt"] = "Halvorsen Robotics was founded in 1999."  # supports 1999, not the value
    assert c.post("/_test/import", json=ex).status_code == 204
    h = {"Authorization": "Bearer " + fx["token"]}
    d = c.get(f"/dossiers/{D}", headers=h).json()
    assert all(x["url"] != "https://x.test/1" for x in d["fields"]["ceo"]["candidates"])
    assert d["fields"]["ceo"]["status"] == "known"
    f = d["fields"]["founded_year"]
    assert f["candidates"] == [] and f["status"] == "unknown" and f["value"] is None  # no supported candidate left


def test_partial_extract_429_refunded_and_retried(c, monkeypatch):
    """Reviewer defect: partial extract results. 429'd URLs cost 0 and are retried; spent == mock cost; pages not lost."""
    h = login(c)
    mock("/_mock/weather", {"on": True})  # n-th call 429 per traits.json rate_limit (nimble 0.1): partial extract results
    c.post("/dossiers", headers={**h, "Idempotency-Key": "k"}, json={"domain": D})
    d = wait_ready(c, h, t=60)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == sum(x["cost"] for x in log) <= 80
    answered = {u for x in log if x["method"] == "extract" and x["status"] == 200 for u in x["urls"]}
    cited = {cd["url"] for f in d["fields"].values() for cd in f["candidates"]}
    assert cited <= answered | {x["url"] for x in log if x["method"] == "search" for x in x["served"]}
    mock("/_mock/weather", {"on": False})
    # reference build without faults finds the same candidates (no page lost to a 429)
    mock("/_mock/reset", {"epoch": 0})
    c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "r"})
    d2 = wait_ready(c, h)
    assert d2["fields"] == d["fields"]
