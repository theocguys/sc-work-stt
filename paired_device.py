"""Match the owner-selected D3200 across rotating CoreBluetooth identifiers."""

import hashlib
import struct
import time

from vault import get_state, setup, state


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def advertisement(ad):
    # Six manufacturer bytes identify the hardware, followed by the binding bit.
    records = [k.to_bytes(2, "little") + v for k, v in ad.manufacturer_data.items() if len(v) >= 5]
    if len(records) != 1 or len(set(records[0][:6])) < 2:
        return None, None
    return digest(records[0][:6]), bool(records[0][6] & 128)


def parse_info(payload):
    if len(payload) < 51 or len(set(payload[8:24])) < 3:
        raise ValueError("Invalid device identity")
    total, free = struct.unpack_from("<II", payload, 24)

    def percent(raw):
        return (raw + 1) * 10 if raw <= 9 else raw if raw <= 100 else None

    return {
        "serial_digest": digest(payload[8:24]),
        "firmware": payload[3:8].decode("ascii").strip("\0 "),
        "case_firmware": payload[33:38].decode("ascii").strip("\0 "),
        "mic_battery": percent(payload[1]),
        "case_battery": percent(payload[38]),
        "charging": payload[2] == 1,
        "recording": payload[50] != 0,
        "storage_kib": total,
        "free_kib": free,
        "time": time.time(),
    }


async def preflight():
    from recorder import (
        INFO,
        BleakClient,
        Channel,
        discover,
        known_apple_device,
        require,
    )

    devices = [(d, a) for d, a, n, m in await discover(6) if m and n and known_apple_device(a)]
    require(len(devices) == 1, "Expected the single recorder already known to this Mac.")
    d, ad = devices[0]
    identity, bound = advertisement(ad)
    require(identity and ad.rssi >= -74, "Recorder identity or range unclear.")
    async with BleakClient(d, timeout=16, pair=False) as client:
        channel = Channel(client)
        await channel.start()
        await channel.send(INFO, b"")
        info = parse_info(await channel.expect(INFO))
    token = info.pop("serial_digest")
    require(info["firmware"] == "03.68", "Firmware changed.")
    device_ref = {"hardware": identity, "serial": token}
    existing = get_state("owner_device")
    require(not existing or existing == device_ref, "Different device. Nothing changed.")
    state("owner_device", device_ref)
    state("recorder_info", {**info, "macos_match": True, "bound": bound})
    print("Matched saved hardware and read live device info.", info, "Bound", bound)


if __name__ == "__main__":
    import asyncio

    setup()
    asyncio.run(preflight())
