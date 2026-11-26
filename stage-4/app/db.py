"""Durable state (stage 3, R34): SQLite WAL with synchronous=FULL on the container filesystem.

Every mutation is written (and committed) before the HTTP response is produced. Reads are served from memory."""
from __future__ import annotations

import json
import os
import sqlite3

TRANSIENT = ("build_time", "spent_before")


class DB:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=FULL")
        for t in ("users", "tokens", "dossiers", "idem", "changes", "batches", "meta"):
            self.con.execute(f"CREATE TABLE IF NOT EXISTS {t} (k TEXT PRIMARY KEY, v TEXT NOT NULL)")

    # --- primitive
    def put(self, table: str, key: str, value) -> None:
        self.con.execute(f"INSERT OR REPLACE INTO {table} (k, v) VALUES (?, ?)", (key, json.dumps(value)))

    def tx(self):
        return _Tx(self.con)

    def load(self) -> dict:
        out = {}
        for t in ("users", "tokens", "dossiers", "idem", "changes", "batches", "meta"):
            out[t] = {k: json.loads(v) for k, v in self.con.execute(f"SELECT k, v FROM {t}")}
        return out

    def wipe(self) -> None:
        for t in ("users", "tokens", "dossiers", "idem", "changes", "batches", "meta"):
            self.con.execute(f"DELETE FROM {t}")


class _Tx:
    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN IMMEDIATE")
        return self

    def __exit__(self, et, ev, tb):
        self.con.execute("ROLLBACK" if et else "COMMIT")
        return False


def dossier_blob(d: dict) -> dict:
    b = {k: v for k, v in d.items() if k not in TRANSIENT}
    b["state"] = d["last_state"] or "failed" if d["state"] == "building" else d["state"]
    return b


def batch_blob(b: dict) -> dict:
    return {k: v for k, v in b.items() if k not in ("running", "reserved")}


class WAL:
    """Write-ahead spend journal (R46): one row per running build. synchronous=NORMAL in WAL mode survives the
    process being killed (the data is in the OS cache); the main state db keeps synchronous=FULL."""

    def __init__(self, path: str):
        import threading
        self.lock = threading.Lock()
        self.con = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.execute("CREATE TABLE IF NOT EXISTS inflight (k TEXT PRIMARY KEY, v TEXT NOT NULL)")

    def put(self, domain: str, rec: dict) -> None:
        with self.lock:
            self.con.execute("INSERT OR REPLACE INTO inflight (k, v) VALUES (?, ?)", (domain, json.dumps(rec)))

    def delete(self, domain: str) -> None:
        with self.lock:
            self.con.execute("DELETE FROM inflight WHERE k=?", (domain,))

    def rows(self) -> dict:
        with self.lock:
            return {k: json.loads(v) for k, v in self.con.execute("SELECT k, v FROM inflight")}

    def wipe(self) -> None:
        with self.lock:
            self.con.execute("DELETE FROM inflight")
