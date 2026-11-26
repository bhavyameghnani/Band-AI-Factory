"""Stage-3 tests (M3-xx). Needs the mock web at MOCK_URL (default localhost:8090)."""
import json, os, signal, subprocess, sys, tempfile, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
os.environ.setdefault("NIMBLE_API_KEY", "x")
os.environ["NIMBLE_BASE_URL"] = MOCK + "/nimble"
import pytest
from fastapi.testclient import TestClient
from app.main import app

ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}


def mock(path, body=None):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode() if body is not None else None,
                               headers=ADMIN, method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r) as x:
        t = x.read()
        return json.loads(t) if t else None


try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
except Exception:
    pytest.skip("mock web not running", allow_module_level=True)

FX = {"now": "2026-03-01T09:00:00+00:00", "users": [
    {"id": "u_ada", "email": "ada@example.com", "password": "correct horse", "display_name": "Ada"}]}
D = "halvorsen-robotics.test"
SEVEN = ["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total", "executives", "investors"]
FIX = os.path.join(os.path.dirname(__file__), "fixtures")


@pytest.fixture()
def c():
    mock("/_mock/reset", {"epoch": 0})
    cl = TestClient(app)
    assert cl.post("/_test/reset", json=FX).status_code == 204
    cl.headers.update({"Authorization": "Bearer " + cl.post("/auth/login", json={"email": "ada@example.com", "password": "correct horse"}).json()["token"]})
    return cl


def build(c, dom=D, key=None):
    key = key or f"k{time.time_ns()}"
    r = c.post("/dossiers", headers={"Idempotency-Key": key}, json={"domain": dom})
    assert r.status_code in (200, 202), r.text
    return wait(c, dom)


def refresh(c, dom=D):
    assert c.post(f"/dossiers/{dom}/refresh", headers={"Idempotency-Key": f"r{time.time_ns()}"}).status_code == 202
    return wait(c, dom)


def wait(c, dom=D, t=30):
    end = time.time() + t
    while time.time() < end:
        r = c.get(f"/dossiers/{dom}").json()
        if r["state"] != "building":
            return r
        time.sleep(0.2)
    raise AssertionError("build did not finish")


def clock(c, iso):
    assert c.post("/_test/clock", json={"now": iso}).status_code == 204


def test_seven_fields_executives_and_times(c):
    d = build(c)
    assert list(d["fields"]) == SEVEN
    ex = d["fields"]["executives"]
    assert ex["value"] == [{"title": "cto", "name": "Dmitri Fenwick"}] and ex["status"] == "known"
    assert ex["true_from"] == "2023-10-06" and ex["learned_at"] == "2026-03-01T09:00:00+00:00"
    assert [x["title"] for x in ex["candidates"]] == ["cto"] and ex["candidates"][0]["selected"]
    assert ex["citations"] == [{"url": x["url"], "excerpt": x["excerpt"], "provider": x["provider"]} for x in ex["candidates"]]
    for n, f in d["fields"].items():
        assert "true_from" in f and "learned_at" in f
        for cd in f["candidates"]:
            assert {"true_from", "learned_at", "retrieved_at"} <= set(cd)
        if f["value"] is None:
            assert f["true_from"] is None and f["learned_at"] is None
    assert d["fields"]["founded_year"]["true_from"] == "2025-04-14"  # Effective header absent -> UTC date of Published
    assert sum(x["cost"] for x in mock("/_mock/log")["calls"]) == d["spent_units"] <= 80
    # the 7th field never leaks into the list endpoint
    assert set(c.get("/dossiers").json()["dossiers"][0]) == {"dossier_id", "domain", "state", "legal_name", "researched_at", "spent_units"}


def test_history_feed_changes_and_corrections(c):
    build(c)
    h0 = c.get(f"/dossiers/{D}/history").json()
    assert list(h0["fields"]) == SEVEN and h0["domain"] == D
    assert [e["type"] for e in h0["fields"]["ceo"]] == ["initial"] and h0["fields"]["ceo"][0]["learned_at"] == "2026-03-01T09:00:00+00:00"
    assert c.get("/changes").json() == {"changes": [], "has_more": False}  # initial never in feed
    clock(c, "2026-03-02T09:00:00+00:00")
    mock("/_mock/epoch", {"epoch": 1})
    d1 = refresh(c)
    assert d1["fields"]["ceo"]["value"] == "Marcus Abbott"
    ch = c.get("/changes").json()["changes"]
    assert [(x["seq"], x["field"], x["type"]) for x in ch] == [(1, "ceo", "change")]
    e = ch[0]
    assert e["from"] == "Priya Dalton" and e["to"] == "Marcus Abbott" and e["domain"] == D
    assert e["learned_at"] == "2026-03-02T09:00:00+00:00" and e["true_from"] == d1["fields"]["ceo"]["true_from"]
    assert d1["fields"]["ceo"]["learned_at"] == "2026-03-02T09:00:00+00:00"
    assert d1["fields"]["legal_name"]["learned_at"] == "2026-03-01T09:00:00+00:00"  # unchanged value keeps learned_at
    hist = c.get(f"/dossiers/{D}/history").json()["fields"]["ceo"]
    assert [x["type"] for x in hist] == ["initial", "change"]
    # unchanged refresh adds nothing (exactly once)
    clock(c, "2026-03-03T09:00:00+00:00")
    refresh(c)
    assert len(c.get("/changes").json()["changes"]) == 1
    # pagination and validation
    assert c.get("/changes?since=1").json() == {"changes": [], "has_more": False}
    assert c.get("/changes?limit=1").json()["has_more"] is False
    for q in ("since=abc", "since=-1", "since=1e2", "since=4.0", "since=%2B4", "limit=0", "limit=201"):
        assert c.get("/changes?" + q).status_code == 422, q
    assert c.get("/changes", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_as_of(c):
    clock(c, "2026-03-01T09:00:00+00:00")
    d0 = build(c)
    clock(c, "2026-03-02T09:00:00+00:00")
    mock("/_mock/epoch", {"epoch": 1})
    d1 = refresh(c)
    q = lambda s: c.get(f"/dossiers/{D}", params={"as_of": s})
    assert q("2026-02-28T00:00:00Z").status_code == 404
    r = q("2026-03-01T09:00:00Z")  # equal instant, different notation below
    assert r.status_code == 200 and r.json()["state"] == "ready" and r.json()["fields"]["ceo"]["value"] == "Priya Dalton"
    assert r.json()["spent_units"] == d0["spent_units"] and r.json()["researched_at"] == "2026-03-01T09:00:00+00:00"
    assert q("2026-03-01T11:00:00+02:00").json()["fields"]["ceo"]["value"] == "Priya Dalton"
    assert q("2026-03-02T09:00:00+00:00").json()["fields"]["ceo"]["value"] == "Marcus Abbott"
    assert q("2030-01-01T00:00:00Z").json()["spent_units"] == d1["spent_units"]
    assert c.get(f"/dossiers/{D}?as_of=2026-03-01T11:00:00+02:00").status_code == 200  # unencoded '+' arrives as a space
    for bad in ("2026-03-01", "2026-03-01T09:00:00", "garbage", ""):
        assert q(bad).status_code == 422, bad
    assert c.get("/dossiers/nodossier.test", params={"as_of": "2026-03-01T09:00:00Z"}).status_code == 404
    # as_of snapshot matches what the service answered then, learned_at/true_from from history as of that time
    assert q("2026-03-01T12:00:00Z").json()["fields"] == d0["fields"]


def test_values_true_at(c):
    build(c)
    clock(c, "2026-03-02T09:00:00+00:00")
    mock("/_mock/epoch", {"epoch": 1})
    refresh(c)
    v = lambda **p: c.get(f"/dossiers/{D}/values", params=p)
    r = v(true_at="2026-03-20").json()
    assert list(r) == ["domain", "true_at", "as_of", "fields"] and list(r["fields"]) == SEVEN
    assert all(set(f) == {"value", "true_from", "citations"} for f in r["fields"].values())
    assert r["fields"]["ceo"]["value"] == "Marcus Abbott"
    old = v(true_at="2025-01-01", as_of="2026-03-02T09:00:00Z").json()["fields"]["ceo"]
    assert old["value"] == "Priya Dalton"
    assert v(true_at="2000-01-01").json()["fields"]["ceo"]["value"] is None
    assert v(true_at="2025-01-01", as_of="2026-03-01T09:00:00Z").json()["as_of"] == "2026-03-01T09:00:00Z"
    for bad in ({}, {"true_at": "2025-13-01"}, {"true_at": "2025-1-1"}, {"true_at": "2025-01-01", "as_of": "nope"}):
        assert v(**bad).status_code == 422, bad
    assert v(true_at="2025-01-01", as_of="2020-01-01T00:00:00Z").status_code == 404
    assert c.get("/dossiers/zzz.test/values?true_at=2025-01-01").status_code == 404


def test_version_algorithm_and_exec_rules():
    from app.select import holding_candidates, classify_change, build_exec, page_true_from
    mk = lambda tag: [{"tag": tag}]
    h = lambda vs, d: [x["tag"] for x in holding_candidates({"u": vs}, d)]
    assert h([("2020-01-01", mk("a")), ("2022-01-01", mk("b"))], "2021-06-01") == ["a"]
    assert h([("2020-01-01", mk("a")), ("2022-01-01", mk("b"))], "2022-01-01") == ["b"]
    assert h([("2020-01-01", mk("a")), ("2019-01-01", mk("b"))], "2020-06-01") == ["b"]       # later V replaces a (from>=t)... a replaced
    assert h([("2020-01-01", mk("a")), ("2019-01-01", mk("b"))], "2019-06-01") == ["b"]
    assert h([("2020-01-01", mk("a")), (None, [])], "2021-01-01") == []                         # null replaces all
    assert h([("2020-01-01", mk("a")), ("2021-01-01", [])], "2022-01-01") == []                  # zero-candidate version
    assert h([("2020-01-01", mk("a")), ("2021-01-01", [])], "2020-06-01") == ["a"]
    assert h([(None, mk("a"))], "2020-01-01") == []
    assert page_true_from({"Effective": "2024-02-30", "Published": "2025-01-01T23:30:00-05:00"}) == "2025-01-02"
    assert page_true_from({"Effective": "2024-02-29"}) == "2024-02-29" and page_true_from({}) is None
    f = lambda v, tf: {"value": v, "true_from": tf, "candidates": []}
    assert classify_change("ceo", f("A", "2024-01-01"), f("B", "2024-01-01")) == "correction"   # on or before
    assert classify_change("ceo", f("A", "2024-01-01"), f("B", "2024-06-01")) == "change"
    assert classify_change("ceo", f("A", None), f("B", "2024-06-01")) == "change"
    assert classify_change("ceo", f(None, None), f("B", "2024-06-01")) == "change"
    assert classify_change("ceo", f("A", "2024-01-01"), f(None, None)) == "change"
    assert classify_change("ceo", f("A", "2024-01-01"), f("A", "2020-01-01")) is None
    e = lambda title, name, tf: {"title": title, "name": name, "tf": tf}
    mkx = lambda members: {"value": [{"title": m[0], "name": m[1]} for m in members] or None,
                           "candidates": [{"title": m[0], "selected": True, "true_from": m[2]} for m in members]}
    assert classify_change("executives", mkx([("cto", "A", "2024-01-01")]), mkx([("cto", "B", "2023-01-01")])) == "correction"
    assert classify_change("executives", mkx([("cto", "A", "2024-01-01")]), mkx([("cto", "B", "2023-01-01"), ("cfo", "C", "2020-01-01")])) == "change"
    assert classify_change("executives", mkx([("cto", "A", "2024-01-01")]), mkx([("cto", "A", "2020-01-01")])) is None


def test_executive_support_rules():
    from app.support import supported_value, title_supports_in_prose
    d = "acme-robotics.test"
    assert supported_value("Ana Silva is the Chief Financial Officer of Acme Robotics.", d, "cfo") == "Ana Silva"
    assert supported_value("Acme Robotics CFO: Ana Silva.", d, "cfo") == "Ana Silva"
    assert supported_value("Acme Robotics former CFO Ana Silva left.", d, "cfo") is None
    assert title_supports_in_prose("CFO Ana Silva and CTO Ben Okafor lead Acme Robotics.", d) == []
    assert supported_value("Ben Okafor is chief technology officer at Acme Robotics.", d, "cto") == "Ben Okafor"
    assert supported_value("Ben Okafor is chief technology officer at Acme Robotics.", d, "cfo") is None


def test_no_executives_testids_in_ui_bundle():
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "app.js")).read()
    assert "field-executives" not in js and "evidence-executives" not in js and "candidate-executives" not in js


def test_upgrade_from_real_stage1_and_stage2_exports(c):
    for name, stage in (("stage1_export.json", 1), ("stage2_export.json", 2)):
        fx = json.load(open(os.path.join(FIX, name)))
        n = len(mock("/_mock/log")["calls"])
        assert c.post("/_test/import", json=fx["export"]).status_code == 204
        h = {"Authorization": "Bearer " + fx["token"]}
        assert c.get("/changes", headers=h).json() == {"changes": [], "has_more": False}
        old = [x for x in fx["export"]["state"]["dossiers"] if x["domain"] == D][0]
        d = c.get(f"/dossiers/{D}", headers=h).json()
        assert list(d["fields"]) == SEVEN and d["fields"]["executives"]["value"] is None
        hist = c.get(f"/dossiers/{D}/history", headers=h).json()["fields"]
        for f in SEVEN:
            if d["fields"][f]["value"] is not None:
                assert [(e["type"], e["learned_at"]) for e in hist[f]] == [("initial", old["researched_at"])]
                assert d["fields"][f]["learned_at"] == old["researched_at"]
            else:
                assert hist[f] == []
        assert d["fields"]["founded_year"]["true_from"] == (None if stage == 1 else "2025-04-14")
        # M3-41/42: one ready build at researched_at
        r = c.get(f"/dossiers/{D}", params={"as_of": old["researched_at"]}, headers=h)
        assert r.status_code == 200 and r.json()["spent_units"] == old["spent"]
        assert c.get(f"/dossiers/{D}", params={"as_of": "2020-01-01T00:00:00Z"}, headers=h).status_code == 404
        assert len(mock("/_mock/log")["calls"]) == n  # no provider call
        # first build after import compares with imported values; executives appear as a change (not initial)
        r = c.post(f"/dossiers/{D}/refresh", headers={**h, "Idempotency-Key": "up"})
        assert r.status_code == 202
        end = time.time() + 30
        while c.get(f"/dossiers/{D}", headers=h).json()["state"] == "building" and time.time() < end:
            time.sleep(0.2)
        ex = c.get(f"/dossiers/{D}/history", headers=h).json()["fields"]["executives"]
        assert [e["type"] for e in ex] == ["change"]
        feed = c.get("/changes", headers=h).json()["changes"]
        assert any(x["field"] == "executives" for x in feed)
        # stage-3 round trip: feed seq, history, as_of identical after import
        exp = c.get("/_test/export").json()
        c.post("/_test/reset", json=FX)
        assert c.post("/_test/import", json=exp).status_code == 204
        assert c.get("/changes", headers=h).json()["changes"] == feed
        assert c.get("/_test/export").json() == exp


def test_concurrent_refreshes_single_feed_entry(c):
    from concurrent.futures import ThreadPoolExecutor
    build(c)
    clock(c, "2026-03-02T09:00:00+00:00")
    mock("/_mock/epoch", {"epoch": 1})
    def go(i):
        return c.post(f"/dossiers/{D}/refresh", headers={"Idempotency-Key": f"c{i}"}).status_code
    with ThreadPoolExecutor(20) as ex:
        assert set(ex.map(go, range(20))) == {202}
    wait(c)
    ch = c.get("/changes").json()["changes"]
    assert [(x["seq"], x["field"]) for x in ch] == [(1, "ceo")]
    assert len(mock("/_mock/log")["calls"]) < 200


def _start(port, data):
    env = {**os.environ, "NIMBLE_API_KEY": "x", "NIMBLE_BASE_URL": MOCK + "/nimble", "PORT": str(port),
           "DOSSIER_DATA_DIR": data}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                         cwd=os.path.join(os.path.dirname(__file__), ".."), env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(100):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p
        except Exception:
            time.sleep(0.1)
    raise AssertionError("service did not start")


def _call(port, method, path, body=None, headers=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                               data=json.dumps(body).encode() if body is not None else None, headers=headers or {})
    try:
        with urllib.request.urlopen(r) as x:
            t = x.read()
            return x.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def test_kill9_restart_preserves_state_and_builds_killed_midrun_revert():
    mock("/_mock/reset", {"epoch": 0})
    data = tempfile.mkdtemp(prefix="dossier-kill-")
    import socket
    with socket.socket() as sk:  # a fresh free port: never talk to a leftover service from an earlier run
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    p = _start(port, data)
    try:
        assert _call(port, "POST", "/_test/reset", FX)[0] == 204
        tok = _call(port, "POST", "/auth/login", {"email": "ada@example.com", "password": "correct horse"})[1]["token"]
        H = {"Authorization": "Bearer " + tok}
        assert _call(port, "POST", "/dossiers", {"domain": D}, {**H, "Idempotency-Key": "k1"})[0] == 202
        for _ in range(100):
            d = _call(port, "GET", f"/dossiers/{D}", headers=H)[1]
            if d["state"] != "building":
                break
            time.sleep(0.2)
        assert d["state"] == "ready"
        _call(port, "POST", "/_test/clock", {"now": "2026-03-02T09:00:00+00:00"})
        mock("/_mock/epoch", {"epoch": 1})
        assert _call(port, "POST", f"/dossiers/{D}/refresh", headers={**H, "Idempotency-Key": "r1"})[0] == 202
        for _ in range(100):
            d2 = _call(port, "GET", f"/dossiers/{D}", headers=H)[1]
            if d2["state"] != "building":
                break
            time.sleep(0.2)
        before = {k: _call(port, "GET", u, headers=H)[1] for k, u in {
            "d": f"/dossiers/{D}", "asof": f"/dossiers/{D}?as_of=2026-03-01T12:00:00Z", "hist": f"/dossiers/{D}/history",
            "vals": f"/dossiers/{D}/values?true_at=2025-01-01", "list": "/dossiers", "feed": "/changes"}.items()}
        exp = _call(port, "GET", "/_test/export")[1]
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        p = _start(port, data)
        for k, u in {"d": f"/dossiers/{D}", "asof": f"/dossiers/{D}?as_of=2026-03-01T12:00:00Z", "hist": f"/dossiers/{D}/history",
                     "vals": f"/dossiers/{D}/values?true_at=2025-01-01", "list": "/dossiers", "feed": "/changes"}.items():
            assert _call(port, "GET", u, headers=H)[1] == before[k], k  # tokens valid, same answers, same seq
        assert _call(port, "GET", "/_test/export")[1] == exp
        r = _call(port, "POST", "/dossiers", {"domain": D}, {**H, "Idempotency-Key": "k1"})
        assert r[0] == 200 and r[1]["dossier_id"] == before["d"]["dossier_id"]  # idempotent replay after restart
        assert _call(port, "POST", "/auth/login", {"email": "ada@example.com", "password": "correct horse"})[0] == 200
        _call(port, "POST", "/_test/clock", {"now": "2026-03-01T00:00:00+00:00"})  # earlier than persisted clock => 422
        assert _call(port, "POST", "/_test/clock", {"now": "2026-03-01T00:00:00+00:00"})[0] == 422
        # kill during a running build: dossier reverts to the last completed build, not stuck in building
        mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "delay", "seconds": 8})
        _call(port, "POST", "/_test/clock", {"now": "2026-03-05T09:00:00+00:00"})
        assert _call(port, "POST", f"/dossiers/{D}/refresh", headers={**H, "Idempotency-Key": "r2"})[0] == 202
        time.sleep(0.5)
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "none"})
        p = _start(port, data)
        d3 = _call(port, "GET", f"/dossiers/{D}", headers=H)[1]
        # stage 4 (M4-50/R47): the interrupted build ends FAILED at startup (stage 3 left the state as ready); fields unchanged
        assert d3["state"] == "failed" and d3["fields"] == before["d"]["fields"]
        assert _call(port, "GET", "/changes", headers=H)[1] == before["feed"]
        # new entries continue the sequence
        assert _call(port, "POST", "/_test/clock", {"now": "2026-03-06T09:00:00+00:00"})[0] == 204
    finally:
        p.kill()
        mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "none"})
