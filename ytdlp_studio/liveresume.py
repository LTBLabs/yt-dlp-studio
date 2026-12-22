"""Continue a live recording after the connection drops, and join the pieces afterwards.

ffmpeg gives up on a live stream within about a second of losing the connection and reports success,
so yt-dlp can't tell an outage from the end of the stream. After every live recording the app therefore
asks the site whether the stream is still going (check), carries on from the first missing segment as a
new part, and joins the parts into one file when the stream is really over (join).

Nothing here touches the window; app.py calls the slow functions from background threads.
"""
import json
import os
import re
import shutil
import subprocess
import time
import urllib.request

from . import osutil

MARK = "@@LIVE@@"
OFFLINE = re.compile(r"timed out|time-?out|connection|resolve|name or service|getaddrinfo|network|unreachable|"
                     r"TransportError|IncompleteRead|EOF occurred|HTTP Error (429|5\d\d)", re.I)


class Part:
    """One uninterrupted stretch of a recording."""

    def __init__(self, path="", start_seq=None, captured=None, wall=None, behind=None, failed_seq=None, size=0):
        self.path = path
        self.dest = ""                # what yt-dlp was writing to, before any conversion
        self.start_seq = start_seq    # number of its first segment, or None if unknown
        self.captured = captured      # seconds recorded
        self.wall = wall              # when recording started (time.time())
        self.behind = behind          # how far behind the live edge it started, in seconds
        self.failed_seq = failed_seq  # the segment that couldn't be fetched, if that's what ended it
        self.size = size
        self.keep = None              # seconds to use; anything later comes after a gap and is in the next part
        self.discard = False

    def state(self):
        return {k: getattr(self, k) for k in ("start_seq", "captured", "wall", "behind", "failed_seq")}


class Playlist:
    def __init__(self, text):
        seq = re.search(r"#EXT-X-MEDIA-SEQUENCE:\s*(\d+)", text)
        target = re.search(r"#EXT-X-TARGETDURATION:\s*([\d.]+)", text)
        self.durations = [float(d) for d in re.findall(r"#EXTINF:\s*([\d.]+)", text)]
        self.seq = int(seq.group(1)) if seq else 0
        self.target = float(target.group(1)) if target else 6.0
        self.ended = "#EXT-X-ENDLIST" in text
        # old segments drop off the front of a sliding playlist, so positions in it keep changing
        self.sliding = self.seq > 0 and not re.search(r"#EXT-X-PLAYLIST-TYPE:\s*(EVENT|VOD)", text)

    def next_index(self, part, now=None):
        """Index of the first segment after `part`. Unsure cases repeat a few seconds instead of losing them."""
        n = len(self.durations)
        if part.failed_seq is not None and part.failed_seq >= self.seq:
            return min(part.failed_seq - self.seq, n)
        captured = part.captured or 0
        if part.start_seq is not None and part.start_seq >= self.seq:
            i, at = part.start_seq - self.seq, 0.0
            while i < n and at + self.durations[i] <= captured + 0.1:
                at += self.durations[i]
                i += 1
            return min(i, n)
        if part.wall is None:
            return 0
        behind = part.behind
        if behind is None:  # ffmpeg starts three segments back, or at the oldest one when rewinding
            behind = sum(self.durations) if part.start_seq is not None else 3 * self.target
        missed = (now or time.time()) - part.wall - captured + behind + 2 * self.target
        i = n
        while i > 0 and missed > 0:
            i -= 1
            missed -= self.durations[i]
        return i


# --------------------------------------------------------------- yt-dlp args ---
def _drop(args, *names):
    """Remove options that take a value."""
    out, skip = [], False
    for a in args:
        if skip:
            skip = False
        elif a in names:
            skip = True
        else:
            out.append(a)
    return out


def _split(args):
    cut = len(args) - 1 - args[::-1].index("--")
    base = [a for a in args[:cut] if a != "--live-from-start"]
    return _drop(base, "--wait-for-video", "--download-archive"), args[cut:]


def part_args(args, quiet, number, index=None, seek=None):
    """The original yt-dlp command changed to record from a segment (or a time, for a stream that has ended)."""
    opts, tail = _split(args)
    where = f" -ss {seek:.3f}" if seek is not None else "" if index is None else f" -live_start_index {index}"
    opts = [quiet + where if a.startswith("ffmpeg_i:") else a for a in opts]
    i = opts.index("-o") + 1
    opts[i] = re.sub(r"\.%\(ext\)s$", f" (part {number}).%(ext)s", opts[i])
    if seek is not None:
        opts += ["--downloader", "m3u8:ffmpeg"]
    return opts + tail


# ------------------------------------------------------------- is it still on? ---
def check(args, part):
    """Ask the site about the stream. Returns a dict whose "kind" is one of:

    offline  no connection; try again later        error    the site answered with something else
    live     continue at "index"                   waiting  still live, but nothing new yet
    ended    complete                              tail     ended, but the part from "seek" on is missing
    """
    if part.captured is None:
        part.captured = duration(part.path) or 0
    opts, tail = _split(args)
    cmd = opts + ["--simulate", "--print", MARK + "%(is_live)s|%(url,requested_formats.0.url)s|"
                  "%(http_headers,requested_formats.0.http_headers)j"] + tail
    try:
        r = osutil.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8",
                       errors="replace", timeout=90)
    except subprocess.TimeoutExpired:
        return {"kind": "offline", "why": "the site didn't answer in time"}
    except OSError as e:
        return {"kind": "error", "why": str(e)}
    line = next((x for x in r.stdout.splitlines() if x.startswith(MARK)), None)
    if line is None:
        why = next((x for x in reversed(r.stdout.splitlines()) if x.startswith("ERROR")), "no answer from the site")
        return {"kind": "offline" if OFFLINE.search(why) else "error", "why": why}
    live, url, headers = line[len(MARK):].split("|", 2)
    proxy = opts[opts.index("--proxy") + 1] if "--proxy" in opts else ""
    try:
        text = fetch_playlist(url, headers, proxy)
    except (OSError, ValueError) as e:
        return {"kind": "offline" if live == "True" else "error", "why": f"Couldn't read the stream: {e}"}
    if text is None:  # not HLS, so there's no way to go back for what was missed
        return {"kind": "live", "index": None, "start_seq": None, "behind": None, "gap": True} if live == "True" \
            else {"kind": "ended"}
    return decide(Playlist(text), part, live == "True")


def decide(pl, part, live, now=None):
    i, n = pl.next_index(part, now), len(pl.durations)
    left = sum(pl.durations[i:])
    exact = part.failed_seq is not None or (part.start_seq is not None and part.start_seq >= pl.seq)
    enough = 1.5 * pl.target if exact else 10 + 2 * pl.target  # a finished stream missing less is complete
    if part.failed_seq is not None and part.start_seq is not None and part.start_seq >= pl.seq:
        part.keep = sum(pl.durations[part.start_seq - pl.seq:part.failed_seq - pl.seq])
    if pl.ended:
        return {"kind": "tail", "seek": sum(pl.durations[:i]), "start_seq": pl.seq + i, "behind": left} \
            if left > enough else {"kind": "ended"}
    if i >= n:
        return {"kind": "waiting"} if live else {"kind": "ended"}
    if not live and left <= enough:
        return {"kind": "ended"}
    if pl.sliding:  # it moves on while yt-dlp starts up, so begin a little earlier
        j = max(0, i - int(5 / max(pl.target, 1)) - 1)
        return {"kind": "live", "index": j, "start_seq": None, "behind": sum(pl.durations[j:]), "gap": i == 0}
    return {"kind": "live", "index": i, "start_seq": pl.seq + i, "behind": left, "gap": False}


def fetch_playlist(url, headers="", proxy=""):
    """The playlist's text, or None if this isn't a plain HLS media playlist."""
    if not re.match(r"https?://", url):
        return None
    try:
        headers = json.loads(headers) or {}
    except ValueError:
        headers = {}
    headers = {k: v for k, v in headers.items() if k.lower() != "accept-encoding"}
    handlers = [urllib.request.ProxyHandler({"http": proxy, "https": proxy})] if proxy.startswith("http") else []
    with urllib.request.build_opener(*handlers).open(urllib.request.Request(url, headers=headers), timeout=20) as r:
        if not r.read(7) == b"#EXTM3U":  # could be an endless video stream, so don't read on
            return None
        text = r.read().decode("utf-8", "replace")
    return None if "#EXT-X-STREAM-INF" in text else text


# ------------------------------------------------------------------- joining ---
def duration(path):
    try:
        out = osutil.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path],
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, timeout=120).stdout
        return float(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def join(paths, keeps=None, on_proc=lambda proc: None):
    """Join parts into the first one's name without re-encoding. Returns (files, error).

    The parts are only replaced once the joined file is complete and as long as all of them together.
    """
    if len(paths) == 1:
        return paths, ""
    keeps = keeps or [None] * len(paths)
    folder = os.path.dirname(paths[0])
    exts = [os.path.splitext(p)[1].lower() for p in paths]
    ext = next((e for e in exts if e != ".ts"), ".mkv")
    if any(e not in (ext, ".ts") for e in exts):
        return paths, "the parts are in different formats"
    target = os.path.splitext(paths[0])[0] + ext
    work = os.path.splitext(paths[0])[0] + ".joining"
    temp, listing, converted = work + ext, work + ".txt", []

    def ffmpeg(*args):
        proc = osutil.popen_job(["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *args],
                                stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True, errors="replace")
        on_proc(proc)
        err = proc.communicate()[1].strip()
        if proc.returncode:
            raise ValueError(err.splitlines()[-1] if err else f"ffmpeg stopped with code {proc.returncode}")

    try:
        need = sum(os.path.getsize(p) for p in paths) * (2 if ".ts" in exts else 1)
        if shutil.disk_usage(folder).free < need * 1.02:
            return paths, "there isn't enough free space"
        lengths = [duration(p) for p in paths]
        if None in lengths:
            return paths, "a part couldn't be read"
        sources = []
        for i, p in enumerate(paths):  # raw stream parts store video differently, so convert those first
            if exts[i] == ".ts":
                converted.append(f"{work}{i}{ext}")
                ffmpeg("-i", p, "-map", "0:v?", "-map", "0:a?", "-c", "copy", converted[-1])
                p = converted[-1]
            sources.append(p)
        with open(listing, "w", encoding="utf-8") as f:
            for p, keep in zip(sources, keeps, strict=True):
                f.write("file '" + os.path.abspath(p).replace("\\", "/").replace("'", "'\\''") + "'\n")
                if keep:
                    f.write(f"outpoint {keep:.3f}\n")
        ffmpeg("-f", "concat", "-safe", "0", "-i", listing, "-i", sources[0], "-map", "0:v?", "-map", "0:a?",
               "-map_metadata", "1", "-c", "copy", temp)
        got = duration(temp) or 0
        if got < sum(min(n, k or n) for n, k in zip(lengths, keeps, strict=True)) - 2 * len(paths):
            return paths, "the joined file came out too short"
        os.replace(temp, target)
        for p in paths:
            if p != target:
                os.remove(p)
        return [target], ""
    except (OSError, ValueError) as e:
        return [p for p in paths if os.path.exists(p)], str(e)
    finally:
        for p in [temp, listing, *converted]:
            try:
                os.remove(p)
            except OSError:
                pass
