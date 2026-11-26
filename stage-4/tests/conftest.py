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


def _mock_call(path, body=None):
    import json
    import urllib.request
    base = os.environ.get("MOCK_URL", "http://localhost:8090")
    admin = {"X-Mock-Admin": os.environ.get("MOCK_ADMIN_TOKEN", "local-admin")}
    r = urllib.request.Request(base + path, data=json.dumps(body).encode() if body is not None else None, headers=admin,
                               method="POST" if body is not None else "GET")
    with urllib.request.urlopen(r, timeout=5) as x:
        t = x.read()
        return json.loads(t) if t else None


@pytest.fixture(autouse=True)
def _quiesce_mock_after_delay_tests(request):
    """Tests that inject mock delays or kill/reset mid-build leave requests the mock already accepted: it logs them
    only when their delay ends, i.e. AFTER the next test's reset. Wait until the mock log is quiet, then reset it."""
    yield
    try:
        import inspect
        src = inspect.getsource(request.function)
    except (OSError, TypeError):
        return
    if '"delay"' not in src and "kill" not in src:
        return
    import re
    delays = [float(x) for x in re.findall(r'seconds"?\s*[:=]\s*(\d+(?:\.\d+)?)', src)]
    time.sleep(max(delays, default=0) + 1.5)  # the mock logs a delayed call only when its delay ends
    try:
        last, stable, end = -1, 0.0, time.time() + 14
        while time.time() < end and stable < 1.6:
            n = len(_mock_call("/_mock/log")["calls"])
            stable = stable + 0.2 if n == last else 0.0
            last = n
            time.sleep(0.2)
        _mock_call("/_mock/reset", {"epoch": 0})
    except Exception:
        pass
