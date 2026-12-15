"""Loopback-only archive. No external assets, telemetry, URL fetch or file paths from requests."""

import datetime as dt
import fcntl
import json
import logging
import mimetypes
import re
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import exports
import worker
from recorder_status import recorder_status
from vault import (
    DATA,
    PORT,
    ROOT,
    db,
    get_state,
    get_track,
    modify,
    original,
    setup,
    state,
    unpack,
)

logger = logging.getLogger(__name__)

IDENT = r"([0-9a-f]{64})"
ASK = threading.Lock()
SEARCH = threading.Lock()


def verified_recorder():
    token = (get_state("owner_device") or {}).get("hardware")
    if (
        token
        and token == get_state("verified_device")
        and get_state("last_inventory")
        and (DATA / "recorder-private" / "owner.v1").is_file()
    ):
        return token
    return None


def library(q="", semantic=False):
    score = {}
    if q and semantic:
        with SEARCH:
            from intelligence import ranked

            hits = ranked(q, 30)
            for h in hits:
                score.setdefault(h["id"], h)
    with db() as c:
        cols = "id,filename,title,recorded,date_source,duration,status,error,warning,lang,notes,checked,speakers,edited"
        rows = [unpack(r) for r in c.execute(f"SELECT {cols} FROM tracks ORDER BY recorded DESC")]
        if q:
            terms = re.findall(r"\w+", q)[:20]
            match = " AND ".join('"' + s + '"*' for s in terms)
            exact = (
                {r[0] for r in c.execute("SELECT id FROM words WHERE words MATCH ?", (match,))}
                if terms
                else set()
            )
            rows = [t for t in rows if t["id"] in exact or t["id"] in score]
            rows.sort(
                key=lambda t: (
                    0 if t["id"] in exact else 1,
                    list(score).index(t["id"]) if t["id"] in score else 99999,
                )
            )
            for t in rows:
                t["exact"] = t["id"] in exact
                if t["exact"]:
                    speech = json.loads(
                        c.execute("SELECT segments FROM tracks WHERE id=?", (t["id"],)).fetchone()[0]
                    )
                    best = max(
                        speech,
                        key=lambda s: sum(x.casefold() in s["text"].casefold() for x in terms),
                        default=None,
                    )
                    if best and any(x.casefold() in best["text"].casefold() for x in terms):
                        t["match"] = {"text": best["text"], "start": best["start"]}
                if "match" not in t and t["id"] in score:
                    t["match"] = score[t["id"]]
        for t in rows:
            t["notes"] = {
                k: v
                for k, v in t["notes"].items()
                if k in ("people", "companies", "tags", "projects", "categories", "actions", "summary")
            }
            t.pop("edited", None)
        stats = dict(
            c.execute(
                "SELECT count(*) as total, coalesce(sum(duration),0) as seconds,coalesce(sum(status='ready'),0) as ready,(SELECT count(*) FROM source_files) as sources FROM tracks"
            ).fetchone()
        )
    return {
        "rows": rows,
        "stats": stats,
        "watch": get_state("watch"),
        "ble": get_state("bluetooth"),
        "linked": bool(verified_recorder()),
        "inventory": get_state("last_inventory"),
        "direct": get_state("last_direct"),
        "recorder": {
            key: (get_state("recorder_info") or {}).get(key)
            for key in ("mic_battery", "case_battery", "time")
        },
        "firmware": (get_state("recorder_info") or {}).get("firmware"),
        "automatic": bool(get_state("auto_ble")),
    }


def update(tid, p):
    with db() as c:
        c.execute("BEGIN IMMEDIATE")
        t = get_track(c, tid)
        changes = {}
        if "retry" in p:
            if t["status"] != "failed":
                raise ValueError()
            changes["status"] = "transcribed" if t["lang"] else "queued"
            changes["error"] = ""
        if "title" in p:
            title = str(p["title"]).strip()
            if not 0 < len(title) <= 160:
                raise ValueError()
            changes["title"] = title
        if "recorded" in p:
            value = p["recorded"]
            if value != t["recorded"]:
                changes["recorded"] = dt.datetime.fromisoformat(value).isoformat(timespec="seconds")
                changes["date_source"] = "edited"
        if "speakers" in p:
            names = p["speakers"]
            if type(names) != dict or set(names) - {s["speaker"] for s in t["segments"]}:
                raise ValueError()
            changes["speakers"] = {
                k: v.strip()[:72] for k, v in names.items() if type(v) == str and v.strip() and v != k
            }
        if "fields" in p:
            fields = p["fields"]
            if type(fields) != dict or set(fields) - {
                "people",
                "companies",
                "projects",
                "tags",
                "categories",
            }:
                raise ValueError()
            edits = t["edited"].copy()
            for k, v in fields.items():
                if type(v) != list or len(v) > 50:
                    raise ValueError()
                edits[k] = [s.strip()[:120] for s in v if type(s) == str and s.strip()]
            changes["edited"] = edits
        if "toggle" in p:
            idx = int(p["toggle"])
            if idx < 0 or idx >= len(t["notes"].get("actions", [])):
                raise ValueError()
            changes["checked"] = sorted(set(t["checked"]) ^ {idx})
        if not changes:
            raise ValueError()
        modify(c, tid, **changes)
        return get_track(c, tid)


class Handler(BaseHTTPRequestHandler):
    server_version = "WorkArchive"
    sys_version = ""

    def log_message(self, *a):
        pass

    def headers_for(self, kind, size, status=200, headers=None):
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", "private, no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; connect-src 'self'; img-src 'self' data:; style-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'; object-src 'none'",
        )
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()

    def write_data(self, b, kind="application/json; charset=utf-8", status=200, headers=None):
        if type(b) != bytes:
            b = json.dumps(b, ensure_ascii=False).encode()
        self.headers_for(kind, len(b), status, headers)
        if self.command != "HEAD":
            self.wfile.write(b)

    def audio(self, t, fallback):
        path = (DATA / "audio" / (t["id"] + ".m4a")) if fallback else original(t)
        total = path.stat().st_size
        kind = {
            ".mp3": "audio/mpeg",
            ".ogg": "audio/ogg",
            ".opus": "audio/ogg",
            ".m4a": "audio/mp4",
            ".wav": "audio/wav",
            ".flac": "audio/flac",
        }[path.suffix]
        headers = {"Accept-Ranges": "bytes"}
        status = 200
        start = 0
        end = total - 1
        if "Range" in self.headers:
            m = re.fullmatch(r"bytes=(\d*)-(\d*)", self.headers["Range"])
            if not m or not (m[1] or m[2]):
                return self.write_data({}, status=416)
            if m[1]:
                start = int(m[1])
                end = min(total - 1, int(m[2] or total - 1))
            else:
                start = max(0, total - int(m[2]))
            if start > end:
                return self.write_data({}, status=416, headers={"Content-Range": f"bytes */{total}"})
            status = 206
            headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        n = end - start + 1
        self.headers_for(kind, n, status, headers)
        if self.command == "HEAD":
            return
        with path.open("rb") as f:
            f.seek(start)
            while n > 0:
                data = f.read(min(n, 128 * 1024))
                if not data:
                    break
                self.wfile.write(data)
                n -= len(data)

    def dispatch(self):
        host = self.headers.get("Host", "")
        if (
            host not in [f"127.0.0.1:{PORT}", f"localhost:{PORT}"]
            or self.headers.get("Origin", "http://" + host) != "http://" + host
            or self.headers.get("Sec-Fetch-Site") == "cross-site"
            and self.path != "/"
        ):
            return self.write_data({}, status=403)
        url = urlsplit(self.path)
        route = url.path
        if self.command == "POST":
            if (
                self.headers.get("X-Work-Archive") != "1"
                or self.headers.get_content_type() != "application/json"
            ):
                return self.write_data({}, status=403)
            n = int(self.headers.get("Content-Length", 0))
            if n > 32768 or n <= 0:
                raise ValueError()
            p = json.loads(self.rfile.read(n))
            if type(p) != dict:
                raise ValueError()
            m = re.fullmatch("/api/item/" + IDENT, route)
            if m:
                return self.write_data(update(m[1], p))
            if route == "/api/ask":
                question = p.get("question", "").strip()
                if not 1 <= len(question) <= 800:
                    raise ValueError()
                if not ASK.acquire(blocking=False):
                    return self.write_data({"error": "One question is already running."}, status=429)
                try:
                    ans = subprocess.run(
                        [sys.executable, str(ROOT / "intelligence.py"), "ask"],
                        input=question.encode(),
                        capture_output=True,
                        timeout=180,
                        check=True,
                    )
                    return self.write_data(json.loads(ans.stdout))
                finally:
                    ASK.release()
            if route == "/api/sync":
                token = verified_recorder()
                if not token:
                    return self.write_data({"error": "Pair the recorder on this Mac first."}, status=409)
                state("auto_ble", token)
                state("sync_requested", True)
                return self.write_data({"automatic": True})
            if route == "/api/disable":
                state("auto_ble", None)
                state("sync_requested", False)
                return self.write_data({"automatic": False})
            raise KeyError()
        if route in ("/", "/app.js", "/style.css", "/mark.svg"):
            name = route[1:] or "index.html"
            return self.write_data(
                (ROOT / "web" / name).read_bytes(), mimetypes.guess_type(name)[0] + "; charset=utf-8"
            )
        if route == "/api/library":
            pr = parse_qs(url.query)
            return self.write_data(
                library(pr.get("q", [""])[0].strip()[:200], pr.get("semantic") == ["1"])
            )
        if route == "/api/recorder-status":
            return self.write_data(recorder_status())
        if route == "/api/health":
            with db() as c:
                rows = {
                    r[0]: r[1] for r in c.execute("SELECT status,count(*) FROM tracks GROUP BY status")
                }
            w = get_state("watch") or {}
            return self.write_data(
                {
                    "jobs": rows,
                    "waiting": w.get("waiting", 0),
                    "watch_errors": len(w.get("problems", [])),
                    "last_scan": w.get("timestamp"),
                    "automatic": bool(get_state("auto_ble")),
                }
            )
        m = re.fullmatch(
            r"/api/(item|audio|fallback|export)/" + IDENT + r"(?:\.(md|txt|json|srt|pdf))?", route
        )
        if not m:
            raise KeyError()
        op, tid, fmt = m.groups()
        with db() as c:
            t = get_track(c, tid)
            t["sources"] = [
                json.loads(r[0])
                for r in c.execute("SELECT info FROM source_files WHERE track=? ORDER BY path", (tid,))
            ]
        if op == "item":
            t["wave"] = get_state("wave:" + tid) or []
            return self.write_data(t)
        if op in ("audio", "fallback"):
            return self.audio(t, op == "fallback")
        if op == "export" and fmt:
            return self.write_data(
                exports.render(t, fmt),
                exports.FORMATS[fmt],
                headers={
                    "Content-Disposition": f'attachment; filename="Work-{t["recorded"][:10]}-{tid[:8]}.{fmt}"'
                },
            )
        raise KeyError()

    def do_GET(self):
        try:
            self.dispatch()
        except (BrokenPipeError, ConnectionResetError):
            pass
        except (KeyError, FileNotFoundError):
            self.write_data({"error": "Item unavailable."}, status=404)
        except (ValueError, TypeError, AttributeError):
            self.write_data({"error": "Check the submitted values."}, status=400)
        except Exception as e:  # noqa: BLE001 - isolate jobs, never log transcript or transport contents
            logger.error("API failure %s", type(e).__name__)
            self.write_data({"error": "Local processing failed. See the service log."}, status=500)

    do_HEAD = do_POST = do_GET


if __name__ == "__main__":
    setup()
    worker.configure_logger()
    lock = (DATA / "service.lock").open("a")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    if "--web-only" not in sys.argv:
        worker.start()
    logger.info("Serving locally on %s", PORT)
    server.serve_forever()
