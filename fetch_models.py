"""Setup only. Fetch reviewed model data at pinned revisions, never code."""

import concurrent.futures
import hashlib
import json
import subprocess
import sys
from pathlib import Path
import os

ROOT = Path(__file__).resolve().parent
MODELS = Path(os.getenv("WORK_ARCHIVE", str(Path.home() / "Library/Application Support/WorkArchive Open"))) / "models"
FILESETS = {
    "whisper": ("whisper-large-v3-turbo", lambda p: p in ("weights.safetensors", "config.json")),
    "qwen": (
        "Qwen3-4B-Instruct-2507-4bit",
        lambda p: p.endswith((".json", ".safetensors", ".txt", ".jinja")),
    ),
    "search": ("multilingual-e5-small", lambda p: p in ("onnx/model_quantized.onnx", "tokenizer.json")),
    "voice": ("wespeaker-voxceleb-resnet34-LM", lambda p: p == "onnx/model.onnx"),
    "vad": ("pyannote-segmentation-3.0", lambda p: p == "onnx/model.onnx"),

}


def get(job):
    url, path, size, sha = job
    path.parent.mkdir(exist_ok=True, parents=True)

    def ok(x):
        if not x.is_file() or (size and x.stat().st_size != size):
            return False
        with x.open("rb") as f:
            return not sha or hashlib.file_digest(f, "sha256").hexdigest() == sha

    if ok(path):
        return
    tmp = path.with_name(path.name + ".part")
    base = [
        "curl",
        "-q",
        "--silent",
        "--fail",
        "--location",
        "--proto",
        "=https",
        "--retry",
        "3",
        "--max-time",
        "1800",
    ]
    if size and size > 450_000_000 and sha and "huggingface.co" in url:
        offset = tmp.stat().st_size if tmp.exists() and tmp.stat().st_size < size else 0

        def part(start):
            end = min(size, start + 100_000_000) - 1
            dest = tmp.with_suffix(".chunk" + str(start))
            if not dest.exists() or dest.stat().st_size != end - start + 1:
                subprocess.run(
                    base
                    + [
                        "--range",
                        f"{start}-{end}",
                        "--max-filesize",
                        str(end - start + 1),
                        "-o",
                        str(dest),
                        url,
                    ],
                    check=True,
                )
            if dest.stat().st_size != end - start + 1:
                raise ValueError("Incomplete model chunk")
            return dest

        import shutil

        with (
            concurrent.futures.ThreadPoolExecutor(4) as pool,
            tmp.open("ab" if offset else "wb") as output,
        ):
            for chunk in pool.map(part, range(offset, size, 100_000_000)):
                with chunk.open("rb") as source:
                    shutil.copyfileobj(source, output)
                chunk.unlink()
    else:
        subprocess.run(base + ["-o", str(tmp), url], check=True)
    if not ok(tmp):
        raise ValueError("Failed integrity check " + str(path.name))
    tmp.replace(path)
    if path.stat().st_size > 5e6:
        print(path.relative_to(MODELS), path.stat().st_size, flush=True)


def main(choices):
    jobs = []
    for category in choices:
        if category == "torch":
            url = "https://openaipublic.azureedge.net/main/whisper/models/aff26ae408abcba5fbf8813c21e62b0941638c5f6eebfb145be0c9839262a19a/large-v3-turbo.pt"
            jobs.append((url, MODELS / "torch/large-v3-turbo.pt", 0, url.split("/")[-2]))
            continue
        name, allowed = FILESETS[category]
        meta = json.loads((ROOT / "model-manifests" / f"{name}.json").read_text())
        for p, (size, sha) in meta["files"].items():
            if (
                allowed(p)
                and ".." not in p
                and not p.startswith("/")
                and p.endswith(
                    (".bin", ".json", ".onnx", ".safetensors", ".txt", ".jinja", ".mlmodel", ".mil")
                )
            ):
                jobs.append(
                    (
                        f"https://huggingface.co/{meta['repo']}/resolve/{meta['rev']}/{p}",
                        MODELS / category / p,
                        size,
                        sha,
                    )
                )
    with concurrent.futures.ThreadPoolExecutor(4) as pool:
        list(pool.map(get, jobs))
    print("Verified", len(jobs), "files")


if __name__ == "__main__":
    main(sys.argv[1:] or ["whisper", "qwen", "search", "voice", "vad"])
