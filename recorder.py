"""Owner-scoped D3200 import. Only the foreground --pair flow can enroll.
No unlink, control, clock sync, recording deletion or firmware operations.
Uses the reviewed GPLv3+ D3200 SDK helpers from research/d3200.
"""

import argparse
import asyncio
import datetime as dt
import fcntl
import json
import os
import struct
import subprocess
import tempfile
import time

from bleak import BleakClient
from bleak.exc import BleakBluetoothNotAvailableError, BleakBluetoothNotAvailableReason
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from tools.d3200_sdk_crypto import (
    decrypt_data_chunk,
    derive_session_key,
    parse_file_header,
    unwrap_file_key,
)

from discovery import SERVICE, discover
from owner_link import AUTH, CONFIRM, PAIR, Denied, Stop, authenticate, enroll, require
from paired_device import advertisement, parse_info
from staging import Partial, write_ogg
from recorder_status import observe
from vault import (
    DATA,
    complete_ogg,
    get_state,
    ingest,
    setup,
    sha,
    stamp,
    state,
    strict_check,
)

INFO = (1, 1)
LIST = (0x1A, 0x0E)
LIST_WITH_END = (0x1B, 0x0E)  # diagnostic first page only
SESSION = (0x2E, 1)
READ = (0x1A, 7)
END = (0x1A, 10)
AUDIO = (0x1A, 8)
WRITE_UUID = "00007777-0000-1000-8000-00805f9b34fb"
NOTIFY_UUID = "00008888-0000-1000-8000-00805f9b34fb"


def command(op, body, *, pairing=False):
    require(
        (op == INFO and body == b"")
        or (op == LIST and len(body) == 2)
        or (op == LIST_WITH_END and body == bytes(2))
        or (op == SESSION and len(body) == 65 and body[0] == 4)
        or (op == AUTH and len(body) == 62 and body[0] == 44 and body[45] == 16)
        or (
            pairing
            and op == PAIR
            and len(body) == 112
            and body[:2] == bytes([1, 40])
            and body[46:48] == bytes([65, 4])
        )
        or (
            op == READ
            and len(body) == 9
            and int.from_bytes(body[:4], "little") % 166 == 0
            and int.from_bytes(body[:4], "little") < 166 * 1_440_000
            and body[-1] == 0
        ),
        "Blocked command",
    )
    packet = bytes([8, 238, 0, 0, 0, *op]) + struct.pack("<H", 10 + len(body)) + body
    return packet + bytes([sum(packet) % 256])


def known_apple_device(ad):
    # Compare in memory to the existing Bluetooth entry. Never log an address.
    info = json.loads(
        subprocess.check_output(
            ["/usr/sbin/system_profiler", "SPBluetoothDataType", "-json"], timeout=15
        )
    )["SPBluetoothDataType"][0]
    known = set()
    for section in ("device_connected", "device_not_connected"):
        for device in info.get(section, []):
            for name, props in device.items():
                if name.lower() == "soundcore work":
                    value = props.get("device_address", "").replace(":", "").replace("-", "")
                    if len(value) == 12:
                        known.add(bytes.fromhex(value))
    for company, payload in ad.manufacturer_data.items():
        mac = (company.to_bytes(2, "little") + payload)[:6]
        if len(mac) == 6 and (mac in known or mac[:-1] + bytes([(mac[-1] - 1) % 256]) in known):
            return True
    return False


class Channel:
    def __init__(self, client):
        self.client = client
        self.q = asyncio.Queue(maxsize=4096)
        self.buf = bytearray()
        self.overflow = False
        self.pairing = False

    async def start(self):
        svc = self.client.services.get_service(SERVICE)
        require(
            svc and svc.get_characteristic(WRITE_UUID) and svc.get_characteristic(NOTIFY_UUID),
            "Unexpected service",
        )
        self.write = svc.get_characteristic(WRITE_UUID)
        await self.client.start_notify(svc.get_characteristic(NOTIFY_UUID), self.notify)

    def notify(self, _, data):
        if self.q.full():
            self.overflow = True
        else:
            self.q.put_nowait(bytes(data))

    async def send(self, op, body):
        await self.client.write_gatt_char(
            self.write,
            command(op, body, pairing=self.pairing),
            response="write-without-response" not in self.write.properties,
        )

    async def receive(self):
        while True:
            require(not self.overflow, "Transfer queue full")
            if len(self.buf) >= 9:
                size = int.from_bytes(self.buf[7:9], "little")
                require(self.buf[:2] == bytes([9, 255]) and 10 <= size <= 8192)
                if len(self.buf) >= size:
                    frame = bytes(self.buf[:size])
                    del self.buf[:size]
                    require(sum(frame[:-1]) % 256 == frame[-1], "Checksum error")
                    op = tuple(frame[5:7])
                    body = frame[9:-1]
                    if op in (AUTH, LIST, LIST_WITH_END, READ, SESSION, PAIR) and body == bytes([255]):
                        raise Denied("Recorder rejected access. Automatic imports paused.")
                    return op, body, frame
            self.buf.extend(await asyncio.wait_for(self.q.get(), 8))

    async def expect(self, wanted, timeout=12):
        async with asyncio.timeout(timeout):
            while True:
                try:
                    op, body, frame = await self.receive()
                except TimeoutError:
                    if wanted == CONFIRM and self.client.is_connected:
                        continue
                    raise
                if op == wanted:
                    require(frame[4] & 15 == 1, "Recorder declined the requested operation.")
                    return body


async def inventory(channel):
    files = {}
    for page in range(512):
        await channel.send(LIST, struct.pack("<H", page))
        payload = await channel.expect(LIST)
        require(len(payload) >= 2)
        n = int.from_bytes(payload[:2], "little")
        require(n <= 10 and len(payload) >= 2 + 8 * n)
        for i in range(n):
            file_id, size = struct.unpack_from("<II", payload, 2 + i * 8)
            if file_id and size:
                require(file_id not in files, "Repeated page. No transfer.")
                files[file_id] = size
        if len(payload) >= 10 + 8 * n:
            current, _ = struct.unpack_from("<II", payload, 2 + 8 * n)
            require(not current, "Recorder busy. Try when recording has stopped.")
        if n < 10:
            return files
        await asyncio.sleep(0.5)
    raise Stop("Inventory exceeded page limit")


async def session(channel):
    key = ec.generate_private_key(ec.SECP256R1())
    await channel.send(
        SESSION,
        key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
        ),
    )
    payload = await channel.expect(SESSION)
    require(len(payload) >= 65 and payload[0] == 4)
    device = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), payload[:65])
    return derive_session_key(key.exchange(ec.ECDH(), device))


async def download(channel, file_id, session_key, staged=None):
    packets = [] if staged is None else staged
    overlap = bool(len(packets))
    offset = max(0, len(packets) - 1) * 166
    await channel.send(READ, struct.pack("<IIB", offset, file_id, 0))
    header = None
    async with asyncio.timeout(9000):
        while True:
            op, body, raw = await channel.receive()
            if op == READ:
                require(header is None and len(raw) >= 97)
                header = parse_file_header(raw)
                require(
                    header.file_id == file_id and header.status == 0, "File changed or recorder busy."
                )
                require(
                    0 < header.file_size <= 166 * 1_440_000 and header.file_size % 166 == 0,
                    "Unknown file-size convention",
                )
                if staged is not None:
                    require(
                        header.file_size == 166 * staged.total, "Header and listed duration disagree."
                    )
                file_key = unwrap_file_key(session_key, header)
            elif op in (AUDIO, (0x1A, 0x12)):
                require(header and len(body) % 166 in (0, 165) and len(body) > 0)
                for offset in range(0, len(body), 166):
                    seq = struct.unpack_from("<I", body, offset)[0]
                    require(seq < header.file_size // 166, "Out of range packet")
                    packet = decrypt_data_chunk(
                        file_key, header.nonce, seq, body[offset + 5 : offset + 165]
                    )
                    if overlap:
                        overlap = False
                        if seq == 0 and len(staged) > 1:
                            # A recorder that ignores offsets just restarted the transfer.
                            staged.restart()
                        else:
                            staged.verify_overlap(seq, packet)
                            continue
                    if staged is not None:
                        staged.append(seq, packet)
                    else:
                        require(seq == len(packets), "Missing or repeated packet")
                        packets.append(packet)
            elif op == END:
                require(
                    header and not overlap and len(packets) * 166 == header.file_size,
                    "Incomplete transfer",
                )
                require(
                    len(body) >= 9 and int.from_bytes(body[5:9], "little") == file_id,
                    "End marker mismatch",
                )
                return packets


def publish(file_id, packets):
    name = dt.datetime.fromtimestamp(file_id).strftime("%Y-%m-%d %H-%M-%S") + f" D3200 {file_id}.ogg"
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=DATA / "inbox", suffix=".part", delete=False) as f:
            tmp = type(DATA)(f.name)
            write_ogg(f, packets)
            f.flush()
            os.fsync(f.fileno())
        require(complete_ogg(tmp) and strict_check(tmp), "Audio validation failed")
        dest = DATA / "inbox" / name
        if dest.exists():
            require(sha(tmp) == sha(dest), "Conflicting file ID. Existing file retained.")
        else:
            os.link(tmp, dest)
        return {"name": name, "sha": sha(dest), "packets": len(packets)}
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


async def connect_once(args, owner, *, pairing=False):
    found = await discover(8 if pairing else 6)
    candidates = [
        (d, a) for d, a, _, matched in found if matched and advertisement(a)[0] == owner["hardware"]
    ]
    require(
        len(candidates) == 1,
        "Waiting for your D3200 to come within range and disconnect from other apps.",
    )
    d, ad = candidates[0]
    _, bound = advertisement(ad)
    token = owner["hardware"]
    if pairing:
        require(
            bound is False,
            "Your recorder still reports an account link. Check Linked Account in the soundcore app. Mac pairing has not started.",
        )
        require(ad.rssi >= -74, "Bluetooth signal is weak. Bring the recorder closer to the Mac.")
    count = 0
    async with BleakClient(d, timeout=16, pair=False) as client:
        ch = Channel(client)
        await ch.start()
        await ch.send(INFO, b"")
        info = parse_info(await ch.expect(INFO))
        require(info.pop("serial_digest") == owner["serial"], "Recorder identity mismatch.")
        require(info["firmware"] == "03.68", "Unverified firmware. No changes made.")
        state("recorder_info", {**info, "bound": bound})
        if args.info:
            return f"Firmware {info['firmware']}. Linked {bound}. In case {info['charging']}. Recording {info['recording']}."
        if info["recording"]:
            raise Stop("Recording in progress. Waiting until it stops.")
        if pairing:
            ch.pairing = True
            await enroll(ch, owner["serial"], bound=bound, in_case=info["charging"])
            return
        require(bound, "Recorder is unlinked. Only foreground setup can pair it.")
        key = await session(ch)
        await authenticate(ch, owner["serial"])
        observe("connected")
        files = await inventory(ch)
        print(f"Authenticated. Listed {len(files)} recording(s).", flush=True)
        state("verified_device", token)
        state(
            "last_inventory",
            {
                "time": time.time(),
                "files": len(files),
                "source": "background" if args.auto else "foreground",
            },
        )
        if args.list or args.pair or args.enable:
            if args.enable or args.pair:
                state("auto_ble", token)
                state("sync_requested", True)
            return f"Direct connection verified. {len(files)} on recorder."
        if not files:
            return "Connected. Recorder is empty."

        def needed(fid):
            item = get_state(f"ble:{token}:{fid}")
            if not item or item["size"] != files[fid]:
                return True
            target = DATA / "inbox" / item["name"]
            if not target.is_file():
                return True
            if item.get("stamp") == stamp(target.stat()):
                return False
            return sha(target) != item["sha"]

        ids = [fid for fid in sorted(files, reverse=True) if needed(fid)]
        if not ids:
            return "Connected. All listed recordings have been saved."
        await asyncio.sleep(1)
        require(files == await inventory(ch), "File list changed. Waiting for an idle recorder.")
        for fid in ids[: 5 if args.auto else 1]:
            if args.auto and get_state("auto_ble") != token:
                break
            state(
                "bluetooth",
                {"time": time.time(), "message": "Copying audio directly from the D3200…", "ok": True},
            )
            with Partial(DATA, token, fid, files[fid]) as partial:
                packets = await download(ch, fid, key, partial)
                require(len(packets) * 20 == files[fid], "Received duration differs from the file list.")
                partial.report(phase="validating")
                result = await asyncio.to_thread(publish, fid, packets)
                target = DATA / "inbox" / result["name"]
                fp = stamp(target.stat())
                require(
                    await asyncio.to_thread(ingest, target, fp) == result["sha"],
                    "Archive verification failed.",
                )
                state(f"ble:{token}:{fid}", dict(result, size=files[fid], stamp=fp))
                partial.cleanup = True
            state(
                "last_direct",
                {
                    "time": time.time(),
                    "seconds": len(packets) / 50,
                    "source": "background" if args.auto else "foreground",
                },
            )
            count += 1
            await asyncio.sleep(0.5)
    return f"Validated and saved {count} recording(s) directly."


async def run(args):
    owner = get_state("owner_device")
    require(
        owner and owner.get("hardware") and owner.get("serial"), "Owner device has not been identified."
    )
    if args.auto:
        require(
            get_state("auto_ble") == owner["hardware"] == get_state("verified_device"),
            "Automatic Bluetooth imports are paused.",
        )
    if args.pair:
        require(not get_state("auto_ble"), "Automatic imports already enabled.")
        await connect_once(args, owner, pairing=True)
        print("Reconnecting for a separate authenticated check…", flush=True)
        await asyncio.sleep(3)
    return await connect_once(args, owner)


def main():
    setup()
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    for flag in ("info", "list", "enable", "auto", "disable", "pair"):
        group.add_argument("--" + flag, action="store_true")
    args = parser.parse_args()
    if args.disable:
        state("auto_ble", None)
        print("Automatic Bluetooth imports paused")
        return
    lock = (DATA / "recorder.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("Another recorder check is running.")
        return
    ok = False
    if not args.info:
        observe("checking")
    try:
        message = asyncio.run(run(args))
        ok = True
    except BleakBluetoothNotAvailableError as e:
        if e.reason == BleakBluetoothNotAvailableReason.POWERED_OFF:
            message = "Turn on Bluetooth in Mac Control Center to reach your recorder."
        else:
            message = "Bluetooth unavailable. Check Bluetooth access in Mac System Settings."
    except Denied as e:
        state("auto_ble", None)
        message = str(e)
    except Stop as e:
        message = str(e)
    except Exception as e:  # noqa: BLE001 - keep transport secrets out of logs
        message = type(e).__name__ + " during Bluetooth check. Connection unverified."
    if not args.info:
        try:
            state("bluetooth", {"time": time.time(), "message": message, "ok": ok})
        finally:
            observe(None)
    print(message, flush=True)
    if not ok:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
