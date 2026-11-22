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
from .support import FIELDS, collapse, company_name

CAP = 80
SEARCH_COST = 1  # nimble lite
EXTRACT_COST = 1  # per URL
RESEARCH_COST = 25
SEARCH_TIMEOUT = 45.0
EXTRACT_TIMEOUT = 60.0
RESEARCH_TIMEOUT = 150.0
HARD_END = 270.0       # every build ends (ready/failed) by here
NO_NEW_CALLS = 200.0   # no new provider call is started after this many seconds
MIN_WAIT = 30.0        # a call is never abandoned before it has waited this long
WATCHDOG_SLACK = 15.0  # watchdog fires this long after HARD_END
RETRY_PAUSE = 1.1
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
            hdr[lines[i].split(":", 1)[0]] = lines[i].split(":", 1)[1].strip()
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
        with self.lock:
            if self.spent + units > CAP:
                return False
            self.spent += units
            return True

    def refund(self, units: int):
        with self.lock:
            self.spent -= units

    def settle(self, units: int):
        """units finally charged for a call: record against the dossier."""
        self.ctx.charge(units)


def _refused(exc: BaseException) -> bool:
    """True when the provider answered with an error status (call costs nothing)."""
    return getattr(exc, "status_code", None) is not None


class Gather:
    def __init__(self, ctx, domain: str):
        self.ctx = ctx
        self.domain = domain
        self.name = company_name(domain)
        self.title = self.name.title()
        self.budget = Budget(ctx)
        self.router = None
        self.ok = 0  # successful provider calls
        self.lock = threading.Lock()
        self.pages: dict[str, dict[str, Any]] = {}  # url -> {prose, complete, header, full}
        self.search_urls: list[str] = []
        self.claims: list[dict[str, Any]] = []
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
            try:
                res = fn(timeout)
            except BaseException as exc:  # noqa: BLE001
                if _refused(exc):
                    self.budget.refund(units)
                    if attempt + 1 < ATTEMPTS and not self.ctx.cancelled():
                        time.sleep(RETRY_PAUSE)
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
        ru = list(urls)
        r = self._call(EXTRACT_COST * len(ru), EXTRACT_TIMEOUT, lambda t: self._router().extract(
            ru, provider="nimble", timeout=t))
        if r is None:
            return
        for d in r.documents:
            hdr, prose = split_header(d.content or "")
            with self.lock:
                prev = self.pages.get(d.url, {})
                self.pages[d.url] = {"prose": prose, "complete": True, "header": hdr, "full": True,
                                     "searched": prev.get("searched", False)}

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
            if f in FIELDS and c.url and c.snippet:
                self.claims.append({"field": f, "url": c.url, "excerpt": c.snippet, "value": structured.get(f)})

    # --------------------------------------------------------------- run
    def run(self):
        try:
            with ThreadPoolExecutor(max_workers=5) as pool:
                futs = [pool.submit(self.search, self.domain),
                        pool.submit(self.research),
                        pool.submit(self.search, f"{self.title} headquarters city CEO founded year"),
                        pool.submit(self.search, f"{self.title} funding raised employees headcount legal name"),
                        pool.submit(self.search, f"{self.domain} company profile")]
                for f in futs:
                    f.result()
            if self.ctx.cancelled():
                return
            self._extraction()
        finally:
            if self.router is not None:
                try:
                    self.router.close()
                except Exception:
                    pass

    def _needs_full(self, url: str) -> bool:
        p = self.pages.get(url)
        return not (p and (p["full"] or p["complete"]))

    def _extraction(self):
        order: list[str] = []
        # research-cited pages first, unless their excerpt is already confirmed in a served text
        for c in self.claims:
            if self._excerpt_in_page(c["url"], c["excerpt"]):
                continue
            if c["url"] not in order and self._needs_full(c["url"]):
                order.append(c["url"])
        for u in self.search_urls:
            if u not in order and self._needs_full(u):
                order.append(u)
        batches = [order[i:i + BATCH] for i in range(0, len(order), BATCH)]
        if batches:
            with ThreadPoolExecutor(max_workers=len(batches)) as pool:
                list(pool.map(self.extract, batches))
        # research citations still unverified and not yet requested once: nothing further (never pay twice)

    def _excerpt_in_page(self, url: str, excerpt: str) -> bool:
        p = self.pages.get(url)
        if not p:
            return False
        prose = collapse(p["prose"])
        return collapse(excerpt) in prose

    # --------------------------------------------------------------- decide
    def decide(self) -> dict[str, dict]:
        cands: dict[str, dict[Any, list[tuple[str, str, float | None]]]] = {f: {} for f in FIELDS}

        def add(field, value, url, excerpt, ts):
            lst = cands[field].setdefault(value, [])
            if all(u != url for u, _, _ in lst):
                lst.append((url, excerpt, ts))

        for url, p in self.pages.items():
            if not p.get("searched"):
                continue
            ts = _parse_time(p["header"].get("Effective")) or _parse_time(p["header"].get("Published"))
            for sent, f, v in support.supports_in_prose(p["prose"], self.domain, complete_tail=p["complete"]):
                add(f, v, url, sent, ts)
        for c in self.claims:
            ex = collapse(c["excerpt"])
            if not self._excerpt_in_page(c["url"], ex):
                continue
            v = support.supported_value(ex, self.domain, c["field"])
            if v is None or v != c["value"]:
                continue
            p = self.pages[c["url"]]
            ts = _parse_time(p["header"].get("Effective")) or _parse_time(p["header"].get("Published"))
            add(c["field"], v, c["url"], ex, ts)

        out: dict[str, dict] = {}
        for f in FIELDS:
            vals = cands[f]
            if not vals:
                out[f] = {"value": None, "status": "unknown", "citations": []}
                continue

            def key(v):
                lst = vals[v]
                latest = max((t for _, _, t in lst if t is not None), default=float("-inf"))
                return (-len(lst), -latest, str(v))
            best = sorted(vals, key=key)[0]
            cites = [{"url": u, "excerpt": e, "provider": "nimble"} for u, e, _ in vals[best][:MAX_CITES]]
            out[f] = {"value": best, "status": "known", "citations": cites}
        return out


def run_build(ctx) -> None:
    """ctx: has .domain, .charge(units), .cancelled(), .finish(ok, fields)."""
    g = Gather(ctx, ctx.domain)
    try:
        t = threading.Thread(target=g.run, daemon=True)
        t.start()
        t.join(max(0.0, HARD_END + WATCHDOG_SLACK - (time.monotonic() - g.t0)))
        g.closed = True
        fields = g.decide() if g.ok > 0 else None
        ctx.finish(g.ok > 0, fields)
    except BaseException:  # noqa: BLE001
        ctx.finish(g.ok > 0, None)
