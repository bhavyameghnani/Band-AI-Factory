"""Stage-4 S4-C: batches, shared budget, concurrency (M4-30..M4-35, R42..R44, I44). Needs the mock web."""
import json, os, sys, time, urllib.request
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
os.environ.setdefault("NIMBLE_API_KEY", "x")
os.environ["NIMBLE_BASE_URL"] = MOCK + "/nimble"
import pytest
from fastapi.testclient import TestClient
from app.main import app

ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}


def mock(path, body=None):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode() if body is not None else None, headers=ADMIN,
                               method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r) as x:
        t = x.read()
        return json.loads(t) if t else None


try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
except Exception:
    pytest.skip("mock web not running", allow_module_level=True)

FX = {"now": "2026-03-01T09:00:00+00:00", "users": [
    {"id": "u_a", "email": "a@b.co", "password": "correct horse", "display_name": "A"},
    {"id": "u_b", "email": "b@b.co", "password": "correct horse", "display_name": "B"}]}
D1, D2, D3 = "halvorsen-robotics.test", "quillmate.test", "larkspur-health.test"


def tok(c, who):
    return {"Authorization": "Bearer " + c.post("/auth/login", json={"email": f"{who}@b.co", "password": "correct horse"}).json()["token"]}


@pytest.fixture()
def c():
    mock("/_mock/reset", {"epoch": 0})
    cl = TestClient(app)
    assert cl.post("/_test/reset", json=FX).status_code == 204
    cl.ha, cl.hb = tok(cl, "a"), tok(cl, "b")
    return cl


def post(c, body, key=None, h=None, **kw):
    return c.post("/batches", headers={**(h or c.ha), "Idempotency-Key": key or f"k{time.time_ns()}"}, json=body, **kw)


def wait_done(c, bid, t=60):
    end = time.time() + t
    while time.time() < end:
        r = c.get(f"/batches/{bid}", headers=c.ha).json()
        if r["state"] == "done":
            return r
        time.sleep(0.2)
    raise AssertionError("batch did not finish")


def cost(log):
    return sum(x["cost"] for x in log)


def err(r, status, code):
    assert r.status_code == status, r.text
    assert r.json()["error"]["code"] == code


def test_validation(c):
    ok = {"domains": [D1], "budget_units": 100}
    err(c.post("/batches", headers=c.ha, json=ok), 400, "missing_idempotency_key")
    err(c.post("/batches", json=ok, headers={"Idempotency-Key": "k"}), 401, "unauthenticated")
    err(c.post("/batches", headers={**c.ha, "Idempotency-Key": "k"}, content=b"[1]"), 400, "malformed_request")
    err(c.post("/batches", headers={**c.ha, "Idempotency-Key": "x" * 256}, json=ok), 422, "validation_failed")
    for bad in ({"budget_units": 10}, {"domains": [], "budget_units": 10}, {"domains": [f"d{i}.test" for i in range(51)], "budget_units": 10},
                {"domains": ["bad domain"], "budget_units": 10}, {"domains": ["A.test", " www.a.test."], "budget_units": 10},
                {"domains": [D1]}, {"domains": [D1], "budget_units": 0}, {"domains": [D1], "budget_units": 100001},
                {"domains": [D1], "budget_units": "5"}, {"domains": [D1], "budget_units": True}, {"domains": [D1], "budget_units": 1.5},
                {"domains": [D1], "budget_units": 200.0}, {"domains": [D1], "budget_units": None}):
        err(post(c, bad), 422, "validation_failed")
    err(post(c, {"domains": D1, "budget_units": 10}), 400, "malformed_request")
    err(post(c, {"domains": [5], "budget_units": 10}), 400, "malformed_request")
    assert mock("/_mock/log")["calls"] == []  # nothing validated started a build
    assert post(c, {"domains": [f"d{i}.test" for i in range(50)], "budget_units": 1}).status_code == 202  # 50 ok, budget edge 1


def test_batch_flow_budget_replay_ownership(c):
    # existing dossier is listed but not researched
    assert c.post("/dossiers", headers={**c.ha, "Idempotency-Key": "pre"}, json={"domain": D3}).status_code == 202
    end = time.time() + 30
    while c.get(f"/dossiers/{D3}", headers=c.ha).json()["state"] == "building" and time.time() < end:
        time.sleep(0.2)
    pre_log = len(mock("/_mock/log")["calls"])
    body = {"domains": [D2, D3.upper(), "www." + D1], "budget_units": 500}
    r = post(c, body, key="bk")
    assert r.status_code == 202
    first = r.json()
    assert first["state"] == "running" and first["budget_units"] == 500 and first["spent_units"] == 0
    assert [x["domain"] for x in first["dossiers"]] == [D2, D3, D1]                      # order given, normalised
    assert first["dossiers"][1]["state"] == "ready"                                      # existing: current state, no build
    done = wait_done(c, first["batch_id"])
    log = mock("/_mock/log")["calls"][pre_log:]
    assert [x["state"] for x in done["dossiers"]] == ["ready"] * 3
    assert done["spent_units"] == cost(log) <= 500
    dossier_spend = sum(c.get(f"/dossiers/{d}", headers=c.ha).json()["spent_units"] for d in (D1, D2))
    assert dossier_spend == done["spent_units"]                                          # every unit also counts in its dossier
    assert not any(D3.split(".")[0] in (x["query"] or "") for x in log)                  # existing dossier not researched
    # replay: 200, original body, no calls; different body 409; other user 404; unknown 404
    n = len(mock("/_mock/log")["calls"])
    rp = post(c, body, key="bk")
    assert rp.status_code == 200 and rp.json() == first and len(mock("/_mock/log")["calls"]) == n
    err(post(c, {**body, "budget_units": 501}, key="bk"), 409, "idempotency_key_reuse")
    err(c.get(f"/batches/{first['batch_id']}", headers=c.hb), 404, "not_found")
    err(c.get("/batches/b_999", headers=c.ha), 404, "not_found")
    assert post(c, body, key="bk", h=c.hb).status_code == 202                             # keys are per user (all existing -> done at once)
    assert c.get(f"/batches/{first['batch_id']}", headers=c.ha).json()["state"] == "done"


def test_small_budget_is_a_hard_ceiling(c):
    r = post(c, {"domains": [D1, D2], "budget_units": 30})
    done = wait_done(c, r.json()["batch_id"])
    log = mock("/_mock/log")["calls"]
    assert done["spent_units"] == cost(log) <= 30
    assert all(x["state"] in ("ready", "failed") for x in done["dossiers"])
    # budget 1: at most one 1-unit call; builds end (ready, nothing known) and never exceed
    mock("/_mock/reset", {"epoch": 0})
    c.post("/_test/reset", json=FX)
    c.ha = tok(c, "a")
    r = post(c, {"domains": [D1], "budget_units": 1})
    done = wait_done(c, r.json()["batch_id"])
    log = mock("/_mock/log")["calls"]
    assert done["spent_units"] == cost(log) <= 1 and len(log) <= 1


def test_batch_budget_with_faults_spend_equals_mock_cost(c):
    mock("/_mock/weather", {"on": True})
    r = post(c, {"domains": [D1, D2, D3], "budget_units": 120})
    done = wait_done(c, r.json()["batch_id"], t=90)
    log = mock("/_mock/log")["calls"]
    assert done["spent_units"] == cost(log) <= 120
    for d in done["dossiers"]:
        assert c.get(f"/dossiers/{d['domain']}", headers=c.ha).json()["spent_units"] <= 80


def test_concurrent_identical_batch_posts_create_one_batch(c):
    body = {"domains": [D1, D2], "budget_units": 400}
    with ThreadPoolExecutor(20) as ex:
        rs = list(ex.map(lambda i: post(c, body, key="same"), range(20)))
    codes = sorted(r.status_code for r in rs)
    assert codes.count(202) == 1 and set(codes) <= {200, 202}
    assert len({r.json()["batch_id"] for r in rs}) == 1
    wait_done(c, rs[0].json()["batch_id"])
    log = mock("/_mock/log")["calls"]
    assert sum(1 for x in log if x["method"] == "research") == 2   # one build per dossier


def test_fifty_builds_run_concurrently(c):
    doms = [f"company{i}.test" for i in range(50)]
    t0 = time.time()
    r = post(c, {"domains": doms, "budget_units": 100000})
    assert r.status_code == 202 and time.time() - t0 < 5          # returns immediately
    done = wait_done(c, r.json()["batch_id"], t=120)
    took = time.time() - t0
    log = mock("/_mock/log")["calls"]
    assert done["spent_units"] == cost(log) and all(x["state"] in ("ready", "failed") for x in done["dossiers"])
    assert took < 40, took   # sequential builds would need ~50 x 1-2 s
    assert max(c.get(f"/dossiers/{d}", headers=c.ha).json()["spent_units"] for d in doms) <= 80
