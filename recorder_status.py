"""Read-only public-to-loopback status; transport instrumentation is best effort."""
import fcntl
import math
import re
import sqlite3
import time

from vault import DATA, get_state, state

def observe(phase, **facts):
    try:
        state("recorder_live", {"phase": phase, "time": time.time(), **facts} if phase else None)
    except (sqlite3.Error, OSError):
        pass  # a status display must never interrupt a recording import


def busy():
    try:
        with (DATA / "recorder.lock").open("rb") as lock:
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        pass
    return False


def recorder_status(now=None):
    now = time.time() if now is None else now
    active = busy()
    is_auto = bool(get_state("auto_ble"))
    live = get_state("recorder_live") or {}
    last = get_state("bluetooth") or {}
    checked = last.get("time")
    msg = last.get("message", "")
    phase = live.get("phase")
    detail = None
    transfer = None
    fresh = active and (now - (live.get("time") or 0)) < 30
    legacy_pct = re.search(r"Copying (?:audio )?directly .*?(\d{1,3})%", msg, flags=re.I)
    if fresh and phase in ("transferring", "validating"):
        count = live.get("received")
        total = live.get("total")
        progress = min(100, max(0, math.floor(count / total * 100))) if total and count is not None else None
        transfer = dict(bytes_received=count, total_bytes=total, percent=progress,
                        elapsed_seconds=live.get("elapsed"), eta_seconds=live.get("eta"))
        status, connected = "transferring", True
        label = "Verifying recording" if phase == "validating" else "Syncing recording"
    elif active and checked and now - checked < 100 and msg.lower().startswith("copying "):
        status, connected, label = "transferring", True, "Syncing recording"
        transfer = dict(bytes_received=None, total_bytes=None,
                        percent=min(100, int(legacy_pct[1])) if legacy_pct else None,
                        elapsed_seconds=None, eta_seconds=None)
    elif active:
        status, connected, label = ("connected", True, "Connected · checking files") if fresh and phase == "connected" else ("checking", None, "Checking recorder")
        if phase == "transferring" and not fresh:
            label = "Waiting for transfer data"
    elif not is_auto and get_state("verified_device"):
        status, connected, label = "idle", None, "Sync paused"
    elif checked and last.get("ok") is False and now - checked < 125:
        status, connected, label = "disconnected", False, "Not connected"
        if "turn on bluetooth" in msg.lower():
            label = "Bluetooth is off"
        elif any(w in msg.lower() for w in ("recording in progress", "recorder busy")):
            status, connected, label = "idle", None, "Recorder is recording"
        elif "unverified" in msg.lower():
            status, connected, label = "unknown", None, "Connection unverified"
        detail = msg[:220]
    elif checked and last.get("ok") and now - checked < 125 and not msg.lower().startswith("copying "):
        status, connected, label = "idle", None, "Ready · last check connected"
    elif not get_state("verified_device"):
        status, connected, label = "unknown", None, "Recorder not linked"
    else:
        status, connected, label = "unknown", None, "No recent connection check"
    return dict(state=status, connected=connected, label=label, transfer=transfer,
                checked_at=checked, detail=detail, automatic=is_auto)
