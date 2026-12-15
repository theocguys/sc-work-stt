import asyncio
import hashlib
import struct
from pathlib import Path
from unittest.mock import AsyncMock

import pytest


@pytest.fixture
def scratch(monkeypatch, tmp_path):
    import vault

    for folder in ["originals", "audio", "reports", "inbox"]:
        (tmp_path / folder).mkdir()
    monkeypatch.setattr(vault, "DATA", tmp_path)
    vault.setup()
    return vault


def test_no_command_for_mutations_or_other_messages():
    pytest.importorskip("tools.d3200_sdk_crypto")
    import recorder

    for op in [(1, 166), (11, 3), (11, 135), (26, 16), (1, 184), (24, 130)]:
        with pytest.raises(recorder.Stop):
            recorder.command(op, b"")
    with pytest.raises(recorder.Stop):
        recorder.command(recorder.READ, b"\0" * 8 + b"\1")


def test_refusal_does_not_look_empty():
    from recorder import Channel, Stop, inventory

    ch = Channel(None)
    ch.send = AsyncMock()
    packet = bytes.fromhex("09ff0000001a0e0b00ff")
    ch.notify(None, packet + bytes([sum(packet) % 256]))
    with pytest.raises(Stop, match="rejected"):
        asyncio.run(inventory(ch))
    assert ch.send.await_count == 1


def test_busy_and_invalid_inventory():
    from recorder import Stop, inventory

    for reply in [struct.pack("<HII", 0, 1111, 5000), struct.pack("<H", 2)]:
        ch = AsyncMock()
        ch.expect.return_value = reply
        with pytest.raises(Stop):
            asyncio.run(inventory(ch))


def test_incomplete_transfer_stops():
    from recorder import END, Stop, download

    ch = AsyncMock()
    ch.receive.return_value = (END, b"", b"")
    with pytest.raises(Stop, match="Incomplete"):
        asyncio.run(download(ch, 1111, None))


def test_watch_hash_and_incomplete(scratch, monkeypatch):
    v = scratch
    folder = v.DATA / "inbox"
    monkeypatch.setattr(v, "WATCH", [folder])
    origin = min(
        (Path.home() / "Downloads/Soundcore Work").glob("*.ogg"),
        key=lambda p: abs(p.stat().st_size - 31768),
    )
    raw = origin.read_bytes()
    partial = folder / "half.ogg"
    partial.write_bytes(raw[:-3])
    (folder / "one.ogg").write_bytes(raw)
    (folder / "two.ogg").write_bytes(raw)
    (folder / "link.ogg").symlink_to(origin)
    w = v.Watcher(delay=0)
    w.scan()
    w.scan()
    with v.db() as c:
        assert c.execute("select count(*) from tracks").fetchone()[0] == 1
        assert c.execute("select count(*) from sources").fetchone()[0] == 2
        t = v.get_track(c, hashlib.sha256(raw).hexdigest())
        assert v.original(t).read_bytes() == raw
        assert v.get_state("watch")["problems"] == [["half.ogg", "ValueError"]]
        assert partial.read_bytes() == raw[:-3]


def test_timestamps(scratch):
    v = scratch
    assert v.capture_date("2026-12-10_2026-12-09 16:44:12.ogg", None)[0] == "2026-12-09T16:44:12"
    assert "verify" in v.capture_date("2025-01-01_2026-12-09-2026-12-09.ogg", None)[1]
    from exports import timestamp

    assert timestamp(3659.9988, True) == "01:00:59,999"


def test_quality():
    from speech import unreliable

    assert unreliable("hello " * 112, 7)
    assert not unreliable("Thank you very much for your time today", 4)


def test_multilingual_semantic_index():
    from intelligence import MODELS, encode

    if not (MODELS / "search/tokenizer.json").is_file():
        pytest.skip("Optional semantic model artifacts not installed for this test")
    q = encode(["Quando é a reunião?"], True)
    a = encode(["We meet on Friday at noon", "The cotton sweater is blue"])
    assert q[0] @ a[0] > q[0] @ a[1]


def test_short_language_summaries_do_not_create_new_tasks(monkeypatch):
    import intelligence

    monkeypatch.setattr(
        intelligence,
        "_summary",
        lambda t: {
            "actions": ["Buy a subscription"],
            "details": ["draft"],
            "tags": [],
            "decisions": [],
            "followups": [],
            "dates": [],
            "ideas": [],
        },
    )
    monkeypatch.setattr(
        intelligence, "generate", lambda *args: '{"evidence": ["please buy a subscription"]}'
    )
    ans = intelligence.summarize({"segments": [{"text": "Okay."}]})
    assert not ans["actions"] and not ans["details"]


def test_remount_keeps_stamps_without_double_counting(scratch):
    with scratch.db() as c:
        c.executemany("INSERT INTO tracks(id) values(?)", [("one",), ("two",)])
        rows = [
            ("a", "11:21:1:3:4", "one", "old"),
            ("a", "22:21:1:3:4", "one", "new"),
            ("b", "22:22:1:3:4", "one", "copy"),
            ("a", "22:23:1:3:4", "two", "changed"),
        ]
        c.executemany("INSERT INTO sources values(?,?,?,?)", rows)
        assert c.execute("SELECT COUNT(*) FROM sources").fetchone()[0] == 4
        assert {r[0] for r in c.execute("SELECT info FROM source_files")} == {"new", "copy", "changed"}
