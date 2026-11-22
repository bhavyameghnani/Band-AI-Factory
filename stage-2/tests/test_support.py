"""Oracle test: the support engine vs the sample corpus key.json (Appendix A labels)."""
import json, os, glob, sys
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import pytest
from app import support

CORPUS = os.environ.get("DOSSIER_CORPUS", "/Users/bhavyameghnani/Desktop/Projects/Band/sf-buildathon-2026/challenges/dossier/web/corpus/sample")


def _prose(text):
    lines = text.split("\n")
    i = 0
    while i < len(lines) and lines[i].strip() != "" and ":" in lines[i]:
        i += 1
    return "\n".join(lines[i + 1:]) if i < len(lines) and i > 0 else text


@pytest.mark.skipif(not os.path.exists(os.path.join(CORPUS, "key.json")), reason="no corpus")
def test_oracle():
    key = json.load(open(os.path.join(CORPUS, "key.json")))
    missing, extra = [], []
    for domain, info in key.items():
        corp = json.load(open(os.path.join(CORPUS, domain + ".json")))
        if "supports" not in info:
            continue
        want = {(s["url"], s["excerpt"], s["field"], s["value"]) for s in info["supports"] if s["field"] in support.FIELDS}
        got = set()
        for pg in corp["pages"]:
            for sent, f, v in support.supports_in_prose(pg["text"], domain):
                got.add((pg["url"], sent, f, v))
        missing += [(domain, w) for w in want - got]
        extra += [(domain, g) for g in got - want]
    assert not missing, missing[:10]
    assert not extra, extra[:10]
