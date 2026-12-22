# yt-dlp Studio

A friendly desktop app for downloading video and audio from YouTube and
[thousands of other sites](https://github.com/yt-dlp/yt-dlp/blob/master/supportedsites.md),
powered by [yt-dlp](https://github.com/yt-dlp/yt-dlp). Runs on **Windows** and **Linux**.

Paste a link, see what it is, choose how you want it, and add it to the queue. No command line needed.

- **Preview before downloading:** title, channel, length, best quality and estimated size
- **Video or audio:** pick a quality (up to 4K), container and codec, or save as MP3, M4A, Opus, FLAC or WAV
- **Playlists and channels:** download all of them or only some items
- **Queue:** run several downloads at once, pause and resume them, and retry failed ones
- **Live streams:** record from now or from the beginning, wait for a scheduled stream to start, and stop after a set time. Recordings continue by themselves after an internet outage
- **Extras:** subtitles, chapters, thumbnails, metadata, SponsorBlock, clips (download only part of a video), speed limits and browser cookies for members-only videos
- **History:** everything you've downloaded, one click away
- **Stays up to date:** the app keeps yt-dlp updated (sites change often) and tells you when a new version of the app is out

> yt-dlp Studio is an independent project. It is not affiliated with yt-dlp, YouTube or Google.

---

## Install

### Windows 10 and 11

1. Download **[yt-dlp-Studio-Setup.exe](https://github.com/LTBLabs/yt-dlp-studio/releases/latest/download/yt-dlp-Studio-Setup.exe)**.
2. Run it. You don't need admin rights.
3. Press the **Windows** key, type **yt-dlp Studio** and press Enter.

Windows may show *"Windows protected your PC"* because the installer isn't code-signed yet. Click
**More info → Run anyway**.

Or with winget, once the package has been accepted there:

```powershell
winget install LTBLabs.YtDlpStudio
```

### Ubuntu, Debian, Linux Mint, Zorin OS, Pop!_OS

**Quickest:** download the package and install it. This also adds the update repository, so the
Software Updater keeps the app current.

```bash
wget -O /tmp/yt-dlp-studio.deb https://github.com/LTBLabs/yt-dlp-studio/releases/latest/download/yt-dlp-studio_all.deb
```

```bash
sudo apt install /tmp/yt-dlp-studio.deb
```

**Or add the apt repository yourself:**

```bash
sudo wget -qO /usr/share/keyrings/yt-dlp-studio.gpg https://ltblabs.github.io/yt-dlp-studio/apt/yt-dlp-studio.gpg
```

```bash
echo "deb [signed-by=/usr/share/keyrings/yt-dlp-studio.gpg] https://ltblabs.github.io/yt-dlp-studio/apt ./" | sudo tee /etc/apt/sources.list.d/yt-dlp-studio.list
```

```bash
sudo apt update && sudo apt install yt-dlp-studio
```

Then press the **Super** key and search for **yt-dlp Studio** or **youtube**.

apt installs Python, Tk and ffmpeg for you.

### What happens the first time you open it

The app downloads the free tools it needs into your user folder. This only happens once:

| Tool | Why | Where it goes |
|------|-----|---------------|
| [yt-dlp](https://github.com/yt-dlp/yt-dlp) | Does the downloading | Linux: `~/.local/share/yt-dlp-studio/bin`<br>Windows: `%LOCALAPPDATA%\yt-dlp Studio\bin` |
| [Deno](https://deno.com) | YouTube needs a JavaScript runtime. Skipped if you already have Deno or Node. | same |
| [ffmpeg](https://ffmpeg.org) | Merges video and audio, converts formats. On Windows (and Linux without it) only. | same |

Every file is checked against the SHA-256 checksum its project publishes before it is used.
The app uses its own copy of yt-dlp because the one in Linux distributions is usually too old
to work with YouTube. To use a different yt-dlp, set its path in **Options → App behaviour**.

## Updating

| What | How |
|------|-----|
| **yt-dlp** | Automatic, once a day (turn off in **Options → App behaviour**), or click **↻ Update yt-dlp** |
| **The app on Linux** | Your Software Updater, or `sudo apt update && sudo apt upgrade` |
| **The app on Windows** | The app shows a button when a new version is out. Run the new installer, or `winget upgrade LTBLabs.YtDlpStudio` |

## Uninstall

- **Windows:** Settings → Apps → yt-dlp Studio → Uninstall
- **Linux:** `sudo apt purge yt-dlp-studio` (purge also removes the update repository)

Your settings stay in `~/.config/yt-dlp-studio` (Linux) or `%APPDATA%\yt-dlp Studio` (Windows),
and the downloaded tools in the folders listed above. Delete them too if you want nothing left behind.

## Run from source

You need Python 3.10 or newer with Tk (`sudo apt install python3-tk` on Debian/Ubuntu; the
python.org installer includes it on Windows).

```bash
git clone https://github.com/LTBLabs/yt-dlp-studio.git
```

```bash
cd yt-dlp-studio && python3 -m ytdlp_studio
```

Useful flags: `--version`, `--skip-setup` (don't download missing tools), `--repair`
(download yt-dlp again).

## Building

| Output | Command | Needs |
|--------|---------|-------|
| `.deb` | `scripts/build_deb.sh` | Debian/Ubuntu (`dpkg-deb`) |
| Windows installer | `scripts\build_windows.ps1` | Windows, Python, [Inno Setup 6](https://jrsoftware.org/isinfo.php) |
| Icons | `python3 scripts/make_icons.py` | Pillow |

Releases are built and published by GitHub Actions. See [docs/RELEASING.md](docs/RELEASING.md).

## Project layout

```
ytdlp_studio/        the app
  app.py             the window and download queue
  deps.py            downloads, checks and updates yt-dlp, Deno and ffmpeg
  osutil.py          everything that differs between Windows and Linux
  assets/            icons
packaging/linux/     .desktop file, launcher and package scripts for the .deb
packaging/windows/   Inno Setup script and PyInstaller entry point
packaging/site/      install page published to GitHub Pages
scripts/             build scripts
.github/workflows/   CI and releases
```

## Contributing

Bug reports and pull requests are welcome. If a download fails, try **↻ Update yt-dlp** first:
most failures are fixed by a newer yt-dlp. When reporting a problem, include the text from the
**Log** tab.

## Legal

yt-dlp Studio is a graphical front end. It downloads nothing by itself; yt-dlp does. Only
download content you have the right to download, and follow the terms of the sites you use.

Released under the [MIT License](LICENSE). The tools it downloads have their own licenses:
yt-dlp (Unlicense), Deno (MIT) and ffmpeg (GPL builds from
[yt-dlp/FFmpeg-Builds](https://github.com/yt-dlp/FFmpeg-Builds)).
