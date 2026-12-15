"""Local owner pairing for a previously identified, explicitly unlinked D3200.
Protocol reference: imraywang/openbean PR 3 (Apache-2.0), docs/PROTOCOL.md §8a.
"""

import hmac
import os
import secrets
import struct
import subprocess
import tempfile
import time

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from tools.d3200_sdk_crypto import aes_ctr_crypt, derive_session_key

from vault import DATA, ROOT

PAIR = (11, 135)
CONFIRM = (11, 136)
AUTH = (11, 139)
STORE = DATA / "recorder-private"


class Stop(Exception):
    pass


class Denied(Stop):
    pass


def require(valid, message="Invalid response. No file accepted."):
    if not valid:
        raise Stop(message)


def wrapping(operation, data):
    result = subprocess.run(
        [ROOT / "bin/recorder-vault", operation],
        input=data,
        capture_output=True,
        timeout=25,
        check=False,
    )
    require(
        result.returncode == 0 and len(result.stdout) == (132 if operation == "seal" else 104),
        "Local pairing protection unavailable. Unlock the login keychain.",
    )
    return result.stdout


def store_new(path, data):
    with tempfile.NamedTemporaryFile(dir=STORE, delete=False) as file:
        file.write(data)
        file.flush()
        os.fsync(file.fileno())
    try:
        os.link(file.name, path)
    finally:
        os.unlink(file.name)


def precheck():
    STORE.mkdir(mode=0o700, exist_ok=True)
    require(
        not STORE.is_symlink() and STORE.stat().st_mode & 0o077 == 0,
        "Private folder permissions changed.",
    )
    require(
        not (STORE / "owner.v1").exists() and not list(STORE.glob("recovery-*")),
        "Existing Mac pairing preserved.",
    )
    sample = secrets.token_bytes(104)
    with tempfile.TemporaryDirectory(dir=STORE) as tmp:
        from pathlib import Path

        test = Path(tmp) / "test"
        store_new(test, wrapping("seal", sample))
        require(wrapping("open", test.read_bytes()) == sample, "Keychain protection failed.")


def save(serial, identity, key):
    data = bytes.fromhex(serial) + identity + key
    try:
        sealed = wrapping("seal", data)
        require(hmac.compare_digest(wrapping("open", sealed), data))
        store_new(STORE / "owner.v1", sealed)
    except (Stop, OSError, subprocess.SubprocessError):
        # Last resort if the keychain becomes unavailable DURING physical confirmation.
        # Losing this new key could force another destructive re-pair.
        store_new(STORE / ("recovery-" + secrets.token_hex(8)), data)
        raise Stop("New pairing needs local recovery. Keep the private folder intact.") from None


def load(serial):
    p = STORE / "owner.v1"
    require(
        p.is_file() and not p.is_symlink() and not (p.stat().st_mode & 0o077),
        "No protected pairing available for this recorder.",
    )
    data = wrapping("open", p.read_bytes())
    require(hmac.compare_digest(bytes.fromhex(serial), data[:32]), "Wrong recorder. Pairing preserved.")
    return data[32:72], data[72:]


def timestamp():
    return struct.pack("<I", int(time.time()))


async def enroll(channel, serial, *, bound, in_case):
    require(bound is False, "Still linked. The Mac will not replace an existing pairing.")
    require(in_case, "Seat the recorder in its case first.")
    precheck()
    key = ec.generate_private_key(ec.SECP256R1())
    public = key.public_key().public_bytes(
        serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
    )
    identity = secrets.token_hex(20).encode("ascii")
    await channel.send(PAIR, b"\x01\x28" + identity + timestamp() + b"\x41" + public)
    require(await channel.expect(PAIR) == b"", "Pairing request declined.")
    print("READY — press the case button briefly once now.", flush=True)
    reply = await channel.expect(CONFIRM, timeout=120)
    require(
        len(reply) >= 100 and reply[:2] == b"\x01\x41" and reply[67] == 32,
        "No valid case confirmation. Pairing unverified.",
    )
    peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), reply[2:67])
    shared = key.exchange(ec.ECDH(), peer)
    require(hmac.compare_digest(shared, reply[68:100]), "Pairing confirmation mismatch.")
    save(serial, identity, derive_session_key(shared))
    print("Case confirmation verified. Local pairing saved.", flush=True)


async def authenticate(channel, serial):
    identity, key = load(serial)
    nonce = secrets.token_bytes(16)
    token = aes_ctr_crypt(key, nonce, identity + timestamp())
    await channel.send(AUTH, b"\x2c" + token + b"\x10" + nonce)
    if await channel.expect(AUTH) != b"\x00":
        raise Denied("Recorder rejected this Mac pairing. Automatic imports paused.")
