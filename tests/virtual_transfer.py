"""Exercise the complete owner-mode importer with a synthetic D3200, in a temporary library."""

import asyncio
import os
import secrets
import struct
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from tools.d3200_sdk_crypto import (
    FILE_KEY_HEAD,
    aes_ctr_crypt,
    decrypt_data_chunk,
    derive_session_key,
)
from tools.known_plaintext import parse_ogg_opus_packets

import owner_link
import recorder as r
from paired_device import digest
from vault import DATA, db, get_state, setup, state

assert (
    os.environ.get("WORK_ARCHIVE") and DATA.name.startswith("work-qa-") and (DATA / "test.ogg").exists()
)
assert DATA.resolve().parent != Path.home() / "Library/Application Support"
setup()
frames = parse_ogg_opus_packets((DATA / "test.ogg").read_bytes())
fid = 1797260090
ad = SimpleNamespace(manufacturer_data={1: bytes([2, 3, 4, 5, 0])}, rssi=-45)
hardware = r.advertisement(ad)[0]
sn = secrets.token_bytes(16)
state("owner_device", {"hardware": hardware, "serial": digest(sn)})


def frame(op, data):
    v = bytes([9, 255, 0, 0, 1, *op]) + struct.pack("<H", len(data) + 10) + data
    return v + bytes([sum(v) % 256])


class Fake:
    is_connected = True
    authenticated = False
    copies = 0

    def __init__(self, *a, **kw):
        self.services = self
        self.properties = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        pass

    def get_service(self, name):
        assert name == r.SERVICE
        return self

    def get_characteristic(self, name):
        return self

    async def start_notify(self, _, notify):
        self.notify = notify

    def send(self, op, data):
        raw = frame(op, data)
        for index in range(0, len(raw), 196):
            self.notify(None, raw[index : index + 196])

    async def write_gatt_char(self, _, raw, **kw):
        op = tuple(raw[5:7])
        p = raw[9:-1]
        if op == r.INFO:
            info = bytearray(56)
            info[2] = 1
            info[3:8] = b"03.68"
            info[8:24] = sn
            info[33:38] = b"1.2.2"
            self.send(op, bytes(info))
        elif op in (r.PAIR, r.SESSION):
            k = ec.generate_private_key(ec.SECP256R1())
            dev = k.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
            client = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p[-65:])
            shared = k.exchange(ec.ECDH(), client)
            if op == r.PAIR:
                assert r.advertisement(ad)[1] is False
                Fake.identity = p[2:42]
                Fake.binding = derive_session_key(shared)
                self.send(op, b"")
                self.send((7, 4), b"\x01")
                self.send(r.CONFIRM, b"\x01\x41" + dev + b"\x20" + shared)
                ad.manufacturer_data[1] = bytes([2, 3, 4, 5, 128])
            else:
                self.key = derive_session_key(shared)
                self.send(op, dev + shared)
        elif op == r.AUTH:
            assert aes_ctr_crypt(self.binding, p[-16:], p[1:45])[:40] == self.identity
            self.authenticated = True
            self.send(op, b"\0")
        elif op == r.LIST:
            assert self.authenticated
            self.send(op, struct.pack("<HIIII", 1, fid, len(frames) * 20, 0, 0))
        elif op == r.READ:
            assert self.authenticated and p == struct.pack("<IIB", 0, fid, 0)
            Fake.copies += 1
            nonce = secrets.token_bytes(16)
            iv = secrets.token_bytes(16)
            fk = secrets.token_bytes(32)
            self.send(
                op,
                struct.pack("<II", fid, len(frames) * 166)
                + nonce
                + aes_ctr_crypt(self.key, iv, FILE_KEY_HEAD + fk)
                + iv
                + b"\0",
            )
            for i in range(0, len(frames), 3):
                self.send(
                    r.AUDIO,
                    b"".join(
                        struct.pack("<IB", j, 0) + decrypt_data_chunk(fk, nonce, j, frames[j]) + b"\0"
                        for j in range(i, min(i + 3, len(frames)))
                    ),
                )
            self.send(r.END, bytes(5) + struct.pack("<I", fid))
        else:
            raise AssertionError("Unexpected command")


async def trial():
    args = SimpleNamespace(pair=True, auto=False, info=False, list=False, enable=False)
    with (
        patch.object(r, "BleakClient", Fake),
        patch.object(r, "discover", AsyncMock(return_value=[(None, ad, True, True)])),
    ):
        await r.run(args)
        assert get_state("auto_ble") == hardware
        args.pair = False
        args.auto = True
        await r.run(args)
        await r.run(args)
        assert Fake.copies == 1 and get_state("last_direct")["source"] == "background"
    state("auto_ble", None)
    with db() as c:
        assert c.execute("SELECT count(*) FROM tracks").fetchone()[0] == 1
    assert (owner_link.STORE / "owner.v1").is_file()
    print(
        "Simulation passed. Pairing, reauthentication, import and a second poll yielded one recording.",
        flush=True,
    )


asyncio.run(trial())
