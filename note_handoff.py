"""Optional local-only outbox. Recording text is data, never a command."""
import argparse
import json
import logging
import os
import re
import tempfile
import time

import vault

LOGGER = logging.getLogger(__name__)
KEY = "local_note_handoff_after"


def publish(track_id=None):
    try:
        cutoff = vault.get_state(KEY)
        if not isinstance(cutoff, (int, float)) or isinstance(cutoff, bool):
            return 0
        with vault.db() as connection:
            sql = "SELECT id FROM tracks WHERE status='ready' AND imported>=?"
            keys = connection.execute(sql + (" AND id=?" if track_id else ""),
                                      (cutoff, track_id) if track_id else (cutoff,)).fetchall()
            directory = vault.DATA / "note-outbox"
            count = 0
            for (key,) in keys:
                if not re.fullmatch(r"[0-9a-f]{64}", key):
                    continue
                destination = directory / (key + ".json")
                if destination.exists():
                    continue
                track = vault.get_track(connection, key)
                notes = track.get("notes") or {}
                summary = notes.get("summary")
                if not isinstance(summary, str) or not summary.strip():
                    continue
                checked = track.get("checked") or []
                actions = [item for i, item in enumerate(notes.get("actions") or [])
                           if i not in checked and isinstance(item, str)]
                data = {"schema": 1, "recording_id": key, "summary": summary, "actions": actions}
                directory.mkdir(mode=0o700, exist_ok=True)
                with tempfile.NamedTemporaryFile(dir=vault.DATA, delete=False) as staging:
                    staging.write(json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8"))
                    name = staging.name
                try:
                    os.link(name, destination)
                    count += 1
                except FileExistsError:
                    pass
                finally:
                    os.unlink(name)
            return count
    except Exception as error:
        LOGGER.warning("Local note outbox: %s", type(error).__name__)
        return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("enable", "disable", "status"))
    action = parser.parse_args().action
    vault.setup()
    if action == "enable" and vault.get_state(KEY) is None:
        vault.state(KEY, time.time())
    elif action == "disable":
        vault.state(KEY, None)
    print("Enabled for new imports." if vault.get_state(KEY) is not None else "Disabled.")
    print(vault.DATA / "note-outbox")
