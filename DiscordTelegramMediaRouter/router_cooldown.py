"""Persist only a rate-limit deadline, never credentials or forwarding state."""
import json
import math
import os
import time
from pathlib import Path

COOLDOWN_FILE = Path(os.environ.get("ROUTER_COOLDOWN_FILE", str(Path(__file__).with_name("router_cooldown.json"))))
FALLBACK_SECONDS = 24 * 60 * 60


class RateLimited(RuntimeError):
    pass


def positive_seconds(value):
    try:
        seconds = float(value)
        return seconds if math.isfinite(seconds) and seconds > 0 else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def read_deadline():
    if not COOLDOWN_FILE.exists():
        return 0
    value = json.loads(COOLDOWN_FILE.read_text())["until"]
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise RuntimeError("Invalid router cooldown state; refusing to contact APIs")
    return value


def remaining():
    return max(0, math.ceil(read_deadline() - time.time()))


def stop_for_rate_limit(service, retry_after=0):
    """Abort on terminal throttling, using the longer of 24 h or the server wait."""
    until = max(read_deadline(), math.ceil(time.time() + max(FALLBACK_SECONDS, positive_seconds(retry_after)) + 1))
    tmp = COOLDOWN_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps({"until": until}) + "\n")
    tmp.replace(COOLDOWN_FILE)
    raise RateLimited(f"{service} rate limit: sync paused until Unix time {until}")


def discord_retry_after(response):
    try:
        body = response.json()
        body_wait = positive_seconds(body.get("retry_after")) if isinstance(body, dict) else 0
    except ValueError:
        body_wait = 0
    return max(body_wait, positive_seconds(response.headers.get("Retry-After")))


def is_telegram_rate_limit(exc):
    return getattr(exc, "code", None) in (420, 429)
