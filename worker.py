"""Single-job worker. The SQLite status is a checkpoint after each stage."""

import logging
import subprocess
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from note_handoff import publish as publish_local_note
from vault import DATA, ROOT, Watcher, db, get_state, get_track, modify, state

logger = logging.getLogger(__name__)


def configure_logger():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[RotatingFileHandler(DATA / "logs/service.log", maxBytes=1_000_000, backupCount=4)],
    )


def notify():
    import os

    if os.environ.get("WORK_ARCHIVE"):
        return
    result = subprocess.run(
        [
            "/usr/bin/osascript",
            "-e",
            'display notification "Your recording is ready to review." with title "Work Archive"',
        ],
        check=False,
        capture_output=True,
        timeout=10,
    )
    logger.info("notification exit %d", result.returncode)


def recover():
    with db() as c:
        c.execute("UPDATE tracks SET status='queued' WHERE status='transcribing'")
        c.execute("UPDATE tracks SET status='transcribed' WHERE status='summarizing'")


def claim():
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        row = c.execute(
            "SELECT id,status FROM tracks WHERE status IN ('queued','transcribed') ORDER BY status='transcribed' DESC,imported LIMIT 1"
        ).fetchone()
        if not row:
            return None
        stage = "transcribing" if row["status"] == "queued" else "summarizing"
        modify(c, row["id"], status=stage)
        return row["id"], stage


def handle(job):
    tid, stage = job
    start = time.time()
    logger.info("%s %s", stage, tid[:8])
    try:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "worker.py"), tid, stage],
            check=False,
            timeout=10800,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        if proc.returncode:
            raise RuntimeError("stage exit " + str(proc.returncode))
    except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
        with db() as c:
            modify(c, tid, status="failed", error=stage + " · " + type(e).__name__)
        logger.error("%s %s failed %s", stage, tid[:8], type(e).__name__)
        return
    logger.info("%s %s finished in %.1fs", stage, tid[:8], time.time() - start)
    if stage == "summarizing":
        publish_local_note(tid)
        try:
            notify()
        except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
            logger.warning("notification %s", type(e).__name__)


def queue():
    publish_local_note()
    while True:
        try:
            task = claim()
            if task:
                handle(task)
            else:
                time.sleep(4)
        except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
            logger.error("queue %s", type(e).__name__)
            time.sleep(10)


def watch():
    w = Watcher()
    while True:
        try:
            w.scan()
        except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
            logger.error("watch %s", type(e).__name__)
        time.sleep(15)


def ble():
    due = 0
    while True:
        try:
            if get_state("probe_requested"):
                state("probe_requested", False)
                result = subprocess.run(
                    [sys.executable, str(ROOT / "probe_recorder.py")],
                    capture_output=True,
                    timeout=105,
                    check=False,
                )
                if result.returncode:
                    logger.warning("recorder preflight exit %d", result.returncode)
            if get_state("auto_ble") and (time.monotonic() >= due or get_state("sync_requested")):
                state("sync_requested", False)
                result = subprocess.run(
                    [sys.executable, str(ROOT / "recorder.py"), "--auto"],
                    check=False,
                    timeout=9300,
                    capture_output=True,
                )
                due = time.monotonic() + 50
                if result.returncode:
                    logger.warning("recorder import exit %d", result.returncode)

        except Exception as e:  # noqa: BLE001 - keep transport secrets out of logs
            logger.warning("bluetooth %s", type(e).__name__)
            due = time.monotonic() + 60
        time.sleep(4)


def start():
    recover()
    tasks = (watch, queue, ble) if os.getenv("WORK_ARCHIVE_BLE") == "1" else (watch, queue)
    for task in tasks:
        threading.Thread(target=task, daemon=True).start()


if __name__ == "__main__":
    import fcntl

    configure_logger()
    with (DATA / "job.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        tid, stage = sys.argv[1:]
        with db() as c:
            t = get_track(c, tid)
        if t["status"] != stage:
            sys.exit()
        try:
            if stage == "transcribing":
                import speech

                speech.process(t)
            elif stage == "summarizing":
                import intelligence

                intelligence.process(t)
            else:
                raise ValueError()
        except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
            import traceback

            here = traceback.extract_tb(e.__traceback__)[-1]
            logger.error(
                "%s %s %s %s:%d", stage, tid[:8], type(e).__name__, Path(here.filename).name, here.lineno
            )
            sys.exit(1)
