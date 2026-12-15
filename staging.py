"""Private, sequential Opus staging for interrupted Bluetooth reads.

A partial file is never a source. Only a contiguous checksum-verified prefix
can resume. Re-read one overlapping packet to catch changed content.
"""

import hashlib
import os
import struct
import time

from tools.known_plaintext import (
    OGG_SERIAL,
    OPUS_FRAME_SAMPLES,
    _ogg_page,
    build_opus_head,
    build_opus_tags,
    ogg_crc,
)

from owner_link import Stop, require
from recorder_status import observe
from vault import get_state, state

# Table equivalent of the SDK helper's per-bit Ogg CRC, checked against that writer.
CRC = tuple(ogg_crc(bytes([i])) for i in range(256))


def write_ogg(out, packets):
    for index, data in enumerate((build_opus_head(), build_opus_tags())):
        out.write(
            _ogg_page(data, header_type=0 if index else 2, granule=0, serial=OGG_SERIAL, sequence=index)
        )
    n = len(packets)
    require(n > 0)
    page = bytearray(188)
    page[:4] = b"OggS"
    page[26:28] = bytes([1, 160])
    seq = 0
    for seq, packet in enumerate(packets, 1):
        require(len(packet) == 160)
        page[5] = 4 if seq == n else 0
        struct.pack_into("<QIII", page, 6, seq * OPUS_FRAME_SAMPLES, OGG_SERIAL, seq + 1, 0)
        page[28:] = packet
        crc = 0
        for byte in page:
            crc = ((crc << 8) & 0xFFFFFFFF) ^ CRC[(crc >> 24) ^ byte]
        struct.pack_into("<I", page, 22, crc)
        out.write(page)
    require(seq == n, "Staging file changed. No file accepted.")


class Partial:
    def __init__(self, base, hardware, fid, ms):
        require(ms > 0 and ms % 20 == 0 and ms <= 28_800_000, "Unexpected recording duration.")
        directory = base / "transfers"
        directory.mkdir(mode=0o700, exist_ok=True)
        require(not directory.is_symlink() and not directory.stat().st_mode & 0o077)
        stem = hashlib.sha256(f"{hardware}/{fid}/{ms}".encode()).hexdigest()
        self.path = directory / (stem + ".part")
        self.name = "partial:" + stem
        self.total = ms // 20
        self.count = 0
        self.cleanup = False

    def __len__(self):
        return self.count

    def __enter__(self):
        self.f = os.fdopen(os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+b")
        self.digest = hashlib.sha256()
        saved = get_state(self.name) or {}
        n = saved.get("count", 0)
        if 0 < n <= self.total:
            data_left = 160 * n
            while data_left:
                chunk = self.f.read(min(data_left, 1024 * 1024))
                if not chunk:
                    break
                self.digest.update(chunk)
                data_left -= len(chunk)
            if not data_left and self.digest.hexdigest() == saved.get("digest"):
                self.count = n
        if not self.count:
            self.digest = hashlib.sha256()
        self.f.seek(160 * self.count)
        self.f.truncate()
        self.started = time.monotonic()
        self.initial_count = self.count
        self.last_update = self.started
        self.report()
        return self

    def __exit__(self, typ, exc, tb):
        try:
            if not self.cleanup:
                self.save()
        finally:
            self.f.close()
        if self.cleanup:
            self.path.unlink(missing_ok=True)
            state(self.name, None)

    def save(self):
        self.f.flush()
        os.fsync(self.f.fileno())
        state(self.name, {"count": self.count, "digest": self.digest.hexdigest()})

    def __iter__(self):
        self.f.seek(0)
        for _ in range(self.count):
            yield self.f.read(160)

    def restart(self):
        self.count = 0
        self.f.seek(0)
        self.f.truncate()
        self.digest = hashlib.sha256()
        self.save()
        self.started = time.monotonic()
        self.initial_count = 0
        self.report()

    def report(self, phase="transferring"):
        now = time.monotonic()
        elapsed = now - self.started
        copied = self.count - self.initial_count
        eta = round((self.total - self.count) * elapsed / copied) if elapsed >= 3 and copied >= 50 else None
        self.last_update = now
        observe(phase, received=self.count * 160, total=self.total * 160,
                elapsed=round(elapsed), eta=eta if phase == "transferring" else None)

    def append(self, seq, packet):
        require(
            len(packet) == 160 and self.count < self.total and seq == self.count,
            "Missing or repeated packet",
        )
        self.f.write(packet)
        self.count += 1
        self.digest.update(packet)
        if time.monotonic() - self.last_update >= 1 or self.count == self.total:
            self.report()
        if self.count % 2500 == 0:
            self.save()
            state(
                "bluetooth",
                {
                    "time": time.time(),
                    "message": f"Copying directly from D3200 · {int(100 * self.count / self.total)}%",
                    "ok": True,
                },
            )

    def verify_overlap(self, seq, packet):
        if seq == self.count - 1 and seq >= 0:
            self.f.seek(seq * 160)
            if self.f.read(160) == packet:
                return
        self.restart()
        raise Stop("Partial transfer could not be verified. Retrying from the beginning.")
