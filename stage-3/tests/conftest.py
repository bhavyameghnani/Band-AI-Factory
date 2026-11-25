import os
import tempfile

# the service keeps durable state on disk; tests use a throwaway directory (inherited by spawned services)
os.environ.setdefault("DOSSIER_DATA_DIR", tempfile.mkdtemp(prefix="dossier-test-"))

import time

import pytest


@pytest.fixture(autouse=True)
def _drain_builds():
    """No build thread of a previous test may still be issuing provider calls when the next one starts."""
    def drain():
        import sys
        mod = sys.modules.get("app.main")
        if mod is None:
            return
        end = time.time() + 30
        while time.time() < end:
            with mod.store.lock:
                if mod.store.active == 0:
                    return
            time.sleep(0.1)
    drain()
    yield
    drain()
