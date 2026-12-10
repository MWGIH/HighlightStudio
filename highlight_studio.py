#!/usr/bin/env python3
"""
Highlight Studio - make a football highlights reel from a full match recording.

1. Add the match recording(s) (e.g. XbotGo videos, in order).
2. Find highlights: the app listens for cheers and groans, and for keywords
   people shout on the sideline ("nice", "unlucky", "goal"...).
3. Tick the moments you want, add labels, preview them.
4. Build the reel.

Keywords live in keywords.txt next to this file - add your own any time.
Needs Python 3, FFmpeg and (for keywords) faster-whisper. Run Setup.bat once.
"""
import json
import os
import queue
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from statistics import median

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

# pythonw has no console: give libraries somewhere harmless to print to
if sys.stdout is None:
    sys.stdout = open(os.devnull, "w")
if sys.stderr is None:
    sys.stderr = open(os.devnull, "w")

APP_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_KEYWORDS_FILE = os.path.join(APP_DIR, "default_keywords.txt")   # replaced by updates
MY_KEYWORDS_FILE = os.path.join(APP_DIR, "my_keywords.txt")             # yours - never shipped
OLD_KEYWORDS_FILE = os.path.join(APP_DIR, "keywords.txt")               # earlier versions
MY_KEYWORDS_HEADER = """\
# MY KEYWORDS - your own words and phrases for Highlight Studio.
# This file is yours: app updates never replace it.
# One word or phrase per line. Capitals and punctuation don't matter.
#
# The built-in list is in default_keywords.txt (that one IS replaced by updates,
# so don't edit it). To switch off a built-in word, add it here with a minus:
#   -nice
#
# Examples - delete the # to use them:
# keeper
# Sam
# come on you blues

"""
SETTINGS_FILE = os.path.join(APP_DIR, "settings.json")
UPDATE_REPO, UPDATE_BRANCH = "MWGIH/HighlightStudio", "main"
VERSION_FILE = os.path.join(APP_DIR, "installed_version.txt")   # commit this copy came from
TOKEN_FILE = os.path.join(APP_DIR, "github_token.txt")          # only for a private repo
BACKUP_DIR = os.path.join(APP_DIR, "previous_version")          # last version, in case
# never replaced by an update: your settings, keywords, saved highlights and sign-in
KEEP_ON_UPDATE = {"my_keywords.txt", "settings.json", "python_path.txt", "keywords.txt",
                  "keywords_old_backup.txt", "installed_version.txt", "github_token.txt"}
NO_WINDOW = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
VIDEO_TYPES = [("Video files", "*.mp4 *.mov *.mkv *.webm *.avi *.m4v *.MP4 *.MOV *.MKV *.WEBM"),
               ("All files", "*.*")]
SPEECH_PACKAGES = ["faster-whisper", "nvidia-cublas-cu12", "nvidia-cudnn-cu12==9.*"]
WINDOW = 0.5            # seconds per loudness reading
FLOOR = 4.0             # crowd rises found during the search; the slider then picks from them
SENS_MIN, SENS_MAX = 0, 100   # Fewer/More slider: 0 keeps everything, 100 only the very best
KEEP_AT_MAX = 0.03      # share of a match's moments kept at the "fewer" end (top 3%)
MAX_MOMENTS = ["No limit", "10", "15", "20", "25", "30", "40", "50"]
SPEECH_MODELS = {"Fast": "base.en", "Accurate": "small.en"}

DEFAULTS = {"before": 10, "after": 6, "strictness": 40, "use_crowd": True,
            "use_keywords": True, "model": "Accurate", "gpu": True, "labels": True,
            "wind_filter": True, "reel_wind": "Reduce", "max_moments": "No limit",
            "auto_update_check": True, "last_update_check": 0,
            "last_dir": os.path.expanduser("~")}


class EngineError(Exception):
    pass


# ======================================================================= helpers
def fmt(t):
    t = int(round(max(t, 0)))
    h, rem = divmod(t, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02}:{s:02}" if h else f"{m}:{s:02}"


def parse_time(text):
    text = text.strip()
    if not re.fullmatch(r"\d+(:\d+){0,2}(\.\d+)?", text):
        raise ValueError(text)
    secs = 0.0
    for p in text.split(":"):
        secs = secs * 60 + float(p)
    return secs


def run(cmd, cwd=None):
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd,
                       creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        raise EngineError("FFmpeg failed:\n" + r.stderr.strip()[-800:])
    return r


def need_tool(name):
    path = shutil.which(name)
    if not path:
        raise EngineError(f"{name} isn't installed or isn't on your PATH.\n"
                          "Run Setup.bat, then restart this app.")
    return path


def duration(path):
    r = run([need_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", path])
    try:
        return float(r.stdout.strip())
    except ValueError:
        pass
    # WebM/MKV from recorders and browsers often don't store their length.
    # Read through the file (no decoding, so it's quick) and take the last timestamp.
    r = subprocess.run([need_tool("ffmpeg"), "-hide_banner", "-i", path, "-map", "0",
                        "-c", "copy", "-f", "null", "-"], capture_output=True, text=True,
                       creationflags=NO_WINDOW, encoding="utf-8", errors="replace")
    stamps = re.findall(r"time=(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    if stamps:
        h, m, s = stamps[-1]
        return int(h) * 3600 + int(m) * 60 + float(s)
    raise EngineError(f"Couldn't read the length of {os.path.basename(path)}")


class SpeechMissing(EngineError):
    pass


def console_python():
    """The python.exe that runs this app (pythonw.exe has no console for pip)."""
    exe = sys.executable
    if os.path.basename(exe).lower() == "pythonw.exe":
        alt = os.path.join(os.path.dirname(exe), "python.exe")
        if os.path.exists(alt):
            return alt
    return exe


def squash(text):
    """Lower-case, drop punctuation, collapse stretched letters (ahhhh -> ah)."""
    text = re.sub(r"[^a-z0-9 ]", "", text.lower().replace("'", ""))
    return re.sub(r"(.)\1+", r"\1", text).strip()


def read_keyword_lines(path):
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8-sig") as f:
        return [ln.strip() for ln in f if ln.strip() and not ln.strip().startswith("#")]


def migrate_old_keywords():
    """Earlier versions kept everything in keywords.txt. Move the user's own additions
    into my_keywords.txt so the next update can't overwrite them."""
    if not os.path.exists(OLD_KEYWORDS_FILE) or os.path.exists(MY_KEYWORDS_FILE):
        return 0
    defaults = {squash(k) for k in read_keyword_lines(DEFAULT_KEYWORDS_FILE)}
    own = [k for k in read_keyword_lines(OLD_KEYWORDS_FILE) if squash(k) not in defaults]
    with open(MY_KEYWORDS_FILE, "w", encoding="utf-8") as f:
        f.write(MY_KEYWORDS_HEADER)
        if own:
            f.write("# Moved here from your old keywords.txt:\n")
            f.writelines(k + "\n" for k in own)
    try:
        os.replace(OLD_KEYWORDS_FILE, os.path.join(APP_DIR, "keywords_old_backup.txt"))
    except OSError:
        pass
    return len(own)


def load_keywords():
    """Built-in keywords + your own, minus any you've switched off with '-word'."""
    mine = read_keyword_lines(MY_KEYWORDS_FILE)
    off = {squash(k[1:]) for k in mine if k.startswith("-")}
    phrases, seen = [], set()
    for line in read_keyword_lines(DEFAULT_KEYWORDS_FILE) + [k for k in mine
                                                              if not k.startswith("-")]:
        key = squash(line)
        if key and key not in off and key not in seen:
            seen.add(key)
            phrases.append((line, key.split()))
    return phrases


def add_cuda_dlls():
    """Let faster-whisper find the CUDA libraries installed by Setup.bat (Windows)."""
    if os.name != "nt":
        return
    import importlib.util
    for mod in ("nvidia.cublas", "nvidia.cudnn", "nvidia.cuda_runtime"):
        try:
            spec = importlib.util.find_spec(mod)
        except Exception:
            spec = None
        for loc in (spec.submodule_search_locations or []) if spec else []:
            b = os.path.join(loc, "bin")
            if os.path.isdir(b):
                os.add_dll_directory(b)
                os.environ["PATH"] = b + os.pathsep + os.environ.get("PATH", "")


# ======================================================================= updates
def open_in_default_app(path):
    if os.name == "nt":
        os.startfile(path)
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


class UpdateError(Exception):
    pass


class NeedToken(UpdateError):
    pass


def read_text(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def github(path, token, raw=False):
    """Call the GitHub API. raw=True returns bytes (for the download). A saved token that
    GitHub refuses is retried without it, so a public repository always works."""
    try:
        return _github(path, token, raw)
    except NeedToken:
        if not token:
            raise
        try:
            return _github(path, "", raw)
        except NeedToken:
            raise NeedToken("token rejected")


def _github(path, token, raw=False):
    import urllib.error
    import urllib.request
    req = urllib.request.Request(
        f"https://api.github.com/repos/{UPDATE_REPO}/{path}",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "HighlightStudio-updater",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = r.read()
    except urllib.error.HTTPError as e:
        if e.code in (401, 403, 404):
            raise NeedToken("token rejected" if token else "private repository")
        raise UpdateError(f"GitHub answered {e.code}")
    except (urllib.error.URLError, OSError) as e:
        raise UpdateError(f"Couldn't reach GitHub ({getattr(e, 'reason', e)})")
    return data if raw else json.loads(data.decode("utf-8"))


def check_for_update(token):
    """-> dict(latest sha, installed sha, what's new lines, setup_changed) or raises."""
    head = github(f"commits/{UPDATE_BRANCH}", token)
    latest, have = head["sha"], read_text(VERSION_FILE)
    info = {"latest": latest, "installed": have, "new": [], "setup_changed": False,
            "date": head["commit"]["committer"]["date"][:10]}
    if have == latest:
        return info
    if have:
        try:
            cmp = github(f"compare/{have}...{latest}", token)
            info["new"] = [c["commit"]["message"].splitlines()[0] for c in cmp["commits"]][::-1]
            info["setup_changed"] = any(f["filename"] == "Setup.bat" for f in cmp.get("files", []))
        except UpdateError:
            pass
    if not info["new"]:
        info["new"] = [head["commit"]["message"].splitlines()[0]]
    return info


def install_update(sha, token):
    """Download that version and copy it over the app, keeping your own files.
    The files it replaces are kept in previous_version/ first."""
    import io
    import zipfile
    data = github(f"zipball/{sha}", token, raw=True)
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        names = [n for n in z.namelist() if not n.endswith("/")]
        top = names[0].split("/")[0] + "/"
        files = {n[len(top):]: n for n in names if n.startswith(top) and n[len(top):]}
        if "highlight_studio.py" not in files:
            raise UpdateError("The download doesn't look like Highlight Studio.")
        shutil.rmtree(BACKUP_DIR, ignore_errors=True)
        for rel, name in files.items():
            if os.path.basename(rel) in KEEP_ON_UPDATE or rel.endswith("_highlights.json"):
                continue
            dest = os.path.join(APP_DIR, *rel.split("/"))
            if os.path.exists(dest):
                back = os.path.join(BACKUP_DIR, *rel.split("/"))
                os.makedirs(os.path.dirname(back), exist_ok=True)
                shutil.copy2(dest, back)
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            tmp = dest + ".new"
            with z.open(name) as src, open(tmp, "wb") as out:
                shutil.copyfileobj(src, out)
            os.replace(tmp, dest)
    with open(VERSION_FILE, "w", encoding="utf-8") as f:
        f.write(sha)


# ======================================================================= analysis
class Match:
    """One or more recordings treated as a single timeline."""

    def __init__(self, files):
        self.files = list(files)
        self.durations = [duration(f) for f in self.files]
        self.offsets = []
        acc = 0.0
        for d in self.durations:
            self.offsets.append(acc)
            acc += d
        self.total = acc

    def locate(self, t):
        """Global time -> (file, local time, end of that file in global time)."""
        for f, off, d in zip(self.files, self.offsets, self.durations):
            if t < off + d or f == self.files[-1]:
                return f, max(0.0, t - off), off + d
        return self.files[-1], 0.0, self.total


def extract_audio(match, wav):
    cmd = [need_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error"]
    for f in match.files:
        cmd += ["-i", f]
    n = len(match.files)
    # Pin each file's sound to that file's exact length on the video timeline: gaps in a
    # camera's audio are filled with silence and any overrun trimmed, so a moment found
    # in the sound lands on the same second of the video, even hours and files later.
    fc = "".join(f"[{i}:a]aresample=16000:async=1:first_pts=0,apad,"
                 f"atrim=end={d:.3f},asetpts=N/SR/TB[a{i}];"
                 for i, d in enumerate(match.durations))
    fc += "".join(f"[a{i}]" for i in range(n)) + f"concat=n={n}:v=0:a=1[a]"
    run(cmd + ["-filter_complex", fc, "-map", "[a]", "-ac", "1", "-ar", "16000",
               "-c:a", "pcm_s16le", wav])


def loudness_levels(wav, wind_filter=True):
    """Loudness every WINDOW seconds in two bands:
       voice - 800-3800 Hz, where cheers, shouts and groans live
       rumble - 40-250 Hz, where wind on the microphone lives
    Without the wind filter the voice band is wider (300-3500 Hz) like earlier versions."""
    rate, n = 8000, int(8000 * WINDOW)
    stats = (f"asetnsamples=n={n}:p=0,astats=metadata=1:reset=1,"
             "ametadata=print:key=lavfi.astats.Overall.RMS_level")
    voice = "highpass=f=800,lowpass=f=3800" if wind_filter else "highpass=f=300,lowpass=f=3500"
    tmp = os.path.dirname(os.path.abspath(wav))
    fc = (f"[0:a]aresample={rate},asplit=2[v][r];"
          f"[v]{voice},{stats}:file=voice.txt[vo];"
          f"[r]highpass=f=40,lowpass=f=250,{stats}:file=rumble.txt[ro];"
          "[vo][ro]amix=inputs=2[out]")
    run([need_tool("ffmpeg"), "-hide_banner", "-nostats", "-loglevel", "error", "-y",
         "-i", os.path.basename(wav), "-filter_complex", fc, "-map", "[out]",
         "-f", "null", "-"], cwd=tmp)

    def read(name):
        out = []
        with open(os.path.join(tmp, name), encoding="utf-8", errors="replace") as f:
            for line in f:
                if "RMS_level=" in line:
                    v = line.split("=", 1)[1].strip()
                    out.append(-120.0 if v in ("-inf", "inf", "nan") else max(float(v), -120.0))
        return out

    levels, rumble = read("voice.txt"), read("rumble.txt")
    if not levels:
        raise EngineError("No sound found in the recording.")
    rumble = (rumble + [-120.0] * len(levels))[:len(levels)]
    return levels, rumble


def rise(levels):
    """How far each moment sits above the surrounding minute (dB), lightly smoothed."""
    n = len(levels)
    half, step = int(30 / WINDOW), int(5 / WINDOW)
    baseline = [0.0] * n
    for i in range(0, n, step):
        b = median(levels[max(0, i - half):min(n, i + half)])
        for j in range(i, min(n, i + step)):
            baseline[j] = b
    return [median(levels[max(0, i - 1):min(n, i + 2)]) - baseline[i] for i in range(n)]


# Wind reduction for the reel's sound. Wind on a phone mic is mostly low rumble:
# cut the deepest rumble, squash the low band hard when a gust hits (so normal
# low sounds like a ball being kicked survive), then lightly clean steady breeze.
REEL_WIND_FILTERS = {
    "Keep": None,
    "Reduce": ("highpass=f=90,highpass=f=90,acrossover=split=250[wlo][whi];"
               "[wlo]acompressor=threshold=0.02:ratio=8:attack=5:release=250[wlc];"
               "[wlc][whi]amix=inputs=2:normalize=0,afftdn=nr=10:nf=-45:tn=1"),
    "Strong": ("highpass=f=150,highpass=f=150,acrossover=split=400[wlo][whi];"
               "[wlo]acompressor=threshold=0.01:ratio=20:attack=3:release=300[wlc];"
               "[wlc][whi]amix=inputs=2:normalize=0,afftdn=nr=18:nf=-40:tn=1"),
}

WIND_MARGIN = 6.0   # rumble rising this many dB more than the voices = a wind gust
WIND_TILT = 8.0     # rumble this many dB louder than the voice band = wind is what we hear


def crowd_events(bands, sensitivity, wind_filter=True, wind_log=None):
    levels, rumble = bands
    n = len(levels)
    score = rise(levels)
    if wind_filter:
        rumble_rise = rise(rumble)
        # Cheers and shouts are mostly mid-pitched; wind on a mic is mostly low rumble.
        tilt = [median(rumble[max(0, i - 1):min(n, i + 2)]) -
                median(levels[max(0, i - 1):min(n, i + 2)]) for i in range(n)]
        removed = [False] * n
        for i in range(n):
            # the rumble jump is checked 1 s either side (gusts fade in and out);
            # the balance is checked only right now, so a cheer next to breeze still counts
            lo, hi = max(0, i - 2), min(n, i + 3)
            windy = (max(rumble_rise[lo:hi]) - score[i] > WIND_MARGIN or tilt[i] > WIND_TILT)
            if score[i] > 0 and windy:
                removed[i] = score[i] >= sensitivity
                score[i] = 0.0
        if wind_log:
            # count gusts lasting 1 s or more (single slices are just the edge of a cheer)
            wind_log(sum(1 for i in range(n - 1) if removed[i] and removed[i + 1]
                         and (i == 0 or not removed[i - 1])))
    events, i = [], 0
    while i < n:
        if score[i] >= sensitivity:
            j, best = i, i
            while j < n and score[j] >= sensitivity * 0.6:
                if score[j] > score[best]:
                    best = j
                j += 1
            # the moment is the LOUDEST point, not where the noise began to rise: a long
            # build-up ends in the big shout, and the clip must include it
            events.append({"time": best * WINDOW, "start": i * WINDOW, "kind": "crowd",
                           "score": score[best], "dur": (j - i) * WINDOW,
                           "text": f"Crowd +{score[best]:.0f} dB"})
            i = j
        else:
            i += 1
    return events


def keyword_events(wav, phrases, model_name, use_gpu, total, progress, status):
    try:
        from faster_whisper import WhisperModel
    except Exception as e:      # missing, or installed but broken
        raise SpeechMissing(f"{type(e).__name__}: {e}")
    import wave
    import numpy as np
    add_cuda_dlls()
    # Load the 16 kHz mono WAV ourselves (avoids PyAV version clashes in faster-whisper)
    with wave.open(wav, "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), np.int16).astype(np.float32) / 32768.0
    status(f"Loading speech model '{model_name}' (downloads once, may take a few minutes) ...")

    def transcribe(device):
        compute = "float16" if device == "cuda" else "int8"
        model = WhisperModel(model_name, device=device, compute_type=compute)
        segments, _ = model.transcribe(
            audio, language="en", word_timestamps=True, vad_filter=True,
            # looser than the default 0.5: shouts over cheering were being thrown away
            vad_parameters={"threshold": 0.2},
            condition_on_previous_text=False)
        status(f"Listening for keywords ({'GPU' if device == 'cuda' else 'CPU'}) ...")
        words = []
        for seg in segments:
            progress(min(seg.end, total), total)
            for w in seg.words or []:
                words.append((w.start, squash(w.word)))
        return words

    words = None
    if use_gpu:
        try:
            words = transcribe("cuda")
        except Exception as e:
            status(f"GPU speech recognition unavailable ({type(e).__name__}) - using CPU.")
    if words is None:
        words = transcribe("cpu")

    tokens = [w for _, w in words]
    events = []
    for label, phrase in phrases:
        k = len(phrase)
        for i in range(len(tokens) - k + 1):
            if tokens[i:i + k] == phrase:
                events.append({"time": words[i][0], "kind": "word", "score": 0,
                               "text": f"\u201c{label}\u201d"})
    return events


CLAIM_BEFORE, CLAIM_AFTER = 8.0, 5.0   # seconds a moment takes in around its loudest point


def group_events(events):
    """Turn events into moments. The strongest crowd reactions go first and each claims
    the few seconds around it (roughly what its clip shows); weaker events and keywords
    in that stretch join it, anything outside starts its own moment. (Chaining events
    that were each within 10 s of the last let a long noisy spell swallow a goal.)"""
    crowd = sorted([e for e in events if e["kind"] == "crowd"], key=lambda e: -e["score"])
    words = sorted([e for e in events if e["kind"] != "crowd"], key=lambda e: e["time"])
    moments = []
    for e in crowd + words:
        home = None
        for m in moments:
            if m["at"] - CLAIM_BEFORE <= e["time"] <= m["at"] + CLAIM_AFTER:
                if home is None or abs(e["time"] - m["at"]) < abs(e["time"] - home["at"]):
                    home = m
        if home:
            home["events"].append(e)
        else:
            moments.append({"events": [e], "at": e["time"]})
    moments.sort(key=lambda m: m["at"])
    out = []
    for m in moments:
        crowd = max([e["score"] for e in m["events"] if e["kind"] == "crowd"] or [0])
        said = []
        for e in m["events"]:
            if e["kind"] == "word" and e["text"] not in said:
                said.append(e["text"])
        # drop "nice" when "nice one" was heard, "goal" when "what a goal" was, etc.
        bare = [s.strip("“”") for s in said]
        said = [s for s, b in zip(said, bare)
                if not any(b != o and re.search(rf"\b{re.escape(b)}\b", o) for o in bare)]
        dur = max([e.get("dur", 0) for e in m["events"] if e["kind"] == "crowd"] or [0])
        parts = ([f"Crowd noise +{crowd:.0f} dB"] if crowd else []) + said
        when = m["at"]                       # the loudest point (or the first keyword)
        out.append({"time": when, "found": " · ".join(parts),
                    "crowd": round(crowd, 1), "dur": dur, "words": len(said),
                    "score": round(moment_score(crowd, dur, len(said)), 1),
                    "label": "", "keep": True})
    return out


def moment_score(crowd, dur, words):
    """How strong a moment is: the size of the crowd reaction, a bonus when it lasts (a real
    cheer goes on; a single shout doesn't), and a bonus for each different keyword heard."""
    return crowd + 1.5 * min(dur, 6) + 4 * words


def rank_moments(candidates):
    """Judge every moment against the rest of THIS match, so quiet camera audio and loud
    sidelines both work: rank 1.0 = the strongest moment, 0.0 = the weakest. The list then
    says Big cheer (top 10%), Cheer (top 35%) or Crowd noise."""
    order = sorted(candidates, key=lambda m: m["score"])
    n = len(order)
    for i, m in enumerate(order):
        m["rank"] = (i + 0.5) / n if n else 1.0
        if m.get("crowd"):
            kind = ("Big cheer" if m["rank"] >= 0.9 else "Cheer" if m["rank"] >= 0.65
                    else "Crowd noise")
            rest = m["found"].split(" · ", 1)
            words = " · " + rest[1] if len(rest) > 1 and rest[0].startswith(
                ("Crowd noise", "Cheer", "Big cheer")) else ""
            m["found"] = f"{kind} (+{m['crowd']:.0f} dB, {m.get('dur', 0):.0f} s)" + words
    return candidates


def pick_moments(candidates, strictness, max_n=0):
    """The moments that pass the Fewer/More slider, back in time order. The slider keeps a
    share of this match's moments, strongest first: everything at "more", about the top
    fifth in the middle, the top 3% at "fewer". 'At most' then caps the count."""
    t = (strictness - SENS_MIN) / (SENS_MAX - SENS_MIN)          # 0 .. 1
    share = KEEP_AT_MAX ** t
    if any("rank" not in m for m in candidates):
        rank_moments(candidates)
    keep = [m for m in candidates if m["rank"] >= 1 - share - 1e-9]
    if not keep and candidates:
        keep = [max(candidates, key=lambda m: m["score"])]
    if max_n and len(keep) > max_n:
        keep = sorted(keep, key=lambda m: -m["score"])[:max_n]
    return sorted(keep, key=lambda m: m["time"])


# ======================================================================= building
def find_font(tmp):
    for p in [r"C:\Windows\Fonts\arialbd.ttf", r"C:\Windows\Fonts\segoeuib.ttf",
              r"C:\Windows\Fonts\arial.ttf", "/System/Library/Fonts/Supplemental/Arial Bold.ttf",
              "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"]:
        if os.path.exists(p):
            shutil.copy(p, os.path.join(tmp, "font.ttf"))
            return "font.ttf"
    return None


def gpu_encoder_works():
    r = subprocess.run([need_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-f", "lavfi",
                        "-i", "color=s=256x256:d=0.1", "-c:v", "h264_nvenc", "-f", "null", "-"],
                       capture_output=True, creationflags=NO_WINDOW)
    return r.returncode == 0


def build_reel(match, moments, before, after, out, gpu, labels, progress, status,
               wind_audio=None):
    spans = []
    for m in sorted(moments, key=lambda m: m["time"]):
        a, b = max(0.0, m["time"] - before), min(match.total, m["time"] + after)
        if spans and a <= spans[-1]["end"]:
            spans[-1]["end"] = max(spans[-1]["end"], b)
            spans[-1]["label"] = spans[-1]["label"] or m["label"]
        else:
            spans.append({"start": a, "end": b, "label": m["label"]})
    if not spans:
        raise EngineError("No moments ticked.")

    webm = out.lower().endswith(".webm")
    if webm:
        # VP9 + Opus. NVIDIA cards can't encode VP9, so this always uses the CPU.
        venc = ["-c:v", "libvpx-vp9", "-deadline", "realtime", "-cpu-used", "8",
                "-row-mt", "1", "-b:v", "0", "-crf", "31"]
        aenc = ["-c:a", "libopus", "-b:a", "128k"]
        ext = ".webm"
    else:
        if gpu and not gpu_encoder_works():
            status("GPU encoder unavailable - using the CPU encoder.")
            gpu = False
        venc = (["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "20", "-b:v", "0"]
                if gpu else ["-c:v", "libx264", "-preset", "veryfast", "-crf", "19"])
        aenc = ["-c:a", "aac", "-b:a", "192k"]
        ext = ".mp4"

    tmp = tempfile.mkdtemp(prefix="highlight_studio_")
    try:
        font = find_font(tmp) if labels else None
        parts = []
        for i, s in enumerate(spans, 1):
            status(f"Cutting clip {i} of {len(spans)} ...")
            progress(i - 1, len(spans))
            src, local, file_end = match.locate(s["start"])
            d = min(s["end"], file_end) - s["start"]
            fade = min(0.4, d / 4)
            vf = ("scale=1920:1080:force_original_aspect_ratio=decrease,"
                  "pad=1920:1080:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30")
            if font and s["label"]:
                with open(os.path.join(tmp, f"label_{i}.txt"), "w", encoding="utf-8") as f:
                    f.write(s["label"])
                vf += (f",drawtext=fontfile={font}:textfile=label_{i}.txt:fontsize=54:"
                       "fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=18:"
                       "x=60:y=h-th-90:enable='lt(t,4)'")
            vf += f",fade=t=in:st=0:d={fade},fade=t=out:st={d - fade:.3f}:d={fade},format=yuv420p"
            clip = f"clip_{i:03}{ext}"
            run([need_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
                 "-ss", f"{local:.3f}", "-i", src, "-t", f"{d:.3f}", "-vf", vf,
                 "-af", (f"{wind_audio}," if wind_audio else "") +
                        f"aresample=48000,afade=t=in:st=0:d={fade},"
                        f"afade=t=out:st={d - fade:.3f}:d={fade}",
                 *venc, *aenc, "-ac", "2", clip], cwd=tmp)
            parts.append(clip)
        status("Joining clips ...")
        with open(os.path.join(tmp, "list.txt"), "w", encoding="utf-8") as f:
            f.writelines(f"file '{p}'\n" for p in parts)
        run([need_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error", "-f", "concat",
             "-safe", "0", "-i", "list.txt", "-c", "copy",
             *([] if webm else ["-movflags", "+faststart"]), os.path.abspath(out)], cwd=tmp)
        progress(len(spans), len(spans))
        return len(spans), duration(out)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


# ======================================================================= player
class Player:
    """Plays a clip inside the window: pictures from FFmpeg, sound from ffplay (no window)."""
    W, H, FPS = 400, 225, 25
    AUDIO_LAG = 0.2     # seconds ffplay takes to start making sound

    def __init__(self, parent, root, open_external, audio_filter=lambda: None):
        self.root = root
        self.audio_filter = audio_filter
        self.frame = ttk.Frame(parent)
        self.img = tk.PhotoImage(width=self.W, height=self.H)
        self.screen = tk.Canvas(self.frame, width=self.W, height=self.H, bg="black",
                                highlightthickness=0, cursor="hand2")
        self.screen.pack()
        self.screen.create_image(0, 0, image=self.img, anchor="nw")
        self.msg = self.screen.create_text(self.W / 2, self.H / 2, fill="#bbbbbb",
                                           text="Click a moment in the list to play it")
        self.screen.bind("<Button-1>", lambda e: self.toggle())
        self.bar = tk.Canvas(self.frame, width=self.W, height=18, highlightthickness=0,
                             cursor="hand2")
        self.bar.pack(pady=(6, 4))
        self.bar.bind("<Button-1>", self.on_seek)
        self.bar.bind("<B1-Motion>", self.on_seek)
        ctl = ttk.Frame(self.frame)
        ctl.pack(fill="x")
        self.play_btn = ttk.Button(ctl, text="▶ Play", width=9, command=self.toggle)
        self.play_btn.pack(side="left")
        ttk.Button(ctl, text="↺ Replay", command=lambda: self.play(0)).pack(side="left",
                                                                               padx=4)
        self.sound = tk.BooleanVar(value=True)
        ttk.Checkbutton(ctl, text="Sound", variable=self.sound,
                        command=self.on_sound).pack(side="left", padx=4)
        ttk.Button(ctl, text="Full size", command=open_external).pack(side="right")
        self.time_lbl = ttk.Label(ctl, text="", width=12, anchor="e")
        self.time_lbl.pack(side="right", padx=6)
        self.clip = None
        self.proc = self.audio = self.audio_src = None
        self.playing = False
        self.gen = 0
        self.pos = 0.0
        self.header = b"P6 %d %d 255\n" % (self.W, self.H)
        self.draw_bar()

    # -------------------------------------------------------------- control
    def load(self, clip):
        """clip = {src, start (seconds into src), dur, mark (moment, seconds into clip)}"""
        self.stop()
        self.clip = clip
        self.pos = 0.0
        self.screen.itemconfigure(self.msg, text="")
        self.play(0)

    def message(self, text):
        self.stop()
        self.clip = None
        self.img.blank()
        self.screen.itemconfigure(self.msg, text=text)
        self.draw_bar()

    def toggle(self):
        if not self.clip:
            return
        if self.playing:
            self.stop()
        else:
            self.play(self.pos if self.pos < self.clip["dur"] - 0.2 else 0)

    def on_seek(self, e):
        if self.clip:
            self.play(max(0.0, min(e.x / self.W, 1.0)) * self.clip["dur"])

    def on_sound(self):
        if self.playing:
            self.play(self.pos)

    def play(self, offset):
        self.stop()
        if not self.clip:
            return
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            self.message("FFmpeg not found - run Setup.bat")
            return
        c = self.clip
        offset = max(0.0, min(offset, c["dur"] - 0.05))
        self.pos = self.base = offset
        self.gen += 1
        gen = self.gen
        W, H = self.W, self.H
        self.proc = subprocess.Popen(
            [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{c['start'] + offset:.3f}",
             "-i", c["src"], "-t", f"{c['dur'] - offset:.3f}", "-an",
             "-vf", f"scale={W}:{H}:force_original_aspect_ratio=decrease,"
                    f"pad={W}:{H}:(ow-iw)/2:(oh-ih)/2,fps={self.FPS}",
             "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
            creationflags=NO_WINDOW)
        self.frames = queue.Queue(maxsize=12)
        threading.Thread(target=self.reader, args=(self.proc, self.frames, gen),
                         daemon=True).start()
        ffplay = shutil.which("ffplay")
        self.sync_t0 = None
        if self.sound.get() and ffplay:
            # FFmpeg cuts the sound at the exact point (ffplay on its own jumps back to the
            # nearest keyframe, seconds early) and hands it to ffplay to play
            af = self.audio_filter()
            self.audio_src = subprocess.Popen(
                [ffmpeg, "-hide_banner", "-loglevel", "error", "-ss", f"{c['start'] + offset:.3f}",
                 "-i", c["src"], "-t", f"{c['dur'] - offset:.3f}", "-vn",
                 *(["-af", af] if af else []), "-ac", "2", "-ar", "48000", "-f", "wav", "-"],
                stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
                creationflags=NO_WINDOW)
            self.audio = subprocess.Popen(
                [ffplay, "-nodisp", "-autoexit", "-loglevel", "quiet", "-f", "wav", "-i", "pipe:0"],
                stdin=self.audio_src.stdout, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, creationflags=NO_WINDOW)
            self.audio_src.stdout.close()      # ffplay owns the pipe now
            # the picture follows the sound's clock: frames are shown (or skipped) to match
            self.sync_t0 = time.perf_counter() + self.AUDIO_LAG
        self.playing = True
        self.t0 = None
        self.shown = 0
        self.play_btn.configure(text="❚❚ Pause")
        self.root.after(5, self.tick, gen)

    def stop(self):
        """Pause: stops playback but remembers the position."""
        self.gen += 1
        self.playing = False
        for p in (self.proc, self.audio):
            if p and p.poll() is None:
                try:
                    p.kill()
                except OSError:
                    pass
        src = getattr(self, "audio_src", None)
        if src and src.poll() is None:
            try:
                src.kill()
            except OSError:
                pass
        self.proc = self.audio = self.audio_src = None
        try:
            self.play_btn.configure(text="▶ Play")
        except tk.TclError:
            pass

    # -------------------------------------------------------------- frames
    def reader(self, proc, frames, gen):
        n = self.W * self.H * 3
        while gen == self.gen:
            data = proc.stdout.read(n)
            item = data if len(data) == n else None
            while gen == self.gen:
                try:
                    frames.put(item, timeout=0.2)
                    break
                except queue.Full:
                    continue
            if item is None:
                return

    def tick(self, gen):
        if gen != self.gen or not self.playing:
            return
        now = time.perf_counter()
        latest = None
        if self.t0 is None:                       # wait for the first picture
            try:
                latest = self.frames.get_nowait()
            except queue.Empty:
                self.root.after(5, self.tick, gen)
                return
            if latest is None:
                return self.finish()
            self.t0 = self.sync_t0 or now        # with sound: the moment the sound started
            self.shown = 1
        else:
            target = int((now - self.t0) * self.FPS) + 1
            while self.shown < target:            # skip frames if we fell behind
                try:
                    item = self.frames.get_nowait()
                except queue.Empty:
                    break
                if item is None:
                    return self.finish()
                latest = item
                self.shown += 1
        if latest is not None:
            self.img.configure(data=self.header + latest, format="PPM")
        self.pos = min(self.base + self.shown / self.FPS, self.clip["dur"])
        self.draw_bar()
        self.root.after(10, self.tick, gen)

    def finish(self):
        self.stop()
        if self.clip:
            self.pos = self.clip["dur"]
        self.draw_bar()

    # -------------------------------------------------------------- timeline
    def draw_bar(self):
        b, W = self.bar, self.W
        b.delete("all")
        b.create_rectangle(0, 6, W, 12, fill="#c8c8c8", outline="")
        if not self.clip:
            self.time_lbl.configure(text="")
            return
        dur = max(self.clip["dur"], 0.01)
        x = W * self.pos / dur
        b.create_rectangle(0, 6, x, 12, fill="#2f6fd6", outline="")
        mx = W * self.clip["mark"] / dur          # where the moment itself happens
        b.create_line(mx, 1, mx, 17, fill="#e0782a", width=3)
        b.create_oval(x - 6, 3, x + 6, 15, fill="#2f6fd6", outline="white")
        self.time_lbl.configure(text=f"{fmt(self.pos)} / {fmt(dur)}")


# ======================================================================= the app
class App:
    def __init__(self, root):
        self.root = root
        self.q = queue.Queue()
        self.busy = False
        self.moments = []
        self.candidates = []        # everything heard; the slider and limit pick from these
        self.match = None
        self.settings = dict(DEFAULTS)
        try:
            with open(SETTINGS_FILE, encoding="utf-8") as f:
                self.settings.update(json.load(f))
        except (OSError, ValueError):
            pass

        root.title("Highlight Studio")
        root.geometry("1180x860")
        root.minsize(1040, 700)
        self._build_ui()
        # look for a new version once a day, quietly (the button changes if there is one)
        if (self.settings.get("auto_update_check", True)
                and time.time() - self.settings.get("last_update_check", 0) > 20 * 3600):
            self.root.after(2000, self.check_updates)
        root.protocol("WM_DELETE_WINDOW", self.on_close)
        root.after(100, self.poll)
        moved = migrate_old_keywords()
        if moved:
            self.log(f"Moved {moved} of your own keywords into my_keywords.txt "
                     "(safe from updates).")
        if not os.path.exists(DEFAULT_KEYWORDS_FILE):
            self.log("default_keywords.txt not found - only my_keywords.txt will be used.")

    # ------------------------------------------------------------------ layout
    def _build_ui(self):
        pad = {"padx": 10, "pady": 6}
        s = self.settings

        top = ttk.Frame(self.root)
        top.pack(fill="x", padx=10, pady=(6, 0))
        self.update_btn = ttk.Button(top, text="Check for updates",
                                     command=lambda: self.check_updates(quiet=False))
        self.update_btn.pack(side="right")
        have = read_text(VERSION_FILE)
        self.version_var = tk.StringVar(value=f"Version {have[:7]}" if have else "")
        ttk.Label(top, textvariable=self.version_var, foreground="#777777").pack(
            side="right", padx=8)

        f1 = ttk.LabelFrame(self.root, text="1. Match recordings (in order)")
        f1.pack(fill="x", **pad)
        self.files_list = tk.Listbox(f1, height=3, activestyle="none")
        self.files_list.pack(side="left", fill="both", expand=True, padx=(8, 4), pady=8)
        fb = ttk.Frame(f1)
        fb.pack(side="left", fill="y", padx=(4, 8), pady=8)
        ttk.Button(fb, text="Add files...", command=self.add_files).pack(fill="x")
        ttk.Button(fb, text="Remove", command=self.remove_file).pack(fill="x", pady=2)
        ttk.Button(fb, text="Move up", command=lambda: self.move_file(-1)).pack(fill="x")
        ttk.Button(fb, text="Move down", command=lambda: self.move_file(1)).pack(fill="x", pady=2)

        f2 = ttk.LabelFrame(self.root, text="2. Find highlights")
        f2.pack(fill="x", **pad)
        row = ttk.Frame(f2)
        row.pack(fill="x", padx=8, pady=(8, 2))
        self.use_crowd = tk.BooleanVar(value=s["use_crowd"])
        self.use_keywords = tk.BooleanVar(value=s["use_keywords"])
        ttk.Checkbutton(row, text="Cheers and groans", variable=self.use_crowd).pack(side="left")
        ttk.Checkbutton(row, text="Spoken keywords", variable=self.use_keywords).pack(
            side="left", padx=(16, 4))
        ttk.Button(row, text="Edit keywords...", command=self.edit_keywords).pack(side="left")
        ttk.Label(row, text="Speech model:").pack(side="left", padx=(16, 4))
        self.model = tk.StringVar(value=s["model"])
        ttk.Combobox(row, textvariable=self.model, values=list(SPEECH_MODELS), width=10,
                     state="readonly").pack(side="left")

        row = ttk.Frame(f2)
        row.pack(fill="x", padx=8, pady=(2, 8))
        ttk.Label(row, text="Moments:").pack(side="left")
        self.sens = tk.DoubleVar(value=min(SENS_MAX, max(SENS_MIN, s["strictness"])))
        ttk.Label(row, text="more").pack(side="left", padx=(8, 2))
        ttk.Scale(row, from_=SENS_MIN, to=SENS_MAX, variable=self.sens, length=220,
                  command=lambda v: self.schedule_filter()).pack(side="left")
        ttk.Label(row, text="fewer").pack(side="left", padx=(2, 10))
        ttk.Label(row, text="At most:").pack(side="left")
        self.max_n = tk.StringVar(value=s["max_moments"] if s["max_moments"] in MAX_MOMENTS
                                  else "No limit")
        cb = ttk.Combobox(row, textvariable=self.max_n, values=MAX_MOMENTS, width=8,
                          state="readonly")
        cb.pack(side="left", padx=(4, 6))
        cb.bind("<<ComboboxSelected>>", lambda e: self.apply_filter())
        self.count_var = tk.StringVar()
        ttk.Label(row, textvariable=self.count_var, foreground="#555555").pack(
            side="left", padx=(0, 16))
        self.wind = tk.BooleanVar(value=s["wind_filter"])
        ttk.Checkbutton(row, text="Ignore wind noise", variable=self.wind).pack(side="left")
        self.find_btn = ttk.Button(row, text="Find highlights", command=self.find)
        self.find_btn.pack(side="right")

        f3 = ttk.LabelFrame(self.root, text="3. Choose moments  (click a row to play it, "
                                            "\u2610 to tick, double-click to label)")
        f3.pack(fill="both", expand=True, **pad)
        body = ttk.Frame(f3)
        body.pack(fill="both", expand=True, padx=8, pady=(8, 4))
        self.player = Player(body, self.root, self.preview,
                             lambda: REEL_WIND_FILTERS.get(self.reel_wind.get()))
        self.player.frame.pack(side="right", fill="y", padx=(10, 0))
        tv_frame = ttk.Frame(body)
        tv_frame.pack(side="left", fill="both", expand=True)
        cols = ("keep", "time", "found", "label")
        self.tree = ttk.Treeview(tv_frame, columns=cols, show="headings", selectmode="extended",
                                 height=11)
        for c, w, txt in (("keep", 46, "Keep"), ("time", 64, "Time"),
                          ("found", 250, "Found by"), ("label", 170, "Label")):
            self.tree.heading(c, text=txt)
            self.tree.column(c, width=w, anchor="center" if c in ("keep", "time") else "w",
                             stretch=c in ("found", "label"))
        sb = ttk.Scrollbar(tv_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Button-1>", self.on_click)
        self.tree.bind("<Double-1>", self.on_double)
        self.tree.bind("<space>", lambda e: self.toggle_selected())
        self.tree.bind("<Delete>", lambda e: self.remove_moment())
        self.tree.bind("<Return>", lambda e: self.player.toggle())
        self.tree.bind("<<TreeviewSelect>>", self.on_select)
        self.loaded_key = None
        self.select_job = None

        bar = ttk.Frame(f3)
        bar.pack(side="bottom", fill="x", padx=8, pady=(0, 8), before=body)
        for txt, cmd in (("Label...", self.label_selected),
                         ("\u25C0 2s earlier", lambda: self.nudge(-2)),
                         ("2s later \u25B6", lambda: self.nudge(2)),
                         ("Add moment...", self.add_moment), ("Remove", self.remove_moment),
                         ("Tick all", lambda: self.tick_all(True)),
                         ("Untick all", lambda: self.tick_all(False))):
            ttk.Button(bar, text=txt, command=cmd).pack(side="left", padx=(0, 4))

        f4 = ttk.LabelFrame(self.root, text="4. Build the reel")
        row = ttk.Frame(f4)
        row.pack(fill="x", padx=8, pady=8)
        ttk.Label(row, text="Seconds before:").pack(side="left")
        self.before = tk.IntVar(value=s["before"])
        ttk.Spinbox(row, from_=2, to=30, textvariable=self.before, width=4).pack(side="left",
                                                                                  padx=(4, 12))
        ttk.Label(row, text="after:").pack(side="left")
        self.after = tk.IntVar(value=s["after"])
        ttk.Spinbox(row, from_=2, to=30, textvariable=self.after, width=4).pack(side="left",
                                                                                padx=(4, 12))
        self.labels = tk.BooleanVar(value=s["labels"])
        ttk.Checkbutton(row, text="Show labels on screen", variable=self.labels).pack(side="left")
        ttk.Label(row, text="Wind noise:").pack(side="left", padx=(16, 4))
        self.reel_wind = tk.StringVar(value=s["reel_wind"]
                                      if s["reel_wind"] in REEL_WIND_FILTERS else "Reduce")
        wind_box = ttk.Combobox(row, textvariable=self.reel_wind, values=list(REEL_WIND_FILTERS),
                                width=8, state="readonly")
        wind_box.pack(side="left")
        wind_box.bind("<<ComboboxSelected>>", lambda e: self.player.on_sound())
        self.gpu = tk.BooleanVar(value=s["gpu"])
        ttk.Checkbutton(row, text="Use GPU", variable=self.gpu).pack(side="left", padx=12)
        self.build_btn = ttk.Button(row, text="Build highlights reel", command=self.build)
        self.build_btn.pack(side="right")

        bottom = ttk.Frame(self.root)
        self.status = tk.StringVar(value="Add your match recording(s) to start.")
        ttk.Label(bottom, textvariable=self.status).pack(anchor="w")
        self.prog = ttk.Progressbar(bottom, mode="determinate")
        self.prog.pack(fill="x", pady=(2, 4))
        self.logbox = tk.Text(self.root, height=4, state="disabled", wrap="word",
                              font=("Consolas", 9) if os.name == "nt" else ("Monospace", 9))
        # pack the bottom parts first so a short window squeezes the list/player, not these
        self.logbox.pack(side="bottom", fill="x", padx=10, pady=(0, 10), before=f1)
        bottom.pack(side="bottom", fill="x", padx=10, pady=(0, 4), before=f1)
        f4.pack(side="bottom", fill="x", before=f1, **pad)

    # ------------------------------------------------------------------ files
    def files(self):
        return list(self.files_list.get(0, "end"))

    def add_files(self):
        paths = filedialog.askopenfilenames(title="Choose match recording(s)",
                                            initialdir=self.settings["last_dir"],
                                            filetypes=VIDEO_TYPES)
        if not paths:
            return
        self.settings["last_dir"] = os.path.dirname(paths[0])
        had = self.files()
        for p in sorted(paths):
            if p not in had:
                self.files_list.insert("end", p)
        self.match = None
        self.offer_saved_session()

    def remove_file(self):
        for i in reversed(self.files_list.curselection()):
            self.files_list.delete(i)
        self.match = None

    def move_file(self, d):
        sel = self.files_list.curselection()
        if not sel:
            return
        i = sel[0]
        j = i + d
        if 0 <= j < self.files_list.size():
            v = self.files_list.get(i)
            self.files_list.delete(i)
            self.files_list.insert(j, v)
            self.files_list.selection_set(j)
            self.match = None

    def session_path(self):
        f = self.files()
        return os.path.splitext(f[0])[0] + "_highlights.json" if f else None

    def save_session(self):
        p = self.session_path()
        if not p:
            return
        try:
            with open(p, "w", encoding="utf-8") as f:
                # moments and candidates share objects: store candidates once, moments by index
                idx = {id(c): i for i, c in enumerate(self.candidates)}
                json.dump({"files": self.files(), "candidates": self.candidates,
                           "shown": [idx[id(m)] for m in self.moments if id(m) in idx],
                           "own": [m for m in self.moments if id(m) not in idx]}, f, indent=1)
        except OSError:
            pass

    def offer_saved_session(self):
        p = self.session_path()
        if not (p and os.path.exists(p)):
            return
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return
        if "candidates" in data:                 # current format
            cands = data["candidates"]
            moments = [cands[i] for i in data.get("shown", []) if i < len(cands)]
            moments += data.get("own", [])
        else:                                    # older saves: just the list
            cands, moments = [], data.get("moments", [])
        if moments and messagebox.askyesno(
                "Saved highlights found",
                f"You already picked {len(moments)} moments for this match.\n"
                "Load them?"):
            self.candidates = cands
            self.moments = moments
            self.refresh()
            self.show_count()
            self.status.set("Loaded your saved moments.")

    # ------------------------------------------------------------------ fewer / more
    def schedule_filter(self):
        if getattr(self, "filter_job", None):
            self.root.after_cancel(self.filter_job)
        self.filter_job = self.root.after(120, self.apply_filter)

    def apply_filter(self):
        """Rebuild the list from everything heard, keeping your ticks, labels, nudges and
        moments you added; ones you removed stay removed."""
        self.filter_job = None
        if not self.candidates:
            self.show_count()
            return
        n = 0 if self.max_n.get() == "No limit" else int(self.max_n.get())
        pool = [c for c in self.candidates if not c.get("removed")]
        picked = pick_moments(pool, self.sens.get(), n)
        # moments you've labelled stay, whatever the slider or limit says
        chosen = {id(m) for m in picked}
        picked += [m for m in pool if m.get("label", "").strip() and id(m) not in chosen]
        own = [m for m in self.moments if m.get("manual") or m.get("found") == "Added by you"]
        keep_sel = {id(m) for m in self.selected()}
        self.moments = picked + own
        self.refresh(keep_sel)
        self.show_count()
        self.save_session()

    def show_count(self):
        if self.candidates:
            pool = sum(1 for c in self.candidates if not c.get("removed"))
            self.count_var.set(f"{len(self.moments)} of {pool} shown")
        else:
            self.count_var.set("")

    # ------------------------------------------------------------------ moment list
    def refresh(self, keep_sel=None):
        self.moments.sort(key=lambda m: m["time"])
        self.tree.delete(*self.tree.get_children())
        for i, m in enumerate(self.moments):
            self.tree.insert("", "end", iid=str(i), values=(
                "\u2611" if m["keep"] else "\u2610", fmt(m["time"]), m["found"], m["label"]))
        if keep_sel:
            ids = [str(i) for i, m in enumerate(self.moments) if id(m) in keep_sel]
            self.tree.selection_set(ids)
        n = sum(m["keep"] for m in self.moments)
        if self.moments:
            self.status.set(f"{len(self.moments)} moments, {n} ticked.")

    def selected(self):
        return [self.moments[int(i)] for i in self.tree.selection()
                if i.isdigit() and int(i) < len(self.moments)]

    def on_click(self, e):
        if self.tree.identify_region(e.x, e.y) == "cell" and self.tree.identify_column(e.x) == "#1":
            row = self.tree.identify_row(e.y)
            if row:
                m = self.moments[int(row)]
                m["keep"] = not m["keep"]
                self.refresh({id(m)})
                self.save_session()
                return "break"

    def on_double(self, e):
        if self.tree.identify_column(e.x) != "#1" and self.tree.identify_row(e.y):
            self.label_selected()

    def toggle_selected(self):
        sel = self.selected()
        for m in sel:
            m["keep"] = not m["keep"]
        self.refresh({id(m) for m in sel})
        self.save_session()

    def tick_all(self, value):
        for m in self.moments:
            m["keep"] = value
        self.refresh()
        self.save_session()

    def label_selected(self):
        sel = self.selected()
        if not sel:
            return
        text = simpledialog.askstring("Label", "Label for this moment (e.g. Goal - Sam):",
                                      initialvalue=sel[0]["label"], parent=self.root)
        if text is None:
            return
        for m in sel:
            m["label"] = text.strip()
            m["keep"] = True
        self.refresh({id(m) for m in sel})
        self.save_session()

    def nudge(self, d):
        sel = self.selected()
        for m in sel:
            m["time"] = max(0.0, m["time"] + d)
        self.refresh({id(m) for m in sel})
        self.save_session()

    def add_moment(self):
        t = simpledialog.askstring("Add moment", "Time in the match (e.g. 12:34 or 1:02:10):",
                                   parent=self.root)
        if not t:
            return
        try:
            secs = parse_time(t)
        except ValueError:
            messagebox.showerror("Add moment", f"'{t}' isn't a time. Use minutes:seconds, e.g. 12:34")
            return
        label = simpledialog.askstring("Add moment", "Label (optional):", parent=self.root) or ""
        m = {"time": secs, "found": "Added by you", "score": 99, "label": label.strip(),
             "keep": True, "manual": True}
        self.moments.append(m)
        self.refresh({id(m)})
        self.save_session()

    def remove_moment(self):
        sel = {id(m) for m in self.selected()}
        for m in self.selected():
            m["removed"] = True                  # so moving the slider doesn't bring it back
        self.moments = [m for m in self.moments if id(m) not in sel]
        self.refresh()
        self.save_session()

    def on_select(self, _event=None):
        # wait a moment so arrow-keying through the list doesn't start a dozen players
        if self.select_job:
            self.root.after_cancel(self.select_job)
        self.select_job = self.root.after(150, self.load_preview)

    def load_preview(self):
        self.select_job = None
        sel = self.selected()
        if len(sel) != 1:
            return
        m = sel[0]
        try:
            before, after = int(self.before.get()), int(self.after.get())
        except (tk.TclError, ValueError):
            before, after = 10, 6
        key = (id(m), m["time"], before, after, tuple(self.files()))
        if key == self.loaded_key:
            return                     # same clip (e.g. just ticked it) - keep playing
        try:
            match = self.get_match()
        except EngineError as e:
            self.player.message(str(e).splitlines()[0])
            return
        start = max(0.0, m["time"] - before)
        src, local, file_end = match.locate(start)
        end = min(m["time"] + after, file_end, match.total)
        if end - start < 0.5:
            self.player.message("This moment is past the end of the recording.")
            return
        self.loaded_key = key
        self.player.load({"src": src, "start": local, "dur": end - start,
                          "mark": m["time"] - start})

    def preview(self):
        """Full size: pauses the small player, cuts the clip exactly (with the reel's wind
        setting) and opens it in your normal video player, which has its own seek bar."""
        sel = self.selected()
        if not sel:
            messagebox.showinfo("Preview", "Select a moment in the list first.")
            return
        try:
            match = self.get_match()
        except EngineError as e:
            messagebox.showerror("Preview", str(e))
            return
        self.player.stop()
        m = sel[0]
        try:
            before, after = int(self.before.get()), int(self.after.get())
        except (tk.TclError, ValueError):
            before, after = 10, 6
        start = max(0.0, m["time"] - before)
        src, local, file_end = match.locate(start)
        dur = min(m["time"] + after, file_end, match.total) - start
        if dur < 0.5:
            messagebox.showinfo("Preview", "This moment is past the end of the recording.")
            return
        af = REEL_WIND_FILTERS.get(self.reel_wind.get())
        gpu = self.gpu.get()
        self.status.set(f"Opening {fmt(m['time'])} full size ...")

        def work():
            tmpdir = os.path.join(tempfile.gettempdir(), "highlight_studio_preview")
            os.makedirs(tmpdir, exist_ok=True)
            for old in os.listdir(tmpdir):          # tidy up earlier previews
                try:
                    os.remove(os.path.join(tmpdir, old))
                except OSError:
                    pass                             # still open in a player - fine
            out = os.path.join(tmpdir, f"moment_{fmt(m['time']).replace(':', '-')}_"
                                       f"{int(time.time())}.mp4")
            venc = (["-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23"]
                    if gpu and gpu_encoder_works() else
                    ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"])
            try:
                run([need_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
                     "-ss", f"{local:.3f}", "-i", src, "-t", f"{dur:.3f}",
                     *venc, "-pix_fmt", "yuv420p", *(["-af", af] if af else []),
                     "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart", out])
            except (EngineError, OSError) as e:
                self.q.put(("status", f"Couldn't open full size: {str(e).splitlines()[0]}"))
                return
            self.q.put(("open_file", out))
            self.q.put(("status", f"Opened {fmt(m['time'])} in your video player."))
        threading.Thread(target=work, daemon=True).start()

    def edit_keywords(self):
        """Opens YOUR keyword file - the built-in list stays untouched."""
        if not os.path.exists(MY_KEYWORDS_FILE):
            with open(MY_KEYWORDS_FILE, "w", encoding="utf-8") as f:
                f.write(MY_KEYWORDS_HEADER)
        n_default = len(read_keyword_lines(DEFAULT_KEYWORDS_FILE))
        n_mine = len(read_keyword_lines(MY_KEYWORDS_FILE))
        self.log(f"Keywords: {n_default} built-in + {n_mine} of yours. Editing my_keywords.txt "
                 "- save it, then click Find highlights.")
        if os.name == "nt":
            os.startfile(MY_KEYWORDS_FILE)
        elif sys.platform == "darwin":
            subprocess.Popen(["open", MY_KEYWORDS_FILE])
        else:
            subprocess.Popen(["xdg-open", MY_KEYWORDS_FILE])

    # ------------------------------------------------------------------ work
    def get_match(self):
        files = self.files()
        if not files:
            raise EngineError("Add your match recording(s) first.")
        if self.match is None or self.match.files != files:
            self.match = Match(files)
        return self.match

    def set_busy(self, busy):
        self.busy = busy
        state = "disabled" if busy else "normal"
        self.find_btn.configure(state=state)
        self.build_btn.configure(state=state)
        self.root.configure(cursor="watch" if busy else "")

    def start(self, target, *args):
        self.set_busy(True)
        self.prog.configure(value=0)
        threading.Thread(target=self.worker, args=(target, args), daemon=True).start()

    def worker(self, target, args):
        try:
            target(*args)
        except SpeechMissing as e:
            self.q.put(("need_speech", str(e)))
        except EngineError as e:
            self.q.put(("error", str(e)))
        except Exception as e:  # unexpected - show it rather than vanish
            self.q.put(("error", f"{type(e).__name__}: {e}"))
        finally:
            self.q.put(("idle",))

    def status_cb(self, text):
        self.q.put(("status", text))

    def progress_cb(self, value, maximum):
        self.q.put(("progress", value, maximum))

    def find(self):
        if self.busy:
            return
        if not (self.use_crowd.get() or self.use_keywords.get()):
            messagebox.showinfo("Find highlights", "Tick at least one way of finding moments.")
            return
        if self.moments and not messagebox.askyesno(
                "Find highlights", "This replaces the current list of moments. Carry on?"):
            return
        self.save_settings()
        self.start(self.find_work, self.use_crowd.get(), self.use_keywords.get(),
                   self.sens.get(), SPEECH_MODELS[self.model.get()], self.gpu.get(),
                   self.wind.get())

    def find_work(self, use_crowd, use_keywords, sens, model, gpu, wind=True):
        t0 = time.time()
        self.status_cb("Reading the recording(s) ...")
        match = self.get_match()
        tmp = tempfile.mkdtemp(prefix="highlight_studio_")
        try:
            wav = os.path.join(tmp, "audio.wav")
            self.status_cb(f"Extracting the sound ({fmt(match.total)} of match) ...")
            extract_audio(match, wav)
            events = []
            if use_crowd:
                self.status_cb("Listening for cheers and groans ...")
                c = crowd_events(loudness_levels(wav, wind), FLOOR, wind,
                                 lambda g: self.q.put(("log", f"Wind filter: ignored {g} "
                                                              "wind gust(s).")))
                self.q.put(("log", f"Crowd: {len(c)} rises found."))
                events += c
            if use_keywords:
                phrases = load_keywords()
                if not phrases:
                    self.q.put(("log", "No keywords found - skipping speech."))
                else:
                    speech_wav = wav
                    if wind:
                        # strip the rumble so speech recognition doesn't hear words in wind
                        speech_wav = os.path.join(tmp, "speech.wav")
                        run([need_tool("ffmpeg"), "-y", "-hide_banner", "-loglevel", "error",
                             "-i", wav, "-af", "highpass=f=150,highpass=f=150",
                             "-c:a", "pcm_s16le", speech_wav])
                    k = keyword_events(speech_wav, phrases, model, gpu, match.total,
                                       self.progress_cb, self.status_cb)
                    self.q.put(("log", f"Keywords: {len(k)} heard."))
                    events += k
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        candidates = rank_moments(group_events(events))
        self.q.put(("candidates", candidates))
        self.q.put(("status", f"Listened to the match in {fmt(time.time() - t0)}. Move the "
                              "Fewer/More slider or set a limit to change the list instantly."))

    def build(self):
        if self.busy:
            return
        chosen = [m for m in self.moments if m["keep"]]
        if not chosen:
            messagebox.showinfo("Build", "Tick at least one moment first.")
            return
        files = self.files()
        if not files:
            messagebox.showinfo("Build", "Add your match recording(s) first.")
            return
        stem = os.path.splitext(os.path.basename(files[0]))[0]
        ext = self.settings.get("reel_format", ".mp4")
        types = [("MP4 video", "*.mp4"), ("WebM video", "*.webm")]
        if ext == ".webm":
            types.reverse()
        chosen_type = tk.StringVar(value=types[0][0])
        out = filedialog.asksaveasfilename(title="Save highlights reel as",
                                           initialdir=os.path.dirname(files[0]),
                                           initialfile=f"{stem}_highlights{ext}",
                                           filetypes=types, typevariable=chosen_type)
        if not out:
            return
        if not out.lower().endswith((".mp4", ".webm")):
            out += ".webm" if "WebM" in chosen_type.get() else ".mp4"
        self.settings["reel_format"] = os.path.splitext(out)[1].lower()
        if out.lower().endswith(".webm"):
            self.log("WebM reels are encoded on the CPU (NVIDIA cards can't encode WebM).")
        self.save_settings()
        self.save_session()
        self.start(self.build_work, [dict(m) for m in chosen], self.before.get(),
                   self.after.get(), out, self.gpu.get(), self.labels.get(),
                   REEL_WIND_FILTERS.get(self.reel_wind.get()))

    def build_work(self, chosen, before, after, out, gpu, labels, wind_audio=None):
        match = self.get_match()
        n, d = build_reel(match, chosen, before, after, out, gpu, labels,
                          self.progress_cb, self.status_cb, wind_audio)
        self.q.put(("built", out, n, d))

    # ------------------------------------------------------------------ messages
    def log(self, text):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", time.strftime("%H:%M:%S  ") + text + "\n")
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def poll(self):
        try:
            while True:
                msg = self.q.get_nowait()
                try:
                    self.handle(msg)
                except Exception as e:   # never let one message stop the window updating
                    self.log(f"ERROR handling {msg[0]}: {type(e).__name__}: {e}")
                    if msg[0] in ("candidates", "built", "idle"):
                        self.set_busy(False)
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def handle(self, msg):
        kind = msg[0]
        if kind == "status":
            self.status.set(msg[1])
            self.log(msg[1])
        elif kind == "log":
            self.log(msg[1])
        elif kind == "progress":
            self.prog.configure(maximum=max(msg[2], 1), value=msg[1])
        elif kind == "open_file":
            open_in_default_app(msg[1])
        elif kind == "update_info":
            self.on_update_info(msg[1], msg[2])
        elif kind == "update_token":
            self.on_update_token(*msg[1:])
        elif kind == "update_done":
            self.on_update_done(msg[1])
        elif kind == "update_fail":
            self.checking = False
            self.update_btn.configure(text="Check for updates", state="normal")
            if not msg[2]:
                messagebox.showerror("Update", f"Couldn't update: {msg[1]}")
        elif kind == "candidates":
            self.prog.configure(value=self.prog["maximum"])
            self.tree.selection_set(())       # the old rows are about to go
            self.loaded_key = None
            self.candidates = msg[1]
            # a new search replaces the list, but moments you added by hand stay
            self.moments = [m for m in self.moments if m.get("manual")
                            or m.get("found") == "Added by you"]
            self.apply_filter()
        elif kind == "built":
            _, out, n, d = msg
            self.status.set(f"Done: {n} clips, {fmt(d)} long.")
            self.log(f"Saved {out}")
            if messagebox.askyesno("Reel ready",
                                   f"Your highlights reel is ready ({n} clips, {fmt(d)}).\n\n"
                                   f"{out}\n\nOpen the folder?"):
                self.open_folder(out)
        elif kind == "need_speech":
            self.offer_speech_install(msg[1])
        elif kind == "installed":
            self.status.set("Speech recognition installed - click Find highlights again.")
            messagebox.showinfo("Highlight Studio",
                                "Speech recognition is installed.\n"
                                "Click 'Find highlights' again.")
        elif kind == "error":
            self.status.set("Something went wrong - see the message.")
            self.log("ERROR: " + msg[1])
            messagebox.showerror("Highlight Studio", msg[1])
        elif kind == "idle":
            self.set_busy(False)

    def offer_speech_install(self, reason):
        py = console_python()
        self.log(f"Speech recognition not available: {reason}")
        self.log(f"App is running on: {py}")
        self.status.set("Speech recognition isn't installed for this Python.")
        if messagebox.askyesno(
                "Install speech recognition?",
                "Spoken-keyword detection needs the speech recognition add-on, and it isn't "
                "installed for the Python this app runs on.\n\n"
                f"Python: {py}\nReason: {reason}\n\n"
                "Install it now? It's about 1 GB and takes a few minutes. "
                "You can watch progress in the box at the bottom.\n\n"
                "(Choose No to skip it and untick 'Spoken keywords' instead.)"):
            self.start(self.install_speech_work, py)

    def install_speech_work(self, py):
        self.status_cb("Installing speech recognition - this takes a few minutes ...")
        proc = subprocess.Popen([py, "-m", "pip", "install", "--upgrade", *SPEECH_PACKAGES],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        tail = []
        for line in proc.stdout:
            line = line.rstrip()
            if line:
                tail = (tail + [line])[-15:]
                if line.startswith(("Collecting", "Downloading", "Installing", "Successfully",
                                    "ERROR", "error")):
                    self.q.put(("log", line[:160]))
        if proc.wait() != 0:
            raise EngineError("Installing speech recognition failed:\n\n" + "\n".join(tail[-6:]))
        import importlib
        importlib.invalidate_caches()
        try:
            import faster_whisper  # noqa: F401
        except Exception as e:
            raise EngineError("Installed, but it still won't load:\n"
                              f"{type(e).__name__}: {e}\n\nTry restarting Highlight Studio.")
        self.q.put(("installed",))

    def open_folder(self, path):
        if os.name == "nt":
            subprocess.Popen(["explorer", "/select,", os.path.normpath(path)])
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)])

    def save_settings(self):
        s = self.settings
        try:
            s.update(before=int(self.before.get()), after=int(self.after.get()))
        except (tk.TclError, ValueError):
            pass
        s.update(strictness=round(self.sens.get()), use_crowd=self.use_crowd.get(),
                 use_keywords=self.use_keywords.get(), model=self.model.get(),
                 gpu=self.gpu.get(), labels=self.labels.get(), wind_filter=self.wind.get(),
                 reel_wind=self.reel_wind.get(), max_moments=self.max_n.get())
        try:
            with open(SETTINGS_FILE, "w", encoding="utf-8") as f:
                json.dump(s, f, indent=1)
        except OSError:
            pass

    # ------------------------------------------------------------------ updates
    def check_updates(self, quiet=True, new_token=False):
        """Ask GitHub for a newer version (in the background). quiet = on start-up: only
        speak up when there is one."""
        if getattr(self, "checking", False):
            return
        self.checking = True
        if not quiet:
            self.update_btn.configure(text="Checking...", state="disabled")
        token = read_text(TOKEN_FILE)

        def work():
            try:
                self.q.put(("update_info", check_for_update(token), quiet))
            except NeedToken as e:
                self.q.put(("update_token", str(e), quiet, new_token))
            except UpdateError as e:
                self.q.put(("update_fail", str(e), quiet))
        threading.Thread(target=work, daemon=True).start()

    def on_update_info(self, info, quiet):
        self.checking = False
        self.update_btn.configure(state="normal")
        self.settings["last_update_check"] = time.time()
        if info["installed"] == info["latest"]:
            self.update_btn.configure(text="Check for updates")
            if not quiet:
                messagebox.showinfo("Updates", "You have the latest version.")
            return
        self.update_btn.configure(text="\u2b07 Update available")
        self.log("Update available: " + "; ".join(info["new"][:3]))
        if quiet:
            return                              # the button says so; don't interrupt
        news = "\n".join(f"\u2022 {n}" for n in info["new"][:8])
        intro = ("A newer version is available:" if info["installed"] else
                 "Install the latest version from GitHub? (This copy's version isn't "
                 "recorded yet, so it may already be up to date.)")
        if not messagebox.askyesno("Update Highlight Studio", f"{intro}\n\n{news}\n\n"
                                   "Your keywords, settings and saved highlights are kept. "
                                   "Install it and restart?"):
            return
        if self.busy:
            messagebox.showinfo("Update", "Wait for the current job to finish, then try again.")
            return
        self.update_btn.configure(text="Updating...", state="disabled")
        token = read_text(TOKEN_FILE)

        def work():
            try:
                install_update(info["latest"], token)
                self.q.put(("update_done", info["setup_changed"]))
            except (UpdateError, OSError, ValueError) as e:
                self.q.put(("update_fail", str(e), False))
        threading.Thread(target=work, daemon=True).start()

    def on_update_token(self, why, quiet, new_token=False):
        self.checking = False
        self.update_btn.configure(text="Check for updates", state="normal")
        if quiet:
            return
        if new_token:                             # the token just pasted didn't work
            messagebox.showerror(
                "Updates", "GitHub didn't accept that token. Check it gives the "
                "HighlightStudio repository 'Contents: Read-only' access and hasn't expired, "
                "then click Check for updates to paste a new one.")
            return
        had = bool(read_text(TOKEN_FILE))
        if not messagebox.askyesno(
                "Updates - GitHub access",
                ("Your saved GitHub token didn't work (it may have expired).\n\n" if had else
                 "The Highlight Studio repository on GitHub is private, so the app needs "
                 "permission to download it.\n\n") +
                "Create a read-only token on GitHub:\n"
                "  1. Repository access: Only select repositories > HighlightStudio\n"
                "  2. Permissions: Contents > Read-only\n"
                "  3. Generate, and copy the token\n\n"
                "Open that GitHub page now? (If you make the repository public instead, "
                "no token is needed.)"):
            return
        import webbrowser
        webbrowser.open("https://github.com/settings/personal-access-tokens/new")
        tok = simpledialog.askstring("GitHub token", "Paste the token here. It's saved only on "
                                     "this PC (github_token.txt in the app folder).",
                                     parent=self.root, show="*")
        if tok and tok.strip():
            with open(TOKEN_FILE, "w", encoding="utf-8") as f:
                f.write(tok.strip())
            self.check_updates(quiet=False, new_token=True)

    def on_update_done(self, setup_changed):
        self.version_var.set(f"Version {read_text(VERSION_FILE)[:7]}")
        msg = "Updated. Highlight Studio will now restart."
        if setup_changed:
            msg += ("\n\nThis update changed Setup.bat - run Setup.bat once after the restart "
                    "to install anything new.")
        messagebox.showinfo("Update", msg)
        self.save_settings()
        self.save_session()
        self.player.stop()
        exe = sys.executable
        if os.name == "nt" and os.path.basename(exe).lower() == "python.exe":
            w = os.path.join(os.path.dirname(exe), "pythonw.exe")
            exe = w if os.path.exists(w) else exe
        subprocess.Popen([exe, os.path.join(APP_DIR, "highlight_studio.py")], cwd=APP_DIR,
                         creationflags=NO_WINDOW)
        self.root.destroy()

    def on_close(self):
        if self.busy and not messagebox.askyesno("Quit", "Still working - quit anyway?"):
            return
        self.player.stop()
        self.save_settings()
        self.root.destroy()


def main():
    root = tk.Tk()
    if os.name == "nt":
        try:
            from ctypes import windll
            windll.shcore.SetProcessDpiAwareness(1)   # crisp text on high-DPI screens
        except Exception:
            pass
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
