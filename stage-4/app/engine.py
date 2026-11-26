"""Build engine: gathers evidence through web_router (nimble only) and decides the six fields."""
from __future__ import annotations

import os
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from . import support
from .lineage import canonical_chain_urls, origin_of
from .select import host_domain, page_kind, page_true_from, published_out
from .support import FIELDS, collapse, company_name

CAP = 80
SEARCH_COST = 1  # nimble lite
EXTRACT_COST = 1  # per URL
RESEARCH_COST = 25
SEARCH_TIMEOUT = 45.0
EXTRACT_TIMEOUT = 60.0
RESEARCH_TIMEOUT = 150.0
MAX_HOPS = 3
HARD_END = 270.0       # every build ends (ready/failed) by here
NO_NEW_CALLS = 200.0   # no new provider call is started after this many seconds
MIN_WAIT = 30.0        # a call is never abandoned before it has waited this long
WATCHDOG_SLACK = 15.0  # watchdog fires this long after HARD_END
RETRY_PAUSE = 1.1       # after a 429 (R17: >= 1.1 s; the wait is outside the 10 s bound)
ERROR_PAUSE = 0.3       # after a 5xx (R45: short backoff, up to 3 retries)
ATTEMPTS = 4
BATCH = 5
MAX_CITES = 3
SNIPPET_LEN = 300

_HEADER = re.compile(r"^[A-Z][a-z]*(?:-[A-Z][a-z]*)*: ?")


def split_header(text: str) -> tuple[dict[str, str], str]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines or not _HEADER.match(lines[0]):
        return {}, text
    hdr: dict[str, str] = {}
    i = 0
    while i < len(lines) and lines[i].strip() != "":
        m = _HEADER.match(lines[i])
        if m:
            hdr.setdefault(lines[i].split(":", 1)[0], lines[i].split(":", 1)[1].strip())
        i += 1
    return hdr, "\n".join(lines[i + 1:])


def _parse_time(v: str | None):
    if not v:
        return None
    try:
        d = datetime.fromisoformat(v.strip().replace("Z", "+00:00"))
        return d.timestamp() if d.tzinfo else d.replace(tzinfo=None).timestamp()
    except Exception:
        return None


def is_live() -> bool:
    base = os.environ.get("NIMBLE_BASE_URL")
    if not base:
        return True
    return (urlparse(base).hostname or "") == "sdk.nimbleway.com"


class Budget:
    def __init__(self, ctx):
        self.ctx = ctx
        self.lock = threading.Lock()
        self.spent = 0

    def reserve(self, units: int) -> bool:
        """Atomic admission: this build stays <= CAP and, in a batch, the batch stays <= its budget (R44)."""
        with self.lock:
            if self.spent + units > CAP or not self.ctx.batch_reserve(units):
                return False
            self.spent += units
            self.ctx.wal_reserve(units)  # write-ahead: durable before the provider call is issued (R46)
            return True

    def refund(self, units: int):
        with self.lock:
            self.spent -= units
            self.ctx.batch_release(units)
            self.ctx.wal_release(units)

    def settle(self, units: int):
        """units finally charged for a call: record against the dossier."""
        self.ctx.charge(units)


def _pause(status) -> float:
    return RETRY_PAUSE if status == 429 else ERROR_PAUSE


def _refused(exc: BaseException) -> bool:
    """True when the provider answered with an error status (call costs nothing)."""
    return getattr(exc, "status_code", None) is not None


def _url_refused(f) -> bool:
    """A per-URL failure that is the provider refusing the call (rate limit / server error), not 'no page'."""
    sc = getattr(f, "status_code", None)
    return getattr(f, "kind", None) == "rate_limit" or (sc is not None and (sc == 429 or sc >= 500))


class Gather:
    def __init__(self, ctx, domain: str):
        self.ctx = ctx
        self.domain = domain
        self.name = company_name(domain)
        self.title = self.name.title()
        self.budget = Budget(ctx)
        self.router = None
        self.ok = 0  # successful provider calls
        self.attempted = 0  # calls actually issued
        self.lock = threading.Lock()
        self.pages: dict[str, dict[str, Any]] = {}  # url -> {prose, complete, header, full}
        self.search_urls: list[str] = []
        self.claims: list[dict[str, Any]] = []
        self.claims_all = self.claims
        self.t0 = time.monotonic()
        self.closed = False

    def _wait(self, base: float):
        """Timeout for a call about to start, or None when no new call may start any more."""
        elapsed = time.monotonic() - self.t0
        if elapsed > NO_NEW_CALLS:
            return None
        return max(MIN_WAIT, min(base, HARD_END - elapsed))

    # --------------------------------------------------------------- provider calls
    def _router(self):
        if self.router is None:
            from web_router import WebRouter
            self.router = WebRouter("nimble", provider_config={"nimble": {"max_retries": 0}})
        return self.router

    def _call(self, units: int, base: float, fn):
        """Run one provider call with admission, retry on refusal, and cost accounting."""
        for attempt in range(ATTEMPTS):
            if self.ctx.cancelled() or self.closed:
                return None
            timeout = self._wait(base)
            if timeout is None or not self.budget.reserve(units):
                return None
            with self.lock:
                self.attempted += 1
            try:
                res = fn(timeout)
            except BaseException as exc:  # noqa: BLE001
                if _refused(exc):
                    self.budget.refund(units)
                    if attempt + 1 < ATTEMPTS and not self.ctx.cancelled():
                        time.sleep(_pause(getattr(exc, "status_code", None)))
                        continue
                    return None
                if not self.closed:
                    self.budget.settle(units)  # no answer / no page served: full cost, never retried
                return None
            if not self.closed:
                self.budget.settle(units)
            with self.lock:
                self.ok += 1
            return res
        return None

    def search(self, query: str):
        r = self._call(SEARCH_COST, SEARCH_TIMEOUT, lambda t: self._router().search(
            query, provider="nimble", search_depth="lite", max_results=10, timeout=t))
        if r is None:
            return None
        urls = []
        for it in r.results[:10]:
            text = it.content or it.description or ""
            self._add_snippet(it.url, text)
            urls.append(it.url)
        with self.lock:
            for u in urls:
                if u not in self.search_urls:
                    self.search_urls.append(u)
        return urls

    def _add_snippet(self, url: str, text: str):
        with self.lock:
            cur = self.pages.get(url)
            if cur and cur.get("full"):
                return
            complete = (not is_live()) and len(text) < SNIPPET_LEN
            if not cur or len(text) > len(cur["prose"]):
                self.pages[url] = {"prose": text, "complete": complete, "header": {}, "full": False,
                                   "searched": True}
            else:
                cur["searched"] = True

    def extract(self, urls: list[str]):
        """Extract with per-URL accounting: URLs the provider refused (429/5xx) cost nothing and are retried
        alone after a pause; URLs answered, or answered with no page, cost 1 unit each and are never re-fetched."""
        pending = list(urls)
        for attempt in range(ATTEMPTS):
            if not pending or self.ctx.cancelled() or self.closed:
                return
            timeout = self._wait(EXTRACT_TIMEOUT)
            units = EXTRACT_COST * len(pending)
            if timeout is None or not self.budget.reserve(units):
                return
            with self.lock:
                self.attempted += 1
            try:
                r = self._router().extract(pending, provider="nimble", timeout=timeout)
            except BaseException as exc:  # noqa: BLE001
                if _refused(exc):  # whole call refused: free
                    self.budget.refund(units)
                    if attempt + 1 < ATTEMPTS and not self.ctx.cancelled():
                        time.sleep(_pause(getattr(exc, "status_code", None)))
                        continue
                    return
                if not self.closed:
                    self.budget.settle(units)  # no answer / no page for any URL: full cost, never retried
                return
            refused = [f.url for f in r.failures if _url_refused(f)]
            refund = EXTRACT_COST * len(refused)
            if refund:
                self.budget.refund(refund)
            if not self.closed:
                self.budget.settle(units - refund)
            with self.lock:
                self.ok += 1
            for d in r.documents:
                hdr, prose = split_header(d.content or "")
                with self.lock:
                    prev = self.pages.get(d.url, {})
                    self.pages[d.url] = {"prose": prose, "complete": True, "header": hdr, "full": True,
                                         "searched": prev.get("searched", False)}
            pending = refused
            if pending and attempt + 1 < ATTEMPTS:
                time.sleep(max(_pause(getattr(f, "status_code", None) or (429 if f.kind == "rate_limit" else 500))
                               for f in r.failures if f.url in pending))

    def research(self):
        schema = {"type": "object", "properties": {
            "legal_name": {"type": "string"}, "hq_city": {"type": "string"}, "ceo": {"type": "string"},
            "founded_year": {"type": "integer"}, "headcount_range": {"type": "string"},
            "funding_total": {"type": "integer"}}}
        q = (f"Research the company with web domain {self.domain}: its legal name, headquarters city, CEO, "
             f"founding year, headcount range and total equity funding raised.")
        r = self._call(RESEARCH_COST, RESEARCH_TIMEOUT, lambda t: self._router().research(
            q, provider="nimble", output_schema=schema, timeout=t))
        if r is None:
            return
        structured = r.structured if isinstance(r.structured, dict) else {}
        for c in r.citations:
            f = (c.field or "").replace("$.", "")
            if c.url:
                self.claims.append({"field": f, "url": c.url, "excerpt": c.snippet or "", "value": structured.get(f)})

    # --------------------------------------------------------------- run
    def run(self):
        try:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futs = [pool.submit(self.search, self.domain),
                        pool.submit(self.research),
                        pool.submit(self.search, f"{self.title} headquarters city CEO founded year"),
                        pool.submit(self.search, f"{self.title} funding raised employees headcount legal name"),
                        pool.submit(self.search, f"{self.title} CFO COO CTO leadership team")]
                for f in futs:
                    f.result()
            if self.ctx.cancelled():
                return
            self._extraction()
            self._fetch_originals()
        finally:
            if self.router is not None:
                try:
                    self.router.close()
                except Exception:
                    pass

    def _needs_full(self, url: str) -> bool:
        p = self.pages.get(url)
        return not (p and p["full"])

    def _extraction(self):
        """Read every evidence page in full (plain nimble extract, 1 unit/URL), cheapest-first priority:
        research-cited pages, then pages on the company domain, then other search results by rank."""
        order: list[str] = []

        def push(u):
            if u not in order and self._needs_full(u):
                order.append(u)
        for c in self.claims_all:
            push(c["url"])
        for u in self.search_urls:
            if host_domain(u) == self.domain:
                push(u)
        for u in self.search_urls:
            push(u)
        batches = [order[i:i + BATCH] for i in range(0, len(order), BATCH)]
        if batches:
            with ThreadPoolExecutor(max_workers=len(batches)) as pool:
                list(pool.map(self.extract, batches))

    # --------------------------------------------------------------- origins (stage 4)
    def get_header(self, url: str):
        with self.lock:
            p = self.pages.get(url)
            return dict(p["header"]) if p and p["full"] else None

    def _candidate_urls(self) -> list[str]:
        """Evidence pages that yield at least one candidate (originals are fetched only for these, R39)."""
        with self.lock:
            pages = {u: dict(p) for u, p in self.pages.items()}
            claim_urls = {c["url"] for c in self.claims_all}
        out = []
        for u in sorted(pages):
            p = pages[u]
            if not (p.get("searched") or u in claim_urls):
                continue
            if support.supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]) or \
                    support.title_supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]) or \
                    support.investor_supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]):
                out.append(u)
        return out

    def _fetch_originals(self):
        """Fetch the pages a Canonical chain points at (<=3 hops per page), deduped, 1 unit each; unavailable
        pages are not retried (their host stands in for the origin)."""
        tried: set[str] = set()
        cand = self._candidate_urls()
        for _ in range(MAX_HOPS):
            need: list[str] = []
            for u in cand:
                hdr = self.get_header(u) or {}
                for c in canonical_chain_urls(u, hdr, self.get_header):
                    if self.get_header(c) is None and c not in tried and c not in need:
                        need.append(c)
            if not need or self.ctx.cancelled():
                return
            tried.update(need)
            batches = [need[i:i + BATCH] for i in range(0, len(need), BATCH)]
            with ThreadPoolExecutor(max_workers=len(batches)) as pool:
                list(pool.map(self.extract, batches))

    # --------------------------------------------------------------- decide
    def decide(self) -> dict:
        """Raw build result: per-field candidates, executive candidates and every gathered page with its true_from."""
        with self.lock:
            pages = {u: dict(p) for u, p in self.pages.items()}
            claim_urls = {c["url"] for c in self.claims_all}
        retrieved = self.ctx.build_time
        six: dict[str, list[dict]] = {f: [] for f in FIELDS}
        execs: list[dict] = []
        invs: list[dict] = []
        out_pages: dict[str, dict] = {}
        for url in sorted(pages):
            p = pages[url]
            hdr = p["header"]
            tf = page_true_from(hdr)
            kind = page_kind(hdr, url, self.domain)
            pub = published_out(hdr.get("Published"))
            pcands: list[dict] = []
            if p.get("searched") or url in claim_urls:
                base = {"provider": "nimble", "kind": kind, "published_at": pub, "retrieved_at": retrieved,
                        "true_from": tf,
                        "origin": origin_of(url, hdr, self.domain, self.get_header)}
                seen = set()
                for sent, f, v in support.supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]):
                    if (f, v) in seen:
                        continue
                    seen.add((f, v))
                    c = {**base, "field": f, "value": v, "url": url, "excerpt": sent}
                    six[f].append(c)
                    pcands.append(c)
                for sent, t, v in support.title_supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]):
                    if (t, v) in seen:
                        continue
                    seen.add((t, v))
                    c = {**base, "field": "executives", "title": t, "value": v, "url": url, "excerpt": sent}
                    execs.append(c)
                    pcands.append(c)
                iseen = set()
                for sent, n in support.investor_supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]):
                    if n in iseen:
                        continue
                    iseen.add(n)
                    c = {**base, "field": "investors", "value": n, "url": url, "excerpt": sent}
                    invs.append(c)
                    pcands.append(c)
            out_pages[url] = {"true_from": tf, "cands": pcands}
        return {"six": six, "execs": execs, "invs": invs, "pages": out_pages}


def run_build(ctx) -> None:
    """ctx: has .domain, .charge(units), .cancelled(), .finish(ok, fields)."""
    g = Gather(ctx, ctx.domain)
    try:
        t = threading.Thread(target=g.run, daemon=True)
        t.start()
        t.join(max(0.0, HARD_END + WATCHDOG_SLACK - (time.monotonic() - g.t0)))
        g.closed = True
        # R04/R44: failed only when calls were attempted and none succeeded; a build the budget stopped before any
        # error ends ready (with whatever it obtained)
        ready = g.ok > 0 or g.attempted == 0
        result = g.decide() if ready else None
        ctx.finish(ready, result)
    except BaseException:  # noqa: BLE001
        ctx.finish(False, None)
