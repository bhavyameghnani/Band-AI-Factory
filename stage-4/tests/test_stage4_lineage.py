"""Stage-4 S4-A: lineage headers, own pages, origins, corroboration (M4-02..M4-10, R35-R41, I40-I42)."""
import json, os, sys, time, urllib.request
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest
from app import lineage
from app.history import corroboration

C = "acme.test"


def test_registrant_and_kind():
    k = lambda h, url: lineage.page_kind(h, url, C)
    assert k({"Kind": "own", "Registrant": "acme.test"}, "https://acme.test/a") == "own"
    assert k({"Kind": "own", "Registrant": "www.ACME.test."}, "https://www.acme.test/a") == "own"  # normalised (L16)
    assert k({}, "https://www.acme.test/a") == "own"                     # no Kind, host == company, registrant = host
    assert k({}, "https://acme.test/a") == "own"
    assert k({"Kind": "own", "Registrant": "other.test"}, "https://acme.test/a") == "aggregator"
    assert k({"Kind": "own", "Registrant": "acme.test"}, "https://getacme.test/a") == "aggregator"   # I40 lookalike
    assert k({"Kind": "own", "Registrant": "sitebuilder.test"}, "https://getacme.test/a") == "aggregator"
    assert k({}, "https://getacme.test/a") == "aggregator"
    assert k({"Kind": "news", "Registrant": "x.test"}, "https://x.test/a") == "news"
    assert k({"Kind": "filing"}, "https://reg.test/a") == "filing"
    assert k({"Kind": "bogus"}, "https://x.test/a") == "aggregator"
    assert k({"Registrant": "bad domain"}, "https://acme.test/a") == "own"   # invalid Registrant -> host of own URL
    assert lineage.is_lookalike({"Kind": "own", "Registrant": "acme.test"}, "https://getacme.test/a")
    assert not lineage.is_lookalike({"Kind": "news", "Registrant": "acme.test"}, "https://getacme.test/a")


def test_canonical_and_origin_chain():
    pages = {}
    add = lambda url, **h: pages.__setitem__(url, h)
    get = lambda u: pages.get(u)
    org = lambda url: lineage.origin_of(url, pages[url], C, get)
    add("https://a.test/1", Registrant="a.test", Canonical="https://b.test/1")
    add("https://b.test/1", Registrant="b.test", Canonical="https://c.test/1")
    add("https://c.test/1", Registrant="c.test", Canonical="https://d.test/1")
    add("https://d.test/1", Registrant="d.test", Canonical="https://e.test/1")
    add("https://e.test/1", Registrant="e.test", Canonical="https://f.test/1")
    assert org("https://c.test/1") == "f.test"   # c -> d (1) -> e (2) -> f (3): f is not served, its host is the origin
    # three hops followed: a -> b -> c -> d (3 URLs); a fourth (e) is replaced by its host
    assert org("https://a.test/1") == "e.test"
    # unavailable original: host of that URL
    add("https://x.test/1", Registrant="x.test", Canonical="https://gone.test/p")
    assert org("https://x.test/1") == "gone.test"
    # First-Published-By beats Canonical; invalid FPB ignored (R35); canonical equal to own URL ignored (R37)
    add("https://y.test/1", Registrant="y.test", Canonical="https://b.test/1", **{"First-Published-By": "Orig.TEST"})
    assert org("https://y.test/1") == "orig.test"
    add("https://z.test/1", Registrant="z.test", Canonical="https://b.test/1", **{"First-Published-By": "not a domain"})
    assert org("https://z.test/1") == "e.test"   # invalid First-Published-By ignored: follows z -> b -> c -> d, 4th is e
    add("https://s.test/1", Registrant="s.test", Canonical=" https://s.test/1 ")
    assert org("https://s.test/1") == "s.test"
    add("https://u.test/1", Registrant="u.test", Canonical="notaurl")
    assert org("https://u.test/1") == "u.test"
    # lookalike origin is the company; registrant otherwise
    add("https://getacme.test/1", Kind="own", Registrant="host.test")
    assert org("https://getacme.test/1") == C
    add("https://p.test/1", Registrant="reg.test")
    assert org("https://p.test/1") == "reg.test"
    # cycle ends at the 4th URL's host
    add("https://c1.test/1", Registrant="c1.test", Canonical="https://c2.test/1")
    add("https://c2.test/1", Registrant="c2.test", Canonical="https://c1.test/1")
    assert org("https://c1.test/1") in ("c1.test", "c2.test")
    assert lineage.canonical_chain_urls("https://a.test/1", pages["https://a.test/1"], get) == ["https://b.test/1", "https://c.test/1", "https://d.test/1"]


def test_corroboration_standing_and_reset():
    fo = lambda value, origins: {"value": value, "candidates": [{"value": value, "origin": o} for o in origins]}
    t = ["t0", "t1", "t2", "t3", "t4"]
    # one origin, then a second origin gathered later => corroborated since that build; stays after fewer origins
    fos = [fo("A", ["x.test"]), fo("A", ["x.test", "y.test"]), fo("A", ["x.test"])]
    r = corroboration("ceo", fos[:2], t[:2])
    assert r == {"origins": ["x.test", "y.test"], "corroborated": True, "corroborated_since": "t1"}
    r = corroboration("ceo", fos, t[:3])
    assert r["corroborated"] is False and r["corroborated_since"] == "t1"  # standing: stays after a build with fewer origins
    # standing origins accumulate across builds (x then y gathered separately) => since the second build
    r = corroboration("ceo", [fo("A", ["x.test"]), fo("A", ["y.test"])], t[:2])
    assert r["corroborated"] is False and r["corroborated_since"] == "t1"
    # a changed value starts over; changing back is a new start
    fos = [fo("A", ["x.test", "y.test"]), fo("B", ["x.test"]), fo("A", ["x.test"])]
    assert corroboration("ceo", fos[:2], t[:2])["corroborated_since"] is None
    assert corroboration("ceo", fos, t[:3])["corroborated_since"] is None
    # unknown field
    assert corroboration("ceo", [fo(None, [])], t[:1]) == {"origins": [], "corroborated": False, "corroborated_since": None}
    # executives: every member needs >=2 origins
    ex = lambda members: {"value": [{"title": a, "name": b} for a, b, _ in members] or None,
                          "candidates": [{"title": a, "value": b, "origin": o} for a, b, os_ in members for o in os_]}
    e1 = ex([("cto", "A", ["x.test", "y.test"]), ("cfo", "B", ["x.test"])])
    assert corroboration("executives", [e1], t[:1])["corroborated"] is False
    e2 = ex([("cto", "A", ["x.test", "y.test"]), ("cfo", "B", ["x.test", "z.test"])])
    r = corroboration("executives", [e1, e2], t[:2])
    assert r["corroborated"] is True and r["corroborated_since"] == "t1" and r["origins"] == ["x.test", "y.test", "z.test"]
    # member that leaves resets its standing
    e3 = ex([("cto", "A", ["x.test", "y.test"])])
    e4 = ex([("cto", "A", ["x.test", "y.test"]), ("cfo", "B", ["x.test"])])
    r = corroboration("executives", [e2, e3, e4], t[:3])
    assert r["corroborated_since"] is None


MOCK = os.environ.get("MOCK_URL", "http://localhost:8090")
ADMIN = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}
try:
    urllib.request.urlopen(MOCK + "/_mock/health", timeout=2)
    HAVE_MOCK = True
except Exception:
    HAVE_MOCK = False


@pytest.mark.skipif(not HAVE_MOCK, reason="mock web not running")
def test_origins_on_sample_corpus():
    os.environ.setdefault("NIMBLE_API_KEY", "x")
    os.environ["NIMBLE_BASE_URL"] = MOCK + "/nimble"
    from fastapi.testclient import TestClient
    from app.main import app
    urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/reset", data=b'{"epoch":0}', headers=ADMIN, method="POST")).read()
    c = TestClient(app)
    fx = {"now": "2026-03-01T09:00:00+00:00", "users": [{"id": "u", "email": "a@b.co", "password": "correct horse", "display_name": "A"}]}
    assert c.post("/_test/reset", json=fx).status_code == 204
    tok = c.post("/auth/login", json={"email": "a@b.co", "password": "correct horse"}).json()["token"]
    c.headers.update({"Authorization": "Bearer " + tok})
    doms = ["ferncliff-foods.test", "larkspur-health.test", "quillmate.test"]
    for d in doms:
        assert c.post("/dossiers", headers={"Idempotency-Key": d}, json={"domain": d}).status_code == 202
    res = {}
    end = time.time() + 40
    while len(res) < 3 and time.time() < end:
        for d in doms:
            r = c.get(f"/dossiers/{d}").json()
            if r["state"] != "building":
                res[d] = r
        time.sleep(0.3)
    assert len(res) == 3
    cands = lambda d: [(f, x) for f, v in res[d]["fields"].items() for x in v["candidates"]]
    for d in doms:
        assert res[d]["spent_units"] <= 80
        for f, v in res[d]["fields"].items():
            assert {"origins", "corroborated", "corroborated_since"} <= set(v)
            assert all(x.get("origin") for x in v["candidates"])
            assert v["origins"] == sorted(set(v["origins"]))
    # lookalike own page: aggregator, origin = company domain, never independent
    look = [x for _, x in cands("ferncliff-foods.test") if x["url"].startswith("https://getferncliff-foods.test")]
    assert look and all(x["kind"] == "aggregator" and x["origin"] == "ferncliff-foods.test" for x in look)
    # syndicated copies (canonical chain) share an origin with the original: no corroboration from copies
    led = [x for _, x in cands("larkspur-health.test") if "the-ledger-post.test" in x["url"] or "metroherald.test" in x["url"] or "pressline.test" in x["url"]]
    assert led and {x["origin"] for x in led} == {"pressline.test"}
    q = [x for _, x in cands("quillmate.test") if x["url"].startswith(("https://harbourdaily.test", "https://businessbeat.test"))]
    assert q and {x["origin"] for x in q} == {"pressline.test"}  # First-Published-By
    fund = res["quillmate.test"]["fields"]["funding_total"]
    assert fund["origins"] == ["pressline.test"] and fund["corroborated"] is False
    # cost: originals add at most their own 1-unit extracts and stay inside the cap; spent == mock cost
    log = json.loads(urllib.request.urlopen(urllib.request.Request(MOCK + "/_mock/log", headers=ADMIN)).read())["calls"]
    assert sum(x["cost"] for x in log) == sum(r["spent_units"] for r in res.values())
