"""Isolated protocol tests. No radio, no owner recording or real pairing involved."""

import asyncio
import secrets
import struct
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
pytest.importorskip("tools.d3200_sdk_crypto")
from tools.d3200_sdk_crypto import aes_ctr_crypt, derive_session_key

import owner_link as link
import recorder as r


def rx(op, body):
    raw = bytes([9, 255, 0, 0, 1, *op]) + struct.pack("<H", len(body) + 10) + body
    return raw + bytes([sum(raw) % 256])


class Simulated:
    is_connected = True

    def __init__(self, wrong=False):
        self.channel = r.Channel(self)
        self.channel.write = SimpleNamespace(properties=[])
        self.wrong = wrong
        self.key = None

    async def write_gatt_char(self, _, packet, **kw):
        op = tuple(packet[5:7])
        p = packet[9:-1]
        assert packet[-1] == sum(packet[:-1]) % 256
        if op == link.PAIR:
            assert len(p) == 112
            self.local = p[2:42]
            peer = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p[47:])
            priv = ec.generate_private_key(ec.SECP256R1())
            pub = priv.public_key().public_bytes(
                serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint
            )
            result = priv.exchange(ec.ECDH(), peer)
            self.key = derive_session_key(result)
            data = (
                rx(op, b"")
                + rx((7, 4), b"\x01")
                + rx(link.CONFIRM, b"\x01\x41" + pub + b"\x20" + (bytes(32) if self.wrong else result))
            )
        else:
            assert op == link.AUTH and len(p) == 62
            assert aes_ctr_crypt(self.key, p[-16:], p[1:45])[:40] == self.local
            data = rx(link.AUTH, b"\x00")
        for i in range(0, len(data), 7):
            self.channel.notify(None, data[i : i + 7])


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(link, "STORE", tmp_path / "private")
    key = AESGCM(AESGCM.generate_key(bit_length=256))

    def wrap(operation, data):
        if operation == "seal":
            nonce = secrets.token_bytes(12)
            return nonce + key.encrypt(nonce, data, None)
        assert operation == "open"
        return key.decrypt(data[:12], data[12:], None)

    monkeypatch.setattr(link, "wrapping", wrap)
    return "12" * 32


def test_simulated_fresh_enrollment_and_reconnect(isolated):
    peer = Simulated()
    peer.channel.pairing = True
    asyncio.run(link.enroll(peer.channel, isolated, bound=False, in_case=True))
    assert (link.STORE / "owner.v1").stat().st_size == 132
    assert (link.STORE / "owner.v1").stat().st_mode & 0o077 == 0
    peer.channel = r.Channel(peer)
    peer.channel.write = SimpleNamespace(properties=[])
    asyncio.run(link.authenticate(peer.channel, isolated))
    with pytest.raises(link.Stop, match="Wrong recorder"):
        link.load("23" * 32)
    with pytest.raises(link.Stop, match="preserved"):
        link.precheck()
    assert link.load(isolated)[1] == peer.key


def test_mismatched_confirmation_cannot_save(isolated):
    peer = Simulated(wrong=True)
    peer.channel.pairing = True
    with pytest.raises(link.Stop, match="mismatch"):
        asyncio.run(link.enroll(peer.channel, isolated, bound=False, in_case=True))
    assert not (link.STORE / "owner.v1").exists()


@pytest.mark.parametrize("bound,case", [(True, True), (None, True), (False, False)])
def test_refuse_bound_unknown_or_out_of_case(isolated, bound, case):
    ch = AsyncMock()
    with pytest.raises(link.Stop):
        asyncio.run(link.enroll(ch, isolated, bound=bound, in_case=case))
    ch.send.assert_not_called()


def test_pair_command_never_available_in_background():
    p = b"\x01\x28" + secrets.token_bytes(44) + b"\x41\x04" + secrets.token_bytes(64)
    with pytest.raises(link.Stop):
        r.command(link.PAIR, p)
    assert len(r.command(link.PAIR, p, pairing=True)) == 122


def test_denied_is_not_no_files():
    ch = r.Channel(None)
    ch.notify(None, rx(link.AUTH, b"\xff"))
    with pytest.raises(link.Denied):
        asyncio.run(ch.expect(link.AUTH))


def test_different_hardware_stops_before_connect(monkeypatch):
    ad = SimpleNamespace(manufacturer_data={1: b"\x02\x03\x04\x05\x80"})
    monkeypatch.setattr(r, "discover", AsyncMock(return_value=[(None, ad, True, True)]))
    client = AsyncMock()
    monkeypatch.setattr(r, "BleakClient", client)
    with pytest.raises(link.Stop, match="range"):
        asyncio.run(r.connect_once(SimpleNamespace(), {"hardware": "01" * 32}, pairing=True))
    client.assert_not_called()


def audio_trial(tmp_path, monkeypatch):
    import subprocess

    pytest.importorskip("tools.d3200_sdk_crypto")
    from tools.d3200_sdk_crypto import FILE_KEY_HEAD, decrypt_data_chunk
    from tools.known_plaintext import parse_ogg_opus_packets

    import vault

    monkeypatch.setattr(vault, "DATA", tmp_path)
    monkeypatch.setattr(r, "DATA", tmp_path)
    for path in ("inbox", "originals", "audio", "reports"):
        (tmp_path / path).mkdir()
    vault.setup()
    ogg = subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=360:duration=1",
            "-ac",
            "2",
            "-c:a",
            "libopus",
            "-b:a",
            "64k",
            "-frame_duration",
            "20",
            "-vbr",
            "off",
            "-f",
            "ogg",
            "pipe:1",
        ]
    )
    packets = parse_ogg_opus_packets(ogg)
    sk, fk = secrets.token_bytes(32), secrets.token_bytes(32)
    nonce, snonce = secrets.token_bytes(16), secrets.token_bytes(16)
    fid = 1797256000
    head = (
        struct.pack("<II", fid, len(packets) * 166)
        + nonce
        + aes_ctr_crypt(sk, snonce, FILE_KEY_HEAD + fk)
        + snonce
        + b"\0"
    )
    chunks = [
        struct.pack("<IB", i, 0) + decrypt_data_chunk(fk, nonce, i, p) + b"\0"
        for i, p in enumerate(packets)
    ]

    def make_channel(drop=False):
        ch = r.Channel(None)
        ch.send = AsyncMock()
        ch.notify(None, rx(r.READ, head))
        for i in range(0, len(chunks), 3):
            if i == 3 and drop:
                continue
            ch.notify(None, rx(r.AUDIO, b"".join(chunks[i : i + 3])))
        ch.notify(None, rx(r.END, bytes(5) + struct.pack("<I", fid)))
        return ch

    return fid, packets, sk, make_channel


def test_encrypted_transfer_to_immutable_archive_and_duplicate(tmp_path, monkeypatch):
    from tools.known_plaintext import parse_ogg_opus_packets

    import vault

    fid, expected, sk, channel = audio_trial(tmp_path, monkeypatch)
    frames = asyncio.run(r.download(channel(), fid, sk))
    assert frames == expected
    result = r.publish(fid, frames)
    path = tmp_path / "inbox" / result["name"]
    assert parse_ogg_opus_packets(path.read_bytes()) == expected
    for attempt in range(2):
        assert vault.ingest(path, vault.stamp(path.stat())) == result["sha"]
    with vault.db() as db:
        assert db.execute("select count(*) from tracks").fetchone()[0] == 1
    assert len(list((tmp_path / "originals").glob("*.ogg"))) == 1
    with pytest.raises(link.Stop, match="Missing"):
        asyncio.run(r.download(channel(True), fid, sk))


def test_resumes_partial_after_disconnect_and_matches_original_writer(tmp_path, monkeypatch):
    from tools.known_plaintext import build_ogg_opus

    from staging import Partial

    fid, frames, sk, channel = audio_trial(tmp_path, monkeypatch)

    def stage():
        return Partial(tmp_path, "fake", fid, 20 * len(frames))

    with pytest.raises(link.Stop, match="Missing"), stage() as first:
        asyncio.run(r.download(channel(True), fid, sk, first))
    assert first.path.stat().st_size == 480
    assert not list((tmp_path / "inbox").iterdir())
    with stage() as second:
        assert len(second) == 3
        ch = channel()
        head = ch.q.get_nowait()
        first3 = ch.q.get_nowait()
        tail = []
        while not ch.q.empty():
            tail.append(ch.q.get_nowait())
        ch.notify(None, head)
        ch.notify(None, rx(r.AUDIO, first3[9 + 2 * 166 : -1]))
        for packet in tail:
            ch.notify(None, packet)
        result = asyncio.run(r.download(ch, fid, sk, second))
        ch.send.assert_awaited_once_with(r.READ, struct.pack("<IIB", 2 * 166, fid, 0))
        name = r.publish(fid, result)["name"]
        assert (tmp_path / "inbox" / name).read_bytes() == build_ogg_opus(frames)
        second.cleanup = True
    assert not second.path.exists()


def test_corrupt_prefix_restarts(tmp_path, monkeypatch):
    from staging import Partial

    fid, frames, sk, channel = audio_trial(tmp_path, monkeypatch)

    def stage():
        return Partial(tmp_path, "fake", fid, 20 * len(frames))

    with stage() as first:
        first.append(0, frames[0])
    first.path.write_bytes(bytes(160))
    with stage() as second:
        assert len(second) == 0
        asyncio.run(r.download(channel(), fid, sk, second))
        assert list(second) == frames


@pytest.mark.parametrize(
    "linked,signal,explanation", [(True, -45, "account link"), (False, -94, "signal is weak")]
)
def test_setup_explains_which_condition_prevents_pairing(monkeypatch, linked, signal, explanation):
    ad = SimpleNamespace(manufacturer_data={1: bytes([2, 3, 4, 5, 128 if linked else 0])}, rssi=signal)
    owner = {"hardware": r.advertisement(ad)[0]}
    monkeypatch.setattr(r, "discover", AsyncMock(return_value=[(None, ad, True, True)]))
    client = AsyncMock()
    monkeypatch.setattr(r, "BleakClient", client)
    with pytest.raises(link.Stop, match=explanation):
        asyncio.run(r.connect_once(SimpleNamespace(), owner, pairing=True))
    client.assert_not_called()


def test_status_read_is_restricted_to_first_page():
    assert r.command(r.LIST_WITH_END, bytes(2))[5:9] == bytes([27, 14, 12, 0])
    for body in (b"", bytes([1, 0]), bytes(3)):
        with pytest.raises(link.Stop):
            r.command(r.LIST_WITH_END, body)
