"""Browser tests (Playwright/Chromium) for the UI ledger clauses M2-30..M2-54. Needs the mock web."""
import json, os, subprocess, sys, time, urllib.request
import pytest

pw = pytest.importorskip("playwright.sync_api")
MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
def _free_port():
    import socket
    with socket.socket() as sk:
        sk.bind(("127.0.0.1", 0))
        return sk.getsockname()[1]


PORT = int(os.environ.get("UI_PORT") or _free_port())
BASE = f"http://127.0.0.1:{PORT}"
SHOTS = os.environ.get("UI_SHOTS")
ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}
D = "halvorsen-robotics.test"
FX = {"now": "2026-03-01T09:00:00+00:00", "users": []}
FIELDS = ["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total"]
try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
except Exception:
    pytest.skip("mock web not running", allow_module_level=True)


def call(method, path, body=None, headers=None):
    r = urllib.request.Request(BASE + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                               headers=headers or {})
    try:
        with urllib.request.urlopen(r) as x:
            t = x.read()
            return x.status, (json.loads(t) if t and x.headers.get_content_type() == "application/json" else t)
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"null")


def mock(path, body):
    r = urllib.request.Request(MOCK + path, data=json.dumps(body).encode(), headers=ADMIN, method="POST")
    urllib.request.urlopen(r).read()


@pytest.fixture(scope="module")
def server():
    env = {**os.environ, "NIMBLE_API_KEY": "x", "NIMBLE_BASE_URL": MOCK + "/nimble", "PORT": str(PORT)}
    here = os.path.join(os.path.dirname(__file__), "..")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=here, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            urllib.request.urlopen(BASE + "/health", timeout=1)
            break
        except Exception:
            time.sleep(0.2)
    yield p
    p.terminate()
    p.wait(10)


@pytest.fixture(scope="module")
def browser():
    with pw.sync_playwright() as p:
        b = p.chromium.launch()
        yield b
        b.close()


@pytest.fixture()
def page(server, browser):
    mock("/_mock/reset", {"epoch": 0})
    assert call("POST", "/_test/reset", FX)[0] == 204
    ctx = browser.new_context(viewport={"width": 375, "height": 800})
    pg = ctx.new_page()
    pg.set_default_timeout(8000)
    yield pg
    ctx.close()
    call("POST", "/_test/reset", FX)


def tid(pg, t):
    return pg.locator(f'[data-testid="{t}"]')


def no_hscroll(pg):
    assert pg.evaluate("document.documentElement.scrollWidth <= window.innerWidth + 1"), "horizontal scroll"


def shot(pg, name):
    if SHOTS:
        os.makedirs(SHOTS, exist_ok=True)
        pg.screenshot(path=os.path.join(SHOTS, name + ".png"), full_page=True)


def signup(pg, email="ui@example.com", name="Una Ui"):
    pg.goto(BASE + "/signup")
    tid(pg, "signup-email").fill(email)
    tid(pg, "signup-password").fill("correct horse")
    tid(pg, "signup-display-name").fill(name)
    tid(pg, "signup-submit").click()
    tid(pg, "current-user").wait_for()


def research(pg, text=D):
    tid(pg, "research-domain").fill(text)
    tid(pg, "research-submit").click()


def test_routes_and_auth(page):
    pg = page
    assert call("GET", "/")[0] == 200 and call("GET", "/contested")[0] == 200 and call("GET", f"/dossiers/{D}/evidence")[0] == 200
    assert call("GET", f"/dossiers/{D}", headers={"Accept": "text/html"})[0] == 200
    assert call("GET", f"/dossiers/{D}")[0] == 401  # JSON route unchanged (no Accept)
    pg.goto(BASE + "/")
    pg.wait_for_url("**/login")  # unauthenticated -> login
    tid(pg, "login-email").fill("nobody@example.com")
    tid(pg, "login-password").fill("wrong wrong")
    tid(pg, "login-submit").click()
    tid(pg, "auth-error").wait_for()
    shot(pg, "login-error")
    no_hscroll(pg)
    pg.goto(BASE + "/signup")
    assert tid(pg, "auth-error").count() == 0
    signup(pg)
    assert "Una Ui" in tid(pg, "current-user").inner_text()
    for path in ("/", "/contested", f"/dossiers/{D}", f"/dossiers/{D}/evidence"):
        pg.goto(BASE + path)
        assert "Una Ui" in tid(pg, "current-user").inner_text(), path
    tid(pg, "logout-button").click()
    pg.wait_for_url("**/login")
    pg.goto(BASE + "/")
    pg.wait_for_url("**/login")


def test_list_research_dossier_flow(page):
    pg = page
    signup(pg)
    tid(pg, "empty-dossiers").wait_for()
    shot(pg, "list-empty")
    research(pg, "  WWW.Halvorsen-Robotics.TEST. ")
    pg.wait_for_url(f"**/dossiers/{D}")
    assert tid(pg, "dossier-domain").inner_text() == D
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    assert tid(pg, "dossier-researched-at").count() == 1
    assert tid(pg, "dossier-spent").get_attribute("data-units").isdigit()
    api = call("GET", f"/dossiers/{D}", headers={"Authorization": "Bearer " + pg.evaluate("localStorage.getItem('dossier_token')")})[1]
    for f in FIELDS:
        el = tid(pg, f"field-{f}")
        assert el.get_attribute("data-status") == api["fields"][f]["status"]
        v = api["fields"][f]["value"]
        if v is None:
            assert tid(pg, f"field-value-{f}").count() == 0
        else:
            assert tid(pg, f"field-value-{f}").get_attribute("data-value") == str(v)
        n = len(api["fields"][f]["citations"])
        assert tid(pg, f"field-citations-{f}").locator('[data-testid^="citation-"]').count() == n
        for i, c in enumerate(api["fields"][f]["citations"], 1):
            ce = tid(pg, f"citation-{f}-{i}")
            assert c["excerpt"] in ce.inner_text() and ce.get_attribute("data-provider") == c["provider"]
            assert ce.locator("a").get_attribute("href") == c["url"]
        assert (tid(pg, f"field-contested-{f}").count() == 1) == (api["fields"][f]["status"] == "contested")
    no_hscroll(pg)
    shot(pg, "dossier-375")
    # list screen shows it; search; uppercase route normalises
    pg.goto(BASE + "/")
    tid(pg, f"dossier-item-{D}").wait_for()
    assert tid(pg, f"dossier-item-{D}").get_attribute("data-state") == "ready"
    tid(pg, "dossier-search").fill("nomatch-zzz")
    tid(pg, "empty-dossiers").wait_for()
    assert tid(pg, "dossier-list").count() == 0
    tid(pg, "dossier-search").fill("HALVORSEN")
    tid(pg, f"dossier-item-{D}").wait_for()
    shot(pg, "list-375")
    no_hscroll(pg)
    # invalid domain -> research-error; existing domain opens without new build
    research(pg, "http://bad domain")
    tid(pg, "research-error").wait_for()
    shot(pg, "research-error")
    n = sum(1 for x in json.loads(urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/log", headers=ADMIN)).read())["calls"])
    research(pg, D.upper())
    pg.wait_for_url(f"**/dossiers/{D}")
    time.sleep(0.5)
    assert sum(1 for x in json.loads(urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/log", headers=ADMIN)).read())["calls"]) == n
    pg.goto(BASE + "/dossiers/UNKNOWN.test")
    tid(pg, "dossier-not-found").wait_for()
    pg.goto(BASE + "/dossiers/not_valid")
    tid(pg, "dossier-not-found").wait_for()


def test_refresh_evidence_contested(page):
    pg = page
    signup(pg)
    research(pg)
    pg.wait_for_url(f"**/dossiers/{D}")
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    tid(pg, "dossier-refresh").click()
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    assert tid(pg, "refresh-error").count() == 0
    tid(pg, "dossier-reload").click()
    tid(pg, "dossier-evidence-link").click()
    pg.wait_for_url(f"**/dossiers/{D}/evidence")
    tid(pg, "evidence-hq_city").wait_for()
    tok = pg.evaluate("localStorage.getItem('dossier_token')")
    api = call("GET", f"/dossiers/{D}", headers={"Authorization": "Bearer " + tok})[1]
    for f in FIELDS:
        cands = api["fields"][f]["candidates"]
        assert tid(pg, f"evidence-{f}").locator('[data-testid^="candidate-"]').count() == len(cands)
        if not cands:
            assert tid(pg, f"evidence-empty-{f}").count() == 1
        for i, c in enumerate(cands, 1):
            el = tid(pg, f"candidate-{f}-{i}")
            assert el.get_attribute("data-selected") == ("true" if c["selected"] else "false")
            assert el.get_attribute("data-url") == c["url"] and el.get_attribute("data-kind") == c["kind"]
            assert el.get_attribute("data-published-at") == (c["published_at"] or "")
            assert c["excerpt"] in el.inner_text()
    no_hscroll(pg)
    shot(pg, "evidence-375")
    pg.goto(BASE + "/contested")
    tid(pg, f"contested-item-{D}-hq_city").wait_for()
    assert tid(pg, f"contested-item-{D}-hq_city").get_attribute("data-value") == api["fields"]["hq_city"]["value"]
    shot(pg, "contested-375")
    no_hscroll(pg)
    pg.set_viewport_size({"width": 1280, "height": 900})
    shot(pg, "contested-desktop")
    no_hscroll(pg)


def test_empty_contested(page):
    pg = page
    signup(pg)
    pg.goto(BASE + "/contested")
    tid(pg, "empty-contested").wait_for()


def test_uncertain_retry_same_key(page):
    """M2-53: lost response -> uncertain (not error); retry uses the same key and body; one build."""
    pg = page
    signup(pg)
    keys, state = [], {"drop": True}

    def handler(route):
        req = route.request
        if req.method == "POST":
            keys.append((req.headers.get("idempotency-key"), req.post_data))
            if state["drop"]:
                state["drop"] = False
                route.fetch()  # the request commits on the server ...
                route.abort("failed")  # ... but the response is lost
                return
        route.continue_()
    pg.route("**/dossiers", handler)
    research(pg)
    tid(pg, "research-uncertain").wait_for()
    assert tid(pg, "research-uncertain").inner_text().strip() and tid(pg, "research-error").count() == 0
    shot(pg, "research-uncertain")
    tid(pg, "research-submit").click()
    pg.wait_for_url(f"**/dossiers/{D}")
    assert len(keys) == 2 and keys[0] == keys[1]
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    assert tid(pg, "research-uncertain").count() == 0 and tid(pg, "research-error").count() == 0
    log = json.loads(urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/log", headers=ADMIN)).read())["calls"]
    assert sum(1 for x in log if x["method"] == "research") == 1  # exactly one build
    # refresh: lost response then retry with the same key
    rkeys, st = [], {"drop": True}

    def rh(route):
        req = route.request
        if req.method == "POST":
            rkeys.append(req.headers.get("idempotency-key"))
            if st["drop"]:
                st["drop"] = False
                route.fetch()
                route.abort("failed")
                return
        route.continue_()
    pg.route("**/refresh", rh)
    tid(pg, "dossier-refresh").click()
    tid(pg, "refresh-uncertain").wait_for()
    assert tid(pg, "refresh-error").count() == 0
    tid(pg, "dossier-refresh").click()
    pg.wait_for_function("document.querySelector('[data-testid=refresh-uncertain]')===null", timeout=10000)
    assert len(rkeys) == 2 and rkeys[0] == rkeys[1]
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    log = json.loads(urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/log", headers=ADMIN)).read())["calls"]
    assert sum(1 for x in log if x["method"] == "research") == 2


def test_latest_read_wins(page):
    """M2-51: a slow earlier read must not overwrite a later one."""
    pg = page
    signup(pg)
    research(pg)
    pg.wait_for_url(f"**/dossiers/{D}")
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    n = {"c": 0}

    def slow_first(route):
        n["c"] += 1
        if n["c"] == 1:
            resp = route.fetch()  # stale snapshot ...
            time.sleep(1.5)  # ... delivered late
            route.fulfill(response=resp)
        else:
            route.continue_()
    pg.route(f"**/dossiers/{D}", slow_first)
    tid(pg, "dossier-reload").click()  # read #1 (slow, will carry a stale state)
    # change server state while read #1 is in flight, then issue read #2
    tok = pg.evaluate("localStorage.getItem('dossier_token')")
    call("POST", f"/dossiers/{D}/refresh", headers={"Authorization": "Bearer " + tok, "Idempotency-Key": "x1"})
    tid(pg, "dossier-reload").click()
    time.sleep(2.5)
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)


CONTRAST_JS = """() => {
  const lum = c => { const a = c.map(v => { v/=255; return v<=0.03928 ? v/12.92 : Math.pow((v+0.055)/1.055,2.4); }); return 0.2126*a[0]+0.7152*a[1]+0.0722*a[2]; };
  const parse = s => { const m = s.match(/rgba?\\(([^)]+)\\)/); if (!m) return null; const p = m[1].split(',').map(Number); return {c:p.slice(0,3), a: p.length>3?p[3]:1}; };
  const bgOf = el => { while (el) { const p = parse(getComputedStyle(el).backgroundColor); if (p && p.a > 0.9) return p.c; el = el.parentElement; } return [255,255,255]; };
  const bad = [];
  document.querySelectorAll('body *').forEach(el => {
    if (![...el.childNodes].some(n => n.nodeType === 3 && n.textContent.trim())) return;
    const st = getComputedStyle(el); const fg = parse(st.color); if (!fg) return;
    const bg = bgOf(el); const L1 = lum(fg.c), L2 = lum(bg); const r = (Math.max(L1,L2)+0.05)/(Math.min(L1,L2)+0.05);
    const size = parseFloat(st.fontSize), bold = parseInt(st.fontWeight) >= 700;
    const need = (size >= 24 || (size >= 18.66 && bold)) ? 3 : 4.5;
    if (r < need) bad.push([el.tagName, el.textContent.trim().slice(0,30), r.toFixed(2)]);
  });
  return bad;
}"""


def test_keyboard_focus_and_contrast(page):
    pg = page
    pg.goto(BASE + "/signup")
    assert pg.evaluate(CONTRAST_JS) == []
    for _ in range(4):  # tab through nav links and form fields: each focused control shows an outline
        pg.keyboard.press("Tab")
        assert pg.evaluate("(()=>{const e=document.activeElement;const s=getComputedStyle(e);return s.outlineStyle!=='none'&&parseFloat(s.outlineWidth)>=2})()")
    signup(pg)
    research(pg)
    pg.wait_for_url(f"**/dossiers/{D}")
    pg.wait_for_function("(document.querySelector('[data-testid=dossier-state]')||{}).innerText==='ready'", timeout=20000)
    assert pg.evaluate(CONTRAST_JS) == []
    pg.goto(BASE + f"/dossiers/{D}/evidence")
    tid(pg, "evidence-hq_city").wait_for()
    assert pg.evaluate(CONTRAST_JS) == []
    # keyboard-only: reach and activate the research form on the list
    pg.goto(BASE + "/")
    tid(pg, "research-domain").focus()
    pg.keyboard.type(D)
    pg.keyboard.press("Enter")
    pg.wait_for_url(f"**/dossiers/{D}")
