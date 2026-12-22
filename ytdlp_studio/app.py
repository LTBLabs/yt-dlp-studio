"""yt-dlp Studio: a friendly desktop front end for yt-dlp.

Paste a link, preview what it is, choose how you want it, and queue it up.
yt-dlp runs as a separate process for every queued link, so the GUI stays
responsive. Platform differences live in osutil.py, helper downloads in deps.py.
"""

import base64
import io
import itertools
import json
import os
import queue
import re
import shlex
import shutil
import subprocess
import threading
import time
import tkinter as tk
import tkinter.font as tkfont
import urllib.request
import webbrowser
from collections import deque
from datetime import date, datetime
from pathlib import Path
from tkinter import messagebox, ttk

try:
    from PIL import Image, ImageDraw
except Exception:  # Pillow is optional; ffmpeg is used for thumbnails instead
    Image = ImageDraw = None

from . import APP_NAME as APP
from . import __version__, deps, liveresume, osutil
from .deps import find_js_runtime
from .osutil import open_path, reveal_path

CONF_DIR = osutil.config_dir()
SETTINGS_FILE = CONF_DIR / "settings.json"
HISTORY_FILE = CONF_DIR / "history.json"
ARCHIVE_FILE = CONF_DIR / "archive.txt"

# ---------------------------------------------------------------- palette ---
C = {
    "bg": "#101217", "surface": "#161920", "card": "#1c2028", "card2": "#252a35",
    "hover": "#2f3543", "border": "#2b313d", "text": "#e8eaf0", "muted": "#8d95a8",
    "dim": "#5f677a", "accent": "#7c6cff", "accent_h": "#958aff", "accent_d": "#2e2a5a",
    "green": "#3ddc97", "amber": "#f5b14c", "red": "#ff5d6c", "blue": "#4ea8ff",
}
F = {}  # fonts, filled in once Tk exists

# --------------------------------------------- yt-dlp machine-readable hooks ---
SEP = "\x1f"
P_DL, P_PP, P_T, P_F = "@@DL@@", "@@PP@@", "@@T@@", "@@F@@"
DL_TEMPLATE = "download:" + P_DL + SEP.join([
    "%(progress.downloaded_bytes)s", "%(progress.total_bytes)s", "%(progress.total_bytes_estimate)s",
    "%(progress.speed)s", "%(progress.eta)s", "%(progress.fragment_index)s", "%(progress.fragment_count)s",
    "%(info.vcodec)s", "%(info.acodec)s"])
PP_TEMPLATE = "postprocess:" + P_PP + "%(progress.postprocessor)s" + SEP + "%(progress.status)s"
TITLE_PRINT = "before_dl:" + P_T + SEP.join([
    "%(title)s", "%(playlist_title|)s", "%(playlist_index|)s", "%(n_entries|)s",
    "%(format_id|)s", "%(resolution|)s", "%(is_live|)s"])
FILE_PRINT = "after_move:" + P_F + "%(filepath)s"
# yt-dlp hands live streams to ffmpeg, which by default logs every playlist tag it skips each time
# it re-reads the playlist. On a long broadcast that is thousands of lines a second.
FFMPEG_QUIET = "ffmpeg_i:-loglevel warning -stats"
# yt-dlp's --live-from-start only works on the sites below and fails on all others. Elsewhere ffmpeg
# can start from the oldest part of the stream the site still offers (the whole broadcast on X).
FFMPEG_REWIND = FFMPEG_QUIET + " -live_start_index 0"
FROM_START_SITES = re.compile(r"https?://([\w-]+\.)*(youtube\.com|youtu\.be|twitch\.tv|tver\.jp|openrec\.tv|"
                              r"whowatch\.tv)/", re.I)
SKIPPED_SEGMENT = re.compile(r"Segment (\d+) of playlist \d+ failed too many times, skipping")
FROM_START_ERRORS = ("--live-from-start is passed, but", "Option live_start_index not found")
FFMPEG_STATS = re.compile(r"(?:frame=.*?)?L?size=\s*(\d+)\s*Ki?B\s+time=(\S+)\s+bitrate=\s*(\S+?)(?:kbits/s)?\s+"
                          r"speed=\s*([\d.]+)?", re.I)

PP_NAMES = {
    "Merger": "Merging video and audio", "ExtractAudio": "Converting audio",
    "EmbedThumbnail": "Embedding thumbnail", "Metadata": "Writing metadata",
    "EmbedSubtitle": "Embedding subtitles", "SubtitlesConvertor": "Converting subtitles",
    "SponsorBlock": "Fetching SponsorBlock segments", "ModifyChapters": "Cutting segments",
    "SplitChapters": "Splitting chapters", "VideoRemuxer": "Remuxing container",
    "VideoConvertor": "Re-encoding video", "ThumbnailsConvertor": "Converting thumbnail",
    "MoveFiles": "Moving files into place", "FixupM3u8": "Repairing stream",
    "FixupM4a": "Repairing container", "FixupStretched": "Fixing aspect ratio",
    "FixupDuplicateMoov": "Repairing container", "FixupTimestamp": "Fixing timestamps",
}

# ----------------------------------------------------------- quick settings ---
QUALITIES = ["Best available", "2160p (4K)", "1440p", "1080p", "720p", "480p", "360p", "Custom (Formats tab)"]
CONTAINERS = ["Auto", "MP4", "MKV", "WEBM"]
CODECS = ["Any", "H.264 (most compatible)", "VP9", "AV1"]
AFORMATS = ["MP3", "M4A", "Opus", "FLAC", "WAV", "Original (no conversion)"]
ABITRATES = ["Best (VBR)", "320K", "256K", "192K", "128K"]
NAME_STYLES = {
    "Title": "%(title)s.%(ext)s",
    "Title [ID]": "%(title)s [%(id)s].%(ext)s",
    "Channel - Title": "%(uploader|Unknown)s - %(title)s.%(ext)s",
    "Date - Title": "%(upload_date>%Y-%m-%d&{} - |)s%(title)s.%(ext)s",
    "Channel folder / Title": "%(uploader|Unknown)s/%(title)s.%(ext)s",
}
SB_CATS = [
    ("sponsor", "Sponsors", True), ("selfpromo", "Self-promotion", True),
    ("interaction", "Like/subscribe asks", True), ("intro", "Intros", False),
    ("outro", "Outros / end cards", False), ("preview", "Previews / recaps", False),
    ("music_offtopic", "Non-music parts", False), ("filler", "Filler / tangents", False),
]


def chk(key, label, flag, tip, default=False):
    return {"kind": "check", "key": key, "label": label, "flag": flag, "tip": tip, "default": default}


def cho(key, label, flag, tip, choices, default=None):
    return {"kind": "choice", "key": key, "label": label, "flag": flag, "tip": tip,
            "choices": choices, "default": default or choices[0][0]}


def ent(key, label, flag, tip, default="", width=14):
    return {"kind": "entry", "key": key, "label": label, "flag": flag, "tip": tip,
            "default": default, "width": width}


def spn(key, label, flag, tip, lo, hi, default):
    return {"kind": "spin", "key": key, "label": label, "flag": flag, "tip": tip,
            "lo": lo, "hi": hi, "default": default}


# (column, title, subtitle, items)
OPTION_GROUPS = [
    (0, "Live streams", "For streams that are on now or about to start. Stopping one keeps what was recorded.", [
        chk("live_start", "Record from the beginning", "--live-from-start",
            "Start from the beginning of the stream instead of the current moment. Some sites only keep the "
            "last part of a stream; then recording starts from the oldest part they still have."),
        cho("live_wait", "If it hasn't started", "--wait-for-video",
            "Keep checking a scheduled stream and start recording when it goes live. "
            "It uses one of the 'Downloads at once' places while it waits.",
            [("Don't wait", ""), ("Check every 30 s", "30"), ("Check every minute", "60"),
             ("Check every 5 min", "300")]),
        cho("live_limit", "Stop recording after", "",
            "Stop and save the recording after this long. The time counts from when recording starts.",
            [("The stream ends", ""), ("15 minutes", "900"), ("30 minutes", "1800"), ("1 hour", "3600"),
             ("2 hours", "7200"), ("3 hours", "10800"), ("4 hours", "14400"), ("6 hours", "21600"),
             ("8 hours", "28800"), ("12 hours", "43200")]),
    ]),
    (0, "Subtitles", "Captions saved next to the file or inside it.", [
        chk("subs", "Download subtitles", "--write-subs",
            "Save subtitles written by the uploader, in the languages chosen below."),
        chk("autosubs", "Include auto-generated captions", "--write-auto-subs",
            "Also save automatically generated captions (e.g. YouTube's speech recognition)."),
        chk("embed_subs", "Embed subtitles inside the video", "--embed-subs",
            "Put subtitle tracks inside the video file so players can toggle them. "
            "Works with MP4, MKV and WEBM. Ignored in audio mode."),
        chk("srt", "Convert subtitles to SRT", "--convert-subs srt",
            "SRT is the most widely supported subtitle format."),
        cho("sub_langs", "Languages", "--sub-langs",
            "Which subtitle languages to fetch. 'en.*' style patterns match regional variants too.",
            [("English", "en.*"), ("English (exact)", "en"), ("Spanish", "es.*"), ("French", "fr.*"),
             ("German", "de.*"), ("Portuguese", "pt.*"), ("Italian", "it.*"), ("Japanese", "ja.*"),
             ("Korean", "ko.*"), ("Chinese", "zh.*"), ("All available", "all")]),
    ]),
    (0, "Metadata & extras", "Extra information stored in or next to the file.", [
        chk("embed_meta", "Embed title, artist and date", "--embed-metadata",
            "Write title, uploader, date, description and more into the file's tags.", True),
        chk("embed_thumb", "Embed thumbnail as cover art", "--embed-thumbnail",
            "Use the video thumbnail as the file's cover image (shows in music players and file managers).", True),
        chk("embed_chapters", "Embed chapters", "--embed-chapters",
            "Keep the video's chapter markers so players can jump between them.", True),
        chk("write_thumb", "Save thumbnail image", "--write-thumbnail",
            "Save the thumbnail as a separate image next to the file."),
        chk("write_desc", "Save description (.description)", "--write-description",
            "Save the video description as a text file."),
        chk("write_info", "Save full info (.info.json)", "--write-info-json",
            "Save all metadata yt-dlp knows about the video as JSON."),
        chk("write_comments", "Save comments", "--write-comments",
            "Download the comments into the .info.json file. Can be slow on popular videos."),
    ]),
    (0, "Clip a section", "Download only part of a video. Times look like 1:30 or 0:01:30.", [
        chk("section", "Only download a time range", "--download-sections",
            "Download just the part between Start and End instead of the whole video."),
        ent("section_start", "Start", "", "Where the clip starts. Leave blank for the beginning.", "0:00", 10),
        ent("section_end", "End", "", "Where the clip ends. Leave blank for the end of the video.", "", 10),
        chk("keyframes", "Precise cuts (re-encodes edges)", "--force-keyframes-at-cuts",
            "Cut exactly at the times given. Slower, because the edges are re-encoded."),
    ]),
    (1, "Playlists & channels", "How links to playlists and channels are handled.", [
        chk("playlist", "Download the whole playlist", "--yes-playlist / --no-playlist",
            "When a link points to a video inside a playlist, download the entire playlist. "
            "Off: only the single video."),
        chk("pl_folder", "Put each playlist in its own folder", "-o %(playlist_title)s/…",
            "Create a sub-folder named after the playlist or channel.", True),
        chk("pl_number", "Number files in playlist order", "-o %(playlist_index)s - …",
            "Prefix files with their position in the playlist, e.g. '03 - Title'.", True),
        ent("pl_items", "Only these items", "-I",
            "Choose items by position, e.g. '1-5', '1,3,7' or '10:' (10 to end). Leave blank for all.", "", 12),
        chk("pl_reverse", "Download newest-last (reverse order)", "-I ::-1",
            "Reverse the playlist order. Ignored when 'Only these items' is filled in."),
        chk("archive", "Skip videos I've already downloaded", "--download-archive",
            "Remember every finished download in an archive file and skip it next time. "
            "Handy for keeping a channel up to date."),
    ]),
    (1, "SponsorBlock", "Community-sourced segment data (YouTube only).", [
        chk("sb_remove", "Cut these segments out of the file", "--sponsorblock-remove",
            "Remove the chosen segment types from the downloaded video."),
        chk("sb_mark", "Mark these segments as chapters", "--sponsorblock-mark",
            "Keep the video intact but add chapters where the segments are, so you can skip them."),
        {"kind": "sbcats"},
    ]),
    (1, "Files & naming", "What happens on disk.", [
        chk("restrict", "Safe filenames (ASCII, no spaces)", "--restrict-filenames",
            "Use only plain ASCII characters and replace spaces with underscores."),
        chk("overwrite", "Overwrite existing files", "--force-overwrites",
            "Replace files that already exist instead of skipping them."),
        chk("keep", "Keep original files after conversion", "-k",
            "Don't delete the original video/audio streams after merging or converting."),
        chk("split_chapters", "Split into one file per chapter", "--split-chapters",
            "Create a separate file for every chapter (great for albums and mixes)."),
        chk("mtime", "Set file date to the upload date", "--mtime",
            "Use the server's Last-Modified date as the file's modified time."),
    ]),
    (0, "Network", "Speed, reliability and sign-in.", [
        cho("rate", "Speed limit", "-r",
            "Cap the download speed so other things on your network stay fast.",
            [("Unlimited", ""), ("500 KB/s", "500K"), ("1 MB/s", "1M"), ("2 MB/s", "2M"),
             ("5 MB/s", "5M"), ("10 MB/s", "10M")]),
        spn("fragments", "Parallel fragments", "-N",
            "How many pieces of a streamed video to download at once. 4-8 is usually fastest.", 1, 16, 4),
        spn("retries", "Retries", "-R", "How many times to retry after a network error.", 0, 50, 10),
        cho("sleep", "Wait between videos", "--sleep-interval",
            "Pause between downloads in a playlist. Helps avoid rate-limiting.",
            [("No wait", ""), ("2 seconds", "2"), ("5 seconds", "5"), ("10 seconds", "10"),
             ("30 seconds", "30")]),
        cho("cookies", "Use sign-in from browser", "--cookies-from-browser",
            "Borrow your browser's cookies for age-restricted, members-only or private videos. "
            "The browser may need to be closed.",
            [("Don't", ""), ("Firefox", "firefox"), ("Chrome", "chrome"), ("Chromium", "chromium"),
             ("Brave", "brave"), ("Edge", "edge"), ("Opera", "opera"), ("Vivaldi", "vivaldi")]),
        chk("ipv4", "Force IPv4", "--force-ipv4", "Only connect over IPv4. Fixes some slow or blocked connections."),
        ent("proxy", "Proxy", "--proxy", "e.g. socks5://127.0.0.1:1080 or http://host:port. Leave blank for none.", "", 22),
    ]),
    (1, "App behaviour", "Settings for this window rather than yt-dlp.", [
        chk("auto_start", "Start downloading as soon as a link is added", "", "Otherwise press Start.", True),
        chk("auto_fetch", "Preview links automatically", "",
            "Fetch the title, thumbnail and formats as soon as a link is pasted.", True),
        chk("watch_clip", "Watch the clipboard for links", "",
            "When you copy a link anywhere, it appears in the link box ready to add."),
        chk("notify", "Desktop notification when finished", "", "Show a system notification for each finished item.", True),
        spn("parallel", "Downloads at once", "", "How many queue items download at the same time.", 1, 6, 2),
        chk("auto_update_ytdlp", "Keep yt-dlp up to date automatically", "",
            "Check for a newer yt-dlp once a day. Sites change often, so this keeps downloads working.", True),
        chk("check_app_updates", f"Tell me when a new {APP} is out", "",
            "Check GitHub once a day for a newer release of this app.", True),
        ent("ytdlp_path", "yt-dlp program", "", "Path to a specific yt-dlp. Leave blank to find it automatically.", "", 22),
    ]),
]


# ------------------------------------------------------------------ helpers ---
def human_bytes(n):
    n = to_float(n)
    if n is None:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024


def human_time(s):
    s = to_float(s)
    if s is None:
        return "—"
    s = int(s)
    h, rem = divmod(s, 3600)
    m, sec = divmod(rem, 60)
    return f"{h}:{m:02d}:{sec:02d}" if h else f"{m}:{sec:02d}"


def human_count(n):
    n = to_float(n)
    if n is None:
        return "—"
    for div, suf in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
        if n >= div:
            return f"{n / div:.1f}{suf}".replace(".0", "")
    return f"{int(n)}"


def human_date(d):
    if not d or len(d) != 8:
        return "—"
    try:
        dt = datetime.strptime(d, "%Y%m%d").date()
    except ValueError:
        return d
    days = (date.today() - dt).days
    if days < 1:
        ago = "today"
    elif days < 60:
        ago = f"{days} days ago"
    elif days < 730:
        ago = f"{days // 30} months ago"
    else:
        ago = f"{days // 365} years ago"
    return f"{dt.strftime('%d %b %Y')} ({ago})"


def to_float(v):
    try:
        f = float(v)
        return f if f == f else None
    except (TypeError, ValueError):
        return None


def bar(pct, cells=10):
    n = max(0, min(cells, int(round((pct or 0) / 100 * cells))))
    return "▰" * n + "▱" * (cells - n)


def looks_like_url(s):
    return bool(re.match(r"^https?://\S+\.\S+", s.strip()))


def is_playlist_url(url):
    return bool(re.search(r"[?&]list=|/playlist|/@[^/]+/?(videos|shorts|streams|playlists)?/?$|"
                          r"/channel/|/c/|/user/|/sets/|/album/", url))


def without_from_start(args):
    """The next thing to try when a stream can't be recorded from its beginning, or None."""
    if "--live-from-start" in args:
        rest = [FFMPEG_REWIND if a == FFMPEG_QUIET else a for a in args if a != "--live-from-start"]
        return rest if FFMPEG_REWIND in rest else None
    if FFMPEG_REWIND in args:
        return [FFMPEG_QUIET if a == FFMPEG_REWIND else a for a in args]
    return None


def clock_seconds(t):
    """'01:02:03.45' -> 3723.45"""
    try:
        h, m, s = t.split(":")
        return max(0.0, int(h) * 3600 + int(m) * 60 + float(s))
    except ValueError:
        return 0.0


def time_ok(t):
    return not t or bool(re.match(r"^\d+(:\d{1,2}){0,2}(\.\d+)?$", t.strip()))


# ------------------------------------------------------------------ widgets ---
class Tooltip:
    def __init__(self, widget, text):
        self.w, self.text, self.tw, self.job = widget, text, None, None
        widget.bind("<Enter>", self.schedule, add="+")
        widget.bind("<Leave>", self.hide, add="+")
        widget.bind("<ButtonPress>", self.hide, add="+")

    def schedule(self, _e=None):
        self.hide()
        self.job = self.w.after(450, self.show)

    def show(self):
        if not self.text or not self.w.winfo_exists():
            return
        self.tw = tw = tk.Toplevel(self.w)
        tw.wm_overrideredirect(True)
        tw.configure(bg=C["border"])
        tk.Label(tw, text=self.text, bg=C["card2"], fg=C["text"], font=F["small"], justify="left",
                 wraplength=360, padx=12, pady=9).pack(padx=1, pady=1)
        tw.wm_geometry(f"+{self.w.winfo_rootx() + 12}+{self.w.winfo_rooty() + self.w.winfo_height() + 6}")

    def hide(self, _e=None):
        if self.job:
            self.w.after_cancel(self.job)
            self.job = None
        if self.tw:
            self.tw.destroy()
            self.tw = None


class Segmented(tk.Frame):
    """A pill-shaped toggle between a few values."""

    def __init__(self, master, variable, values):
        super().__init__(master, bg=C["card2"], padx=3, pady=3)
        self.var, self.btns = variable, {}
        for i, v in enumerate(values):
            b = tk.Label(self, text=v, font=F["body_b"], pady=6, cursor="hand2")
            b.grid(row=0, column=i, sticky="nsew")
            self.columnconfigure(i, weight=1, uniform="seg")
            b.bind("<Button-1>", lambda _e, v=v: self.var.set(v))
            self.btns[v] = b
        variable.trace_add("write", lambda *_: self.refresh())
        self.refresh()

    def refresh(self):
        for v, b in self.btns.items():
            on = self.var.get() == v
            b.configure(bg=C["accent"] if on else C["card2"], fg="white" if on else C["muted"])


class ScrollFrame(tk.Frame):
    def __init__(self, master, bg):
        super().__init__(master, bg=bg)
        self.canvas = tk.Canvas(self, bg=bg, highlightthickness=0, bd=0)
        sb = ttk.Scrollbar(self, orient="vertical", command=self.canvas.yview)
        self.inner = tk.Frame(self.canvas, bg=bg)
        win = self.canvas.create_window(0, 0, window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=sb.set)
        self.canvas.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.inner.bind("<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(win, width=e.width))
        self.bind("<Enter>", self._enter)
        self.bind("<Leave>", self._leave)

    def _scroll(self, n):
        if self.canvas.yview() != (0.0, 1.0):
            self.canvas.yview_scroll(n, "units")

    def _enter(self, _e):
        self.bind_all("<Button-4>", lambda _e: self._scroll(-2))
        self.bind_all("<Button-5>", lambda _e: self._scroll(2))
        self.bind_all("<MouseWheel>", lambda e: self._scroll(-1 if e.delta > 0 else 1))

    def _leave(self, _e):
        for seq in ("<Button-4>", "<Button-5>", "<MouseWheel>"):
            self.unbind_all(seq)


def card(parent, **kw):
    return tk.Frame(parent, bg=C["card"], highlightthickness=1, highlightbackground=C["border"],
                    highlightcolor=C["border"], **kw)


def label(parent, text="", fg="text", font="body", bg=None, **kw):
    return tk.Label(parent, text=text, fg=C[fg], font=F[font], bg=bg or parent["bg"], **kw)


# --------------------------------------------------------------------- jobs ---
class Job:
    _ids = itertools.count(1)

    def __init__(self, url, args, summary, title=None, outdir="", live_limit=0):
        self.id = next(self._ids)
        self.url, self.args, self.summary, self.outdir = url, args, summary, outdir
        self.live_limit = live_limit  # seconds; 0 records until the stream ends
        self.title = title or url
        self.named = bool(title)
        self.iid = None
        self.held = False
        self.new_recording()
        self.reset()

    def new_recording(self):
        """State of a live recording that may be made in several parts (see liveresume.py)."""
        self.parts = []           # finished and saving parts, in order
        self.detached = {}        # processes still saving a part while the next one records
        self.step = ""            # "", "checking", "saving" or "joining"
        self.check_id = self.tries = self.errors = self.empty = 0
        self.start_seq = self.behind = None
        self.seg_fails = {}       # segment number: how often it couldn't be fetched
        self.gap = False
        self.incomplete = ""
        self.history_entry = None  # the finished recording this one continues
        self.join_proc = None

    def reset(self):
        self.status = "Queued"
        self.phase = "Waiting in queue"
        self.pct = 0.0
        self.stream_pct = 0.0
        self.total = self.speed = self.eta = None
        self.size_acc = 0.0
        self.streams = 0
        self.stream_kind = ""
        self.pl_index = self.pl_count = 0
        self.current_item = ""
        self.formats = ""
        self.files = []
        self.error = ""
        self.warnings = 0
        self.note = ""
        self.proc = None
        self.stop_requested = False
        self.live = self.waiting = self.no_from_start = False
        self.captured = ""
        self.captured_s = 0.0
        self.dest = ""
        self.failed_seq = None
        self.began = []  # when ffmpeg started
        self.rec_started = None
        self.started = self.ended = None
        self.log = deque(maxlen=300)

    @property
    def active(self):
        return self.proc is not None or bool(self.step)

    @property
    def saving(self):
        """A live recording that was told to stop and is being turned into its final file."""
        return self.active and self.live and self.stop_requested

    def size_text(self):
        sizes = [os.path.getsize(f) for f in self.files if os.path.isfile(f)]
        if sizes and self.status not in ("Downloading", "Starting"):
            return human_bytes(sum(sizes))
        total = self.size_acc + (self.total or 0)
        return human_bytes(total) if total else "—"


STATUS_STYLE = {
    "Queued": ("○", "muted"), "Starting": ("◌", "blue"), "Downloading": ("↓", "accent"),
    "Processing": ("◆", "blue"), "Done": ("✓", "green"), "Partial": ("!", "amber"),
    "Failed": ("✕", "red"), "Paused": ("‖", "amber"),
}


# ---------------------------------------------------------------------- app ---
class App(tk.Tk):
    def __init__(self, smoke_test=False):
        super().__init__(className="ytdlp-studio")
        self.smoke_test = smoke_test
        self.closing = False
        self.title(APP)
        self.configure(bg=C["bg"])
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        self.geometry(f"{min(1440, sw - 40)}x{min(940, sh - 80)}")
        self.minsize(min(1180, sw - 40), min(760, sh - 80))
        self.setup_fonts()
        self.setup_style()
        self.set_icon()

        self.msgs = queue.Queue()
        self.jobs = []
        self.running = False
        self.run_started = 0
        self.info_cache = {}
        self.cur_info = None
        self.fetch_token = 0
        self.thumb_img = None
        self.speed_hist = deque([0.0] * 90, maxlen=90)
        self.last_clip = None
        self.ticks = 0
        self.toast_w = None
        self.ytdlp_version = "…"
        self.history = self.load_json(HISTORY_FILE, [])
        self.choice_maps = {}

        self.make_vars()
        self.build()
        self.attach_traces()
        self.refresh_history()
        self.on_mode_change()
        self.update_command_preview()

        self.after(80, self.pump)
        self.after(500, self.tick)
        self.after(50, self.check_tools)
        self.after(1500, self.repaint_pills)
        if smoke_test:  # CI: prove the window builds, then quit
            self.after(2500, self.destroy)
        else:
            self.after(4000, self.check_app_update)
        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.bind_all("<Control-l>", lambda _e: self.url_entry.focus_set())
        self.last_clip = self.read_clipboard()

    # ------------------------------------------------------------ setup ----
    def setup_fonts(self):
        fams = set(tkfont.families(self))
        sans_pref, mono_pref = osutil.ui_fonts()
        sans = next((f for f in sans_pref if f in fams), "TkDefaultFont")
        mono = next((f for f in mono_pref if f in fams), "TkFixedFont")
        F.update({
            "body": (sans, 10), "body_b": (sans, 10, "bold"), "small": (sans, 9), "small_b": (sans, 9, "bold"),
            "tiny": (sans, 8), "h1": (sans, 15, "bold"), "h2": (sans, 12, "bold"), "h3": (sans, 11, "bold"),
            "big": (sans, 12), "mono": (mono, 9), "stat": (sans, 11, "bold"), "hero": (sans, 34, "bold"),
        })
        for name in ("TkDefaultFont", "TkTextFont", "TkMenuFont", "TkHeadingFont"):
            tkfont.nametofont(name).configure(family=sans, size=10)

    def setup_style(self):
        s = ttk.Style(self)
        s.theme_use("clam")
        bg, card_, card2, border = C["bg"], C["card"], C["card2"], C["border"]
        s.configure(".", background=bg, foreground=C["text"], font=F["body"], bordercolor=border,
                    darkcolor=card_, lightcolor=card_, troughcolor=card2, focuscolor=card_,
                    selectbackground=C["accent"], selectforeground="white", insertcolor=C["text"],
                    fieldbackground=card2)
        # buttons
        s.configure("TButton", background=card2, foreground=C["text"], bordercolor=border, lightcolor=card2,
                    darkcolor=card2, padding=(14, 7), focuscolor=card2, font=F["body_b"])
        s.map("TButton", background=[("disabled", card_), ("pressed", border), ("active", C["hover"])],
              lightcolor=[("disabled", card_), ("pressed", border), ("active", C["hover"])],
              darkcolor=[("disabled", card_), ("pressed", border), ("active", C["hover"])],
              foreground=[("disabled", C["dim"])], bordercolor=[("disabled", border), ("active", C["dim"])])
        for name, base, hover, fg in (("Accent", C["accent"], C["accent_h"], "white"),
                                      ("Danger", card2, "#4a2830", C["red"]),
                                      ("Ghost", card_, C["card2"], C["muted"])):
            s.configure(f"{name}.TButton", background=base, lightcolor=base, darkcolor=base,
                        bordercolor=base if name != "Ghost" else card_, foreground=fg, focuscolor=base)
            s.map(f"{name}.TButton",
                  background=[("disabled", card_ if name != "Accent" else C["accent_d"]), ("active", hover)],
                  lightcolor=[("disabled", card_ if name != "Accent" else C["accent_d"]), ("active", hover)],
                  darkcolor=[("disabled", card_ if name != "Accent" else C["accent_d"]), ("active", hover)],
                  bordercolor=[("disabled", card_ if name != "Accent" else C["accent_d"]), ("active", hover)],
                  foreground=[("disabled", C["dim"] if name != "Accent" else C["muted"])])
        s.configure("Small.TButton", padding=(10, 4), font=F["small_b"])
        # entries / combos / spinboxes
        for w in ("TEntry", "TCombobox", "TSpinbox"):
            s.configure(w, fieldbackground=card2, background=card2, foreground=C["text"], bordercolor=border,
                        lightcolor=card2, darkcolor=card2, insertcolor=C["text"], padding=(8, 6),
                        arrowcolor=C["muted"], selectbackground=C["accent_d"], selectforeground=C["text"])
            s.map(w, bordercolor=[("focus", C["accent"])], lightcolor=[("focus", card2)],
                  fieldbackground=[("readonly", card2), ("disabled", card_)],
                  foreground=[("disabled", C["dim"]), ("readonly", C["text"])],
                  background=[("active", C["hover"]), ("readonly", card2)],
                  arrowcolor=[("active", C["text"])],
                  selectbackground=[("readonly", card2)], selectforeground=[("readonly", C["text"])])
        s.configure("Big.TEntry", padding=(12, 10))
        self.option_add("*TCombobox*Listbox.background", card2)
        self.option_add("*TCombobox*Listbox.foreground", C["text"])
        self.option_add("*TCombobox*Listbox.selectBackground", C["accent"])
        self.option_add("*TCombobox*Listbox.selectForeground", "white")
        self.option_add("*TCombobox*Listbox.font", F["body"])
        self.option_add("*TCombobox*Listbox.borderWidth", 0)
        self.option_add("*TCombobox*Listbox.relief", "flat")
        # checkbuttons
        for w in ("TCheckbutton", "TRadiobutton"):
            s.configure(w, background=card_, foreground=C["text"], indicatorbackground=card2,
                        indicatorforeground="white", upperbordercolor=C["dim"], lowerbordercolor=C["dim"],
                        indicatormargin=(0, 0, 8, 0), padding=(0, 2), focuscolor=card_, indicatorsize=14)
            s.map(w, background=[("active", card_)], foreground=[("disabled", C["dim"])],
                  indicatorbackground=[("selected", C["accent"]), ("active", C["hover"])],
                  upperbordercolor=[("selected", C["accent"])], lowerbordercolor=[("selected", C["accent"])])
        self.fancy_checkboxes(s)
        # notebook
        s.configure("TNotebook", background=bg, borderwidth=0, tabmargins=(0, 0, 0, 0))
        s.configure("TNotebook.Tab", background=bg, foreground=C["muted"], padding=(18, 9), borderwidth=0,
                    lightcolor=bg, bordercolor=bg, darkcolor=bg, font=F["body_b"], focuscolor=bg)
        s.map("TNotebook.Tab", background=[("selected", card_), ("active", C["surface"])],
              foreground=[("selected", C["text"]), ("active", C["text"])],
              lightcolor=[("selected", card_)], bordercolor=[("selected", card_)],
              expand=[("selected", (0, 0, 0, 0))])
        # treeview
        s.layout("Treeview", [("Treeview.treearea", {"sticky": "nswe"})])
        s.configure("Treeview", background=card_, fieldbackground=card_, foreground=C["text"], rowheight=34,
                    borderwidth=0, font=F["body"])
        s.map("Treeview", background=[("selected", C["accent_d"])], foreground=[("selected", C["text"])])
        s.configure("Treeview.Heading", background=C["surface"], foreground=C["muted"], font=F["small_b"],
                    relief="flat", padding=(10, 7), bordercolor=C["surface"], lightcolor=C["surface"],
                    darkcolor=C["surface"])
        s.map("Treeview.Heading", background=[("active", C["card2"])])
        # progress bars
        for name, color in (("Accent", C["accent"]), ("Green", C["green"])):
            s.configure(f"{name}.Horizontal.TProgressbar", troughcolor=card2, background=color,
                        bordercolor=card2, lightcolor=color, darkcolor=color, thickness=8)
        # scrollbars without arrows
        for o in ("Vertical", "Horizontal"):
            s.layout(f"{o}.TScrollbar", [(f"{o}.Scrollbar.trough", {"sticky": "nswe", "children": [
                (f"{o}.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"})]})])
            s.configure(f"{o}.TScrollbar", troughcolor=card_, background=card2, bordercolor=card_,
                        lightcolor=card2, darkcolor=card2, arrowsize=10, gripcount=0)
            s.map(f"{o}.TScrollbar", background=[("active", C["hover"])],
                  lightcolor=[("active", C["hover"])], darkcolor=[("active", C["hover"])])

    def fancy_checkboxes(self, s):
        """Rounded checkboxes with a real tick mark, drawn anti-aliased with Pillow."""
        if not Image:
            return
        size = max(16, int(round(13 * float(self.tk.call("tk", "scaling")))))
        gap = 9

        def make(fill, outline, tick):
            k = 4
            S = size * k
            im = Image.new("RGBA", ((size + gap) * k, S), (0, 0, 0, 0))
            dr = ImageDraw.Draw(im)
            dr.rounded_rectangle((k, k, S - k, S - k), radius=5 * k, fill=fill,
                                 outline=outline, width=int(1.6 * k))
            if tick:
                pts = [(S * .27, S * .52), (S * .44, S * .68), (S * .74, S * .34)]
                dr.line(pts, fill=tick, width=int(2.3 * k), joint="curve")
            im = im.resize((size + gap, size), Image.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, "PNG")
            return tk.PhotoImage(data=base64.b64encode(buf.getvalue()).decode())

        self._ck = {
            "off": make(C["card2"], C["dim"], None), "off_h": make(C["hover"], C["muted"], None),
            "on": make(C["accent"], C["accent"], "white"), "on_h": make(C["accent_h"], C["accent_h"], "white"),
            "dis": make(C["card"], C["border"], None), "dis_on": make(C["accent_d"], C["accent_d"], C["muted"]),
        }
        ck = self._ck
        s.element_create("Fancy.indicator", "image", ck["off"],
                         ("disabled", "selected", ck["dis_on"]), ("disabled", ck["dis"]),
                         ("active", "selected", ck["on_h"]), ("selected", ck["on"]),
                         ("active", ck["off_h"]), sticky="w")
        s.layout("TCheckbutton", [("Checkbutton.padding", {"sticky": "nswe", "children": [
            ("Fancy.indicator", {"side": "left", "sticky": ""}),
            ("Checkbutton.label", {"side": "left", "sticky": "nswe"})]})])

    def set_icon(self):
        icon = osutil.ASSETS / "icon-256.png"
        if icon.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon))
                self.iconphoto(True, self._icon)
                return
            except tk.TclError:
                pass
        img = tk.PhotoImage(width=48, height=48)
        img.put(C["accent"], to=(4, 4, 44, 44))
        for c in ((4, 4), (43, 4), (4, 43), (43, 43)):  # soften the corners
            img.put(C["bg"], to=(c[0], c[1], c[0] + 1, c[1] + 1))
        img.put("white", to=(21, 12, 27, 27))
        for i in range(9):
            img.put("white", to=(15 + i, 26 + i, 33 - i, 27 + i))
        img.put("white", to=(13, 37, 35, 40))
        self.iconphoto(True, img)
        self._icon = img

    # ------------------------------------------------------------- vars ----
    def make_vars(self):
        st = self.load_json(SETTINGS_FILE, {})
        self.v = {}

        def mk(key, default):
            val = st.get(key, default)
            if isinstance(default, bool):
                var = tk.BooleanVar(value=bool(val))
            elif isinstance(default, int):
                var = tk.IntVar(value=val if isinstance(val, int) else default)
            else:
                var = tk.StringVar(value=val if isinstance(val, str) else default)
            self.v[key] = var

        mk("mode", "Video")
        mk("quality", "Best available")
        mk("container", "Auto")
        mk("codec", "Any")
        mk("afmt", "MP3")
        mk("abr", "Best (VBR)")
        mk("outdir", str(Path.home() / "Downloads"))
        mk("name_style", "Title")
        mk("custom_format", "")
        for _col, _t, _s, items in OPTION_GROUPS:
            for it in items:
                if it["kind"] == "sbcats":
                    for key, _l, d in SB_CATS:
                        mk("sb_" + key, d)
                else:
                    mk(it["key"], it["default"])
                    if it["kind"] == "choice":
                        self.choice_maps[it["key"]] = dict(it["choices"])
        # sanitise values that no longer exist
        for key, allowed in (("quality", QUALITIES), ("container", CONTAINERS), ("codec", CODECS),
                             ("afmt", AFORMATS), ("abr", ABITRATES), ("name_style", list(NAME_STYLES))):
            if self.v[key].get() not in allowed:
                self.v[key].set(allowed[0])

    def int_var(self, key, default, lo, hi):
        try:
            return max(lo, min(hi, int(self.v[key].get())))
        except (tk.TclError, ValueError):
            return default

    def snapshot(self):
        out = {}
        for k, var in self.v.items():
            try:
                out[k] = var.get()
            except tk.TclError:  # half-typed number in a spinbox
                out[k] = {"fragments": 4, "retries": 10, "parallel": 2}.get(k, 0)
        return out

    def save_settings(self):
        self.save_json(SETTINGS_FILE, self.snapshot())

    load_json = staticmethod(deps.read_json)
    save_json = staticmethod(deps.write_json)

    def attach_traces(self):
        self._preview_job = None
        for k, var in self.v.items():
            var.trace_add("write", lambda *_a, k=k: self.on_var_change(k))
        self.url_var.trace_add("write", lambda *_: self.on_url_change())

    def on_var_change(self, key):
        if key == "mode":
            self.on_mode_change()
        if key in ("mode", "quality", "codec", "afmt", "abr", "custom_format"):
            self.update_estimate()
        if key == "custom_format":
            self.update_custom_label()
        if key == "outdir":
            self.update_disk()
        if key == "playlist" and self.v["auto_fetch"].get() and looks_like_url(self.url_var.get()):
            self.fetch_info()
        if self._preview_job:
            self.after_cancel(self._preview_job)
        self._preview_job = self.after(250, self.update_command_preview)

    # ------------------------------------------------------------ build ----
    def build(self):
        self.columnconfigure(0, weight=1)
        self.rowconfigure(2, weight=1)
        self.build_header().grid(row=0, column=0, sticky="ew")
        self.build_urlbar().grid(row=1, column=0, sticky="ew", padx=20, pady=(16, 12))
        body = tk.Frame(self, bg=C["bg"])
        body.grid(row=2, column=0, sticky="nsew", padx=20)
        body.columnconfigure(1, weight=1)
        body.rowconfigure(0, weight=1)
        side = ScrollFrame(body, C["bg"])
        side.configure(width=444)
        side.grid(row=0, column=0, sticky="nsw", padx=(0, 16))
        side.grid_propagate(False)
        side.pack_propagate(False)
        self.build_preview(side.inner).pack(fill="x", pady=(0, 12), padx=(0, 8))
        self.build_quick(side.inner).pack(fill="x", padx=(0, 8), pady=(0, 4))
        self.build_tabs(body).grid(row=0, column=1, sticky="nsew")
        self.build_footer().grid(row=3, column=0, sticky="ew", pady=(14, 0))

    def build_header(self):
        h = tk.Frame(self, bg=C["surface"], padx=20, pady=12)
        logo = tk.Canvas(h, width=40, height=40, bg=C["surface"], highlightthickness=0)
        r = 10
        pts = [r, 0, 40 - r, 0, 40, 0, 40, r, 40, 40 - r, 40, 40, 40 - r, 40, r, 40, 0, 40, 0, 40 - r, 0, r, 0, 0]
        logo.create_polygon(pts, smooth=True, fill=C["accent"])
        logo.create_rectangle(17, 8, 23, 21, fill="white", outline="")
        logo.create_polygon(11, 19, 29, 19, 20, 29, fill="white")
        logo.create_rectangle(10, 31, 30, 34, fill="white", outline="")
        logo.pack(side="left")
        t = tk.Frame(h, bg=C["surface"])
        t.pack(side="left", padx=12)
        label(t, APP, font="h1").pack(anchor="w")
        label(t, "Download video and audio from thousands of sites", fg="muted", font="small").pack(anchor="w")

        right = tk.Frame(h, bg=C["surface"])
        right.pack(side="right")
        self.update_btn = ttk.Button(right, text="↻  Update yt-dlp", command=self.update_ytdlp, style="Small.TButton")
        self.update_btn.pack(side="right", padx=(10, 0))
        # Shown only when a newer release of the app itself is published.
        self.app_update_btn = ttk.Button(right, text="", style="Accent.TButton")
        self.app_update_holder = right
        Tooltip(self.update_btn, "Upgrade yt-dlp to the newest release. Sites change often, so do this "
                                 "whenever downloads start failing.")
        self.pills = {}
        for key, tip in (("disk", "Free space where downloads are saved"),
                         ("js", "JavaScript runtime yt-dlp uses to unlock YouTube formats"),
                         ("ffmpeg", "ffmpeg merges streams, converts audio and embeds extras"),
                         ("ytdlp", "Installed yt-dlp version")):
            p = tk.Frame(right, bg=C["card2"], padx=10, pady=5)
            dot = tk.Label(p, text="●", bg=C["card2"], fg=C["dim"], font=F["tiny"])
            dot.pack(side="left", padx=(0, 6))
            txt = tk.Label(p, text="…", bg=C["card2"], fg=C["text"], font=F["small"])
            txt.pack(side="left")
            p.pack(side="right", padx=4)
            for w in (p, dot, txt):
                Tooltip(w, tip)
            self.pills[key] = (dot, txt)
        return h

    def repaint_pills(self):
        for dot, txt in self.pills.values():
            for w in (dot, txt):
                w.configure(text=w.cget("text"))

    def set_pill(self, key, text, color):
        dot, txt = self.pills[key]
        dot.configure(fg=C[color])
        txt.configure(text=text)

    def build_urlbar(self):
        f = card(self, padx=14, pady=14)
        f.columnconfigure(1, weight=1)
        label(f, "↓", fg="accent", font="h1").grid(row=0, column=0, padx=(4, 12))
        self.url_var = tk.StringVar()
        self.url_entry = ttk.Entry(f, textvariable=self.url_var, style="Big.TEntry", font=F["big"])
        self.url_entry.grid(row=0, column=1, sticky="ew")
        self.url_ph = tk.Label(self.url_entry, text="Paste a video, playlist or channel link…   (several links "
                                                    "separated by spaces work too)",
                               bg=C["card2"], fg=C["dim"], font=F["big"], cursor="xterm")
        self.url_ph.place(x=13, rely=0.5, anchor="w")
        self.url_ph.bind("<Button-1>", lambda _e: self.url_entry.focus_set())
        self.url_entry.bind("<Return>", lambda _e: self.add_from_entry())
        self.url_entry.bind("<Control-Return>", lambda _e: self.fetch_info(force=True))
        for w in (self.url_entry, self.url_ph):
            w.bind("<Button-3>", self.url_menu)
        self.url_entry.bind("<Control-a>", lambda _e: (self.url_entry.select_range(0, "end"),
                                                       self.url_entry.icursor("end"), "break")[-1])
        btns = tk.Frame(f, bg=C["card"])
        btns.grid(row=0, column=2, padx=(10, 0))
        b = ttk.Button(btns, text="Paste", command=self.paste)
        b.pack(side="left")
        Tooltip(b, "Paste the link from the clipboard")
        b = ttk.Button(btns, text="Preview", command=lambda: self.fetch_info(force=True))
        b.pack(side="left", padx=6)
        Tooltip(b, "Look up the title, thumbnail and available formats (Ctrl+Enter)")
        b = ttk.Button(btns, text="＋  Add to queue", style="Accent.TButton", command=self.add_from_entry)
        b.pack(side="left")
        Tooltip(b, "Queue this link with the current settings (Enter)")
        return f

    def build_preview(self, parent):
        f = card(parent, padx=16, pady=16)
        self.TW, self.TH = 380, 214
        self.thumb = tk.Canvas(f, width=self.TW, height=self.TH, bg=C["card2"], highlightthickness=0)
        self.thumb.pack()
        self.draw_thumb_placeholder("Paste a link to see a preview")
        self.badge = tk.Label(f, text="", bg=C["card"], fg=C["accent"], font=F["tiny"])
        self.badge.pack(anchor="w", pady=(12, 0))
        self.p_title = label(f, "Nothing selected yet", font="h2", wraplength=380, justify="left")
        self.p_title.pack(anchor="w", pady=(2, 0))
        self.p_sub = label(f, "Your video's details will show up here.", fg="muted", font="small",
                           wraplength=370, justify="left")
        self.p_sub.pack(anchor="w", pady=(2, 10))
        grid = tk.Frame(f, bg=C["card"])
        grid.pack(fill="x")
        self.stats = {}
        names = ["Duration", "Views", "Uploaded", "Likes", "Best quality", "Formats", "Estimated size", "Type"]
        for i, name in enumerate(names):
            cell = tk.Frame(grid, bg=C["card2"], padx=10, pady=7)
            cell.grid(row=i // 2, column=i % 2, sticky="nsew", padx=(0, 6) if i % 2 == 0 else 0, pady=(0, 6))
            label(cell, name.upper(), fg="dim", font="tiny").pack(anchor="w")
            val = label(cell, "—", font="small_b", wraplength=170, justify="left")
            val.pack(anchor="w")
            self.stats[name] = val
        grid.columnconfigure(0, weight=1, uniform="s")
        grid.columnconfigure(1, weight=1, uniform="s")
        return f

    def draw_thumb_placeholder(self, text, color="dim"):
        self.thumb.delete("all")
        self.thumb_img = None
        w, h = self.TW, self.TH
        self.thumb.create_polygon(w / 2 - 14, h / 2 - 30, w / 2 - 14, h / 2 + 2, w / 2 + 14, h / 2 - 14,
                                  fill=C["border"])
        self.thumb.create_text(w / 2, h / 2 + 30, text=text, fill=C[color], font=F["small"], width=w - 40)

    def build_quick(self, parent):
        f = card(parent, padx=16, pady=16)
        label(f, "Download as", font="h3").pack(anchor="w")
        label(f, "The most common choices. Everything else is on the Options tab.", fg="muted",
              font="small", wraplength=380, justify="left").pack(anchor="w", pady=(2, 10))
        Segmented(f, self.v["mode"], ["Video", "Audio"]).pack(fill="x")

        self.quick_rows = tk.Frame(f, bg=C["card"])
        self.quick_rows.pack(fill="x", pady=(10, 0))
        self.quick_rows.columnconfigure(1, weight=1)

        def row(r, text, widget, tip):
            lab = label(self.quick_rows, text, fg="muted", font="small")
            lab.grid(row=r, column=0, sticky="w", pady=4, padx=(0, 10))
            widget.grid(row=r, column=1, sticky="ew", pady=4)
            Tooltip(lab, tip)
            Tooltip(widget, tip)
            return lab, widget

        combo = lambda key, vals: ttk.Combobox(self.quick_rows, textvariable=self.v[key], values=vals,
                                               state="readonly", font=F["body"])
        self.video_rows = [
            row(0, "Quality", combo("quality", QUALITIES),
                "Highest resolution to download. yt-dlp picks the best version at or below it."),
            row(1, "Container", combo("container", CONTAINERS),
                "File type of the finished video. MP4 plays everywhere; MKV holds anything; WEBM is used "
                "when the video allows it; Auto keeps whatever the site serves."),
            row(2, "Codec", combo("codec", CODECS),
                "Preferred video compression. H.264 is the most compatible; AV1 and VP9 are smaller "
                "but need newer devices."),
        ]
        self.audio_rows = [
            row(3, "Format", combo("afmt", AFORMATS),
                "Audio file type. MP3 plays everywhere; Opus and M4A sound better at the same size; "
                "FLAC and WAV are lossless."),
            row(4, "Bitrate", combo("abr", ABITRATES),
                "Higher means better quality and larger files. Ignored for FLAC, WAV and Original."),
        ]
        self.custom_label = label(self.quick_rows, "", fg="accent", font="small", wraplength=360, justify="left")
        self.custom_label.grid(row=5, column=0, columnspan=2, sticky="w")

        sep = tk.Frame(f, bg=C["border"], height=1)
        sep.pack(fill="x", pady=12)
        label(f, "Save to", fg="muted", font="small").pack(anchor="w")
        out = tk.Frame(f, bg=C["card"])
        out.pack(fill="x", pady=(4, 0))
        out.columnconfigure(0, weight=1)
        ttk.Entry(out, textvariable=self.v["outdir"]).grid(row=0, column=0, sticky="ew")
        b = ttk.Button(out, text="Browse", style="Small.TButton", command=self.browse)
        b.grid(row=0, column=1, padx=(6, 0))
        b = ttk.Button(out, text="Open", style="Small.TButton", command=lambda: open_path(self.v["outdir"].get()))
        b.grid(row=0, column=2, padx=(6, 0))
        self.disk_label = label(f, "", fg="dim", font="tiny")
        self.disk_label.pack(anchor="w", pady=(4, 0))

        nr = tk.Frame(f, bg=C["card"])
        nr.pack(fill="x", pady=(10, 0))
        nr.columnconfigure(1, weight=1)
        lab = label(nr, "File name", fg="muted", font="small")
        lab.grid(row=0, column=0, sticky="w", padx=(0, 10))
        cb = ttk.Combobox(nr, textvariable=self.v["name_style"], values=list(NAME_STYLES), state="readonly")
        cb.grid(row=0, column=1, sticky="ew")
        tip = "How finished files are named. 'Channel folder' makes one folder per channel."
        Tooltip(lab, tip)
        Tooltip(cb, tip)
        c = ttk.Checkbutton(f, text="Download whole playlist when the link has one", variable=self.v["playlist"])
        c.pack(anchor="w", pady=(12, 0))
        Tooltip(c, "Same as the setting on the Options tab. Off: only the single video in the link.")
        return f

    def on_mode_change(self):
        video = self.v["mode"].get() == "Video"
        for lab, w in self.video_rows:
            (lab.grid if video else lab.grid_remove)()
            (w.grid if video else w.grid_remove)()
        for lab, w in self.audio_rows:
            (lab.grid_remove if video else lab.grid)()
            (w.grid_remove if video else w.grid)()
        if hasattr(self, "custom_label"):
            self.update_custom_label()

    def update_custom_label(self):
        cf = self.v["custom_format"].get()
        if self.v["quality"].get().startswith("Custom"):
            self.custom_label.configure(text=f"Using format {cf}" if cf else
                                        "Pick formats on the Formats tab after previewing a link.",
                                        fg=C["accent"] if cf else C["amber"])
        else:
            self.custom_label.configure(text="")

    # tabs ------------------------------------------------------------------
    def build_tabs(self, parent):
        nb = ttk.Notebook(parent)
        self.nb = nb
        self.tab_queue = self.build_queue_tab(nb)
        self.tab_opts = self.build_options_tab(nb)
        self.tab_formats = self.build_formats_tab(nb)
        self.tab_log = self.build_log_tab(nb)
        self.tab_hist = self.build_history_tab(nb)
        for frame, text in ((self.tab_queue, "Queue"), (self.tab_opts, "Options"), (self.tab_formats, "Formats"),
                            (self.tab_log, "Log"), (self.tab_hist, "History")):
            nb.add(frame, text=text)
        return nb

    def toolbar(self, parent):
        t = tk.Frame(parent, bg=C["card"], padx=14, pady=12)
        t.pack(fill="x")
        return t

    def build_queue_tab(self, nb):
        f = tk.Frame(nb, bg=C["card"])
        t = self.toolbar(f)
        self.q_summary = label(t, "Queue is empty", fg="muted", font="small")
        self.q_summary.pack(side="left")
        for text, cmd, tip in (("Import list…", self.import_list, "Add every link from a text file (one per line)"),
                               ("Clear finished", self.clear_finished, "Remove finished items from the queue"),
                               ("Retry failed", self.retry_failed, "Queue every failed item again")):
            b = ttk.Button(t, text=text, style="Small.TButton", command=cmd)
            b.pack(side="right", padx=(6, 0))
            Tooltip(b, tip)

        d = tk.Frame(f, bg=C["card2"], padx=16, pady=12)
        d.pack(side="bottom", fill="x", padx=14, pady=14)
        holder = tk.Frame(f, bg=C["card"])
        holder.pack(fill="both", expand=True, padx=14)
        cols = ("title", "format", "status", "progress", "size", "speed", "eta")
        self.tree = ttk.Treeview(holder, columns=cols, show="headings", selectmode="extended")
        for col, text, w, anchor, stretch in (("title", "Title", 220, "w", True), ("format", "Format", 130, "w", False),
                                              ("status", "Status", 165, "w", False),
                                              ("progress", "Progress", 150, "w", False),
                                              ("size", "Size", 80, "e", False), ("speed", "Speed", 88, "e", False),
                                              ("eta", "Left", 56, "e", False)):
            self.tree.heading(col, text=text, anchor=anchor)
            self.tree.column(col, width=w, minwidth=50, anchor=anchor, stretch=stretch)
        for st, (_sym, color) in STATUS_STYLE.items():
            self.tree.tag_configure(st, foreground=C[color] if st not in ("Queued",) else C["muted"])
        self.tree.tag_configure("Downloading", foreground=C["text"])
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.empty = tk.Frame(self.tree, bg=C["card"])
        label(self.empty, "↓", fg="border", font="hero").pack()
        label(self.empty, "Your queue is empty", font="h3").pack()
        label(self.empty, "Paste a link above and press Add to queue.\nTip: turn on clipboard watching in "
                          "Options → App behaviour.", fg="muted", font="small", justify="center").pack(pady=(4, 0))
        self.empty.place(relx=0.5, rely=0.45, anchor="center")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.show_details())
        self.tree.bind("<Double-1>", self.on_tree_double)
        self.tree.bind("<Button-3>", self.on_tree_menu)
        self.tree.bind("<Delete>", lambda _e: self.remove_selected())

        d.columnconfigure(1, weight=1)
        left = tk.Frame(d, bg=C["card2"])
        left.grid(row=0, column=0, sticky="nsw")
        self.d_title = label(left, "Select an item to see its details", font="h3", wraplength=440, justify="left")
        self.d_title.grid(row=0, column=0, columnspan=2, sticky="w")
        self.d_phase = label(left, "", fg="muted", font="small", wraplength=440, justify="left")
        self.d_phase.grid(row=1, column=0, columnspan=2, sticky="w", pady=(2, 8))
        self.d_bar = ttk.Progressbar(left, style="Accent.Horizontal.TProgressbar", maximum=100, length=440)
        self.d_bar.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        self.d_fields = {}
        for i, name in enumerate(("Format", "Saved to", "Downloaded", "Elapsed", "Link")):
            label(left, name, fg="dim", font="small").grid(row=3 + i, column=0, sticky="nw", padx=(0, 12))
            v = label(left, "—", font="small", wraplength=360, justify="left", anchor="w")
            v.grid(row=3 + i, column=1, sticky="w")
            self.d_fields[name] = v
        self.d_log = tk.Text(d, height=10, width=40, bg=C["bg"], fg=C["muted"], font=F["mono"], relief="flat",
                             highlightthickness=0, wrap="none", padx=10, pady=8, state="disabled",
                             selectbackground=C["accent_d"])
        self.d_log.grid(row=0, column=1, sticky="nsew", padx=(16, 0))
        self.d_log.tag_configure("err", foreground=C["red"])
        self.d_log.tag_configure("warn", foreground=C["amber"])
        return f

    def build_options_tab(self, nb):
        f = tk.Frame(nb, bg=C["card"])
        sf = ScrollFrame(f, C["card"])
        sf.pack(fill="both", expand=True, padx=(14, 4), pady=(14, 0))
        cols = [tk.Frame(sf.inner, bg=C["card"]) for _ in range(2)]
        for i, c in enumerate(cols):
            c.grid(row=0, column=i, sticky="nsew", padx=(0, 12))
            sf.inner.columnconfigure(i, weight=1, uniform="oc")
        for col, title, sub, items in OPTION_GROUPS:
            self.build_option_card(cols[col], title, sub, items).pack(fill="x", pady=(0, 12))

        prev = tk.Frame(f, bg=C["card2"], padx=14, pady=10)
        prev.pack(fill="x", padx=14, pady=14)
        top = tk.Frame(prev, bg=C["card2"])
        top.pack(fill="x")
        label(top, "Command that will run", font="small_b").pack(side="left")
        label(top, "  updates live as you change settings", fg="dim", font="tiny").pack(side="left")
        ttk.Button(top, text="Copy", style="Small.TButton", command=self.copy_command).pack(side="right")
        b = ttk.Button(top, text="Reset all options", style="Small.TButton", command=self.reset_options)
        b.pack(side="right", padx=6)
        self.cmd_text = tk.Text(prev, height=4, bg=C["bg"], fg=C["green"], font=F["mono"], relief="flat",
                                highlightthickness=0, wrap="word", padx=10, pady=8, state="disabled")
        self.cmd_text.pack(fill="x", pady=(8, 0))
        return f

    def build_option_card(self, parent, title, sub, items):
        c = card(parent)
        label(c, title, font="h3").pack(anchor="w", padx=16, pady=(14, 0))
        label(c, sub, fg="muted", font="small", wraplength=420, justify="left").pack(anchor="w", padx=16, pady=(2, 8))
        body = tk.Frame(c, bg=C["card"])
        body.pack(fill="x", padx=16, pady=(0, 14))
        for it in items:
            kind = it["kind"]
            if kind == "sbcats":
                label(body, "Segment types", fg="dim", font="small_b").pack(anchor="w", pady=(8, 2))
                g = tk.Frame(body, bg=C["card"])
                g.pack(fill="x")
                for i, (key, text, _d) in enumerate(SB_CATS):
                    cb = ttk.Checkbutton(g, text=text, variable=self.v["sb_" + key])
                    cb.grid(row=i // 2, column=i % 2, sticky="w", pady=2, padx=(0, 16))
                continue
            tip = it["tip"] + (f"\n\nyt-dlp flag: {it['flag']}" if it["flag"] else "")
            var = self.v[it["key"]]
            if kind == "check":
                w = ttk.Checkbutton(body, text=it["label"], variable=var)
                w.pack(anchor="w", pady=3)
                Tooltip(w, tip)
                continue
            r = tk.Frame(body, bg=C["card"])
            r.pack(fill="x", pady=4)
            lab = label(r, it["label"], fg="muted")
            lab.pack(side="left")
            if kind == "choice":
                w = ttk.Combobox(r, textvariable=var, values=[c[0] for c in it["choices"]], state="readonly",
                                 width=16)
            elif kind == "entry":
                w = ttk.Entry(r, textvariable=var, width=it["width"])
            else:
                w = ttk.Spinbox(r, textvariable=var, from_=it["lo"], to=it["hi"], width=6, increment=1)
            w.pack(side="right")
            Tooltip(lab, tip)
            Tooltip(w, tip)
        return c

    def build_formats_tab(self, nb):
        f = tk.Frame(nb, bg=C["card"])
        t = self.toolbar(f)
        self.f_info = label(t, "Preview a single video to list every format the site offers.", fg="muted",
                            font="small", wraplength=520, justify="left")
        self.f_info.pack(side="left")
        b = ttk.Button(t, text="Use selected", style="Accent.TButton", command=self.use_selected_formats)
        b.pack(side="right")
        Tooltip(b, "Download exactly these formats. Select one video-only and one audio-only format "
                   "(Ctrl+click) to merge them.")
        ttk.Button(t, text="Back to automatic", style="Small.TButton",
                   command=lambda: (self.v["custom_format"].set(""), self.v["quality"].set("Best available"))
                   ).pack(side="right", padx=6)
        holder = tk.Frame(f, bg=C["card"])
        holder.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        cols = ("id", "type", "ext", "res", "fps", "vcodec", "acodec", "bitrate", "size", "note")
        self.ftree = ttk.Treeview(holder, columns=cols, show="headings", selectmode="extended")
        for col, text, w, anchor in (("id", "ID", 70, "w"), ("type", "Contains", 110, "w"), ("ext", "Ext", 55, "w"),
                                     ("res", "Resolution", 100, "w"), ("fps", "FPS", 50, "e"),
                                     ("vcodec", "Video codec", 120, "w"), ("acodec", "Audio codec", 110, "w"),
                                     ("bitrate", "Bitrate", 85, "e"), ("size", "Size", 85, "e"),
                                     ("note", "Note", 140, "w")):
            self.ftree.heading(col, text=text, anchor=anchor)
            self.ftree.column(col, width=w, minwidth=40, anchor=anchor, stretch=col == "note")
        self.ftree.tag_configure("video", foreground=C["blue"])
        self.ftree.tag_configure("audio", foreground=C["green"])
        self.ftree.tag_configure("both", foreground=C["text"])
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.ftree.yview)
        self.ftree.configure(yscrollcommand=sb.set)
        self.ftree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.ftree.bind("<Double-1>", lambda _e: self.use_selected_formats())
        return f

    def build_log_tab(self, nb):
        f = tk.Frame(nb, bg=C["card"])
        t = self.toolbar(f)
        label(t, "Everything yt-dlp reports, for every download", fg="muted", font="small").pack(side="left")
        self.autoscroll = tk.BooleanVar(value=True)
        ttk.Button(t, text="Clear", style="Small.TButton", command=self.clear_log).pack(side="right", padx=(6, 0))
        ttk.Button(t, text="Copy all", style="Small.TButton", command=self.copy_log).pack(side="right", padx=(6, 0))
        ttk.Checkbutton(t, text="Follow new output", variable=self.autoscroll).pack(side="right", padx=10)
        holder = tk.Frame(f, bg=C["card"])
        holder.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        self.log = tk.Text(holder, bg=C["bg"], fg=C["text"], font=F["mono"], relief="flat", highlightthickness=0,
                           wrap="word", padx=12, pady=10, state="disabled", selectbackground=C["accent_d"],
                           spacing1=1, spacing3=1)
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        self.log.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        for tag, color in (("err", "red"), ("warn", "amber"), ("ok", "green"), ("cmd", "accent"), ("tag", "dim"),
                           ("info", "blue"), ("muted", "muted")):
            self.log.tag_configure(tag, foreground=C[color])
        return f

    def build_history_tab(self, nb):
        f = tk.Frame(nb, bg=C["card"])
        t = self.toolbar(f)
        self.h_info = label(t, "", fg="muted", font="small")
        self.h_info.pack(side="left")
        for text, cmd in (("Clear history", self.clear_history), ("Remove", self.history_remove),
                          ("Download again", self.history_again), ("Continue recording", self.history_continue),
                          ("Show in folder", self.history_reveal),
                          ("Open", self.history_open)):
            ttk.Button(t, text=text, style="Small.TButton", command=cmd).pack(side="right", padx=(6, 0))
        holder = tk.Frame(f, bg=C["card"])
        holder.pack(fill="both", expand=True, padx=14, pady=(0, 14))
        cols = ("date", "title", "format", "size", "where")
        self.htree = ttk.Treeview(holder, columns=cols, show="headings", selectmode="extended")
        for col, text, w, stretch in (("date", "Finished", 140, False), ("title", "Title", 340, True),
                                      ("format", "Format", 150, False), ("size", "Size", 90, False),
                                      ("where", "Folder", 260, True)):
            self.htree.heading(col, text=text, anchor="w")
            self.htree.column(col, width=w, anchor="e" if col == "size" else "w", stretch=stretch)
        self.htree.tag_configure("missing", foreground=C["dim"])
        sb = ttk.Scrollbar(holder, orient="vertical", command=self.htree.yview)
        self.htree.configure(yscrollcommand=sb.set)
        self.htree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.htree.bind("<Double-1>", lambda _e: self.history_open())
        return f

    def build_footer(self):
        f = tk.Frame(self, bg=C["surface"], padx=20, pady=12)
        f.columnconfigure(3, weight=1)
        self.start_btn = ttk.Button(f, text="▶  Start", style="Accent.TButton", command=self.start_queue)
        self.start_btn.grid(row=0, column=0, rowspan=2)
        Tooltip(self.start_btn, "Start (or resume) downloading everything in the queue")
        self.stop_btn = ttk.Button(f, text="■  Stop", style="Danger.TButton", command=self.stop_queue)
        self.stop_btn.grid(row=0, column=1, rowspan=2, padx=(8, 20))
        Tooltip(self.stop_btn, "Pause all downloads. Partly downloaded files are kept and resume when you "
                               "press Start again.")
        self.f_state = label(f, "Idle", font="h3")
        self.f_state.grid(row=0, column=2, sticky="w", padx=(0, 20))
        self.f_counts = label(f, "", fg="muted", font="small")
        self.f_counts.grid(row=1, column=2, sticky="w", padx=(0, 20))
        mid = tk.Frame(f, bg=C["surface"])
        mid.grid(row=0, column=3, rowspan=2, sticky="ew")
        mid.columnconfigure(0, weight=1)
        self.f_bar = ttk.Progressbar(mid, style="Accent.Horizontal.TProgressbar", maximum=100)
        self.f_bar.grid(row=0, column=0, sticky="ew")
        self.f_pct = label(mid, "", fg="muted", font="small")
        self.f_pct.grid(row=1, column=0, sticky="w", pady=(4, 0))
        sp = tk.Frame(f, bg=C["surface"])
        sp.grid(row=0, column=4, rowspan=2, padx=(20, 0))
        self.f_speed = label(sp, "0 B/s", font="stat")
        self.f_speed.grid(row=0, column=1, sticky="e", padx=(12, 0))
        label(sp, "total speed", fg="dim", font="tiny").grid(row=1, column=1, sticky="e", padx=(12, 0))
        self.spark = tk.Canvas(sp, width=190, height=40, bg=C["surface"], highlightthickness=0)
        self.spark.grid(row=0, column=0, rowspan=2)
        Tooltip(self.spark, "Combined download speed over the last 45 seconds")
        return f

    # ------------------------------------------------------- info/preview ---
    def on_url_change(self):
        text = self.url_var.get()
        if text:
            self.url_ph.place_forget()
        else:
            self.url_ph.place(x=13, rely=0.5, anchor="w")
        if getattr(self, "_url_job", None):
            self.after_cancel(self._url_job)
        urls = self.entry_urls()
        if urls and self.v["auto_fetch"].get():
            self._url_job = self.after(700, self.fetch_info)

    def entry_urls(self):
        return [u for u in self.url_var.get().split() if looks_like_url(u)]

    def base_cmd(self):
        exe = self.v["ytdlp_path"].get().strip() or deps.default_ytdlp()
        # Windows consoles default to a legacy code page; make titles and paths come through intact.
        return [exe, "--encoding", "utf-8"] if osutil.IS_WIN else [exe]

    def fetch_info(self, force=False):
        urls = self.entry_urls()
        if not urls:
            if force:
                self.toast("Paste a link first.", "warn")
            return
        url = urls[0]
        key = (url, self.v["playlist"].get())
        if key in self.info_cache and not force:
            self.show_info(self.info_cache[key], url)
            return
        self.fetch_token += 1
        tok = self.fetch_token
        self.draw_thumb_placeholder("Fetching preview…", "muted")
        self.badge.configure(text="LOOKING UP", fg=C["blue"])
        self.p_title.configure(text="Fetching details…")
        self.p_sub.configure(text=url)
        for v in self.stats.values():
            v.configure(text="…")
        cmd = self.base_cmd() + ["-J", "--flat-playlist", "--no-warnings",
                                 "--yes-playlist" if key[1] else "--no-playlist"]
        js = find_js_runtime()
        if js:
            cmd += ["--js-runtimes", js]
        cookies = self.choice_maps["cookies"].get(self.v["cookies"].get(), "")
        if cookies:
            cmd += ["--cookies-from-browser", cookies]
        cmd += ["--", url]
        self.log_line(f"Looking up {url}", "info")

        def work():
            try:
                p = osutil.run(cmd, capture_output=True, text=True, timeout=180, errors="replace")
                if p.returncode == 0 and p.stdout.strip():
                    self.msgs.put(("info", tok, key, json.loads(p.stdout), None))
                else:
                    err = next((l for l in p.stderr.splitlines() if l.startswith("ERROR")), p.stderr.strip()[-300:])
                    self.msgs.put(("info", tok, key, None, err or "yt-dlp could not read this link"))
            except Exception as e:  # noqa: BLE001
                self.msgs.put(("info", tok, key, None, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def on_info(self, tok, key, data, err):
        if data:
            self.info_cache[key] = data
        if tok != self.fetch_token:
            return
        if err:
            self.cur_info = None
            self.badge.configure(text="COULDN'T READ LINK", fg=C["red"])
            self.p_title.configure(text="No preview available")
            self.p_sub.configure(text=err.replace("ERROR: ", ""))
            self.draw_thumb_placeholder("No preview", "dim")
            for v in self.stats.values():
                v.configure(text="—")
            self.log_line(err, "err")
            return
        self.show_info(data, key[0])

    def show_info(self, d, url):
        self.cur_info = d
        is_pl = d.get("_type") == "playlist"
        entries = [e for e in (d.get("entries") or []) if e]
        title = d.get("title") or url
        who = d.get("uploader") or d.get("channel") or d.get("playlist_uploader") or d.get("uploader_id") or ""
        site = d.get("extractor_key") or d.get("extractor") or ""
        self.p_title.configure(text=title)
        self.p_sub.configure(text=" · ".join(x for x in (who, site) if x) or url)
        S = self.stats
        if is_pl:
            count = d.get("playlist_count") or len(entries)
            total = sum(e.get("duration") or 0 for e in entries)
            self.badge.configure(text=f"PLAYLIST · {count} ITEMS", fg=C["accent"])
            S["Duration"].configure(text=human_time(total) if total else "—")
            S["Views"].configure(text=human_count(d.get("view_count")))
            S["Uploaded"].configure(text=human_date(d.get("modified_date") or d.get("upload_date")))
            S["Likes"].configure(text="—")
            S["Best quality"].configure(text="Varies per video")
            S["Formats"].configure(text="Per video")
            S["Type"].configure(text=f"Playlist ({count})")
            self.log_line(f"Found playlist '{title}' with {count} items", "ok")
        else:
            live = d.get("is_live") or d.get("live_status") == "is_live"
            self.badge.configure(text="● LIVE NOW" if live else (site.upper() or "VIDEO"),
                                 fg=C["red"] if live else C["accent"])
            S["Duration"].configure(text="Live" if live else human_time(d.get("duration")))
            S["Views"].configure(text=human_count(d.get("view_count")))
            S["Uploaded"].configure(text=human_date(d.get("upload_date")))
            S["Likes"].configure(text=human_count(d.get("like_count")))
            fm = [f for f in d.get("formats") or [] if f.get("vcodec") not in (None, "none")]
            if fm:
                top = max(fm, key=lambda f: (f.get("height") or 0, f.get("fps") or 0))
                fps = int(top.get("fps") or 0)
                S["Best quality"].configure(text=f"{top.get('height') or '?'}p{fps if fps > 30 else ''}"
                                            + (" HDR" if (top.get("dynamic_range") or "SDR") != "SDR" else ""))
            else:
                S["Best quality"].configure(text="Audio only" if d.get("formats") else "—")
            S["Formats"].configure(text=str(len(d.get("formats") or [])))
            S["Type"].configure(text="Live stream" if live else "Single video")
            self.log_line(f"Found '{title}' ({human_time(d.get('duration'))})", "ok")
        self.update_estimate()
        self.fill_formats(d)
        thumb = self.pick_thumb(d) or (self.pick_thumb(entries[0]) if entries else None)
        if thumb:
            self.load_thumb(thumb)
        else:
            self.draw_thumb_placeholder("No thumbnail", "dim")

    @staticmethod
    def pick_thumb(d):
        thumbs = [t for t in d.get("thumbnails") or [] if t.get("url")]
        sized = [t for t in thumbs if t.get("width") and t["width"] <= 1280]
        if sized:
            return max(sized, key=lambda t: t["width"])["url"]
        if d.get("thumbnail"):
            return d["thumbnail"]
        return thumbs[-1]["url"] if thumbs else None

    def load_thumb(self, url):
        tok = self.fetch_token
        W, H = self.TW, self.TH

        def work():
            png = None
            if Image:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
                    raw = urllib.request.urlopen(req, timeout=15).read()
                    im = Image.open(io.BytesIO(raw)).convert("RGB")
                    scale = max(W / im.width, H / im.height)
                    im = im.resize((max(W, int(im.width * scale)), max(H, int(im.height * scale))))
                    left, top = (im.width - W) // 2, (im.height - H) // 2
                    im = im.crop((left, top, left + W, top + H))
                    bg = Image.new("RGB", (W, H), C["card"])
                    mask = Image.new("L", (W, H), 0)
                    ImageDraw.Draw(mask).rounded_rectangle((0, 0, W - 1, H - 1), 12, fill=255)
                    bg.paste(im, (0, 0), mask)
                    buf = io.BytesIO()
                    bg.save(buf, "PNG")
                    png = buf.getvalue()
                except Exception:  # noqa: BLE001
                    png = None
            if png is None and shutil.which("ffmpeg"):
                try:
                    vf = f"scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
                    p = osutil.run(["ffmpeg", "-loglevel", "error", "-i", url, "-vf", vf, "-frames:v", "1",
                                        "-f", "image2pipe", "-vcodec", "png", "-"], capture_output=True, timeout=30)
                    png = p.stdout or None
                except Exception:  # noqa: BLE001
                    png = None
            self.msgs.put(("thumb", tok, png))

        threading.Thread(target=work, daemon=True).start()

    def on_thumb(self, tok, png):
        if tok != self.fetch_token:
            return
        if not png:
            self.draw_thumb_placeholder("Thumbnail unavailable")
            return
        try:
            self.thumb_img = tk.PhotoImage(data=base64.b64encode(png).decode())
        except tk.TclError:
            self.draw_thumb_placeholder("Thumbnail unavailable")
            return
        self.thumb.delete("all")
        self.thumb.create_image(0, 0, image=self.thumb_img, anchor="nw")

    def update_estimate(self):
        if not hasattr(self, "stats"):
            return
        d = self.cur_info
        if not d or d.get("_type") == "playlist" or not d.get("formats"):
            self.stats["Estimated size"].configure(text="—" if not d else "Varies")
            return
        s = self.snapshot()
        fmts = [f for f in d["formats"] if f.get("ext") != "mhtml" and f.get("protocol") != "mhtml"]
        dur = d.get("duration") or 0

        def size(f):
            return f.get("filesize") or f.get("filesize_approx") or ((f.get("tbr") or 0) * dur * 125)

        vids = [f for f in fmts if f.get("vcodec") not in (None, "none")]
        auds = [f for f in fmts if f.get("acodec") not in (None, "none") and f.get("vcodec") in (None, "none")]
        best_a = max(auds, key=lambda f: f.get("abr") or f.get("tbr") or 0) if auds else None
        total = 0
        cf = s["custom_format"]
        if s["quality"].startswith("Custom") and cf and s["mode"] == "Video":
            byid = {f.get("format_id"): f for f in fmts}
            total = sum(size(byid[i]) for i in cf.split("+") if i in byid)
        elif s["mode"] == "Audio":
            kb = {"320K": 320, "256K": 256, "192K": 192, "128K": 128}.get(s["abr"])
            if s["afmt"] == "WAV":
                total = dur * 1411 * 125
            elif s["afmt"] == "FLAC":
                total = dur * 850 * 125
            elif kb and not s["afmt"].startswith("Original"):
                total = dur * kb * 125
            elif best_a:
                total = size(best_a)
        else:
            m = re.match(r"(\d+)p", s["quality"])
            limit = int(m.group(1)) if m else 99999
            cand = [f for f in vids if (f.get("height") or 0) <= limit] or vids
            codec = {"H.264": "avc", "VP9": "vp", "AV1": "av01"}.get(s["codec"].split(" ")[0])
            if codec:
                cand = [f for f in cand if (f.get("vcodec") or "").startswith(codec)] or cand
            if cand:
                v = max(cand, key=lambda f: (f.get("height") or 0, f.get("fps") or 0, f.get("tbr") or 0))
                total = size(v)
                if v.get("acodec") in (None, "none") and best_a:
                    total += size(best_a)
        self.stats["Estimated size"].configure(text=f"≈ {human_bytes(total)}" if total else "Unknown")

    def fill_formats(self, d):
        self.ftree.delete(*self.ftree.get_children())
        if d.get("_type") == "playlist":
            self.f_info.configure(text="This is a playlist. Formats differ per video, so preview a single video "
                                       "to choose formats by hand.")
            return
        fmts = [f for f in d.get("formats") or [] if f.get("ext") != "mhtml"]
        dur = d.get("duration") or 0
        for f in reversed(fmts):
            v, a = f.get("vcodec") or "none", f.get("acodec") or "none"
            kind = "both" if v != "none" and a != "none" else ("video" if v != "none" else "audio")
            size = f.get("filesize") or f.get("filesize_approx") or ((f.get("tbr") or 0) * dur * 125)
            res = f.get("resolution") or (f"{f.get('width')}x{f.get('height')}" if f.get("height") else "")
            self.ftree.insert("", "end", iid=f.get("format_id"), tags=(kind,), values=(
                f.get("format_id"), {"both": "Video + audio", "video": "Video only", "audio": "Audio only"}[kind],
                f.get("ext", ""), "audio only" if kind == "audio" else res,
                int(f["fps"]) if f.get("fps") else "", "" if v == "none" else v.split(".")[0],
                "" if a == "none" else a.split(".")[0],
                f"{int(f['tbr'])}k" if f.get("tbr") else "", human_bytes(size) if size else "",
                f.get("format_note") or ""))
        self.f_info.configure(text=f"{len(fmts)} formats for “{d.get('title', '')[:60]}”. Blue = video only, "
                                   f"green = audio only. Double-click or select and press Use selected.")

    def use_selected_formats(self):
        sel = list(self.ftree.selection())
        if not sel:
            self.toast("Select one or two formats first.", "warn")
            return
        if len(sel) > 2:
            self.toast("Pick at most two formats: one video and one audio.", "warn")
            return
        kinds = {i: self.ftree.item(i, "tags")[0] for i in sel}
        if len(sel) == 2:
            vid = [i for i in sel if kinds[i] in ("video", "both")]
            aud = [i for i in sel if kinds[i] == "audio"]
            if not vid or not aud:
                self.toast("To merge, choose one format with video and one that is audio only.", "warn")
                return
            spec = f"{vid[0]}+{aud[0]}"
        else:
            spec = sel[0]
            if kinds[spec] == "video":
                self.toast("That format has no sound; the best audio will be added automatically.", "info")
                spec = f"{spec}+ba"
        if all(kinds[i] == "audio" for i in sel):
            self.v["mode"].set("Audio")
            self.v["afmt"].set("Original (no conversion)")
        else:
            self.v["mode"].set("Video")
        self.v["custom_format"].set(spec)
        self.v["quality"].set("Custom (Formats tab)")
        self.toast(f"Custom format set: {spec}", "ok")

    # ------------------------------------------------------- build args ----
    def build_args(self, url, s, clean=False):
        cm = self.choice_maps
        a = self.base_cmd()
        if not clean:
            a += ["--newline", "--color", "never", "--no-quiet", "--progress-template", DL_TEMPLATE,
                  "--progress-template", PP_TEMPLATE, "--print", TITLE_PRINT, "--print", FILE_PRINT]
        from_start = s["live_start"] and bool(FROM_START_SITES.match(url))
        rewind = s["live_start"] and not from_start
        if rewind or not clean:
            a += ["--downloader-args", FFMPEG_REWIND if rewind else FFMPEG_QUIET]
        js = find_js_runtime()
        if js and not clean:
            a += ["--js-runtimes", js]
        a += ["-P", s["outdir"]]

        tmpl = NAME_STYLES.get(s["name_style"], "%(title)s.%(ext)s")
        playlist_link = s["playlist"] and (is_playlist_url(url) or self.is_cached_playlist(url))
        if playlist_link:
            head, _, tail = tmpl.rpartition("/")
            if s["pl_number"]:
                tail = "%(playlist_index&{} - |)s" + tail
            tmpl = (head + "/" if head else "") + tail
            if s["pl_folder"]:
                tmpl = "%(playlist_title,playlist_id|Playlist)s/" + tmpl
        a += ["-o", tmpl]

        audio = s["mode"] == "Audio"
        custom = s["custom_format"] if s["quality"].startswith("Custom") else ""
        if audio:
            a += ["-f", custom or "ba/b", "-x"]
            if not s["afmt"].startswith("Original"):
                a += ["--audio-format", s["afmt"].lower()]
                kb = s["abr"] if s["abr"][0].isdigit() else "0"
                if s["afmt"] not in ("FLAC", "WAV"):
                    a += ["--audio-quality", kb]
        else:
            if custom:
                a += ["-f", custom]
            else:
                a += ["-f", "bv*+ba/b"]
                sort = []
                m = re.match(r"(\d+)p", s["quality"])
                if m:
                    sort.append(f"res:{m.group(1)}")
                codec = {"H.264": "vcodec:h264", "VP9": "vcodec:vp9", "AV1": "vcodec:av01"}.get(s["codec"].split(" ")[0])
                if codec:
                    sort.append(codec)
                if s["container"] == "MP4":
                    sort.append("ext:mp4:m4a")
                elif s["container"] == "WEBM":
                    sort.append("ext:webm:webm")
                if sort:
                    a += ["-S", ",".join(sort)]
            if s["container"] == "WEBM":
                # WEBM can't hold H.264 or AAC, which many sites and most live streams use, and forcing it
                # fails after the download. Those are kept as MKV or in the format they came in.
                a += ["--merge-output-format", "webm/mkv"]
            elif s["container"] != "Auto":
                a += ["--merge-output-format", s["container"].lower(), "--remux-video", s["container"].lower()]

        a.append("--yes-playlist" if s["playlist"] else "--no-playlist")
        if s["pl_items"].strip():
            a += ["-I", s["pl_items"].strip()]
        elif s["pl_reverse"]:
            a += ["-I", "::-1"]
        if s["archive"]:
            a += ["--download-archive", str(ARCHIVE_FILE)]

        embed_subs = s["embed_subs"] and not audio
        if s["subs"] or s["autosubs"] or embed_subs:
            if s["subs"] or embed_subs and not s["autosubs"]:
                a.append("--write-subs")
            if s["autosubs"]:
                a.append("--write-auto-subs")
            a += ["--sub-langs", cm["sub_langs"].get(s["sub_langs"], "en.*")]
            if s["srt"]:
                a += ["--convert-subs", "srt"]
            if embed_subs:
                a.append("--embed-subs")

        for key, flag in (("embed_meta", "--embed-metadata"), ("embed_thumb", "--embed-thumbnail"),
                          ("embed_chapters", "--embed-chapters"), ("write_thumb", "--write-thumbnail"),
                          ("write_desc", "--write-description"), ("write_info", "--write-info-json"),
                          ("restrict", "--restrict-filenames"), ("overwrite", "--force-overwrites"),
                          ("keep", "-k"), ("split_chapters", "--split-chapters"), ("mtime", "--mtime"),
                          ("ipv4", "--force-ipv4")):
            if s[key]:
                a.append(flag)
        if from_start:
            a.append("--live-from-start")
        if s["write_comments"]:
            a += ["--write-comments"] + ([] if s["write_info"] else ["--write-info-json"])

        cats = [k for k, _l, _d in SB_CATS if s["sb_" + k]]
        if s["sb_remove"] and cats:
            a += ["--sponsorblock-remove", ",".join(cats)]
        if s["sb_mark"]:
            a += ["--sponsorblock-mark", ",".join(cats) if cats else "all"]

        if s["section"] and (s["section_start"].strip() or s["section_end"].strip()):
            a += ["--download-sections", f"*{s['section_start'].strip() or '0'}-{s['section_end'].strip() or 'inf'}"]
            if s["keyframes"]:
                a.append("--force-keyframes-at-cuts")

        for key, flag in (("rate", "-r"), ("sleep", "--sleep-interval"), ("cookies", "--cookies-from-browser"),
                          ("live_wait", "--wait-for-video")):
            val = cm[key].get(s[key], "")
            if val:
                a += [flag, val]
        frags = max(1, min(16, int(s["fragments"] or 1)))
        if frags > 1:
            a += ["-N", str(frags)]
        if int(s["retries"]) != 10:
            a += ["-R", str(max(0, int(s["retries"])))]
        if s["proxy"].strip():
            a += ["--proxy", s["proxy"].strip()]
        a += ["--", url]
        return a

    def is_cached_playlist(self, url):
        return any(k[0] == url and d.get("_type") == "playlist" for k, d in self.info_cache.items())

    @staticmethod
    def summary(s):
        custom = s["custom_format"] if s["quality"].startswith("Custom") else ""
        if s["mode"] == "Audio":
            fmt = "original" if s["afmt"].startswith("Original") else s["afmt"]
            br = "" if s["afmt"] in ("FLAC", "WAV") or s["afmt"].startswith("Original") else \
                (" · " + (s["abr"] if s["abr"][0].isdigit() else "best"))
            return f"Audio · {custom or fmt}{br}"
        if custom:
            return f"Video · {custom}"
        q = s["quality"].split(" ")[0].replace("Best", "best")
        cont = "" if s["container"] == "Auto" else " · " + s["container"]
        return f"Video · {q}{cont}"

    def validate(self, s):
        if not shutil.which(self.base_cmd()[0]) and not os.path.isfile(self.base_cmd()[0]):
            return "yt-dlp was not found. Install it or set its path in Options → App behaviour."
        if s["quality"].startswith("Custom") and not s["custom_format"]:
            return "Custom quality is selected but no format was picked on the Formats tab."
        if s["section"] and not (time_ok(s["section_start"]) and time_ok(s["section_end"])):
            return "Clip times should look like 90, 1:30 or 0:01:30."
        try:
            os.makedirs(s["outdir"], exist_ok=True)
        except OSError as e:
            return f"Can't use the download folder: {e}"
        return None

    def update_command_preview(self):
        self._preview_job = None
        s = self.snapshot()
        urls = self.entry_urls()
        try:
            cmd = self.build_args(urls[0] if urls else "<link>", s, clean=True)
        except (tk.TclError, ValueError, KeyError):
            return
        cmd[0] = "yt-dlp"
        self.cmd_text.configure(state="normal")
        self.cmd_text.delete("1.0", "end")
        self.cmd_text.insert("1.0", shlex.join(cmd))
        self.cmd_text.configure(state="disabled")

    def copy_command(self):
        self.clipboard_clear()
        self.clipboard_append(self.cmd_text.get("1.0", "end").strip())
        self.toast("Command copied to clipboard.", "ok")

    def reset_options(self):
        if not messagebox.askyesno(APP, "Reset every option on this tab to its default?"):
            return
        for _c, _t, _s, items in OPTION_GROUPS:
            for it in items:
                if it["kind"] == "sbcats":
                    for key, _l, d in SB_CATS:
                        self.v["sb_" + key].set(d)
                else:
                    self.v[it["key"]].set(it["default"])
        self.toast("Options reset to defaults.", "ok")

    # ------------------------------------------------------------ queue ----
    def add_from_entry(self):
        urls = self.entry_urls()
        if not urls:
            self.toast("That doesn't look like a link. Links start with http:// or https://", "warn")
            return
        if self.add_urls(urls):
            self.url_var.set("")

    def add_urls(self, urls):
        s = self.snapshot()
        err = self.validate(s)
        if err:
            self.toast(err, "err")
            return False
        added = dup = 0
        summary = self.summary(s)
        for u in urls:
            if any(j.url == u and j.summary == summary and j.status not in ("Done", "Failed", "Partial")
                   for j in self.jobs):
                dup += 1
                continue
            info = self.info_cache.get((u, s["playlist"]))
            job = Job(u, self.build_args(u, s), summary, info.get("title") if info else None, s["outdir"],
                      int(self.choice_maps["live_limit"].get(s["live_limit"]) or 0))
            self.jobs.append(job)
            job.iid = self.tree.insert("", "end", values=self.row(job), tags=(job.status,))
            self.log_line(f"Queued #{job.id}: {job.title}", "muted")
            added += 1
        if added:
            msg = f"Added {added} item{'s' if added > 1 else ''} to the queue" if added > 1 else \
                f"Added “{self.jobs[-1].title[:60]}”"
            self.toast(msg + (f" ({dup} already queued)" if dup else ""), "ok")
            self.nb.select(self.tab_queue)
            if s["auto_start"]:
                self.start_queue()
        elif dup:
            self.toast("That link is already queued with these settings.", "warn")
        if not shutil.which("ffmpeg"):
            self.toast("ffmpeg isn't installed, so merging and audio conversion will fail.", "warn")
        self.refresh_queue_meta()
        return added > 0

    def row(self, j):
        sym, _c = STATUS_STYLE.get(j.status, ("", ""))
        if j.held and j.status == "Paused":
            status = "Paused by you"
        elif j.status == "Downloading":
            status = "Downloading " + j.stream_kind if j.stream_kind else "Downloading"
            if j.pl_count > 1:
                status = f"Item {j.pl_index}/{j.pl_count} · {j.stream_kind or 'downloading'}"
            if j.live:
                status = "Saving recording" if j.stop_requested else "Recording live"
        elif j.status == "Processing":
            status = j.phase
        elif j.status == "Done" and j.note:
            status = j.note
        else:
            status = j.status
        prog = "" if j.status == "Queued" else f"{bar(j.pct)}  {j.pct:3.0f}%"
        if j.live and j.status == "Downloading":
            prog = j.captured
        if j.step == "checking":
            status, prog = ("Reconnecting" if j.tries else "Checking stream"), j.captured
        active = j.status == "Downloading"
        return (j.title, j.summary, f"{sym}  {status}", prog, j.size_text(),
                f"{human_bytes(j.speed)}/s" if active and j.speed else "—",
                human_time(j.eta) if active and j.eta is not None else "—")

    def refresh_row(self, j):
        if j.iid and self.tree.exists(j.iid):
            self.tree.item(j.iid, values=self.row(j), tags=(j.status,))

    def start_queue(self):
        if not any(j.status in ("Queued", "Paused") for j in self.jobs):
            if not self.running:
                self.toast("Nothing waiting in the queue.", "info")
            return
        if not self.running:
            self.running = True
            self.run_started = time.time()
            for j in self.jobs:
                if j.status == "Paused" and not j.held:
                    j.phase = "Waiting to resume"
            self.log_line("Queue started", "info")
        self.schedule()

    def stop_queue(self):
        active = [j for j in self.jobs if j.active]
        self.running = False
        if active and all(j.saving for j in active):
            if messagebox.askyesno(APP, "Still saving the recording. Long ones can take several minutes.\n\n"
                                        "Force it to stop? The saved file may be unusable."):
                for j in active:
                    self.kill_job(j)
            return
        for j in active:
            self.stop_job(j)
        if any(j.live for j in active):
            self.toast("Stopping. Live recordings are being saved, which can take a few minutes.", "info")
        elif active:
            self.toast(f"Paused {len(active)} download{'s' if len(active) > 1 else ''}. Press Start to resume.", "info")
        if active:
            self.log_line("Queue paused", "warn")

    def stop_job(self, j, hold=False):
        j.held = hold or j.held
        if j.step:  # not recording at this moment, so just finish with what there is
            if not j.stop_requested:
                j.stop_requested = True
                self.finish_live(j)
            return
        if not j.proc:
            if j.status == "Queued" and hold:
                j.status, j.phase = "Paused", "Paused by you"
                self.refresh_row(j)
            return
        if j.saving:  # a second interrupt would break the file being written
            return
        j.stop_requested = True
        j.phase = "Saving the recording…" if j.live else "Stopping…"
        if j.waiting:  # yt-dlp takes an interrupt here as "check again now"
            osutil.kill(j.proc)
            return
        osutil.interrupt(j.proc)
        if j.live:  # converting hours of video takes a while, so there is no time limit
            return
        proc = j.proc
        self.after(6000, lambda: osutil.kill(proc))

    @staticmethod
    def kill_job(j):
        for proc in [j.proc, j.join_proc, *j.detached]:
            if proc:
                osutil.kill(proc)

    def schedule(self):
        if not self.running:
            return
        active = sum(1 for j in self.jobs if j.active)
        slots = self.int_var("parallel", 2, 1, 6) - active
        for j in self.jobs:
            if slots <= 0:
                break
            if j.status in ("Queued", "Paused") and not j.held and not j.active:
                self.launch(j)
                slots -= 1
        if not any(j.active for j in self.jobs) and not any(
                j.status in ("Queued", "Paused") and not j.held for j in self.jobs):
            self.running = False
            self.queue_finished()

    def queue_finished(self):
        ended = [j for j in self.jobs if j.ended and j.ended >= self.run_started]
        done = sum(1 for j in ended if j.status == "Done")
        failed = sum(1 for j in ended if j.status in ("Failed", "Partial"))
        if not ended:
            return
        msg = f"Queue finished: {done} done" + (f", {failed} with problems" if failed else "")
        self.toast(msg, "ok" if not failed else "warn")
        self.log_line(msg, "ok" if not failed else "warn")
        if self.v["notify"].get() and len(ended) > 1:
            self.notify("Queue finished", msg)

    def launch(self, j, part_args=None):
        """Start yt-dlp for a job, or with part_args for the next part of a live recording."""
        args = part_args or j.args
        resumed = j.status == "Paused" or bool(part_args)
        keep_files = j.files if resumed else []
        keep = (j.log, j.started, j.rec_started, j.captured, j.warnings)
        j.reset()
        j.files = keep_files
        j.status, j.phase, j.started = "Starting", "Connecting to the site…", time.time()
        if part_args:
            j.log, j.started, j.rec_started, j.captured, j.warnings = keep
            j.live, j.phase, j.step = True, "Continuing the recording…", ""
            j.size_acc = sum(p.size for p in j.parts)
        else:
            j.new_recording()
            j.start_seq = 0 if FFMPEG_REWIND in args else None
        self.log_line(f"#{j.id} ▶ {'Resuming' if resumed else 'Starting'}: {j.title}", "cmd")
        self.log_line("   " + shlex.join(["yt-dlp"] + [x for x in args[1:] if "@@" not in x]), "tag")
        try:
            j.proc = osutil.popen_job(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, bufsize=1,
                                      encoding="utf-8", errors="replace")
        except OSError as e:
            j.status, j.error, j.phase, j.ended = "Failed", str(e), f"Couldn't start yt-dlp: {e}", time.time()
            j.step = ""
            self.log_line(j.phase, "err")
            self.refresh_row(j)
            return
        proc, began = j.proc, []
        j.began = began

        def reader():
            for line in proc.stdout:
                if line.startswith("[download] Destination:"):
                    # Noted here because a busy window can get to the line seconds later, and resuming
                    # a live stream after an outage depends on it.
                    began.append(time.time())
                self.msgs.put(("line", j, proc, line.rstrip("\r\n")))
            self.msgs.put(("exit", j, proc, proc.wait()))

        threading.Thread(target=reader, daemon=True).start()
        self.refresh_row(j)

    def handle_line(self, j, line):
        if line.startswith(P_DL):
            f = line[len(P_DL):].split(SEP)
            if len(f) < 9:
                return
            done, tot, est, spd, eta, fi, fc, vc, ac = f
            d, t = to_float(done), to_float(tot) or to_float(est)
            if d is not None and t:
                j.stream_pct = min(100.0, d / t * 100)
            elif to_float(fi) and to_float(fc):
                j.stream_pct = min(100.0, to_float(fi) / to_float(fc) * 100)
            j.total, j.speed, j.eta = t, to_float(spd), to_float(eta)
            j.rec_started = j.rec_started or time.time()
            hv, ha = vc not in ("none", "NA", ""), ac not in ("none", "NA", "")
            j.stream_kind = "video + audio" if hv and ha else ("video" if hv else ("audio" if ha else ""))
            j.status = "Downloading"
            j.phase = f"Downloading {j.stream_kind or 'data'} stream"
            if j.pl_count > 1:
                j.phase += f" · item {j.pl_index} of {j.pl_count}"
                j.pct = ((max(j.pl_index, 1) - 1) + j.stream_pct / 100) / j.pl_count * 100
            else:
                j.pct = j.stream_pct
            if j.live:
                j.pct = 0.0
                j.phase = "Saving the recording…" if j.stop_requested else "Recording live"
            return
        if line.startswith(P_PP) and j.live and j.captured_s and not j.stop_requested and j.pl_count <= 1:
            # ffmpeg has stopped recording, but maybe only because the connection dropped. Let this part be
            # saved in the background and find out, so as little as possible is missed.
            self.end_part(j, saving=True)
            return
        if line.startswith(P_PP):
            name, _, state = line[len(P_PP):].partition(SEP)
            j.status, j.speed, j.eta = "Processing", None, None
            j.phase = PP_NAMES.get(name.replace("FFmpeg", ""), re.sub(r"(?<!^)(?=[A-Z])", " ", name)) + \
                ("…" if state != "finished" else " ✓")
            self.add_job_log(j, f"[{name}] {state}", "muted")
            return
        if line.startswith(P_T):
            p = (line[len(P_T):].split(SEP) + [""] * 7)[:7]
            title, pl_title, idx, n, fmt, res, live = p
            j.live, j.waiting = live == "True" or bool(j.parts), False
            if j.parts:
                title = j.title
            if pl_title and pl_title != "NA" and n and n != "NA":
                if not j.named:
                    j.title = pl_title
                    j.named = True
                j.pl_index, j.pl_count = int(to_float(idx) or 0), int(to_float(n) or 0)
                j.current_item = title
            else:
                j.title, j.named = title, True
            j.formats = f"{fmt} ({res})" if res and res != "NA" else fmt
            if j.total:
                j.size_acc += j.total
                j.total = None
            self.add_job_log(j, f"Now downloading: {title}  [format {j.formats}]", "info")
            return
        if line.startswith(P_F):
            path = line[len(P_F):]
            j.files.append(path)
            self.add_job_log(j, f"Saved: {path}", "ok")
            return
        if m := FFMPEG_STATS.match(line):  # live streams: ffmpeg reports progress, yt-dlp doesn't
            size, at, rate, speed = m.groups()
            rate, speed = to_float(rate), to_float(speed)
            j.total, j.eta = int(size) * 1024, None
            j.speed = rate * 1000 / 8 * speed if rate and speed else None
            j.rec_started = j.rec_started or time.time()
            j.captured_s = clock_seconds(at)
            j.captured = human_time(j.captured_s + sum(p.captured or 0 for p in j.parts if not p.discard)) if j.live else at.split(".")[0]
            j.status = "Downloading"
            if not j.stop_requested:
                j.phase = f"{'Recording' if j.live else 'Downloading'} · {j.captured} captured"
            return
        if line.startswith("[wait] Remaining time"):  # once a second
            j.waiting = True
            j.phase = "Waiting for the stream to start · next check in " + line.rsplit(" ", 1)[-1]
            return
        if "Non-monotonic DTS" in line:  # harmless, and constant on some streams
            return
        if line.startswith("[wait]") or not line.strip():
            j.waiting = False
            if not line.strip():
                return
        if (m := SKIPPED_SEGMENT.search(line)) and j.live and j.failed_seq is None and not j.stop_requested:
            seq = int(m.group(1))
            j.seg_fails[seq] = j.seg_fails.get(seq, 0) + 1
            if j.seg_fails[seq] > 2:  # the connection was fine again each time, so the site has lost this piece
                j.gap = True
                self.add_job_log(j, "The site no longer has a piece of the stream, carrying on without it", "warn")
            else:
                # ffmpeg is about to carry on without this piece. Stop it there and fetch the piece again instead.
                j.failed_seq = seq
                self.add_job_log(j, "Connection problem. Stopping here to fetch the missing piece again.", "warn")
                osutil.interrupt(j.proc)
        if any(e in line for e in FROM_START_ERRORS):
            j.no_from_start = True
        tag = None
        if line.startswith("ERROR"):
            tag = "err"
            j.error = line.replace("ERROR: ", "", 1)
        elif line.startswith("WARNING"):
            tag = "warn"
            j.warnings += 1
        elif "has already been downloaded" in line:
            j.note = "Already downloaded"
        elif "has already been recorded in the archive" in line:
            j.note = "Skipped (in archive)"
        elif line.startswith("[download] Destination:"):
            if j.total:
                j.size_acc += j.total
                j.total = None
            j.streams += 1
            j.dest = line.split(":", 1)[1].strip()
        elif m := re.match(r"\[download\] Downloading item (\d+) of (\d+)", line):
            j.pl_index, j.pl_count = int(m.group(1)), int(m.group(2))
        elif m := re.match(r"\[download\] Downloading playlist: (.+)", line):
            if not j.named:
                j.title, j.named = m.group(1), True
        elif m := re.match(r"\[info\] .*Downloading (\d+) format\(s\): (.+)", line):
            j.formats = m.group(2)
        elif re.match(r"\[\w+\] .*(Extracting URL|Downloading webpage)", line) and j.status == "Starting":
            j.phase = "Reading video page…"
        elif "Solving JS challenges" in line and j.status == "Starting":
            j.phase = "Unlocking formats…"
        self.add_job_log(j, line, tag)

    def on_exit(self, j, rc):
        j.proc, j.ended, j.speed, j.eta = None, time.time(), None, None
        if j.no_from_start and rc and not j.files and not j.stop_requested and self.running:
            args = without_from_start(j.args)
            if args:
                self.log_line(f"#{j.id} " + ("Trying another way to record from the beginning" if FFMPEG_REWIND in args
                                            else "Can't start from the beginning here, so recording from now"), "warn")
                j.args = args
                self.launch(j)
                return
        if j.live and j.pl_count <= 1 and (j.captured_s or j.parts) and (j.files or not j.stop_requested or j.parts):
            self.end_part(j)
            return
        if j.stop_requested and j.live and j.files:
            self.live_done(j)
            return
        if j.stop_requested and not (j.live and j.error):
            j.status, j.phase = "Paused", "Paused by you" if j.held else "Paused, resumes when you press Start"
            self.log_line(f"#{j.id} ‖ Paused: {j.title}", "warn")
        elif rc == 0:
            j.status, j.pct = "Done", 100.0
            n = len(j.files)
            j.phase = j.note or (f"Finished · {n} file{'s' if n != 1 else ''} saved" if n else "Finished")
            self.log_line(f"#{j.id} ✓ Done: {j.title}  ({human_time(j.ended - j.started)})", "ok")
            self.add_history(j)
            if self.v["notify"].get():
                self.notify("Download finished", j.title)
        elif j.files:
            j.status = "Partial"
            j.phase = f"Finished with errors · {len(j.files)} files saved. {j.error}"
            self.log_line(f"#{j.id} ! Some items failed: {j.title}", "warn")
            self.add_history(j)
        else:
            j.status = "Failed"
            if j.live and j.rec_started and j.error:
                j.error += "  What was recorded is still in the download folder."
            j.phase = j.error or f"yt-dlp stopped with exit code {rc}. See the Log tab."
            self.log_line(f"#{j.id} ✕ Failed: {j.title}: {j.phase}", "err")
            self.toast(f"Failed: {j.title[:50]}\n{j.phase[:160]}", "err")
        self.refresh_row(j)
        self.schedule()

    # live recordings in parts ---------------------------------------------------
    def end_part(self, j, saving=False):
        """A stretch of recording is over. saving=True: yt-dlp is still converting it."""
        part = liveresume.Part("", j.start_seq, j.captured_s, (j.began or [None])[0], j.behind, j.failed_seq, j.total or 0)
        last = j.parts[-1] if j.parts else None
        # its very first piece failed, so all it holds comes after the gap and will be fetched again
        part.discard = bool(last) and part.failed_seq is not None and part.failed_seq == part.start_seq
        j.speed = j.eta = j.ended = None
        if j.captured_s:
            j.empty = 0
            j.parts.append(part)
            if saving:
                j.detached[j.proc] = part
            else:
                part.path = j.files[-1] if j.files else self.recover_part(j)
        else:
            j.empty += 1
            if last and part.failed_seq is not None:
                last.failed_seq = part.failed_seq
        dest, j.proc, j.files = j.dest, None, []
        part.dest = dest
        if j.stop_requested or not j.parts:
            self.finish_live(j)
        elif j.empty >= 5:
            j.incomplete = "The stream is still listed as live, but nothing more could be recorded"
            self.finish_live(j)
        else:
            j.step, j.status, j.tries, j.errors = "checking", "Starting", 0, 0
            j.phase = "Checking whether the stream is still going…"
            self.check_live(j, 3000 if j.empty else 0)
        self.refresh_row(j)

    @staticmethod
    def recover_part(j):
        """yt-dlp leaves a playable .part file behind when ffmpeg fails."""
        if j.dest and os.path.isfile(j.dest + ".part"):
            path = os.path.splitext(j.dest)[0] + ".ts"
            try:
                if not os.path.exists(path):
                    os.rename(j.dest + ".part", path)
                    return path
            except OSError:
                pass
        return ""

    def check_live(self, j, delay=0):
        j.check_id += 1
        check_id, part = j.check_id, next((p for p in reversed(j.parts) if not p.discard), j.parts[-1])

        def work():
            try:
                res = liveresume.check(j.args, part)
            except Exception as e:  # noqa: BLE001
                res = {"kind": "error", "why": str(e)}
            self.msgs.put(("live", j, check_id, res))

        def start():
            if j.step == "checking" and j.check_id == check_id:
                threading.Thread(target=work, daemon=True).start()

        self.after(delay, start)

    def on_live_checked(self, j, check_id, res):
        if j.step != "checking" or j.check_id != check_id:  # stopped meanwhile
            return
        kind = res["kind"]
        if kind in ("live", "tail"):
            j.start_seq, j.behind, j.tries = res["start_seq"], res["behind"], 0
            if res.get("gap"):
                j.gap = True
            number = len(j.parts) + 1 + j.empty
            args = liveresume.part_args(j.args, FFMPEG_QUIET, number, res.get("index"), res.get("seek"))
            self.add_job_log(j, "The stream is still going, continuing where the recording stopped" if kind == "live"
                             else "The stream has ended, fetching the part that was missed", "info")
            self.launch(j, args)
        elif kind == "ended":
            self.finish_live(j)
        elif kind == "waiting" and j.tries >= 360:  # half an hour
            j.incomplete = "The stream is still listed as live, but has had no new video for half an hour"
            self.finish_live(j)
        elif kind == "error" and j.errors >= 4:
            self.add_job_log(j, res["why"], "warn")
            j.incomplete = "The site stopped answering, so the end may be missing"
            self.finish_live(j)
        else:
            j.tries += 1
            j.errors += kind == "error"
            wait = 5 if kind == "waiting" or j.tries <= 24 else 30
            if kind == "waiting":
                j.phase = "Waiting for the stream to continue…"
            else:
                j.phase = f"Connection lost. What you have is safe. Trying again every {wait} seconds…"
                if j.tries == 1:
                    self.add_job_log(j, f"Waiting for the connection to come back ({res['why']})", "warn")
            self.check_live(j, wait * 1000)
        self.refresh_row(j)

    def on_detached_line(self, j, proc, line):
        if line.startswith(P_F):
            j.detached[proc].path = line[len(P_F):]
            self.add_job_log(j, f"Saved: {j.detached[proc].path}", "ok")
        elif line.startswith("ERROR"):
            self.add_job_log(j, line, "err")

    def on_detached_exit(self, j, proc):
        part = j.detached.pop(proc)
        if not part.path and os.path.isfile(part.dest):  # converting failed, but the original is still there
            part.path = part.dest
        if j.step == "saving":
            self.finish_live(j)

    def finish_live(self, j):
        """Nothing more to record: wait for parts still being saved, then join them."""
        j.live, j.status, j.speed, j.eta = True, "Processing", None, None
        if j.detached:
            j.step, j.phase = "saving", "Saving the recording…"
            self.refresh_row(j)
            return
        for p in j.parts:
            if p.discard and p.path:
                try:
                    os.remove(p.path)
                except OSError:
                    pass
        j.parts = [p for p in j.parts if not p.discard]
        parts = [p for p in j.parts if p.path and os.path.exists(p.path)]
        paths = [p.path for p in parts]
        if len(paths) < len(j.parts):
            j.incomplete = j.incomplete or "One part of the recording couldn't be saved"
        if len(paths) < 2:
            self.on_joined(j, paths, "")
            return
        j.step, j.phase = "joining", f"Joining {len(paths)} parts into one file…"
        self.add_job_log(j, j.phase, "info")
        self.refresh_row(j)

        def work():
            files, err = liveresume.join(paths, [p.keep for p in parts], lambda proc: setattr(j, "join_proc", proc))
            self.msgs.put(("joined", j, files, err))

        threading.Thread(target=work, daemon=True).start()

    def on_joined(self, j, files, err):
        j.step, j.join_proc, j.files, j.ended = "", None, files, time.time()
        if err:
            self.add_job_log(j, f"Couldn't join the parts, so they stay separate files: {err}", "warn")
        if files:
            self.live_done(j, f"{len(files)} separate parts" if len(files) > 1 else "")
        else:
            j.status = "Failed"
            j.phase = j.error or "The recording couldn't be saved. See the Log tab."
            self.log_line(f"#{j.id} ✕ Failed: {j.title}: {j.phase}", "err")
            self.toast(f"Failed: {j.title[:50]}\n{j.phase[:160]}", "err")
            self.refresh_row(j)
            self.schedule()

    def live_done(self, j, extra=""):
        stopped = j.stop_requested
        j.status, j.held, j.pct = "Partial" if j.incomplete else "Done", False, 100.0
        j.ended = j.ended or time.time()
        notes = ["Recording stopped and saved" if stopped else "The stream ended, recording saved", extra,
                 j.incomplete, "A piece is missing where the site no longer had it" if j.gap else ""]
        j.phase = " · ".join(n for n in notes if n)
        self.log_line(f"#{j.id} ✓ {j.phase}: {j.title}", "warn" if j.incomplete or j.gap else "ok")
        if j.history_entry in self.history:
            self.history.remove(j.history_entry)
        self.add_history(j)
        if self.v["notify"].get():
            self.notify("Recording saved", j.title)
        self.refresh_row(j)
        self.schedule()

    @staticmethod
    def can_continue(h):
        """Whether a finished download is a live recording that could be carried on."""
        files = h.get("files") or []
        return bool(files and h.get("args") and all(os.path.exists(f) for f in files)
                    and (h.get("live") or FFMPEG_REWIND in h["args"]))

    def continue_live(self, h):
        files = h["files"]
        if any(j.active and j.url == h["url"] for j in self.jobs):
            self.toast("This stream is already being recorded.", "warn")
            return
        j = Job(h["url"], h["args"], h.get("format", ""), h.get("title"), os.path.dirname(files[0]))
        # recordings from before this was remembered: started at the beginning, length read from the file
        state = h.get("live") or {"start_seq": 0}
        j.parts = [liveresume.Part(f, captured=0) for f in files[:-1]] + [liveresume.Part(files[-1], **state)]
        for p in j.parts:
            p.size = os.path.getsize(p.path)
        j.history_entry, j.live, j.started = h, True, time.time()
        j.step, j.status, j.phase = "checking", "Starting", "Checking whether the stream is still going…"
        self.jobs.append(j)
        j.iid = self.tree.insert("", "end", values=self.row(j), tags=(j.status,))
        self.log_line(f"#{j.id} ▶ Continuing the recording: {j.title}", "cmd")
        if not self.running:
            self.running, self.run_started = True, time.time()
        self.nb.select(self.tab_queue)
        self.check_live(j)

    def add_job_log(self, j, line, tag=None):
        j.log.append((line, tag))
        self.log_line(line, tag, prefix=f"#{j.id}")
        if self.selected_job() is j:
            self.append_detail_log(line, tag)

    # queue actions -----------------------------------------------------------
    def selected_jobs(self):
        ids = set(self.tree.selection())
        return [j for j in self.jobs if j.iid in ids]

    def selected_job(self):
        sel = self.selected_jobs()
        return sel[0] if len(sel) == 1 else None

    def on_tree_double(self, e):
        j = self.selected_job()
        if j and j.files and os.path.exists(j.files[-1]):
            open_path(j.files[-1])
        elif j and j.status in ("Paused",):
            self.resume_jobs([j])

    def on_tree_menu(self, e):
        iid = self.tree.identify_row(e.y)
        if iid and iid not in self.tree.selection():
            self.tree.selection_set(iid)
        sel = self.selected_jobs()
        if not sel:
            return
        m = self.popup_menu()
        one = sel[0] if len(sel) == 1 else None
        if one and one.files:
            m.add_command(label="Open file", command=lambda: open_path(one.files[-1]))
            m.add_command(label="Show in folder", command=lambda: reveal_path(one.files[-1]))
            m.add_separator()
        if any(j.active or j.status == "Queued" for j in sel):
            m.add_command(label="Stop and save" if all(j.live for j in sel) else "Pause", command=lambda: [self.stop_job(j, hold=True) for j in sel])
        if any(j.status == "Paused" for j in sel):
            m.add_command(label="Resume", command=lambda: self.resume_jobs(sel))
        entry = next((h for h in self.history if one and not one.active and one.files
                      and h.get("files") == one.files and self.can_continue(h)), None)
        if entry:
            m.add_command(label="Continue recording", command=lambda: self.continue_live(entry))
        if any(j.status in ("Failed", "Partial", "Done") for j in sel):
            m.add_command(label="Download again", command=lambda: self.retry(sel))
        m.add_command(label="Move to top", command=lambda: self.move_top(sel))
        m.add_separator()
        m.add_command(label="Copy link", command=lambda: self.copy_text("\n".join(j.url for j in sel)))
        m.add_command(label="Copy error", command=lambda: self.copy_text(one.error), state="normal"
                      if one and one.error else "disabled")
        m.add_separator()
        m.add_command(label="Remove from queue", command=self.remove_selected)
        m.tk_popup(e.x_root, e.y_root)

    def resume_jobs(self, jobs):
        for j in jobs:
            if j.status == "Paused":
                j.held = False
                j.phase = "Waiting to resume"
                self.refresh_row(j)
        self.start_queue()

    def retry(self, jobs):
        for j in jobs:
            if not j.active:
                j.reset()
                j.held = False
                self.refresh_row(j)
        self.start_queue()

    def retry_failed(self):
        failed = [j for j in self.jobs if j.status in ("Failed", "Partial")]
        if not failed:
            self.toast("No failed items to retry.", "info")
            return
        self.retry(failed)
        self.toast(f"Retrying {len(failed)} item(s).", "info")

    def move_top(self, jobs):
        for j in reversed(jobs):
            self.jobs.remove(j)
            self.jobs.insert(0, j)
            self.tree.move(j.iid, "", 0)

    def remove_selected(self):
        for j in self.selected_jobs():
            if j.active:
                self.stop_job(j, hold=True)
                if j.saving:
                    self.toast("Saving the recording first. You can remove it when that's done.", "info")
                    continue
            self.jobs.remove(j)
            self.tree.delete(j.iid)
        self.show_details()
        self.refresh_queue_meta()

    def clear_finished(self):
        for j in [j for j in self.jobs if j.status in ("Done",)]:
            self.jobs.remove(j)
            self.tree.delete(j.iid)
        self.show_details()
        self.refresh_queue_meta()

    def import_list(self):
        from .filebrowser import ask_open_file
        path = ask_open_file(self, "Import links", [("Text files", "*.txt"), ("All files", "*")])
        if not path:
            return
        try:
            text = Path(path).read_text(errors="replace")
        except OSError as e:
            self.toast(f"Couldn't read file: {e}", "err")
            return
        urls = [w for line in text.splitlines() if not line.strip().startswith("#") for w in line.split()
                if looks_like_url(w)]
        if urls:
            self.add_urls(urls)
        else:
            self.toast("No links found in that file.", "warn")

    # details panel -----------------------------------------------------------
    def show_details(self):
        j = self.selected_job()
        n = len(self.selected_jobs())
        self.d_log.configure(state="normal")
        self.d_log.delete("1.0", "end")
        if not j:
            self.d_title.configure(text=f"{n} items selected" if n else "Select an item to see its details")
            self.d_phase.configure(text="")
            self.d_bar["value"] = 0
            for v in self.d_fields.values():
                v.configure(text="—")
            self.d_log.configure(state="disabled")
            return
        for line, tag in j.log:
            self.d_log.insert("end", line + "\n", tag or ())
        self.d_log.see("end")
        self.d_log.configure(state="disabled")
        self.update_details()

    def update_details(self):
        j = self.selected_job()
        if not j:
            return
        color = C[STATUS_STYLE.get(j.status, ("", "muted"))[1]]
        self.d_title.configure(text=j.title)
        sub = j.phase
        if j.current_item and j.pl_count:
            sub += f"\nCurrent item: {j.current_item}"
        self.d_phase.configure(text=sub, fg=color if j.status in ("Failed", "Partial", "Done") else C["muted"])
        self.d_bar.configure(value=j.pct, style="Green.Horizontal.TProgressbar" if j.status == "Done"
                             else "Accent.Horizontal.TProgressbar")
        self.d_fields["Format"].configure(text=j.summary + (f"  ·  yt-dlp picked {j.formats}" if j.formats else ""))
        where = j.files[-1] if j.files else j.outdir
        where = where.replace(str(Path.home()), "~", 1)
        if len(where) > 90:
            where = where[:30] + " … " + where[-56:]
        self.d_fields["Saved to"].configure(text=where + (f"  (+{len(j.files) - 1} more)" if len(j.files) > 1 else ""))
        dl = j.size_text()
        if j.status == "Downloading" and j.speed:
            dl += f"  at {human_bytes(j.speed)}/s" + ("" if j.live else f", {human_time(j.eta)} left")
        self.d_fields["Downloaded"].configure(text=dl + (f"   ·   {j.warnings} warning(s)" if j.warnings else ""))
        if j.started:
            el = (j.ended or time.time()) - j.started
            self.d_fields["Elapsed"].configure(text=human_time(el))
        else:
            self.d_fields["Elapsed"].configure(text="Not started")
        self.d_fields["Link"].configure(text=j.url)

    def append_detail_log(self, line, tag):
        self.d_log.configure(state="normal")
        self.d_log.insert("end", line + "\n", tag or ())
        if int(self.d_log.index("end-1c").split(".")[0]) > 400:
            self.d_log.delete("1.0", "50.0")
        self.d_log.see("end")
        self.d_log.configure(state="disabled")

    def refresh_queue_meta(self):
        if self.jobs:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.45, anchor="center")
        n = len(self.jobs)
        self.nb.tab(self.tab_queue, text=f"Queue  {n}" if n else "Queue")
        counts = {k: sum(1 for j in self.jobs if j.status == k) for k in STATUS_STYLE}
        waiting = counts["Queued"] + counts["Paused"]
        active = counts["Downloading"] + counts["Starting"] + counts["Processing"]
        if n:
            parts = [f"{n} item{'s' if n != 1 else ''}"]
            for text, num in (("active", active), ("waiting", waiting), ("done", counts["Done"]),
                              ("failed", counts["Failed"] + counts["Partial"])):
                if num:
                    parts.append(f"{num} {text}")
            self.q_summary.configure(text="  ·  ".join(parts) + "    Right-click an item for more actions")
        else:
            self.q_summary.configure(text="Queue is empty")
        return counts, waiting, active

    # ---------------------------------------------------------- history ----
    def add_history(self, j):
        files = [f for f in j.files if os.path.exists(f)]
        size = sum(os.path.getsize(f) for f in files)
        self.history.insert(0, {"date": datetime.now().isoformat(timespec="seconds"), "title": j.title,
                                "url": j.url, "files": files, "size": size, "format": j.summary,
                                "args": j.args, **({"live": j.parts[-1].state()} if j.parts else {})})
        del self.history[500:]
        self.save_json(HISTORY_FILE, self.history)
        self.refresh_history()

    def refresh_history(self):
        self.htree.delete(*self.htree.get_children())
        for i, h in enumerate(self.history):
            files = h.get("files") or []
            exists = any(os.path.exists(f) for f in files)
            try:
                when = datetime.fromisoformat(h["date"]).strftime("%d %b %Y  %H:%M")
            except (KeyError, ValueError):
                when = h.get("date", "")
            self.htree.insert("", "end", iid=str(i), tags=() if exists else ("missing",), values=(
                when, h.get("title", ""), h.get("format", ""), human_bytes(h.get("size")),
                os.path.dirname(files[0]) if files else "" if exists or not files else "(moved or deleted)"))
        total = sum(h.get("size") or 0 for h in self.history)
        self.h_info.configure(text=f"{len(self.history)} downloads · {human_bytes(total)} in total"
                              if self.history else "Finished downloads will be listed here.")
        self.nb.tab(self.tab_hist, text=f"History  {len(self.history)}" if self.history else "History")

    def history_sel(self):
        return [self.history[int(i)] for i in self.htree.selection() if int(i) < len(self.history)]

    def history_open(self):
        for h in self.history_sel()[:1]:
            f = next((f for f in h.get("files", []) if os.path.exists(f)), None)
            open_path(f) if f else self.toast("That file has been moved or deleted.", "warn")

    def history_reveal(self):
        for h in self.history_sel()[:1]:
            f = next((f for f in h.get("files", []) if os.path.exists(f)), None)
            reveal_path(f) if f else self.toast("That file has been moved or deleted.", "warn")

    def history_again(self):
        sel = self.history_sel()
        if sel:
            self.add_urls([h["url"] for h in sel])

    def history_continue(self):
        sel = [h for h in self.history_sel() if self.can_continue(h)]
        if sel:
            self.continue_live(sel[0])
        else:
            self.toast("Select a live recording whose file is still there.", "info")

    def history_remove(self):
        ids = {int(i) for i in self.htree.selection()}
        self.history = [h for i, h in enumerate(self.history) if i not in ids]
        self.save_json(HISTORY_FILE, self.history)
        self.refresh_history()

    def clear_history(self):
        if self.history and messagebox.askyesno(APP, "Clear the download history?\nYour files are not deleted."):
            self.history = []
            self.save_json(HISTORY_FILE, self.history)
            self.refresh_history()

    # ------------------------------------------------------------- misc ----
    def log_line(self, text, tag=None, prefix=None):
        self.log.configure(state="normal")
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log.insert("end", f"{stamp}  " + (f"{prefix:<4} " if prefix else "     "), "tag")
        self.log.insert("end", text + "\n", tag or ())
        if int(self.log.index("end-1c").split(".")[0]) > 8000:
            self.log.delete("1.0", "1000.0")
        if self.autoscroll.get():
            self.log.see("end")
        self.log.configure(state="disabled")

    def clear_log(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    def copy_log(self):
        self.copy_text(self.log.get("1.0", "end"))

    def copy_text(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.toast("Copied to clipboard.", "ok")

    def toast(self, msg, kind="info"):
        if self.toast_w:
            self.toast_w.destroy()
        color = {"info": "accent", "ok": "green", "warn": "amber", "err": "red"}[kind]
        t = tk.Frame(self, bg=C["border"])
        inner = tk.Frame(t, bg=C["card2"])
        inner.pack(padx=1, pady=1)
        tk.Frame(inner, bg=C[color], width=4).pack(side="left", fill="y")
        tk.Label(inner, text=msg, bg=C["card2"], fg=C["text"], font=F["body"], padx=16, pady=12,
                 wraplength=420, justify="left").pack(side="left")
        close = tk.Label(inner, text="✕", bg=C["card2"], fg=C["dim"], font=F["small"], padx=10, cursor="hand2")
        close.pack(side="left", fill="y")
        close.bind("<Button-1>", lambda _e: t.destroy())
        t.place(relx=1.0, rely=1.0, x=-24, y=-96, anchor="se")
        t.lift()
        self.toast_w = t
        self.after(5000 if kind == "err" else 3500, lambda: t.winfo_exists() and t.destroy())

    def notify(self, title, body):
        osutil.notify(title, body)

    def popup_menu(self):
        """One shared, themed context menu, rebuilt each time it opens."""
        if getattr(self, "_menu", None) is None:
            self._menu = tk.Menu(self, tearoff=0, bg=C["card2"], fg=C["text"], activebackground=C["accent"],
                                 activeforeground="white", disabledforeground=C["dim"], bd=1,
                                 activeborderwidth=0, relief="flat", font=F["body"], selectcolor=C["accent"])
        self._menu.delete(0, "end")
        return self._menu

    def url_menu(self, e):
        self.url_entry.focus_set()
        ent = self.url_entry
        has_sel = bool(ent.selection_present())
        has_text = bool(self.url_var.get())
        has_clip = bool(self.read_clipboard().strip())
        m = self.popup_menu()
        m.add_command(label="Paste", accelerator="Ctrl+V", command=self.paste_at_cursor,
                      state="normal" if has_clip else "disabled")
        m.add_command(label="Paste and add to queue", command=self.paste_and_add,
                      state="normal" if has_clip else "disabled")
        m.add_command(label="Replace with clipboard", command=self.paste,
                      state="normal" if has_clip and has_text else "disabled")
        m.add_separator()
        m.add_command(label="Cut", accelerator="Ctrl+X", command=lambda: ent.event_generate("<<Cut>>"),
                      state="normal" if has_sel else "disabled")
        m.add_command(label="Copy", accelerator="Ctrl+C", command=lambda: ent.event_generate("<<Copy>>"),
                      state="normal" if has_sel else "disabled")
        m.add_command(label="Select all", accelerator="Ctrl+A",
                      command=lambda: (ent.select_range(0, "end"), ent.icursor("end")),
                      state="normal" if has_text else "disabled")
        m.add_command(label="Clear", command=lambda: self.url_var.set(""),
                      state="normal" if has_text else "disabled")
        m.tk_popup(e.x_root, e.y_root)

    def paste_at_cursor(self):
        text = self.read_clipboard().strip()
        if not text:
            return
        ent = self.url_entry
        if ent.selection_present():
            ent.delete("sel.first", "sel.last")
        cur = self.url_var.get()
        pos = ent.index("insert")
        # keep several links apart with spaces
        before = " " if pos > 0 and not cur[pos - 1].isspace() else ""
        after = " " if pos < len(cur) and not cur[pos].isspace() else ""
        ent.insert(pos, before + text + after)

    def paste_and_add(self):
        self.paste_at_cursor()
        self.add_from_entry()

    def paste(self):
        text = self.read_clipboard()
        if text:
            self.url_var.set(text.strip())
            self.url_entry.icursor("end")
        else:
            self.toast("The clipboard is empty.", "warn")

    def read_clipboard(self):
        try:
            return self.clipboard_get()
        except tk.TclError:
            return ""

    def browse(self):
        from .filebrowser import ask_directory
        recent = dict.fromkeys(os.path.dirname(f) for h in self.history for f in (h.get("files") or [])[:1])
        d = ask_directory(self, self.v["outdir"].get() or str(Path.home()), list(recent))
        if d:
            self.v["outdir"].set(d)

    def update_disk(self):
        p = Path(self.v["outdir"].get() or Path.home())
        while not p.exists() and p != p.parent:
            p = p.parent
        try:
            u = shutil.disk_usage(p)
        except OSError:
            self.set_pill("disk", "Disk ?", "dim")
            return
        free_pct = u.free / u.total * 100
        color = "green" if free_pct > 15 else ("amber" if free_pct > 5 else "red")
        self.set_pill("disk", f"{human_bytes(u.free)} free", color)
        if hasattr(self, "disk_label"):
            self.disk_label.configure(text=f"{human_bytes(u.free)} free of {human_bytes(u.total)} "
                                           f"({free_pct:.0f}%) on this drive")

    def check_tools(self):
        self.update_disk()

        def work():
            try:
                v = osutil.run(self.base_cmd() + ["--version"], capture_output=True, text=True,
                                   timeout=30).stdout.strip()
            except Exception:  # noqa: BLE001
                v = ""
            ff = ""
            if shutil.which("ffmpeg"):
                try:
                    out = osutil.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=10).stdout
                    m = re.search(r"ffmpeg version (\S+)", out)
                    ff = m.group(1).split("-")[0] if m else "installed"
                except Exception:  # noqa: BLE001
                    ff = "installed"
            self.msgs.put(("tools", v, ff))
            if v and not self.smoke_test:
                self.auto_update_ytdlp()

        threading.Thread(target=work, daemon=True).start()

    def on_tools(self, v, ff):
        self.ytdlp_version = v
        js = deps.js_runtime_name()
        if js:
            self.set_pill("js", f"JS: {js}", "green")
        else:
            self.set_pill("js", "No JS runtime", "amber")
        self.set_pill("ytdlp", f"yt-dlp {v}" if v else "yt-dlp missing", "green" if v else "red")
        self.set_pill("ffmpeg", f"ffmpeg {ff}" if ff else "ffmpeg missing", "green" if ff else "red")
        if v:
            self.log_line(f"Ready · {APP} {__version__} · yt-dlp {v} · ffmpeg {ff or 'missing'} · "
                          f"JS runtime: {js or 'missing'}", "ok")
        else:
            self.log_line("yt-dlp was not found. Restart the app to download it, or set its path in "
                          "Options → App behaviour.", "err")

    def ytdlp_update_cmd(self):
        exe = os.path.realpath(self.base_cmd()[0])
        if "pipx" in exe and shutil.which("pipx"):
            return ["pipx", "upgrade", "yt-dlp"]
        return [self.base_cmd()[0], "-U"]

    def auto_update_ytdlp(self):
        """Runs on a worker thread: quietly update our own yt-dlp copy once a day."""
        if not (self.v["auto_update_ytdlp"].get() and deps.is_managed(self.base_cmd()[0])
                and deps.due("ytdlp_update_checked", 24)):
            return
        deps.set_state(ytdlp_update_checked=time.time())
        try:
            p = osutil.run(self.ytdlp_update_cmd(), capture_output=True, text=True, timeout=300)
        except Exception:  # noqa: BLE001
            return
        out = (p.stdout + p.stderr).strip()
        if p.returncode == 0 and "Updated yt-dlp to" in out:
            self.msgs.put(("updated", 0, out))

    def check_app_update(self):
        if not (self.v["check_app_updates"].get() and deps.due("app_update_checked", 24)):
            return

        def work():
            try:
                rel = deps.newer_release()
            except Exception:  # noqa: BLE001
                return
            deps.set_state(app_update_checked=time.time())
            if rel:
                self.msgs.put(("appupdate", *rel))

        threading.Thread(target=work, daemon=True).start()

    def on_app_update(self, version, url):
        how = ("Windows: run the new installer." if osutil.IS_WIN else
               "Install it with your Software Updater, or: sudo apt update && sudo apt upgrade")
        self.app_update_btn.configure(text=f"★  {APP} {version} is out", command=lambda: webbrowser.open(url))
        self.app_update_btn.pack(side="right", padx=(10, 0), before=self.update_btn)
        Tooltip(self.app_update_btn, f"You have {__version__}. {how} Click to see what's new.")
        self.log_line(f"{APP} {version} is available (you have {__version__}). {how}", "info")

    def update_ytdlp(self):
        cmd = self.ytdlp_update_cmd()
        self.update_btn.configure(state="disabled", text="Updating…")
        self.log_line("$ " + " ".join(cmd), "cmd")
        self.toast("Checking for a newer yt-dlp…", "info")

        def work():
            try:
                p = osutil.run(cmd, capture_output=True, text=True, timeout=300)
                self.msgs.put(("updated", p.returncode, (p.stdout + p.stderr).strip()))
            except Exception as e:  # noqa: BLE001
                self.msgs.put(("updated", 1, str(e)))

        threading.Thread(target=work, daemon=True).start()

    def on_updated(self, rc, out):
        self.update_btn.configure(state="normal", text="↻  Update yt-dlp")
        for line in out.splitlines():
            self.log_line(line, "err" if rc else None)
        old = self.ytdlp_version
        self.check_tools()
        if rc:
            self.toast("Update failed. See the Log tab.", "err")
        elif "already at latest" in out or "up to date" in out.lower():
            self.toast(f"yt-dlp {old} is already the latest version.", "ok")
        else:
            self.toast("yt-dlp updated.", "ok")

    # ------------------------------------------------------------- loops ----
    def pump(self):
        dirty = set()
        try:
            for _ in range(2000):
                msg = self.msgs.get_nowait()
                kind = msg[0]
                if kind == "line":
                    _, j, proc, line = msg
                    if j.proc is proc:
                        self.handle_line(j, line)
                        dirty.add(j)
                    elif proc in j.detached:
                        self.on_detached_line(j, proc, line)
                elif kind == "exit":
                    _, j, proc, rc = msg
                    if j.proc is proc:
                        self.on_exit(j, rc)
                    elif proc in j.detached:
                        self.on_detached_exit(j, proc)
                elif kind == "live":
                    self.on_live_checked(*msg[1:])
                elif kind == "joined":
                    self.on_joined(*msg[1:])
                elif kind == "info":
                    self.on_info(*msg[1:])
                elif kind == "thumb":
                    self.on_thumb(*msg[1:])
                elif kind == "tools":
                    self.on_tools(*msg[1:])
                elif kind == "updated":
                    self.on_updated(*msg[1:])
                elif kind == "appupdate":
                    self.on_app_update(*msg[1:])
        except queue.Empty:
            pass
        for j in dirty:
            self.refresh_row(j)
        if dirty and self.selected_job() in dirty:
            self.update_details()
        self.after(100, self.pump)

    def tick(self):
        self.ticks += 1
        for j in self.jobs:
            if (j.live and j.active and j.live_limit and j.rec_started and not j.stop_requested
                    and time.time() - j.rec_started >= j.live_limit):
                self.log_line(f"#{j.id} Time limit reached, saving the recording", "info")
                self.stop_job(j, hold=True)
        if self.running:
            self.schedule()
        counts, waiting, active = self.refresh_queue_meta()
        total_speed = sum(j.speed or 0 for j in self.jobs if j.status == "Downloading")
        self.speed_hist.append(total_speed)
        self.draw_spark()
        self.f_speed.configure(text=f"{human_bytes(total_speed)}/s")
        act = [j for j in self.jobs if j.active]
        if act:
            pct = sum(j.pct for j in act) / len(act)
            self.f_bar.configure(value=pct)
            etas = [j.eta for j in act if j.eta]
            self.f_state.configure(text=f"Downloading {len(act)} item{'s' if len(act) > 1 else ''}",
                                   fg=C["text"])
            self.f_pct.configure(text=f"{pct:.0f}% of current item{'s' if len(act) > 1 else ''}"
                                 + (f"  ·  about {human_time(max(etas))} left" if etas else "")
                                 + (f"  ·  {waiting} waiting" if waiting else ""))
            self.title(f"{pct:.0f}% · {APP}")
        else:
            done = counts["Done"]
            failed = counts["Failed"] + counts["Partial"]
            self.f_bar.configure(value=100 if self.jobs and not waiting and done else 0)
            if waiting and not self.running:
                self.f_state.configure(text="Paused" if counts["Paused"] else "Ready", fg=C["amber"]
                                       if counts["Paused"] else C["text"])
                self.f_pct.configure(text=f"{waiting} waiting. Press Start to begin.")
            elif self.jobs and done + failed == len(self.jobs):
                self.f_state.configure(text="All done" if not failed else "Finished with problems",
                                       fg=C["green"] if not failed else C["amber"])
                self.f_pct.configure(text=f"{done} finished" + (f", {failed} failed" if failed else ""))
            else:
                self.f_state.configure(text="Idle", fg=C["text"])
                self.f_pct.configure(text="Add a link to get started")
            self.title(APP)
        self.f_counts.configure(text="  ·  ".join(f"{n} {k.lower()}" for k, n in (
            ("Active", active), ("Waiting", waiting), ("Done", counts["Done"]),
            ("Failed", counts["Failed"] + counts["Partial"])) if n) or "Queue is empty")
        startable = any(j.status in ("Queued", "Paused") and not j.held for j in self.jobs)
        self.start_btn.configure(state="normal" if startable and not self.running else "disabled")
        self.stop_btn.configure(state="normal" if act else "disabled")
        if self.selected_job() and self.selected_job().active:
            self.update_details()
        if self.ticks % 20 == 0:
            self.update_disk()
        if self.ticks % 2 == 0 and self.v["watch_clip"].get():
            clip = self.read_clipboard().strip()
            if clip and clip != self.last_clip and looks_like_url(clip) and clip not in self.url_var.get():
                self.url_var.set(clip)
                self.toast("Link picked up from the clipboard. Press Enter to add it.", "info")
            self.last_clip = clip
        self.after(500, self.tick)

    def draw_spark(self):
        c = self.spark
        c.delete("all")
        w, h = int(c["width"]), int(c["height"])
        data = list(self.speed_hist)
        top = max(data) or 1
        step = w / (len(data) - 1)
        pts = [(i * step, h - 3 - (v / top) * (h - 8)) for i, v in enumerate(data)]
        c.create_line(0, h - 1, w, h - 1, fill=C["border"])
        if max(data) > 0:
            poly = [(0, h)] + pts + [(w, h)]
            c.create_polygon(*[x for p in poly for x in p], fill=C["accent_d"], outline="")
            c.create_line(*[x for p in pts for x in p], fill=C["accent"], width=2, smooth=True)
            c.create_text(w - 2, 2, text=f"peak {human_bytes(top)}/s", anchor="ne", fill=C["dim"], font=F["tiny"])

    def on_close(self):
        active = [j for j in self.jobs if j.active]
        live = [j for j in active if j.live]
        if self.closing:
            if live and not messagebox.askyesno(APP, "Still saving the recording. Long ones can take several "
                                                     "minutes.\n\nQuit anyway? The saved file may be unusable."):
                return
            for j in live:
                self.kill_job(j)
            self.destroy()
            return
        if live:
            msg = "A live stream is being recorded. Stop, save it and quit?\nThe window closes when it's saved."
        else:
            msg = (f"{len(active)} download(s) in progress. Pause them and quit?\n"
                   "Partial files are kept and can resume later.")
        if active and not messagebox.askyesno(APP, msg):
            return
        self.running = False
        for j in active:
            self.stop_job(j)
        self.save_settings()
        self.closing = True
        if live:
            self.toast("Saving the recording. The window will close when it's done.", "info")
        self.finish_close()

    def finish_close(self):
        # yt-dlp can't finish the file without us reading its output, so stay until it's done
        if any(j.live and j.active for j in self.jobs):
            self.after(300, self.finish_close)
        else:
            self.destroy()


if __name__ == "__main__":
    from .__main__ import main

    raise SystemExit(main())
