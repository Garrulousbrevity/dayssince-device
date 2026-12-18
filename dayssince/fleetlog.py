"""Check-in to the HQ fleet log: one report per battery wake, and one every
few minutes while plugged in.

The HQ health poller reads the newest report (event "machine-stats") as the
device's heartbeat and vital signs. Each report says when the next one is due
(`next_report_by`): the next RTC wake on battery, a few minutes out while
plugged in. A report that doesn't arrive by then (+30 min) reads Down, so a
missed wake, a hang or a dead battery is noticed without the poller knowing
the schedule. `battery_alert_v` opts the battery into HQ's low-battery alert.

Credentials stay on the Pi, never in this public repo: config.FLEET_LOG_ENV
holds FLEET_LOG_{USER,PASSWORD,CLIENT_ID,TOKEN_URL,URL} for the device's
ServiceLogger service account (same format as DockerShit/scripts/fleet-log).
Without that file, reporting is skipped. Never raises: a logging problem must
not keep the Pi awake on battery or stop a panel update.
"""

import json
import logging
import os
import shutil
import time
from datetime import datetime

import requests

from . import config

logger = logging.getLogger(__name__)

EVENT = "machine-stats"
TIMEOUT = 8  # seconds per request; a battery wake shouldn't wait longer


def build_report(*, plugged: bool, battery: float | None, volts: float | None,
                 wake_reason: str | None, days_shown: int | None, panel_draw: str,
                 next_report_by: datetime, problems: list[str]) -> tuple[str, str, dict]:
    """(level, message, metadata) for one check-in. Pure, so it's testable."""
    metadata = {
        "power_mode": "plugged" if plugged else "battery",
        "panel_draw": panel_draw,
        "next_report_by": next_report_by.isoformat(timespec="seconds"),
        "battery_alert_v": config.BATTERY_ALERT_V,
    }
    if battery is not None:
        metadata["battery_pct"] = round(battery)
        metadata["battery_state"] = "charging" if plugged else "discharging"
    if volts is not None:
        metadata["battery_v"] = volts
    if wake_reason:
        metadata["wake_reason"] = wake_reason
    if days_shown is not None:
        metadata["days_shown"] = days_shown
    metadata.update(system_stats())

    if panel_draw == "failed" or problems:
        level = "ERROR"
    elif panel_draw == "fetch-failed":
        level = "WARN"
    else:
        level = "INFO"
    parts = [f"battery {round(battery)}%" if battery is not None else "battery unknown",
             "plugged in" if plugged else "on battery",
             f"showing {days_shown}" if days_shown is not None else "nothing shown yet",
             f"panel {panel_draw}",
             f"next report by {next_report_by.strftime('%a %H:%M')}"] + problems
    return level, ", ".join(parts), {k: str(v) for k, v in metadata.items()}


def system_stats() -> dict:
    """The same vital signs scripts/machine-stats sends for other machines."""
    out = {}
    try:
        usage = shutil.disk_usage("/")
        out["disk_root_pct"] = round(100 * usage.used / usage.total, 1)
    except OSError:
        pass
    try:
        info = {}
        with open("/proc/meminfo") as f:
            for line in f:
                key, value = line.split(":", 1)
                info[key] = int(value.split()[0])
        out["mem_pct"] = round(100 * (info["MemTotal"] - info["MemAvailable"]) / info["MemTotal"], 1)
    except (OSError, KeyError, ValueError):
        pass
    try:
        out["load1"] = round(os.getloadavg()[0], 2)
        with open("/proc/uptime") as f:
            out["uptime_h"] = round(float(f.read().split()[0]) / 3600, 1)
    except (OSError, ValueError):
        pass
    return out


def _load_env(path: str) -> dict:
    env = {}
    with open(path) as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                env[key.strip()] = value.strip()
    return env


def _token(env: dict) -> str:
    cache = os.path.join(os.path.dirname(config.STATE_PATH), "fleet-log-token.json")
    try:
        with open(cache) as f:
            cached = json.load(f)
        if cached.get("user") == env["FLEET_LOG_USER"] and cached["expires"] > time.time() + 60:
            return cached["token"]
    except (OSError, ValueError, KeyError):
        pass
    resp = requests.post(env["FLEET_LOG_TOKEN_URL"], data={
        "grant_type": "client_credentials",
        "client_id": env["FLEET_LOG_CLIENT_ID"],
        "username": env["FLEET_LOG_USER"],
        "password": env["FLEET_LOG_PASSWORD"],
        "scope": "openid email profile",
    }, timeout=TIMEOUT)
    resp.raise_for_status()
    reply = resp.json()
    try:  # best-effort: only saves a token request on the next plugged-in report
        fd = os.open(cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump({"user": env["FLEET_LOG_USER"], "token": reply["access_token"],
                       "expires": time.time() + int(reply.get("expires_in", 300))}, f)
    except OSError as err:
        logger.info("token cache not written: %s", err)
    return reply["access_token"]


def send(level: str, message: str, metadata: dict) -> bool:
    """Post one entry. True if HQ accepted it; never raises."""
    if not os.path.exists(config.FLEET_LOG_ENV):
        logger.info("no %s, skipping the fleet-log check-in", config.FLEET_LOG_ENV)
        return False
    try:
        env = _load_env(config.FLEET_LOG_ENV)
        metadata = {**metadata, "host": os.uname().nodename}
        query = "mutation Log($entries: [LogEntryInput!]!) { logEvents(entries: $entries) }"
        resp = requests.post(env["FLEET_LOG_URL"], json={"query": query, "variables": {"entries": [
            {"level": level, "event": EVENT, "message": message, "metadata": metadata}]}},
            headers={"Authorization": f"Bearer {_token(env)}"}, timeout=TIMEOUT)
        resp.raise_for_status()
        errors = resp.json().get("errors")
        if errors:
            logger.warning("fleet-log refused the check-in: %s", errors[0].get("message"))
            return False
        logger.info("checked in: %s", message)
        return True
    except Exception as err:
        logger.warning("fleet-log check-in failed: %s", err)
        return False
