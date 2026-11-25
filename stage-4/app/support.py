"""Appendix A: when an excerpt supports a value.  Pure functions, no I/O."""
from __future__ import annotations

import re
from decimal import Decimal

FIELDS = ["legal_name", "hq_city", "ceo", "founded_year", "headcount_range", "funding_total"]
BUCKETS = [(1, 10, "1-10"), (11, 50, "11-50"), (51, 200, "51-200"), (201, 500, "201-500"),
           (501, 1000, "501-1000"), (1001, 5000, "1001-5000"), (5001, 10000, "5001-10000")]

PHRASES = {
    "legal_name": ["legal name", "registered name", "registered as", "registered company", "legal entity",
                   "name of record"],
    "hq_city": ["headquartered in", "headquarters in", "head office in", "based in", "registered office in",
                "registered seat in"],
    "ceo": ["chief executive officer", "chief executive", "CEO"],
    "founded_year": ["founded", "founding", "established", "incorporated"],
    "headcount_range": ["employs", "employees", "staff", "people", "headcount", "workforce"],
    "funding_total": ["raised", "funding", "invested", "investment"],
    # stage 3 executives: same name format as ceo, own title phrases
    "cfo": ["chief financial officer", "CFO"],
    "coo": ["chief operating officer", "COO"],
    "cto": ["chief technology officer", "CTO"],
}
TITLES = ["cfo", "coo", "cto"]
NEGATING = ["in talks to", "plans to", "planning to", "wants to", "expects to", "hopes to", "aims to", "seeking",
            "could", "would", "might", "reportedly", "rumoured", "former", "formerly", "will become", "not"]
SUFFIXES = ["Inc.", "Corp.", "LLC", "LLP", "L.P.", "Ltd", "Limited", "Pty Ltd", "plc", "PLC", "GmbH", "AG", "KG",
            "SE", "AS", "A/S", "ASA", "AB", "Oy", "Oyj", "B.V.", "N.V.", "S.A.", "S.A.S.", "S.L.", "S.r.l.",
            "S.p.A.", "s.r.o.", "a.s.", "K.K."]
DOT_SUFFIXES = [s for s in SUFFIXES if s.endswith(".")]
CLOSERS = "\"”’)"
_ALNUM = r"[^\W_]"
_WS = re.compile(r"\s+")


def collapse(s: str) -> str:
    return _WS.sub(" ", s).strip()


def _isalnum(c: str) -> bool:
    return c.isalnum()


# ---------------------------------------------------------------- sentences (A.1)
def _ends_dot_suffix(line: str, p: int) -> bool:
    """Does the '.' at index p end a legal-form suffix written as a whole word?"""
    end = p + 1
    for suf in DOT_SUFFIXES:
        start = end - len(suf)
        if start < 0 or line[start:end] != suf:
            continue
        if start > 0 and _isalnum(line[start - 1]):
            continue
        return True
    return False


def split_sentences(prose: str) -> list[str]:
    out: list[str] = []
    for line in re.split(r"\r\n|\r|\n| | |\x0b|\x0c|\x85", prose):
        start = 0
        i = 0
        n = len(line)
        while i < n:
            c = line[i]
            if c in ".!?":
                q = i + 1
                while q < n and line[q] in CLOSERS:
                    q += 1
                if (q == n or line[q].isspace()) and not (c == "." and _ends_dot_suffix(line, i)):
                    s = line[start:q].strip()
                    if s:
                        out.append(s)
                    start = q
                    i = q
                    continue
            i += 1
        s = line[start:].strip()
        if s:
            out.append(s)
    return out


def is_single_sentence(excerpt: str) -> bool:
    return len(split_sentences(collapse(excerpt))) == 1


# ---------------------------------------------------------------- matching helpers
def _word_re(phrase: str) -> re.Pattern:
    body = r" ".join(re.escape(p) for p in phrase.split(" "))
    return re.compile(r"(?<!" + _ALNUM + r")" + body + r"(?!" + _ALNUM + r")", re.IGNORECASE)


_phrase_cache: dict[str, re.Pattern] = {}


def find_all(text: str, phrase: str) -> list[tuple[int, int]]:
    p = _phrase_cache.get(phrase)
    if p is None:
        p = _phrase_cache[phrase] = _word_re(phrase)
    return [(m.start(), m.end()) for m in p.finditer(text)]


def has(text: str, phrase: str) -> bool:
    return bool(find_all(text, phrase))


def company_name(domain: str) -> str:
    return domain.split(".")[0].replace("-", " ")


# ---------------------------------------------------------------- tokens
_TOKEN = re.compile(r"[^\W_]+")


def _is_cap(tok: str) -> bool:
    return len(tok) >= 2 and tok[0].isupper() and all(ch.islower() for ch in tok[1:])


def _is_upper(tok: str) -> bool:
    return len(tok) >= 2 and all(ch.isalpha() and ch.isupper() for ch in tok)


def _tokens(s: str):
    return [(m.start(), m.end(), m.group()) for m in _TOKEN.finditer(s)]


def _cap_runs(s: str, joiners: str) -> list[tuple[int, int]]:
    """Maximal runs of capitalised words joined by single spaces (or other joiners)."""
    toks = _tokens(s)
    runs, cur = [], None
    for st, en, t in toks:
        if _is_cap(t):
            if cur is not None and s[cur[1]:st] in joiners:
                cur = (cur[0], en)
            else:
                if cur:
                    runs.append(cur)
                cur = (st, en)
        else:
            if cur:
                runs.append(cur)
            cur = None
    if cur:
        runs.append(cur)
    return runs


# ---------------------------------------------------------------- numbers & amounts
_NUM = r"(?:\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_SCALE_WORDS = {"thousand": 1000, "million": 1_000_000, "billion": 1_000_000_000}
_SCALE_ABBR = {"k": 1000, "m": 1_000_000, "mn": 1_000_000, "bn": 1_000_000_000}
_NOALN_B = r"(?<!" + _ALNUM + r")"
_NOALN_A = r"(?!" + _ALNUM + r")(?![.,]\d)"
_AMT1 = re.compile(_NOALN_B + r"(?:US\$|USD|\$) ?(" + _NUM + r")(?:(mn|bn|k|m)|( (?:thousand|million|billion)))?" + _NOALN_A,
                   re.IGNORECASE)
_AMT2 = re.compile(_NOALN_B + r"(" + _NUM + r")(?: (thousand|million|billion))? (?:US dollars|dollars)" + _NOALN_A,
                   re.IGNORECASE)
_RAWNUM = re.compile(r"\d[\d,.]*\d|\d")


def _dec(numtxt: str) -> Decimal:
    return Decimal(numtxt.replace(",", ""))


def amounts(s: str) -> list[tuple[int, int, Decimal]]:
    """(start, end, dollars) for each amount; dollars may be non-integral."""
    res: list[tuple[int, int, Decimal]] = []
    for m in _AMT1.finditer(s):
        mult = 1
        if m.group(2):
            mult = _SCALE_ABBR[m.group(2).lower()]
        elif m.group(3):
            mult = _SCALE_WORDS[m.group(3).strip().lower()]
        res.append((m.start(), m.end(), _dec(m.group(1)) * mult))
    for m in _AMT2.finditer(s):
        mult = _SCALE_WORDS[m.group(2).lower()] if m.group(2) else 1
        res.append((m.start(), m.end(), _dec(m.group(1)) * mult))
    return res


def plain_numbers(s: str) -> list[tuple[int, int, str]]:
    """Valid numbers not part of an amount: (start, end, text)."""
    spans = [(a, b) for a, b, _ in amounts(s)]
    out = []
    for m in _RAWNUM.finditer(s):
        st, en, txt = m.start(), m.end(), m.group()
        if not re.fullmatch(_NUM, txt):
            continue
        if st > 0 and s[st - 1].isalpha():
            continue
        if en < len(s) and s[en].isalpha():
            continue
        if any(a <= st and en <= b for a, b in spans):
            continue
        out.append((st, en, txt))
    return out


# ---------------------------------------------------------------- value extraction per field
def _bucket(n: int) -> str:
    for lo, hi, name in BUCKETS:
        if lo <= n <= hi:
            return name
    return "10001+"


def _values_legal_name(s: str, domain: str) -> list[str]:
    vals = []
    for ident in {company_name(domain), domain}:
        for st, en in find_all(s, ident):
            pos = en
            while True:
                hit = None
                for cand in (", ", " "):
                    if s.startswith(cand, pos):
                        p2 = pos + len(cand)
                        for suf in SUFFIXES:
                            if s.startswith(suf, p2):
                                e2 = p2 + len(suf)
                                if e2 < len(s) and _isalnum(s[e2]):
                                    continue
                                hit = e2 if hit is None else min(hit, e2)
                if hit is not None:
                    vals.append(s[st:hit])
                    break
                # extend by one more capitalised/uppercase word after one space
                m = re.compile(r" (" + _ALNUM + r"+)").match(s, pos)
                if not m:
                    break
                tok = m.group(1)
                nxt = m.end()
                if nxt < len(s) and _isalnum(s[nxt]):
                    break
                if not (_is_cap(tok) or _is_upper(tok)):
                    break
                pos = nxt
    return vals


def _values_hq_city(s: str) -> list[str]:
    vals, seen = [], set()
    runs = _cap_runs(s, " -")
    for ph in PHRASES["hq_city"]:
        for st, en in find_all(s, ph):
            p = en
            if not s.startswith(" ", p):
                continue
            p += 1
            for a, b in runs:
                if a == p and a not in seen:
                    seen.add(a)
                    vals.append(s[a:b])
    return vals


def _values_ceo(s: str, domain: str, title: str = "ceo") -> list[str]:
    chars = list(s)
    spans = list(find_all(s, company_name(domain)))
    for ph in PHRASES[title]:
        spans += find_all(s, ph)
    for a, b in spans:
        for i in range(a, b):
            chars[i] = "\x00"
    t = "".join(chars)
    vals = []
    for a, b in _cap_runs(t, " "):
        n = len(t[a:b].split(" "))
        if n in (2, 3):
            vals.append(t[a:b])
    return vals


def _values_year(s: str) -> list[int]:
    out = []
    for _, _, txt in plain_numbers(s):
        if "." in txt:
            continue
        digits = txt.replace(",", "")
        if len(digits) == 4 and 1800 <= int(digits) <= 2099:
            out.append(int(digits))
    return out


def _values_headcount(s: str) -> list[str]:
    out = []
    for _, _, txt in plain_numbers(s):
        if "." in txt:
            continue
        n = int(txt.replace(",", ""))
        if n >= 1:
            out.append(_bucket(n))
    return out


def _values_funding(s: str) -> list[int]:
    out = []
    for _, _, d in amounts(s):
        if d == d.to_integral_value():
            out.append(int(d))
    return out


def values_for(sentence: str, domain: str, field: str) -> list:
    if field == "legal_name":
        return _values_legal_name(sentence, domain)
    if field == "hq_city":
        return _values_hq_city(sentence)
    if field in ("ceo", "cfo", "coo", "cto"):
        return _values_ceo(sentence, domain, field)
    if field == "founded_year":
        return _values_year(sentence)
    if field == "headcount_range":
        return _values_headcount(sentence)
    return _values_funding(sentence)


def supported_value(excerpt: str, domain: str, field: str):
    """The single value `excerpt` supports for `field` of the company at `domain`, or None."""
    s = collapse(excerpt)
    if not s or len(s) > 500 or not is_single_sentence(s):
        return None
    if not (has(s, domain) or has(s, company_name(domain))):
        return None
    if not any(has(s, p) for p in PHRASES[field]):
        return None
    if any(has(s, p) for p in NEGATING):
        return None
    vals = values_for(s, domain, field)
    if not vals or any(v != vals[0] for v in vals):
        return None
    return vals[0]


def supports_in_prose(prose: str, domain: str, complete_tail: bool = True) -> list[tuple[str, str, object]]:
    """All (sentence, field, value) the prose's sentences support.

    When the prose was truncated (complete_tail=False) its final sentence is dropped.
    """
    sents = split_sentences(prose)
    if not complete_tail and sents:
        sents = sents[:-1]
    out = []
    for sent in sents:
        c = collapse(sent)
        for f in FIELDS:
            v = supported_value(c, domain, f)
            if v is not None:
                out.append((c, f, v))
    return out


def title_supports_in_prose(prose: str, domain: str, complete_tail: bool = True) -> list[tuple[str, str, str]]:
    """(sentence, title, name) for the stage-3 executive titles."""
    sents = split_sentences(prose)
    if not complete_tail and sents:
        sents = sents[:-1]
    out = []
    for sent in sents:
        c = collapse(sent)
        for t in TITLES:
            v = supported_value(c, domain, t)
            if v is not None:
                out.append((c, t, v))
    return out


INV_PHRASES = ["investor", "investors", "led by", "backed by", "participated"]
INV_SUFFIX = {"Ventures", "Capital", "Partners", "Fund", "Investments", "Holdings", "Equity"}


def investor_names(sentence: str, domain: str) -> list[str]:
    """Stage 4 (M4-20): investor names a single sentence supports (empty when the rules do not hold)."""
    s = collapse(sentence)
    if not s or len(s) > 500 or not is_single_sentence(s):
        return []
    if not (has(s, domain) or has(s, company_name(domain))):
        return []
    if not any(has(s, p) for p in INV_PHRASES) or any(has(s, p) for p in NEGATING):
        return []
    chars = list(s)
    spans = list(find_all(s, company_name(domain)))
    for ph in INV_PHRASES:
        spans += find_all(s, ph)
    for a, b in spans:
        for i in range(a, b):
            chars[i] = "\x00"
    t = "".join(chars)
    starts = set()
    if amounts(s):
        for ph in ("led by", "backed by"):
            for _, en in find_all(s, ph):
                if s.startswith(" ", en):
                    starts.add(en + 1)
    names: list[str] = []
    for a, b in _cap_runs(t, " "):
        words = t[a:b].split(" ")
        if (len(words) >= 2 and words[-1] in INV_SUFFIX) or a in starts:
            if t[a:b] not in names:
                names.append(t[a:b])
    return names


def investor_supports_in_prose(prose: str, domain: str, complete_tail: bool = True) -> list[tuple[str, str]]:
    sents = split_sentences(prose)
    if not complete_tail and sents:
        sents = sents[:-1]
    out = []
    for sent in sents:
        c = collapse(sent)
        for n in investor_names(c, domain):
            out.append((c, n))
    return out
