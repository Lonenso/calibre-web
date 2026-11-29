"""Per-source request pacing and persistent failure cooldowns."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import threading
import time

from . import cli_param

_lock = threading.RLock()
_gates = {}
_last = {}


class SourceCooldown(RuntimeError):
    pass


def state_path():
    return Path(cli_param.settings_path).parent / "metadata-source-health.json"


def _read():
    try:
        return json.loads(state_path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _write(state):
    path = state_path()
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def check(source):
    with _lock:
        entry = _read().get(source, {})
    remaining = entry.get("retry_at", 0) - time.time()
    if remaining > 0:
        raise SourceCooldown("{} 冷却中（{}，约 {} 秒后重试）".format(
            source, entry.get("reason", "请求失败"), int(remaining) + 1))


@contextmanager
def request_slot(source, interval=1.1):
    # Only the same source shares this lock; a slow API cannot block other APIs.
    with _lock:
        gate = _gates.setdefault(source, threading.Lock())
    check(source)
    with gate:
        check(source)  # A preceding request may have just failed.
        delay = interval - (time.monotonic() - _last.get(source, 0))
        if delay > 0:
            time.sleep(delay)
        _last[source] = time.monotonic()
        yield


def success(source):
    with _lock:
        state = _read()
        if source in state:
            state.pop(source)
            _write(state)


def failure(source, status=0, retry_after=0):
    # Store only categorical errors: never request URLs, queries, credentials or responses.
    with _lock:
        state = _read()
        previous = state.get(source, {})
        failures = previous.get("failures", 0) + 1
        seconds = 21600 if status == 403 else 3600 if status == 429 else min(3600, 120 * 2 ** min(failures - 1, 5))
        seconds = max(seconds, min(86400, max(0, retry_after)))
        reason = "HTTP " + str(status) if status else "网络请求失败"
        state[source] = {"failures": failures, "retry_at": time.time() + seconds, "reason": reason}
        _write(state)
