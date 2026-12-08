"""Everything that differs between Linux, Windows and macOS lives here."""

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

from . import APP_ID, APP_NAME

IS_WIN = os.name == "nt"
IS_MAC = sys.platform == "darwin"
FROZEN = getattr(sys, "frozen", False)  # running from the PyInstaller build
EXE = ".exe" if IS_WIN else ""
WIN_APP_USER_MODEL_ID = "YtDlpStudio.App"  # must match the Start menu shortcut in the installer

ASSETS = Path(__file__).resolve().parent / "assets"


# ------------------------------------------------------------------ folders ---
def config_dir():
    """Settings and history."""
    if IS_WIN:
        return Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming") / APP_NAME
    if IS_MAC:
        return Path.home() / "Library" / "Application Support" / APP_NAME
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / APP_ID


def data_dir():
    """Downloaded helper programs (yt-dlp, Deno, ffmpeg)."""
    if IS_WIN:
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / APP_NAME
    if IS_MAC:
        return config_dir()
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / APP_ID


def bin_dir():
    return data_dir() / "bin"


def migrate_old_config():
    """Copy settings from the pre-release script (~/.config/ytdlp-gui) the first time."""
    old = Path.home() / ".config" / "ytdlp-gui"
    new = config_dir()
    if IS_WIN or new.exists() or not old.is_dir():
        return
    try:
        shutil.copytree(old, new)
    except OSError:
        pass


def prepare_process():
    """Run once at start-up, before any Tk window exists."""
    migrate_old_config()
    # Our own copies of yt-dlp, deno and ffmpeg win over anything else on PATH.
    b = str(bin_dir())
    parts = os.environ.get("PATH", "").split(os.pathsep)
    if b not in parts:
        os.environ["PATH"] = os.pathsep.join([b] + parts)
    if IS_WIN:
        import ctypes

        try:  # crisp text on high-DPI screens
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:  # noqa: BLE001
            pass
        try:  # group the taskbar button with the Start menu shortcut
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(WIN_APP_USER_MODEL_ID)
        except Exception:  # noqa: BLE001
            pass


# ---------------------------------------------------------------- processes ---
def _hidden(kw):
    """Never flash a console window on Windows; decode text output as UTF-8 everywhere."""
    if (kw.get("text") or kw.get("errors")) and not kw.get("encoding"):
        kw["encoding"] = "utf-8"
    if IS_WIN:
        kw["creationflags"] = kw.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
    return kw


def run(cmd, **kw):
    return subprocess.run(cmd, **_hidden(kw))


def popen(cmd, **kw):
    return subprocess.Popen(cmd, **_hidden(kw))


def popen_job(cmd, **kw):
    """Start a download in its own process group so it (and ffmpeg) can be stopped together."""
    if not IS_WIN:
        kw["start_new_session"] = True
    return popen(cmd, **kw)


def interrupt(proc):
    """Ask a download to stop. Partial files are kept so it can resume later."""
    if IS_WIN:
        # A windowless app can't send Ctrl+C to a console child; ending the tree is the
        # reliable option and yt-dlp resumes from the .part file next time.
        kill(proc)
        return
    try:
        os.killpg(proc.pid, signal.SIGINT)
    except OSError:
        pass


def kill(proc):
    if proc.poll() is not None:
        return
    if IS_WIN:
        run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
        return
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass


# ------------------------------------------------------------- desktop glue ---
def open_path(p):
    p = str(p)
    if IS_WIN:
        os.startfile(p)  # noqa: S606
    elif IS_MAC:
        popen(["open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    else:
        popen(["xdg-open", p], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def reveal_path(p):
    """Show a file selected in the file manager (or open its folder)."""
    p = Path(p)
    if p.exists():
        if IS_WIN:
            if p.is_file():
                subprocess.Popen(f'explorer /select,"{p}"')
                return
        elif IS_MAC:
            popen(["open", "-R", str(p)])
            return
        elif shutil.which("dbus-send"):
            r = run(["dbus-send", "--session", "--dest=org.freedesktop.FileManager1", "--type=method_call",
                     "/org/freedesktop/FileManager1", "org.freedesktop.FileManager1.ShowItems",
                     f"array:string:{p.as_uri()}", "string:"], capture_output=True)
            if r.returncode == 0:
                return
    open_path(p.parent if p.is_file() else p)


_WIN_TOAST = r"""
[Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime] > $null
$t = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent([Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$x = $t.GetElementsByTagName('text')
$x.Item(0).AppendChild($t.CreateTextNode($env:YTS_TITLE)) > $null
$x.Item(1).AppendChild($t.CreateTextNode($env:YTS_BODY)) > $null
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier($env:YTS_APPID).Show([Windows.UI.Notifications.ToastNotification]::new($t))
"""
# Windows PowerShell's own ID: shows toasts even when the app was started without the installer.
_POWERSHELL_APPID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"


def notify(title, body):
    """Best-effort desktop notification; silently does nothing if the system can't show one."""
    try:
        if IS_WIN:
            env = dict(os.environ, YTS_TITLE=title, YTS_BODY=body,
                       YTS_APPID=WIN_APP_USER_MODEL_ID if FROZEN else _POWERSHELL_APPID)
            popen(["powershell", "-NoProfile", "-NonInteractive", "-Command", _WIN_TOAST], env=env,
                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif IS_MAC:
            esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')  # noqa: E731
            popen(["osascript", "-e", f'display notification "{esc(body)}" with title "{esc(title)}"'])
        elif shutil.which("notify-send"):
            icon = ASSETS / "icon-256.png"
            popen(["notify-send", "-a", APP_NAME, "-i", str(icon) if icon.exists() else "folder-download",
                   title, body], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        pass


def ui_fonts():
    """Preferred (sans, mono) font families, best first."""
    if IS_WIN:
        return (("Segoe UI Variable Text", "Segoe UI"), ("Cascadia Mono", "Consolas"))
    if IS_MAC:
        return (("SF Pro Text", "Helvetica Neue"), ("SF Mono", "Menlo"))
    return (("Inter", "Cantarell", "Ubuntu", "Noto Sans", "DejaVu Sans"),
            ("JetBrains Mono", "Ubuntu Mono", "DejaVu Sans Mono"))
