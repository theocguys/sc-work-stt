"""Per-user LaunchAgent control. No root privileges."""

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from vault import DATA, ROOT

label = "local.workarchive.open.library"
file = Path.home() / "Library/LaunchAgents" / (label + ".plist")
target = "gui/" + str(os.getuid())


def control(*args, check=True):
    return subprocess.run(
        ["/bin/launchctl", *args],
        check=check,
        stdout=subprocess.DEVNULL,
        stderr=None if check else subprocess.DEVNULL,
    )


if __name__ == "__main__":
    cmd = sys.argv[1]
    if cmd in ("install", "config"):
        spec = {
            "Label": label,
            "ProgramArguments": [
                str(ROOT / "offline"),
                str(ROOT / ".venv/bin/python"),
                str(ROOT / "service.py"),
            ],
            "WorkingDirectory": str(ROOT),
            "EnvironmentVariables": {
                "WORK_ARCHIVE": str(DATA),
                "WORK_ARCHIVE_BLE": "1" if "--ble" in sys.argv[2:] else "0",
            },
            "RunAtLoad": True,
            "KeepAlive": True,
            "ProcessType": "Background",
            "Nice": 8,
            "ThrottleInterval": 20,
            "StandardErrorPath": str(DATA / "logs/launch-error.log"),
            "StandardOutPath": str(DATA / "logs/launch.log"),
            "Umask": 63,
        }
        if cmd == "config":
            sys.stdout.buffer.write(plistlib.dumps(spec))
            sys.exit(0)
        file.parent.mkdir(exist_ok=True, parents=True)
        if file.exists() and plistlib.loads(file.read_bytes()) != spec:
            raise RuntimeError("An unrelated agent already exists")
        file.write_bytes(plistlib.dumps(spec))
        if control("print", target + "/" + label, check=False).returncode:
            control("bootstrap", target, str(file))
        else:
            print("Already installed; no service restart performed.")
    elif cmd == "stop":
        control("bootout", target + "/" + label)
    elif cmd == "start":
        control("bootstrap", target, str(file))
    elif cmd == "restart":
        control("kickstart", "-k", target + "/" + label)
    elif cmd == "uninstall":
        control("bootout", target + "/" + label, check=False)
        if file.exists() and plistlib.loads(file.read_bytes()).get("WorkingDirectory") == str(ROOT):
            file.unlink()
    else:
        raise SystemExit("install [--ble] | config [--ble] | stop | start | restart | uninstall")
