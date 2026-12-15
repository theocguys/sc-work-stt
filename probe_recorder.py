"""Read-only background readiness check before asking for an unlink."""

import asyncio
import time

from owner_link import Stop, precheck, require
from paired_device import advertisement, parse_info
from recorder import INFO, BleakClient, Channel, discover
from vault import get_state, state


async def check():
    precheck()
    state("probe_result", {"phase": "Keychain passed, checking Bluetooth", "time": time.time()})
    owner = get_state("owner_device")
    matched = [
        (d, a) for d, a, _, m in await discover(7) if m and advertisement(a)[0] == owner["hardware"]
    ]
    require(len(matched) == 1, "Recorder out of range or connected elsewhere.")
    d, ad = matched[0]
    async with BleakClient(d, timeout=15, pair=False) as client:
        ch = Channel(client)
        await ch.start()
        await ch.send(INFO, b"")
        info = parse_info(await ch.expect(INFO))
        require(
            info.pop("serial_digest") == owner["serial"] and info["firmware"] == "03.68",
            "Unexpected device.",
        )
        return {"phase": "passed", "bound": advertisement(ad)[1], **info}


if __name__ == "__main__":
    try:
        result = asyncio.run(check())
    except Exception as e:  # noqa: BLE001 - keep transport secrets out of logs
        result = {"phase": str(e) if isinstance(e, Stop) else type(e).__name__, "time": time.time()}
    state("probe_result", result)
