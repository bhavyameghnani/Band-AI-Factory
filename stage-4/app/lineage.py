"""Stage 4: domains, registrant, page kind (own needs the company's registrant), origins (M4-02..M4-08)."""
from __future__ import annotations

import re
from urllib.parse import urlparse

_LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")
MAX_HOPS = 3


def norm_domain(raw) -> str | None:
    """L16 normalisation; None when not a valid host name."""
    if not isinstance(raw, str):
        return None
    d = raw.strip().lower()
    if d.endswith("."):
        d = d[:-1]
    if d.startswith("www."):
        d = d[4:]
    labels = d.split(".")
    if len(d) > 253 or len(labels) < 2 or not all(_LABEL.match(x) for x in labels):
        return None
    return d


def url_host(url) -> str | None:
    """Normalised host of an http(s) URL, else None."""
    if not isinstance(url, str):
        return None
    try:
        u = urlparse(url.strip())
        if u.scheme not in ("http", "https"):
            return None
        return norm_domain(u.hostname or "")
    except ValueError:
        return None


def registrant(header: dict, url: str) -> str | None:
    """Valid Registrant line, else the normalised host of the page's own URL."""
    return norm_domain(header.get("Registrant")) or url_host(url)


def states_own(header: dict) -> bool:
    return (header.get("Kind") or "").strip() == "own"


def is_lookalike(header: dict, url: str) -> bool:
    """States Kind: own AND its registrant is not the host of its own URL (M4-04)."""
    return states_own(header) and registrant(header, url) != url_host(url)


def page_kind(header: dict, url: str, company: str) -> str:
    kind = (header.get("Kind") or "").strip()
    reg = registrant(header, url)
    if kind in ("filing", "news", "aggregator"):
        return kind
    if kind == "own":  # own only when the registrant is the company and the page is not a lookalike
        return "own" if reg == company and not is_lookalike(header, url) else "aggregator"
    # no (or unlisted) Kind: own iff the page is hosted on the company domain AND its registrant is the company
    return "own" if url_host(url) == company and reg == company else "aggregator"


def first_published_by(header: dict) -> str | None:
    return norm_domain(header.get("First-Published-By"))


def canonical(header: dict, url: str) -> str | None:
    """A parsable Canonical URL that is not the page's own URL (exact string match after trimming), else None."""
    c = (header.get("Canonical") or "").strip()
    if not c or url_host(c) is None or c == url.strip():
        return None
    return c


def origin_of(url: str, header: dict, company: str, get_page, followed: int = 0) -> str:
    """Origin domain of the page at `url` (M4-05/06). get_page(url) -> header dict or None when no provider serves it."""
    fpb = first_published_by(header)
    if fpb:
        return fpb
    can = canonical(header, url)
    if can:
        if followed >= MAX_HOPS:
            return url_host(can)  # would follow a fourth Canonical URL
        nxt = get_page(can)
        if nxt is None:
            return url_host(can)
        return origin_of(can, nxt, company, get_page, followed + 1)
    if is_lookalike(header, url):
        return company
    return registrant(header, url) or ""


def canonical_chain_urls(url: str, header: dict, get_header, max_hops: int = MAX_HOPS) -> list[str]:
    """URLs whose text is needed to find the origin (for fetching); stops where the page is unavailable."""
    out, cur_url, cur_h = [], url, header
    for _ in range(max_hops):
        if first_published_by(cur_h):
            break
        can = canonical(cur_h, cur_url)
        if not can:
            break
        out.append(can)
        nxt = get_header(can)
        if nxt is None:
            break
        cur_url, cur_h = can, nxt
    return out
