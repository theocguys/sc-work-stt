"""Discover only D3200 candidates. No connection, pairing or recorder commands."""

import asyncio
import hashlib

from bleak import BleakScanner

SERVICE = "020cf5da-0000-1000-8000-00805f9b34fb"


def signature(device):
    return hashlib.sha256(device.address.encode()).hexdigest()[:16]


async def discover(timeout=14):
    observed = await BleakScanner.discover(timeout=timeout, return_adv=True)
    candidates = []
    for device, ad in observed.values():
        names = [(s or "").lower().strip() for s in (device.name, ad.local_name)]
        named = any(s.startswith(("soundcore work", "d3200")) for s in names)
        matched = SERVICE in ad.service_uuids
        if named or matched:
            candidates.append((device, ad, named, matched))
    return candidates


if __name__ == "__main__":
    found = asyncio.run(discover())
    print("Possible devices:", len(found))
    for d, a, named, matched in found:
        print(
            "Work name:",
            named,
            "Service:",
            matched,
            "signal:",
            a.rssi,
            "advertisement sizes:",
            [len(v) for v in a.manufacturer_data.values()],
            "id hash:",
            signature(d),
        )
