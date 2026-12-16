#!/usr/bin/env python3
"""
Build or verify the 16k HE-AAC offline voice pack (`assets/voice_pack.js`) for 《万物归位》.

Usage:
  python3 scripts/build_voice_pack.py          # Download/cache Youdao MP3s -> encode 8 HE-AAC chunks -> assets/voice_pack.js
  python3 scripts/build_voice_pack.py --check  # Verify existing assets/voice_pack.js syntax & word coverage
"""

import argparse
import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import wave
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT_DIR = os.path.dirname(SCRIPT_DIR)
OUT_JS = os.path.join(ROOT_DIR, "assets", "voice_pack.js")
RAW_MP3_DIR = os.path.join(ROOT_DIR, "xhs_voice", "raw_mp3")

sys.path.insert(0, SCRIPT_DIR)
import validate_levels as vl

SAMPLE_RATE = 32000
NUM_CHUNKS = 8
GAP_SEC = 0.12


def collect_spoken_words():
    """Return sorted unique lowercased words/phrases from ITEM_EN_MAP and CAT_EN_MAP."""
    jsc = vl.find_jsc()
    if not jsc:
        raise RuntimeError("未找到 macOS 内置 jsc 引擎")
    html = open(vl.INDEX_HTML, "r", encoding="utf-8").read()
    ok, data, err = vl.run_jsc_syntax_and_extract(jsc, vl.extract_script_from_html(html))
    if not ok:
        raise RuntimeError(err)
    words = set()
    for w in data["ITEM_EN_MAP"].values():
        s = (w or "").strip().lower()
        if s:
            words.add(s)
    for meta in data["CAT_EN_MAP"].values():
        s = (meta.get("audio") or "").strip().lower()
        if s:
            words.add(s)
    return sorted(words), jsc


def mp3_cache_path(word):
    h = hashlib.sha1(word.encode("utf-8")).hexdigest()[:10]
    slug = re.sub(r"[^a-z0-9]+", "_", word).strip("_")[:32] or "word"
    return os.path.join(RAW_MP3_DIR, f"{h}_{slug}.mp3")


def download_one(word):
    dst = mp3_cache_path(word)
    if os.path.exists(dst) and os.path.getsize(dst) >= 500:
        return (word, "cached", dst)
    url = f"https://dict.youdao.com/dictvoice?audio={urllib.parse.quote(word)}&type=2"
    last_err = ""
    for attempt in range(2):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=8) as resp:
                data = resp.read()
            if len(data) < 500:
                return (word, "too_small", len(data))
            with open(dst, "wb") as f:
                f.write(data)
            return (word, "ok", dst)
        except urllib.error.HTTPError as e:
            if e.code == 404 or e.code == 500:
                return (word, f"http_{e.code}", str(e))
            last_err = f"http_{e.code}"
        except Exception as e:
            last_err = str(e)
        if attempt == 0:
            time.sleep(0.4)
    return (word, "err", last_err)


def trim_silence(frames_bytes, sr=SAMPLE_RATE, thresh=250, pad_ms=50):
    n = len(frames_bytes) // 2
    if n == 0:
        return b"", 0.0
    samples = struct.unpack(f"<{n}h", frames_bytes)
    start = 0
    while start < n and abs(samples[start]) < thresh:
        start += 1
    end = n - 1
    while end > start and abs(samples[end]) < thresh:
        end -= 1
    pad = int(sr * pad_ms / 1000)
    start = max(0, start - pad)
    end = min(n, end + pad)
    if end - start < int(sr * 0.15):
        end = min(n, start + int(sr * 0.15))
    sliced = samples[start:end]
    return struct.pack(f"<{len(sliced)}h", *sliced), len(sliced) / float(sr)


def decode_and_trim(word, mp3_path, tmp_dir):
    h = hashlib.sha1(word.encode("utf-8")).hexdigest()[:10]
    wav_path = os.path.join(tmp_dir, f"{h}.wav")
    src_path = mp3_path
    tmp_src = None
    with open(mp3_path, "rb") as f:
        magic = f.read(4)
    if magic == b"RIFF":
        tmp_src = os.path.join(tmp_dir, f"{h}_src.wav")
        with open(mp3_path, "rb") as rf, open(tmp_src, "wb") as wf_out:
            wf_out.write(rf.read())
        src_path = tmp_src
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "WAVE", "-d", f"LEI16@{SAMPLE_RATE}", "-c", "1", src_path, wav_path],
        check=True,
        capture_output=True,
    )
    if tmp_src and os.path.exists(tmp_src):
        os.remove(tmp_src)
    with wave.open(wav_path, "rb") as wf:
        raw_pcm = wf.readframes(wf.getnframes())
    os.remove(wav_path)
    pcm, dur = trim_silence(raw_pcm)
    return pcm, dur


def cmd_check():
    if not os.path.exists(OUT_JS):
        print(f"[FAIL] Missing {OUT_JS}")
        return 1
    jsc = vl.find_jsc()
    words, _ = collect_spoken_words()
    txt = open(OUT_JS, "r", encoding="utf-8").read()
    m = re.match(r"^window\.OFFLINE_VOICE_PACK\s*=\s*(\{.*\});\s*$", txt, re.S)
    if not m:
        print(f"[FAIL] Invalid format in {OUT_JS}")
        return 1
    pack = json.loads(m.group(1))
    r = subprocess.run(
        [jsc, "-e", f"var window={{}}; try {{ load({json.dumps(OUT_JS)}); }} catch(e) {{ print(e); quit(1); }}"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        print(f"[FAIL] JS syntax error in {OUT_JS}: {r.stdout} {r.stderr}")
        return 1
    chunks = pack.get("chunks", [])
    vmap = pack.get("map", {})
    missing = [w for w in words if w not in vmap]
    cov_pct = (len(words) - len(missing)) * 100.0 / max(1, len(words))
    raw_mib = len(txt.encode("utf-8")) / 1048576.0
    zip_mib = len(zlib.compress(txt.encode("utf-8"), 9)) / 1048576.0
    print(
        f"[VOICE] {OUT_JS}: {len(chunks)} chunks | {len(words)-len(missing)}/{len(words)} words ({cov_pct:.1f}%) | "
        f"raw={raw_mib:.2f} MiB | ZIP={zip_mib:.2f} MiB"
    )
    if missing:
        print(f"[WARN] Skipped {len(missing)} words (local TTS fallback): {', '.join(missing[:12])}")
    if len(chunks) == 0 or cov_pct < 80.0:
        print("[FAIL] Voice pack coverage < 80% or empty chunks")
        return 1
    print("[PASS] Offline voice pack check OK!")
    return 0


def cmd_build():
    words, jsc = collect_spoken_words()
    os.makedirs(RAW_MP3_DIR, exist_ok=True)
    os.makedirs(os.path.dirname(OUT_JS), exist_ok=True)

    print(f"[VOICE] Collecting Youdao type=2 MP3s for {len(words)} spoken entries...")
    ok_files = {}
    skipped = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(download_one, w): w for w in words}
        for fut in as_completed(futs):
            w, st, info = fut.result()
            if st in ("ok", "cached"):
                ok_files[w] = info
            else:
                skipped.append((w, st))

    if skipped:
        print(f"[WARN] Skipped {len(skipped)} words unavailable on Youdao: {', '.join(f'{w}({s})' for w, s in sorted(skipped)[:12])}")
    if len(skipped) > len(words) * 0.20:
        raise RuntimeError(f"Too many Youdao download failures ({len(skipped)}/{len(words)})")

    valid_items = []
    with tempfile.TemporaryDirectory() as tmp_dir:
        for w in sorted(ok_files):
            try:
                pcm, dur = decode_and_trim(w, ok_files[w], tmp_dir)
                if dur > 0.05 and pcm:
                    valid_items.append((w, pcm, dur))
                else:
                    skipped.append((w, "empty_audio"))
            except Exception as e:
                skipped.append((w, f"decode_err:{e}"))

        # Greedy balance across NUM_CHUNKS by total speech duration
        bins = [{"words": [], "dur": 0.0} for _ in range(NUM_CHUNKS)]
        for item in sorted(valid_items, key=lambda x: -x[2]):
            target = min(bins, key=lambda b: b["dur"])
            target["words"].append(item)
            target["dur"] += item[2]

        gap_samples = int(SAMPLE_RATE * GAP_SEC)
        gap_bytes = b"\x00\x00" * gap_samples
        chunks_b64 = []
        word_map = {}

        for c_idx, b in enumerate(bins):
            b["words"].sort(key=lambda x: x[0])
            wav_chunk = os.path.join(tmp_dir, f"chunk_{c_idx}.wav")
            m4a_chunk = os.path.join(tmp_dir, f"chunk_{c_idx}.m4a")
            cur_samples = 0
            with wave.open(wav_chunk, "wb") as wf:
                wf.setnchannels(1)
                wf.setsampwidth(2)
                wf.setframerate(SAMPLE_RATE)
                for idx, (w, pcm, _dur) in enumerate(b["words"]):
                    n_s = len(pcm) // 2
                    start_sec = cur_samples / float(SAMPLE_RATE)
                    dur_sec = n_s / float(SAMPLE_RATE)
                    word_map[w] = [c_idx, round(start_sec, 4), round(dur_sec, 4)]
                    wf.writeframes(pcm)
                    cur_samples += n_s
                    if idx < len(b["words"]) - 1:
                        wf.writeframes(gap_bytes)
                        cur_samples += gap_samples

            subprocess.run(
                ["/usr/bin/afconvert", "-f", "m4af", "-d", "aach", "-c", "1", "-b", "16000", wav_chunk, m4a_chunk],
                check=True,
                capture_output=True,
            )
            info_out = subprocess.run(["afinfo", m4a_chunk], capture_output=True, text=True, check=True).stdout
            assert "estimated duration:" in info_out, f"Invalid m4a chunk {c_idx}: {info_out}"
            m4a_bytes = open(m4a_chunk, "rb").read()
            chunks_b64.append(base64.b64encode(m4a_bytes).decode("ascii"))
            print(f"  chunk {c_idx}: {len(b['words']):>3} words | {cur_samples/SAMPLE_RATE:5.1f}s | m4a={len(m4a_bytes)/1024:5.1f} KB")

    payload = {
        "v": "16k_heaac_v1",
        "chunks": chunks_b64,
        "map": {k: word_map[k] for k in sorted(word_map)},
    }
    js_str = "window.OFFLINE_VOICE_PACK = " + json.dumps(payload, ensure_ascii=False, separators=(",", ":")) + ";\n"
    with open(OUT_JS, "w", encoding="utf-8") as f:
        f.write(js_str)

    r = subprocess.run(
        [jsc, "-e", f"var window={{}}; try {{ load({json.dumps(OUT_JS)}); }} catch(e) {{ print(e); quit(1); }}"],
        capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(f"Generated JS syntax error: {r.stdout} {r.stderr}")

    raw_bytes = len(js_str.encode("utf-8"))
    zip_bytes = len(zlib.compress(js_str.encode("utf-8"), 9))
    print(
        f"[OK] Built {OUT_JS}: {len(word_map)}/{len(words)} words covered ({NUM_CHUNKS} HE-AAC chunks) | "
        f"uncompressed={raw_bytes/1048576:.2f} MiB | ZIP_DEFLATE9={zip_bytes/1048576:.2f} MiB"
    )
    if raw_bytes >= 2 * 1048576:
        print("[WARN] assets/voice_pack.js >= 2.00 MiB (may trigger audit_artifact text-file warning)")
    return 0


def main():
    ap = argparse.ArgumentParser(description="Build or check 16k HE-AAC offline voice pack for Wanwu Guiwei.")
    ap.add_argument("--check", action="store_true", help="Verify existing assets/voice_pack.js without regenerating")
    args = ap.parse_args()
    if args.check:
        sys.exit(cmd_check())
    sys.exit(cmd_build())


if __name__ == "__main__":
    main()
