"""Offline Whisper, segment-level speaker estimates, local audio derivatives."""

import collections
import functools
import math
import re
import subprocess

import numpy as np

from vault import DATA, MODELS, audio_cmd, db, get_track, modify, original

RATE = 16000
ASR = MODELS / "whisper"


@functools.lru_cache(None)
def model(name):
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    path = MODELS / name / "onnx" / ("model_quantized.onnx" if name == "search" else "model.onnx")
    return ort.InferenceSession(str(path), sess_options=options, providers=["CPUExecutionProvider"])


def voice_mask(audio):
    # Pyannote powerset class 0 is non-speech. Use a 10 ms grid.
    n = math.ceil(len(audio) / 160)
    mask = np.zeros(n, dtype=np.float32)
    for pos in range(0, len(audio), RATE * 9):
        left = max(0, pos - RATE // 2)
        block = audio[left : left + RATE * 10]
        if len(block) < RATE * 10:
            block = np.pad(block, (0, RATE * 10 - len(block)))
        logits = model("vad").run(None, {"input_values": block[None, None]})[0][0]
        p = np.exp(logits - logits.max(axis=1, keepdims=True))
        v = 1 - p[:, 0] / p.sum(axis=1)
        first = left // 160
        count = min(1000, n - first)
        mask[first : first + count] = np.maximum(
            mask[first : first + count], np.interp(np.arange(count), np.linspace(0, 999, len(v)), v)
        )
    return mask


@functools.lru_cache(1)
def filters():
    freqs = np.arange(257) * RATE / 512
    edges = np.linspace(np.log1p(20 / 700), np.log1p(8000 / 700), 82)
    diff = (np.log1p(freqs[:, None] / 700) - edges[1:-1]) / (edges[1] - edges[0])
    return np.maximum(0, 1 - abs(diff)).astype("f")


def embedding(samples):
    # Kaldi-compatible 80-bin log Mel features (25 ms window, 10 ms step).
    x = np.lib.stride_tricks.sliding_window_view(samples * 32768, 400)[::160].copy()
    x -= x.mean(axis=1, keepdims=True)
    x -= 0.97 * np.pad(x, ((0, 0), (1, 0)), mode="edge")[:, :-1]
    power = np.abs(np.fft.rfft(x * np.hamming(400), 512)) ** 2
    f = np.log(np.maximum(1e-7, power @ filters()))
    f = (f - f.mean(axis=0)).astype("f")
    y = model("voice").run(None, {"input_features": f[None]})[0][0]
    return y / (np.linalg.norm(y) + 1e-7)


def label_speakers(samples, segments, mask):
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import pdist

    if not segments:
        return
    vec = []
    indices = []
    for i, s in enumerate(segments):
        a, b = s["start"], s["end"]
        if b - a < 1.15 or (mask[int(100 * a) : math.ceil(100 * b)] > 0.4).sum() < 80:
            continue
        clip = samples[int(RATE * a) : int(RATE * min(b, a + 8))]
        vec.append(embedding(clip))
        indices.append(i)
    ids = np.ones(len(vec), dtype=int)
    if len(vec) > 1:
        v = np.array(vec)
        if len(vec) > 2400:
            sel = np.linspace(0, len(v) - 1, 2400, dtype=int)
        else:
            sel = np.arange(len(vec))
        groups = linkage(np.clip(pdist(v[sel], "cosine"), 0, 2), method="average")
        ids = fcluster(groups, t=0.64, criterion="distance")
        sizes = collections.Counter(ids)
        keep = [c for c, n in sizes.most_common(10) if n >= max(1, min(3, len(vec) // 9))]
        if keep:
            centers = np.stack([v[sel[ids == c]].mean(0) for c in keep])
            ids = (
                np.argmax(
                    v @ (centers / (np.linalg.norm(centers, axis=1, keepdims=True) + 1e-6)).T, axis=1
                )
                + 1
            )
    numbered = {}
    for i, s in enumerate(segments):
        idx = min(range(len(indices)), key=lambda k: abs(i - indices[k])) if indices else None
        group = int(ids[idx]) if idx is not None else 1
        s["speaker"] = numbered.setdefault(group, "Speaker " + str(len(numbered) + 1))
        if idx is None or indices[idx] != i:
            s["uncertain"] = True


def unreliable(text, duration):
    words = re.findall(r"\w+", text.casefold())
    return len(words) > 10 and (
        len(set(words)) < 0.22 * len(words) or len(words) > max(1, duration) * 7.5
    )


def recognize(samples, mask):
    import mlx.core as mx
    import mlx_whisper

    if not (ASR / "weights.safetensors").is_file():
        raise FileNotFoundError("Whisper model")
    mx.set_cache_limit(512 * 1024**2)
    result = []
    languages = collections.Counter()
    start = 0
    while start < len(samples):
        stop = min(len(samples), start + RATE * 600)
        if stop < len(samples):
            last = stop // 160
            stop = (
                last
                - 1000
                + int(np.argmin(np.convolve(mask[last - 1000 : last], np.ones(40), mode="valid")))
                + 20
            ) * 160
        cut = mask[start // 160 : math.ceil(stop / 160)]
        if (cut > 0.4).sum() >= 18:
            r = mlx_whisper.transcribe(
                samples[start:stop],
                path_or_hf_repo=str(ASR),
                verbose=None,
                temperature=(0.0, 0.2),
                word_timestamps=True,
                condition_on_previous_text=False,
                hallucination_silence_threshold=2.0,
            )
            languages[r["language"]] += len(r["text"])
            for seg in r["segments"]:
                a = max(start / RATE + seg["start"], result[-1]["end"] if result else 0)
                b = min(start / RATE + seg["end"], stop / RATE)
                text = seg["text"].strip()
                if (
                    not text
                    or b <= a
                    or (mask[max(0, int(a * 100) - 15) : int(b * 100) + 15] > 0.35).sum() < 10
                ):
                    continue
                if unreliable(text, b - a):
                    continue
                if len(result) >= 3 and all(x["text"] == text for x in result[-3:]):
                    continue
                result.append(
                    {
                        "start": round(a, 3),
                        "end": round(b, 3),
                        "text": text,
                        "uncertain": seg.get("avg_logprob", 0) < -0.85,
                    }
                )
        start = stop
    return result, languages.most_common(1)[0][0] if result and languages else "und"


def waveform(samples):
    length = math.ceil(len(samples) / 420)
    peaks = [
        float(np.sqrt(np.mean(samples[p : p + length] ** 2))) for p in range(0, len(samples), length)
    ]
    mx = max(0.0001, np.percentile(peaks, 98))
    return [int(min(1, (x / mx) ** 0.65) * 100) for x in peaks]


def process(t):
    path = original(t)
    cmd = audio_cmd(path)
    # Keep the original for playback and provide an AAC fallback for older Safari.
    alt = DATA / "audio" / (t["id"] + ".m4a")
    if not alt.exists():
        temp = alt.with_suffix(".work.m4a")
        proc = subprocess.run(
            cmd + ["-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-y", str(temp)],
            check=False,
            capture_output=True,
            timeout=1800,
        )
        if proc.returncode == 0:
            temp.replace(alt)
    pcm = DATA / "audio" / (t["id"] + ".partial")
    try:
        res = subprocess.run(
            cmd + ["-ar", str(RATE), "-ac", "1", "-f", "f32le", "-y", str(pcm)],
            check=False,
            capture_output=True,
            timeout=1800,
        )
        if res.returncode or pcm.stat().st_size < 1600:
            raise ValueError("Audio decode failed")
        samples = np.memmap(pcm, mode="r", dtype=np.float32)
        from vault import state

        state("wave:" + t["id"], waveform(samples))
        mask = voice_mask(samples)
        segments, lang = recognize(samples, mask)
        label_speakers(samples, segments, mask)
        with db() as c:
            modify(c, t["id"], segments=segments, lang=lang, status="transcribed", error="")
        print(
            t["id"][:8],
            round(t["duration"], 2),
            lang,
            len(segments),
            len({s["speaker"] for s in segments}),
            round(float((mask > 0.4).mean()), 2),
            flush=True,
        )
    finally:
        pcm.unlink(missing_ok=True)


if __name__ == "__main__":
    with db() as c:
        ids = [
            r[0] for r in c.execute("select id from tracks where status='queued' order by recorded desc")
        ]
    for tid in ids:
        with db() as c:
            t = get_track(c, tid)
        process(t)
