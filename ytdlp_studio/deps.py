"""Find, download and keep up to date the helper programs yt-dlp Studio needs.

* yt-dlp  - the downloader itself. We keep our own copy so it can always update itself
            (distribution packages are usually months out of date and YouTube breaks them).
* Deno    - JavaScript runtime yt-dlp needs to unlock YouTube formats (Node also works).
* ffmpeg  - merges video and audio, converts formats. On Debian/Ubuntu the .deb pulls it in
            from apt; elsewhere we download a build.

Everything we download goes into osutil.bin_dir(), which is put first on PATH at start-up,
and is checked against the SHA-256 checksum the project publishes next to it.
"""

import hashlib
import json
import platform
import queue
import shutil
import stat
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path

from . import APP_NAME, GITHUB_REPO, __version__, osutil
from .osutil import EXE, IS_MAC, IS_WIN

USER_AGENT = f"yt-dlp-Studio/{__version__}"
YTDLP_BASE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/"
DENO_BASE = "https://github.com/denoland/deno/releases/latest/download/"
FFMPEG_BASE = "https://github.com/yt-dlp/FFmpeg-Builds/releases/download/latest/"


# -------------------------------------------------------------- small helpers ---
def arch():
    m = platform.machine().lower()
    if m in ("x86_64", "amd64", "x64"):
        return "x64"
    if m in ("aarch64", "arm64", "armv8l"):
        return "arm64"
    return m


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def write_json(path, data):
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(path)
    except OSError:
        pass


def state():
    """Small key/value store for timestamps of background checks."""
    return read_json(osutil.config_dir() / "state.json", {})


def set_state(**kw):
    s = state()
    s.update(kw)
    write_json(osutil.config_dir() / "state.json", s)


def due(key, hours):
    return time.time() - float(state().get(key, 0) or 0) > hours * 3600


def http_get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    return urllib.request.urlopen(req, timeout=timeout)  # noqa: S310 (https URLs only)


# -------------------------------------------------------------------- finders ---
def managed_ytdlp():
    return osutil.bin_dir() / ("yt-dlp" + EXE)


def is_managed(path):
    try:
        return Path(path).resolve().parent == osutil.bin_dir().resolve()
    except OSError:
        return False


def custom_ytdlp():
    p = str(read_json(osutil.config_dir() / "settings.json", {}).get("ytdlp_path") or "").strip()
    return p if p and (Path(p).exists() or shutil.which(p)) else None


def default_ytdlp():
    """Our own copy if we have one, otherwise whatever is on PATH."""
    m = managed_ytdlp()
    if m.exists():
        return str(m)
    return shutil.which("yt-dlp") or str(m)


def find_node():
    node = shutil.which("node")
    if not node and not IS_WIN:
        nvm = sorted((Path.home() / ".nvm" / "versions" / "node").glob("*/bin/node"))
        node = str(nvm[-1]) if nvm else None
    return node


def find_js_runtime():
    """Extra --js-runtimes value for yt-dlp, or None. yt-dlp only enables deno by default."""
    if shutil.which("deno"):
        return None
    node = find_node()
    return f"node:{node}" if node else None


def js_runtime_name():
    if shutil.which("deno"):
        return "deno"
    return "node" if find_node() else None


# ---------------------------------------------------------------- tool specs ---
class Tool:
    def __init__(self, key, label, why, url, sums_url, install):
        self.key, self.label, self.why = key, label, why
        self.url, self.sums_url, self.install = url, sums_url, install

    @property
    def filename(self):
        return self.url.rsplit("/", 1)[-1]


def _ytdlp_tool():
    if IS_WIN:
        name = "yt-dlp_arm64.exe" if arch() == "arm64" else "yt-dlp.exe"
    elif IS_MAC:
        name = "yt-dlp_macos"
    else:
        name = {"x64": "yt-dlp_linux", "arm64": "yt-dlp_linux_aarch64"}.get(arch(), "yt-dlp")

    def install(archive, dest):
        target = dest / ("yt-dlp" + EXE)
        shutil.move(str(archive), target)
        _make_executable(target)

    return Tool("ytdlp", "yt-dlp", "The downloader that does the real work",
                YTDLP_BASE + name, YTDLP_BASE + "SHA2-256SUMS", install)


def _deno_tool():
    cpu = {"x64": "x86_64", "arm64": "aarch64"}.get(arch())
    if not cpu:
        return None
    triple = "pc-windows-msvc" if IS_WIN else ("apple-darwin" if IS_MAC else "unknown-linux-gnu")
    name = f"deno-{cpu}-{triple}.zip"

    def install(archive, dest):
        with zipfile.ZipFile(archive) as z:
            member = next(n for n in z.namelist() if Path(n).name == "deno" + EXE)
            target = dest / ("deno" + EXE)
            with z.open(member) as src, open(target, "wb") as out:
                shutil.copyfileobj(src, out)
        _make_executable(target)

    return Tool("deno", "Deno", "Lets yt-dlp unlock YouTube's formats",
                DENO_BASE + name, DENO_BASE + name + ".sha256sum", install)


def _ffmpeg_tool():
    if IS_MAC:
        return None  # no official build to fetch; Homebrew's `brew install ffmpeg` is the way
    if IS_WIN:
        name = {"x64": "ffmpeg-master-latest-win64-gpl-shared.zip",
                "arm64": "ffmpeg-master-latest-winarm64-gpl-shared.zip"}.get(arch())
    else:
        name = {"x64": "ffmpeg-master-latest-linux64-gpl.tar.xz",
                "arm64": "ffmpeg-master-latest-linuxarm64-gpl.tar.xz"}.get(arch())
    if not name:
        return None

    def install(archive, dest):
        # Keep only the bin/ folder: ffmpeg, ffprobe and (on Windows) their DLLs.
        if name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                for n in z.namelist():
                    p = Path(n)
                    if len(p.parts) >= 3 and p.parts[-2] == "bin" and not n.endswith("/") \
                            and p.name != "ffplay" + EXE:
                        with z.open(n) as src, open(dest / p.name, "wb") as out:
                            shutil.copyfileobj(src, out)
        else:
            with tarfile.open(archive) as t:
                for m in t.getmembers():
                    p = Path(m.name)
                    if m.isfile() and len(p.parts) >= 3 and p.parts[-2] == "bin" and p.name in ("ffmpeg", "ffprobe"):
                        with t.extractfile(m) as src, open(dest / p.name, "wb") as out:
                            shutil.copyfileobj(src, out)
                        _make_executable(dest / p.name)

    return Tool("ffmpeg", "ffmpeg", "Merges video and audio and converts formats",
                FFMPEG_BASE + name, FFMPEG_BASE + "checksums.sha256", install)


def _make_executable(p):
    if not IS_WIN:
        p.chmod(p.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def missing_tools(force=False):
    """Tools to download now. `force` re-fetches yt-dlp even if present (repair)."""
    out = []
    if force or not (custom_ytdlp() or managed_ytdlp().exists()):
        out.append(_ytdlp_tool())
    if not js_runtime_name():
        out.append(_deno_tool())
    if not shutil.which("ffmpeg"):
        out.append(_ffmpeg_tool())
    return [t for t in out if t]


# ---------------------------------------------------------------- downloading ---
class Cancelled(Exception):
    pass


def _expected_sha256(tool):
    with http_get(tool.sums_url) as r:
        text = r.read().decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].lstrip("*") == tool.filename:
            return parts[0].lower()
        if len(parts) == 1 and len(parts[0]) == 64:  # file holds just the hash
            return parts[0].lower()
    raise RuntimeError(f"No published checksum for {tool.filename}")


def fetch(tool, progress=None, cancel=None):
    """Download, verify and install one tool into bin_dir()."""
    progress = progress or (lambda done, total: None)
    cancel = cancel or threading.Event()
    dest = osutil.bin_dir()
    dest.mkdir(parents=True, exist_ok=True)
    expected = _expected_sha256(tool)
    tmp = dest / (tool.filename + ".download")
    h = hashlib.sha256()
    try:
        with http_get(tool.url, timeout=60) as r, open(tmp, "wb") as out:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while True:
                if cancel.is_set():
                    raise Cancelled()
                chunk = r.read(256 * 1024)
                if not chunk:
                    break
                out.write(chunk)
                h.update(chunk)
                done += len(chunk)
                progress(done, total)
        if h.hexdigest() != expected:
            raise RuntimeError(f"{tool.filename} failed its checksum check; nothing was installed")
        tool.install(tmp, dest)
    finally:
        if tmp.exists():
            tmp.unlink()


# ----------------------------------------------------------------- setup window ---
def ensure_dependencies(force=False):
    """Download anything missing, showing a small progress window. Never raises."""
    try:
        tools = missing_tools(force)
    except Exception:  # noqa: BLE001
        return
    if tools:
        SetupWindow(tools).run()


class SetupWindow:
    BG, CARD, TEXT, MUTED, ACCENT, GREEN, RED = ("#101217", "#1c2028", "#e8eaf0", "#8d95a8",
                                                 "#7c6cff", "#3ddc97", "#ff5d6c")

    def __init__(self, tools):
        import tkinter as tk
        from tkinter import ttk

        self.tk, self.tools = tk, tools
        self.q = queue.Queue()
        self.cancel = threading.Event()
        self.failed = []
        self.root = root = tk.Tk(className="ytdlp-studio")
        root.title(f"Setting up {APP_NAME}")
        root.configure(bg=self.BG, padx=24, pady=20)
        root.resizable(False, False)
        icon = osutil.ASSETS / "icon-256.png"
        if icon.exists():
            try:
                self._icon = tk.PhotoImage(file=str(icon))
                root.iconphoto(True, self._icon)
            except tk.TclError:
                pass
        s = ttk.Style(root)
        s.theme_use("clam")
        s.configure("Setup.Horizontal.TProgressbar", troughcolor=self.CARD, background=self.ACCENT,
                    bordercolor=self.CARD, lightcolor=self.ACCENT, darkcolor=self.ACCENT, thickness=6)

        def lab(parent, text, fg=None, size=10, bold=False, **kw):
            return tk.Label(parent, text=text, bg=parent["bg"], fg=fg or self.TEXT,
                            font=("TkDefaultFont", size, "bold" if bold else "normal"), **kw)

        lab(root, f"Getting {APP_NAME} ready", size=14, bold=True).pack(anchor="w")
        lab(root, "Downloading the free tools it needs. This only happens once.", fg=self.MUTED,
            ).pack(anchor="w", pady=(2, 14))
        self.rows = {}
        for t in tools:
            f = tk.Frame(root, bg=self.CARD, padx=14, pady=10)
            f.pack(fill="x", pady=4)
            top = tk.Frame(f, bg=self.CARD)
            top.pack(fill="x")
            lab(top, t.label, bold=True).pack(side="left")
            status = lab(top, "Waiting", fg=self.MUTED)
            status.pack(side="right")
            lab(f, t.why, fg=self.MUTED, size=9).pack(anchor="w")
            bar = ttk.Progressbar(f, style="Setup.Horizontal.TProgressbar", length=440, maximum=100)
            bar.pack(fill="x", pady=(8, 0))
            self.rows[t.key] = (status, bar)
        self.msg = lab(root, "", fg=self.MUTED, size=9, wraplength=460, justify="left")
        self.msg.pack(anchor="w", pady=(10, 0))
        btns = tk.Frame(root, bg=self.BG)
        btns.pack(fill="x", pady=(12, 0))
        self.retry_btn = ttk.Button(btns, text="Try again", command=self.retry)
        self.skip_btn = ttk.Button(btns, text="Skip for now", command=self.skip)
        self.skip_btn.pack(side="right")
        root.protocol("WM_DELETE_WINDOW", self.skip)

    def run(self):
        self.start(self.tools)
        self.root.after(100, self.poll)
        self.root.mainloop()

    def start(self, tools):
        self.failed = []

        def work():
            for t in tools:
                if self.cancel.is_set():
                    return
                self.q.put(("state", t, "Downloading…", None))
                last = [0.0]

                def progress(done, total, t=t, last=last):
                    now = time.time()
                    if now - last[0] > 0.1 or done == total:
                        last[0] = now
                        self.q.put(("progress", t, done, total))
                try:
                    fetch(t, progress, self.cancel)
                    self.q.put(("state", t, "Ready", self.GREEN))
                except Cancelled:
                    return
                except Exception as e:  # noqa: BLE001
                    self.q.put(("failed", t, str(e)))
            self.q.put(("done",))

        threading.Thread(target=work, daemon=True).start()

    def poll(self):
        try:
            while True:
                m = self.q.get_nowait()
                if m[0] == "state":
                    status, bar = self.rows[m[1].key]
                    status.configure(text=m[2], fg=m[3] or self.TEXT)
                    if m[2] == "Ready":
                        bar.configure(value=100)
                elif m[0] == "progress":
                    status, bar = self.rows[m[1].key]
                    done, total = m[2], m[3]
                    mb = f"{done / 1048576:.0f} MB" + (f" of {total / 1048576:.0f} MB" if total else "")
                    status.configure(text=mb)
                    if total:
                        bar.configure(value=done / total * 100)
                elif m[0] == "failed":
                    self.failed.append(m[1])
                    status, _bar = self.rows[m[1].key]
                    status.configure(text="Failed", fg=self.RED)
                    self.msg.configure(text=f"{m[1].label}: {m[2]}", fg=self.RED)
                elif m[0] == "done":
                    if not self.failed:
                        self.root.after(600, self.root.destroy)
                        return
                    self.msg.configure(text=self.msg.cget("text") + "\n\nCheck your internet connection and "
                                       "try again, or continue and fix it later from the app.")
                    self.skip_btn.configure(text="Continue anyway")
                    self.retry_btn.pack(side="right", padx=(0, 8))
        except queue.Empty:
            pass
        self.root.after(100, self.poll)

    def retry(self):
        self.retry_btn.pack_forget()
        self.skip_btn.configure(text="Skip for now")
        self.msg.configure(text="", fg=self.MUTED)
        self.start(list(self.failed))

    def skip(self):
        self.cancel.set()
        self.root.destroy()


# ------------------------------------------------------------- app updates ---
def version_tuple(v):
    out = []
    for part in str(v).lstrip("vV").split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits) if digits else 0)
    return tuple(out)


def latest_release():
    """(version, page_url) of the newest published release, or None."""
    if GITHUB_REPO.startswith("YOUR_"):
        return None
    with http_get(f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest", timeout=15) as r:
        d = json.loads(r.read().decode("utf-8"))
    tag = d.get("tag_name") or ""
    return tag.lstrip("vV"), d.get("html_url") or f"https://github.com/{GITHUB_REPO}/releases/latest"


def newer_release():
    rel = latest_release()
    if rel and version_tuple(rel[0]) > version_tuple(__version__):
        return rel
    return None
