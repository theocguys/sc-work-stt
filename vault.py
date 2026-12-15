"""Private storage, immutable source copies and resumable queue."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import time
from pathlib import Path

logger = logging.getLogger(__name__)

os.umask(0o077)
ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("WORK_ARCHIVE", Path.home() / "Library/Application Support/WorkArchive Open"))
MODELS = DATA / "models"
DOWNLOADS = Path(os.environ.get("WORK_DOWNLOADS", DATA / "drop"))
WATCH = [DOWNLOADS / "Soundcore Work", DATA / "inbox"]
PORT = int(os.getenv("WORK_PORT", "48722"))
os.environ.update(
    HF_HUB_OFFLINE="1",
    TRANSFORMERS_OFFLINE="1",
    HF_HUB_DISABLE_TELEMETRY="1",
    DO_NOT_TRACK="1",
    TOKENIZERS_PARALLELISM="false",
    OMP_NUM_THREADS="4",
    OPENBLAS_NUM_THREADS="2",
    VECLIB_MAXIMUM_THREADS="4",
)
os.environ["PATH"] = str(Path.home() / ".local/bin") + ":" + os.environ.get("PATH", "/usr/bin:/bin")
for dir in ("", "logs", "reports", "inbox", "drop/Soundcore Work", "originals", "audio", "models"):
    (DATA / dir).mkdir(parents=True, exist_ok=True, mode=0o700)


def db():
    c = sqlite3.connect(DATA / "library.sqlite", timeout=15)
    c.row_factory = sqlite3.Row
    c.execute("PRAGMA foreign_keys=ON")
    return c


def setup():
    with db() as c:
        c.executescript("""
  PRAGMA journal_mode=WAL;
  CREATE TABLE IF NOT EXISTS tracks(
   id TEXT PRIMARY KEY, filename TEXT, suffix TEXT, recorded TEXT, date_source TEXT, duration REAL, metadata TEXT, warning TEXT,
   status TEXT DEFAULT 'queued', error TEXT DEFAULT '', imported REAL, lang TEXT DEFAULT '', segments TEXT DEFAULT '[]',
   notes TEXT DEFAULT '{}', title TEXT DEFAULT '', speakers TEXT DEFAULT '{}', checked TEXT DEFAULT '[]', edited TEXT DEFAULT '{}');
  CREATE TABLE IF NOT EXISTS sources(path TEXT, fingerprint TEXT, track TEXT REFERENCES tracks(id), info TEXT, PRIMARY KEY(path,fingerprint));
  -- A remount can change st_dev. Keep all observed file stamps for safety,
  -- but show one source per path and content hash in the user-facing library.
  CREATE VIEW IF NOT EXISTS source_files AS
      SELECT path, fingerprint, track, info FROM sources
      WHERE rowid IN (SELECT max(rowid) FROM sources GROUP BY path, track);
  CREATE TABLE IF NOT EXISTS passages(track TEXT REFERENCES tracks(id), start REAL, body TEXT, embedding BLOB);
  CREATE INDEX IF NOT EXISTS ontrack ON passages(track);
  CREATE VIRTUAL TABLE IF NOT EXISTS words USING fts5(id UNINDEXED,body,tokenize='unicode61 remove_diacritics 2');
  CREATE TABLE IF NOT EXISTS state(key TEXT PRIMARY KEY, value TEXT);
  """)


def state(key, value):
    with db() as c:
        c.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, json.dumps(value)))


def get_state(key):
    with db() as c:
        r = c.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else None


def get_track(c, key):
    r = c.execute("SELECT * FROM tracks WHERE id=?", (key,)).fetchone()
    if r is None:
        raise KeyError()
    return unpack(r)


def unpack(r):
    d = dict(r)
    for k in ("notes", "speakers", "checked", "segments", "metadata", "edited"):
        if k in d:
            d[k] = json.loads(d[k])
    d["notes"].update(d.get("edited", {}))
    return d


def index(c, tid):
    t = get_track(c, tid)
    body = " ".join(
        [
            t["title"],
            t["filename"],
            t["recorded"],
            json.dumps(list(t["notes"].values()), ensure_ascii=False),
            *t["speakers"].values(),
            *(s["text"] for s in t["segments"]),
        ]
    )
    c.execute("DELETE FROM words WHERE id=?", (tid,))
    c.execute("INSERT INTO words VALUES(?,?)", (tid, body))


def modify(c, key, **values):
    allowed = {
        "recorded",
        "date_source",
        "status",
        "lang",
        "title",
        "notes",
        "segments",
        "speakers",
        "checked",
        "edited",
        "error",
        "warning",
    }
    assert values and set(values) <= allowed
    c.execute(
        "UPDATE tracks SET " + ",".join(k + "=?" for k in values) + " WHERE id=?",
        (
            *[
                json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
                for v in values.values()
            ],
            key,
        ),
    )
    if set(values) - {"checked", "error", "status"}:
        index(c, key)


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def stamp(s):
    return f"{s.st_dev}:{s.st_ino}:{s.st_size}:{s.st_mtime_ns}:{s.st_ctime_ns}"


def capture_date(name, s):
    # An export date often precedes the original timestamp in the title.
    match = re.search(r"(\d{4}-\d\d-\d\d)[ T](\d\d)[:.\-](\d\d)[:.\-](\d\d)", name)
    if match:
        try:
            return dt.datetime.fromisoformat(
                match[1] + "T" + ":".join(match.groups()[1:])
            ).isoformat(), "filename · timezone unknown"
        except ValueError:
            pass
    dates = re.findall(r"\d{4}-\d\d-\d\d", name)
    if dates:
        try:
            return dt.date.fromisoformat(dates[-1]).isoformat(), "estimated date · verify"
        except ValueError:
            pass
    return dt.datetime.fromtimestamp(s.st_mtime).isoformat(timespec="seconds"), "file modified · verify"


def probe(path):
    args = [
        "ffprobe",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "ogg,mp3,wav,mov,mp4,m4a,3gp,3g2,mj2,flac,aiff",
        "-show_format",
        "-show_streams",
        "-of",
        "json",
        str(path),
    ]
    return json.loads(subprocess.run(args, capture_output=True, check=True, timeout=60).stdout)


def audio_cmd(path, strict=False):
    return [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-threads",
        "2",
        "-protocol_whitelist",
        "file,pipe",
        "-format_whitelist",
        "ogg,mp3,wav,mov,mp4,m4a,3gp,3g2,mj2,flac,aiff",
        *(["-xerror"] if strict else []),
        "-i",
        str(path),
        "-map",
        "0:a:0",
        "-vn",
    ]


def strict_check(path):
    r = subprocess.run(
        audio_cmd(path, True) + ["-f", "null", "-"],
        check=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        timeout=1200,
    )
    return r.returncode == 0 and not r.stderr


def complete_ogg(path):
    with path.open("rb") as f:
        f.seek(max(path.stat().st_size - 65536, 0))
        tail = f.read()
    p = tail.rfind(b"OggS")
    if p < 0 or p + 27 > len(tail) or not tail[p + 5] & 4:
        return False
    n = tail[p + 26]
    return p + 27 + n + sum(tail[p + 27 : p + 27 + n]) == len(tail)


def original(t):
    return DATA / "originals" / (t["id"] + t["suffix"])


def ingest(path, expected):
    if path.is_symlink() or stamp(path.stat()) != expected:
        return
    s = path.stat()
    ext = path.suffix.lower()
    if ext in (".ogg", ".opus") and not complete_ogg(path):
        raise ValueError("Missing Ogg end marker")
    with tempfile.NamedTemporaryFile(dir=DATA / "originals", suffix=".part", delete=False) as f:
        tmp = Path(f.name)
    try:
        shutil.copy2(path, tmp)
        tmp.chmod(0o600)
        key = sha(tmp)
        if stamp(path.stat()) != expected or key != sha(path):
            return
        recorded, origin = capture_date(path.name, s)
        info = json.dumps(
            {
                "size": s.st_size,
                "mtime": s.st_mtime,
                "birthtime": getattr(s, "st_birthtime", None),
                "name": path.name,
            }
        )
        with db() as c:
            exists = c.execute("SELECT suffix FROM tracks WHERE id=?", (key,)).fetchone()
            dest = DATA / "originals" / (key + (exists[0] if exists else ext))
            if not exists:
                meta = probe(tmp)
                meta["format"]["filename"] = path.name
                duration = float(meta["format"]["duration"])
                if duration <= 0 or not any(x["codec_type"] == "audio" for x in meta["streams"]):
                    raise ValueError("Missing audio")
                warn = ""
                if not strict_check(tmp):
                    if ext not in (".ogg", ".opus"):
                        raise ValueError("Incomplete or damaged file")
                    warn = "Decode error in source. Playback or transcript may have gaps."
            if not dest.exists():
                tmp.chmod(0o400)
                os.link(tmp, dest)
            if sha(dest) != key:
                raise RuntimeError("Archive checksum mismatch")
            if not exists:
                c.execute(
                    "INSERT INTO tracks(id,filename,suffix,recorded,date_source,duration,metadata,warning,imported) VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        key,
                        path.name,
                        ext,
                        recorded,
                        origin,
                        duration,
                        json.dumps(meta),
                        warn,
                        time.time(),
                    ),
                )
                index(c, key)
            c.execute("INSERT OR IGNORE INTO sources VALUES(?,?,?,?)", (str(path), expected, key, info))
        return key
    finally:
        tmp.unlink(missing_ok=True)


class Watcher:
    def __init__(self, delay=45):
        self.pending = {}
        self.delay = delay
        self.ignored = {}

    def scan(self):
        problems = []
        now = time.time()
        waiting = 0
        with db() as c:
            known = {tuple(x) for x in c.execute("SELECT path,fingerprint FROM sources")}
        for folder in WATCH:
            try:
                entries = sorted(folder.iterdir())
            except OSError as e:
                problems.append([folder.name, type(e).__name__])
                continue
            for path in entries:
                if path.name.startswith(".") or path.suffix.lower() not in {
                    ".ogg",
                    ".opus",
                    ".mp3",
                    ".m4a",
                    ".wav",
                    ".flac",
                }:
                    continue
                try:
                    if folder == DOWNLOADS and path.suffix.lower() != ".ogg":
                        continue
                    if path.is_symlink() or not path.is_file():
                        continue
                    s = path.stat()
                    sig = stamp(s)
                    if (str(path), sig) in known:
                        continue
                    if folder == DOWNLOADS:
                        if self.ignored.get(path) == sig:
                            continue
                        with path.open("rb") as incoming:
                            head = incoming.read(4096)
                        if not (
                            head.startswith(b"OggS")
                            and b"OpusHead" in head
                            and b"OpusTags" in head
                            and b"ENCODER=SoundCore D3200" in head
                        ):
                            self.ignored[path] = sig
                            continue
                    if self.pending.get(path, (None,))[0] != sig:
                        self.pending[path] = (sig, now)
                    if (
                        min(now - self.pending[path][1], now - s.st_mtime) < self.delay
                        or not s.st_size
                        or any(
                            Path(str(path) + v).exists() for v in (".part", ".crdownload", ".download")
                        )
                    ):
                        waiting += 1
                        continue
                    if folder == DOWNLOADS:
                        stream = probe(path)["streams"][0]
                        if (
                            stream.get("tags", {}).get("ENCODER") != "SoundCore D3200"
                            or stream.get("codec_name") != "opus"
                        ):
                            self.ignored[path] = sig
                            continue
                    key = ingest(path, sig)
                    if key:
                        self.pending.pop(path, None)
                        logger.info("archived %s", key[:10])
                except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
                    problems.append([path.name, type(e).__name__])
        state("watch", {"timestamp": now, "waiting": waiting, "problems": problems})


if __name__ == "__main__":
    setup()
    w = Watcher(2)
    w.scan()
    time.sleep(2.1)
    w.scan()
    print(get_state("watch"))
    with db() as c:
        print(
            tuple(c.execute("select count(*),sum(duration),sum(warning!='') from tracks").fetchone()),
            c.execute("select count(*) from source_files").fetchone()[0],
        )
