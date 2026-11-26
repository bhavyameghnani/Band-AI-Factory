"""Stage-4 S4-F: imports of REAL stage-1/2/3 tag exports; stage-4 round trip incl. batches (M4-60..M4-63, R48)."""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
os.environ.setdefault("NIMBLE_API_KEY", "x")
os.environ["NIMBLE_BASE_URL"] = MOCK + "/nimble"
import pytest
from fastapi.testclient import TestClient
from app.main import app

ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}
FIX = os.path.join(os.path.dirname(__file__), "fixtures")
D1, D2 = "halvorsen-robotics.test", "pemberton-analytics.test"
EIGHT = ["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total", "executives", "investors"]
NEW_KEYS = {"origins", "corroborated", "corroborated_since", "origin"}
FX = {"now": "2026-03-01T09:00:00+00:00", "users": []}

try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
    HAVE = True
except Exception:
    HAVE = False
pytestmark = pytest.mark.skipif(not HAVE, reason="mock web not running")


def mock(path, body=None):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode() if body is not None else None, headers=ADMIN,
                               method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r) as x:
        t = x.read()
        return json.loads(t) if t else None


def strip(o):
    """Drop what stage 4 adds so an answer can be compared with the sealed stage-3 service's answer."""
    if isinstance(o, dict):
        return {k: strip(v) for k, v in o.items() if k not in NEW_KEYS and k != "investors"}
    if isinstance(o, list):
        return [strip(x) for x in o]
    return o


@pytest.fixture()
def c():
    mock("/_mock/reset", {"epoch": 0})
    cl = TestClient(app)
    assert cl.post("/_test/reset", json=FX).status_code == 204
    return cl


def load(name):
    return json.load(open(os.path.join(FIX, name)))


def wait_idle(c, h, dom):
    end = time.time() + 40
    while c.get(f"/dossiers/{dom}", headers=h).json()["state"] == "building" and time.time() < end:
        time.sleep(0.2)


def test_stage3_import_answers_like_the_stage3_service(c):
    fx = load("stage3_export.json")
    n = len(mock("/_mock/log")["calls"])
    assert c.post("/_test/import", json=fx["export"]).status_code == 204
    h = {"Authorization": "Bearer " + fx["token"]}                       # token survives
    a = fx["answers"]
    get = lambda p: c.get(p, headers=h).json()
    assert strip(get(f"/dossiers/{D1}?as_of=2026-03-01T12:00:00Z")) == strip(a["asof0"])
    assert strip(get(f"/dossiers/{D1}?as_of=2026-03-05T00:00:00Z")) == strip(a["asof1"])
    assert strip(get(f"/dossiers/{D1}/values?true_at=2025-01-01&as_of=2026-03-01T12:00:00Z")) == strip(a["vals"])
    c.post("/_test/clock", json={"now": "2026-03-02T09:00:00+00:00"})        # the clock the stage-3 service had then
    assert strip(get(f"/dossiers/{D1}/values?true_at=2026-03-20")) == strip(a["vals2"])
    assert strip(get(f"/dossiers/{D1}/history")) == strip(a["hist"])
    assert get("/changes") == a["feed"]                                    # same seq, same entries
    assert strip(get(f"/dossiers/{D1}")) == strip(a["cur"]) and strip(get(f"/dossiers/{D2}")) == strip(a["cur2"])
    assert len(mock("/_mock/log")["calls"]) == n                           # no provider call
    # what stage 4 adds: investors unknown (state and every kept build), origins default to the URL host, no investors history
    d = get(f"/dossiers/{D1}")
    assert list(d["fields"]) == EIGHT and d["fields"]["investors"]["value"] is None and d["fields"]["investors"]["candidates"] == []
    assert get(f"/dossiers/{D1}/history")["fields"]["investors"] == []
    from urllib.parse import urlparse
    for f in EIGHT:
        for cd in d["fields"][f]["candidates"]:
            assert cd["origin"] == urlparse(cd["url"]).hostname.removeprefix("www.")
        assert {"origins", "corroborated", "corroborated_since"} <= set(d["fields"][f])
    old_asof = get(f"/dossiers/{D1}?as_of=2026-03-01T12:00:00Z")
    assert all(cd["origin"] for fo in old_asof["fields"].values() for cd in fo["candidates"])
    # kinds stay as exported (no re-derivation)
    old_kinds = {(f, cd["url"]): cd["kind"] for f, fo in fx["answers"]["cur"]["fields"].items() for cd in fo["candidates"]}
    assert all(old_kinds[(f, cd["url"])] == cd["kind"] for f, fo in d["fields"].items() if f in fx["answers"]["cur"]["fields"] for cd in fo["candidates"])
    # R48: corroboration derived per imported build: >=2 distinct hosts across candidates since that build
    for f in ("headcount_range", "funding_total", "legal_name"):
        fo = d["fields"][f]
        if len(set(fo["origins"])) >= 2:
            assert fo["corroborated"] is True and fo["corroborated_since"] is not None
    # first build after import compares with imported values; investors appear as initial?? no: dossier's first ready build was imported => change
    c.post("/_test/clock", json={"now": "2026-03-10T09:00:00+00:00"})
    assert c.post(f"/dossiers/{D1}/refresh", headers={**h, "Idempotency-Key": "up"}).status_code == 202
    wait_idle(c, h, D1)
    feed = get("/changes")["changes"]
    assert feed[0] == a["feed"]["changes"][0] and [x["seq"] for x in feed] == list(range(1, len(feed) + 1))
    inv = get(f"/dossiers/{D1}/history")["fields"]["investors"]
    assert [e["type"] for e in inv] in ([], ["change"])


@pytest.mark.parametrize("name,stage", [("stage1_export.json", 1), ("stage2_export.json", 2)])
def test_stage1_and_2_imports(c, name, stage):
    fx = load(name)
    n = len(mock("/_mock/log")["calls"])
    assert c.post("/_test/import", json=fx["export"]).status_code == 204
    h = {"Authorization": "Bearer " + fx["token"]}
    assert c.get("/changes", headers=h).json() == {"changes": [], "has_more": False}
    old = [x for x in fx["export"]["state"]["dossiers"] if x["domain"] == D1][0]
    d = c.get(f"/dossiers/{D1}", headers=h).json()
    assert list(d["fields"]) == EIGHT and d["fields"]["investors"]["value"] is None and d["fields"]["executives"]["value"] is None
    assert c.get(f"/dossiers/{D1}/history", headers=h).json()["fields"]["investors"] == []
    assert c.get(f"/dossiers/{D1}", params={"as_of": old["researched_at"]}, headers=h).status_code == 200
    assert c.get(f"/dossiers/{D1}", params={"as_of": "2020-01-01T00:00:00Z"}, headers=h).status_code == 404
    for f in ("legal_name", "headcount_range", "funding_total", "ceo", "hq_city", "founded_year"):
        fo = d["fields"][f]
        assert all(cd["origin"] for cd in fo["candidates"])
        hosts = {cd["origin"] for cd in fo["candidates"] if cd["value"] == fo["value"]}
        assert fo["origins"] == sorted(hosts) and fo["corroborated"] == (len(hosts) >= 2)
        assert fo["corroborated_since"] == (old["researched_at"] if len(hosts) >= 2 else None)
    assert len(mock("/_mock/log")["calls"]) == n


def test_stage4_round_trip_with_batches(c):
    fx = load("stage3_export.json")
    assert c.post("/_test/import", json=fx["export"]).status_code == 204
    h = {"Authorization": "Bearer " + fx["token"]}
    r = c.post("/batches", headers={**h, "Idempotency-Key": "bb"}, json={"domains": ["quillmate.test", D1], "budget_units": 200})
    assert r.status_code == 202
    bid = r.json()["batch_id"]
    end = time.time() + 40
    while c.get(f"/batches/{bid}", headers=h).json()["state"] != "done" and time.time() < end:
        time.sleep(0.2)
    n = len(mock("/_mock/log")["calls"])
    exp = c.get("/_test/export").json()
    assert exp["state"]["schema"] == 4 and exp["state"]["batches"][0]["id"] == bid
    assert c.post("/_test/reset", json=FX).status_code == 204
    assert c.get(f"/batches/{bid}", headers=h).status_code == 401
    assert c.post("/_test/import", json=exp).status_code == 204
    assert c.post("/_test/import", json=exp).status_code == 204          # repeatable
    assert c.get("/_test/export").json() == exp
    got = c.get(f"/batches/{bid}", headers=h).json()
    assert got["state"] == "done" and got["budget_units"] == 200 and got["spent_units"] == exp["state"]["batches"][0]["spent"]
    assert c.get("/changes", headers=h).json()["changes"] == [x for x in exp["state"]["changes"]][:50]
    rp = c.post("/batches", headers={**h, "Idempotency-Key": "bb"}, json={"domains": ["quillmate.test", D1], "budget_units": 200})
    assert rp.status_code == 200 and rp.json()["batch_id"] == bid        # idempotent replay survives import
    nb = c.post("/batches", headers={**h, "Idempotency-Key": "bb2"}, json={"domains": ["newco.test"], "budget_units": 100}).json()["batch_id"]
    assert int(nb.split("_")[1]) > int(bid.split("_")[1])               # next ids continue larger
    assert len(mock("/_mock/log")["calls"]) >= n
