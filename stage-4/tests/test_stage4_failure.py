"""Stage-4 S4-D: provider failure (M4-40..M4-42, R45, I45). Needs the mock web."""
import json, os, sys, time, urllib.request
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

FX = {"now": "2026-03-01T09:00:00+00:00", "users": [{"id": "u", "email": "a@b.co", "password": "correct horse", "display_name": "A"}]}
D = "halvorsen-robotics.test"


@pytest.fixture()
def c():
    mock("/_mock/reset", {"epoch": 0})
    cl = TestClient(app)
    assert cl.post("/_test/reset", json=FX).status_code == 204
    cl.headers.update({"Authorization": "Bearer " + cl.post("/auth/login", json={"email": "a@b.co", "password": "correct horse"}).json()["token"]})
    return cl


def run(c, dom=D, t=40):
    t0 = time.time()
    assert c.post("/dossiers", headers={"Idempotency-Key": f"k{time.time_ns()}"}, json={"domain": dom}).status_code == 202
    while time.time() - t0 < t:
        r = c.get(f"/dossiers/{dom}").json()
        if r["state"] != "building":
            return r, time.time() - t0
        time.sleep(0.1)
    raise AssertionError("did not finish")


def fault(provider_methods, mode, **kw):
    mock("/_mock/faults", {"provider": "nimble", "methods": provider_methods, "mode": mode, **kw})


def cost(log):
    return sum(x["cost"] for x in log)


def test_permanent_rate_limit_each_call_succeeds_on_4th_attempt(c):
    """Mock rate_limit answers 429 x3 then once normally: R17 retries (>=1.1 s apart, max 4 attempts) get through."""
    fault(["search", "extract", "research"], "rate_limit")
    d, _ = run(c, t=60)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == cost(log) <= 80
    assert all(x["cost"] == 0 for x in log if x["status"] == 429)


@pytest.mark.parametrize("mode", ["error"])
def test_every_call_fails_ends_failed_fast_spent_zero(c, mode):
    fault(["search", "extract", "research"], mode)
    d, took = run(c)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "failed" and d["spent_units"] == 0 == cost(log)
    assert all(f["status"] == "unknown" for f in d["fields"].values())
    # no web_router-internal retries on top of ours: each distinct call is attempted at most 4 times
    seen = {}
    for x in log:
        k = (x["method"], x["query"], tuple(x["urls"]))
        seen[k] = seen.get(k, 0) + 1
    assert max(seen.values()) <= 4
    assert took < (10 if mode == "error" else 25)  # 429 waits (>=1.1 s) do not count toward the 10 s bound


def test_research_failing_still_ready_with_search_and_extract_evidence(c):
    fault(["research"], "error")
    d, took = run(c)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == cost(log) <= 80 and took < 10
    assert d["fields"]["ceo"]["status"] in ("known", "contested") and d["fields"]["legal_name"]["value"]
    assert not any(x["method"] == "research" and x["status"] == 200 for x in log)


def test_search_failing_still_ready_via_research_cited_pages(c):
    fault(["search"], "error")
    d, took = run(c)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == cost(log) <= 80 and took < 10
    assert sum(1 for x in log if x["method"] == "search" and x["status"] == 200) == 0  # never a successful domain search


def test_extract_failing_still_ready_from_snippets(c):
    fault(["extract"], "error")
    d, _ = run(c)
    log = mock("/_mock/log")["calls"]
    assert d["state"] == "ready" and d["spent_units"] == cost(log) <= 80


def test_domain_search_exactly_one_success_when_first_attempts_error(c):
    mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "throttle"})
    d, _ = run(c)
    log = mock("/_mock/log")["calls"]
    ok_domain = [x for x in log if x["method"] == "search" and x["query"] == D and x["status"] == 200]
    assert len(ok_domain) == 1 and d["spent_units"] == cost(log)


def test_slow_provider_within_bound(c):
    fault(["search", "extract", "research"], "delay", seconds=1)
    d, took = run(c)
    assert d["state"] == "ready" and d["spent_units"] == cost(mock("/_mock/log")["calls"]) and took < 25


def test_weather_spend_equals_mock_cost_over_all_sample_companies(c):
    mock("/_mock/weather", {"on": True})
    doms = ["halvorsen-robotics.test", "quillmate.test", "larkspur-health.test", "ferncliff-foods.test"]
    for d in doms:
        assert c.post("/dossiers", headers={"Idempotency-Key": d}, json={"domain": d}).status_code == 202
    end = time.time() + 60
    while time.time() < end and any(c.get(f"/dossiers/{d}").json()["state"] == "building" for d in doms):
        time.sleep(0.2)
    res = [c.get(f"/dossiers/{d}").json() for d in doms]
    assert all(r["state"] == "ready" and r["spent_units"] <= 80 for r in res)
    assert sum(r["spent_units"] for r in res) == cost(mock("/_mock/log")["calls"])
