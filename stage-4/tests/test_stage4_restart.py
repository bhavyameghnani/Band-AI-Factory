"""Stage-4 S4-E: kill -9 with builds and a batch running (M4-50..M4-52, R46, R47, I46). Needs the mock web."""
import json, os, signal, socket, subprocess, sys, tempfile, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest

MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}
try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
except Exception:
    pytest.skip("mock web not running", allow_module_level=True)

FX = {"now": "2026-03-01T09:00:00+00:00", "users": [{"id": "u", "email": "a@b.co", "password": "correct horse", "display_name": "A"}]}
D1, D2, D3 = "halvorsen-robotics.test", "quillmate.test", "larkspur-health.test"


def mock(path, body=None):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode() if body is not None else None, headers=ADMIN,
                               method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r) as x:
        t = x.read()
        return json.loads(t) if t else None


def start(port, data):
    env = {**os.environ, "NIMBLE_API_KEY": "x", "NIMBLE_BASE_URL": MOCK + "/nimble", "PORT": str(port), "DOSSIER_DATA_DIR": data}
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(port)],
                         cwd=os.path.join(os.path.dirname(__file__), ".."), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    t0 = time.time()
    while time.time() - t0 < 30:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1)
            return p, time.time() - t0
        except Exception:
            time.sleep(0.05)
    raise AssertionError("service did not start")


def call(port, method, path, body=None, headers=None):
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", method=method,
                               data=json.dumps(body).encode() if body is not None else None, headers=headers or {})
    try:
        with urllib.request.urlopen(r) as x:
            t = x.read()
            return x.status, (json.loads(t) if t else None)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def wait_state(port, H, dom, t=40):
    end = time.time() + t
    while time.time() < end:
        d = call(port, "GET", f"/dossiers/{dom}", headers=H)[1]
        if d["state"] != "building":
            return d
        time.sleep(0.2)
    raise AssertionError("still building")


def test_kill9_with_running_batch_and_build():
    mock("/_mock/reset", {"epoch": 0})
    data = tempfile.mkdtemp(prefix="dossier-s4kill-")
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        port = sk.getsockname()[1]
    p, _ = start(port, data)
    try:
        assert call(port, "POST", "/_test/reset", FX)[0] == 204
        tok = call(port, "POST", "/auth/login", {"email": "a@b.co", "password": "correct horse"})[1]["token"]
        H = {"Authorization": "Bearer " + tok}
        # seed: a ready dossier, then a change in the feed (epoch 1 refresh)
        assert call(port, "POST", "/dossiers", {"domain": D1}, {**H, "Idempotency-Key": "d1"})[0] == 202
        wait_state(port, H, D1)
        call(port, "POST", "/_test/clock", {"now": "2026-03-02T09:00:00+00:00"})
        mock("/_mock/epoch", {"epoch": 1})
        assert call(port, "POST", f"/dossiers/{D1}/refresh", headers={**H, "Idempotency-Key": "r1"})[0] == 202
        d1 = wait_state(port, H, D1)
        feed0 = call(port, "GET", "/changes", headers=H)[1]
        assert len(feed0["changes"]) >= 1
        stable = {k: call(port, "GET", u, headers=H)[1] for k, u in {"d1": f"/dossiers/{D1}", "hist": f"/dossiers/{D1}/history", "list": "/dossiers"}.items()}
        mock("/_mock/reset", {"epoch": 1})
        n0 = len(mock("/_mock/log")["calls"])
        # in-flight work: slow searches keep every build running
        mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "delay", "seconds": 6})
        call(port, "POST", "/_test/clock", {"now": "2026-03-03T09:00:00+00:00"})
        r = call(port, "POST", "/batches", {"domains": [D2, D3], "budget_units": 150}, {**H, "Idempotency-Key": "b1"})
        assert r[0] == 202
        bid, body = r[1]["batch_id"], r[1]
        assert call(port, "POST", f"/dossiers/{D1}/refresh", headers={**H, "Idempotency-Key": "r2"})[0] == 202
        time.sleep(1.5)
        assert call(port, "GET", f"/batches/{bid}", headers=H)[1]["state"] == "running"
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        mock("/_mock/faults", {"provider": "nimble", "methods": ["search"], "mode": "none"})
        p, health_delay = start(port, data)
        assert health_delay < 10
        # nothing stays building; interrupted builds ended failed; old state intact
        t0 = time.time()
        for dom in (D1, D2, D3):
            d = call(port, "GET", f"/dossiers/{dom}", headers=H)[1]
            assert d["state"] == "failed", (dom, d["state"])
        assert time.time() - t0 < 10
        b = call(port, "GET", f"/batches/{bid}", headers=H)[1]
        assert b["state"] == "done" and b["spent_units"] <= 150
        assert b["spent_units"] == sum(call(port, "GET", f"/dossiers/{x}", headers=H)[1]["spent_units"] for x in (D2, D3))
        d1b = call(port, "GET", f"/dossiers/{D1}", headers=H)[1]
        assert d1b["fields"] == stable["d1"]["fields"] and d1b["researched_at"] == stable["d1"]["researched_at"]
        assert call(port, "GET", f"/dossiers/{D1}/history", headers=H)[1] == stable["hist"]
        assert call(port, "GET", "/changes", headers=H)[1] == feed0                      # same entries, same seq
        # units a provider billed (after the stop too) are covered: the journal counted reserved units at full cost
        time.sleep(7.5)  # the mock logs the delayed searches when their delay ends
        billed = sum(x["cost"] for x in mock("/_mock/log")["calls"])
        recovered = (d1b["spent_units"] - stable["d1"]["spent_units"]) + b["spent_units"]
        assert recovered >= billed - 0 and recovered - billed <= 40, (recovered, billed)
        # a second restart does not count anything twice
        before = {x: call(port, "GET", f"/dossiers/{x}", headers=H)[1]["spent_units"] for x in (D1, D2, D3)}
        p.send_signal(signal.SIGKILL)
        p.wait(10)
        p, _ = start(port, data)
        assert {x: call(port, "GET", f"/dossiers/{x}", headers=H)[1]["spent_units"] for x in (D1, D2, D3)} == before
        assert call(port, "GET", f"/batches/{bid}", headers=H)[1]["spent_units"] == b["spent_units"]
        # replays (incl. the batch POST), tokens and clock survive; a refresh now starts a NEW build with a fresh cap
        rp = call(port, "POST", "/batches", {"domains": [D2, D3], "budget_units": 150}, {**H, "Idempotency-Key": "b1"})
        assert rp[0] == 200 and rp[1] == body
        assert call(port, "POST", "/_test/clock", {"now": "2026-03-02T00:00:00+00:00"})[0] == 422   # clock persisted (03-03)
        assert call(port, "POST", f"/dossiers/{D2}/refresh", headers={**H, "Idempotency-Key": "r3"})[0] == 202
        d2 = wait_state(port, H, D2)
        assert d2["state"] == "ready" and 0 < d2["spent_units"] - before[D2] <= 80
        assert call(port, "GET", "/changes", headers=H)[1]["changes"][: len(feed0["changes"])] == feed0["changes"]
    finally:
        p.kill()
        time.sleep(0)
