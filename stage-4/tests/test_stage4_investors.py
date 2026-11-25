"""Stage-4 S4-B: investors field (M4-20..M4-26, I43)."""
import os, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from app.support import investor_names, investor_supports_in_prose
from app.select import build_investors, classify_change

D = "acme-robotics.test"


def test_investor_name_rules():
    n = lambda s: investor_names(s, D)
    assert n("Acme Robotics is backed by Marlowe Equity.") == ["Marlowe Equity"]
    assert n("Acme Robotics raised $40M in a round led by General Atlantic.") == ["General Atlantic"]      # amount present
    assert n("Acme Robotics is led by Dana Ruiz.") == []                                                       # no amount, no suffix
    assert n("Acme Robotics is led by Marlowe Capital.") == ["Marlowe Capital"]
    assert n("Acme Robotics is backed by Dana Ruiz.") == []
    assert n("Acme Robotics raised $40M, backed by Atlas.") == ["Atlas"]                                      # run of 1 word after backed by
    assert n("Investors in Acme Robotics include Northwind Fund and Blue Holdings.") == ["Northwind Fund", "Blue Holdings"]
    assert n("Acme Robotics investors: Alpha Ventures, Beta Partners.") == ["Alpha Ventures", "Beta Partners"]  # both supported
    assert n("Acme Robotics is reportedly backed by Marlowe Equity.") == []                                   # negating phrase
    assert n("Marlowe Equity backs a company.") == []                                                         # no statement phrase
    assert n("Marlowe Equity is an investor.") == []                                                          # does not name the company
    assert n("acme robotics PARTICIPATED with Orchid Fund.") == ["Orchid Fund"]                                # case-insensitive phrases
    assert n("Acme Robotics is backed by Marlowe Equity. Also Beta Fund.") == []                               # not a single sentence
    assert investor_supports_in_prose("Acme Robotics is backed by Marlowe Equity.\nAcme Robotics is backed by Marlowe Equity too.", D) == [
        ("Acme Robotics is backed by Marlowe Equity.", "Marlowe Equity"), ("Acme Robotics is backed by Marlowe Equity too.", "Marlowe Equity")]


def mk(name, kind, origin, url, tf=None):
    return {"value": name, "kind": kind, "origin": origin, "url": url, "excerpt": "e", "provider": "nimble", "true_from": tf,
            "published_at": None, "retrieved_at": "t", "learned_at": "t"}


def test_members_and_shape():
    f = build_investors([mk("Zed Fund", "aggregator", "a.test", "https://a/1"), mk("Alpha Capital", "filing", "r.test", "https://r/1", "2020-01-01"),
                         mk("Mid Equity", "news", "n.test", "https://n/1"), mk("Mid Equity", "aggregator", "m.test", "https://m/1", "2021-05-05"),
                         mk("Solo Ventures", "news", "n.test", "https://n/2")])
    assert f["value"] == ["Alpha Capital", "Mid Equity"] and f["status"] == "known"          # sorted; own/filing or >=2 origins
    assert [c["selected"] for c in f["candidates"]].count(True) == 3                           # every candidate of a member
    assert {c["value"] for c in f["candidates"] if not c["selected"]} == {"Zed Fund", "Solo Ventures"}
    assert [c["url"] for c in f["citations"]][0] == "https://r/1" and len(f["citations"]) == 3
    assert f["true_from"] == "2021-05-05"   # member tf = earliest non-null (Mid 2021, Alpha 2020); field = latest of members
    f2 = build_investors([mk("Alpha Capital", "filing", "r.test", "https://r/1", "2020-01-01"), mk("Mid Equity", "news", "n.test", "https://n/1", "2022-01-01"),
                          mk("Mid Equity", "aggregator", "m.test", "https://m/1", "2021-05-05")])
    assert f2["true_from"] == "2021-05-05"
    non = build_investors([mk("Solo Ventures", "news", "n.test", "https://n/2")])
    assert non["value"] is None and non["status"] == "unknown" and non["citations"] == [] and len(non["candidates"]) == 1 and not non["candidates"][0]["selected"]
    assert build_investors([])["status"] == "unknown"
    # same origin twice is not corroboration
    assert build_investors([mk("X Fund", "news", "n.test", "https://n/1"), mk("X Fund", "aggregator", "n.test", "https://n/2")])["value"] is None


def test_investor_change_vs_correction():
    f = lambda names, tf: {"value": names, "true_from": tf, "candidates": [mk(n, "own", "o.test", "https://o/" + n, tf) for n in (names or [])]}
    assert classify_change("investors", f(["A Fund"], "2024-01-01"), f(["A Fund"], "2020-01-01")) is None
    assert classify_change("investors", f(["A Fund"], "2024-01-01"), f(["A Fund", "B Fund"], "2023-01-01")) == "correction"   # added name dated <= earlier
    assert classify_change("investors", f(["A Fund"], "2024-01-01"), f(["A Fund", "B Fund"], "2025-01-01")) == "change"
    assert classify_change("investors", f(["A Fund", "B Fund"], "2024-01-01"), f(["A Fund"], "2020-01-01")) == "change"        # removal (R41)
    assert classify_change("investors", f(None, None), f(["A Fund"], "2020-01-01")) == "change"
    assert classify_change("investors", f(["A Fund"], None), f(["A Fund", "B Fund"], "2020-01-01")) == "change"
