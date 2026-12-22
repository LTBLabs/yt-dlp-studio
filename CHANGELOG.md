# Changelog

## 1.2.0

- Live recordings survive internet outages: the app waits for the connection, continues from the exact piece where it stopped, and joins everything into one file
- An outage no longer makes a live recording show as finished, or leaves a silent gap in it
- "Continue recording" in the History tab and the queue's right-click menu carries on a live recording that was stopped or cut short

## 1.1.0

- Live streams have their own options: record from the beginning, wait for a stream that hasn't started, and stop after a set time
- Recording from the beginning now works on X and other sites where it used to fail
- Live recordings show how much has been captured, instead of filling the log with thousands of "Skip" lines
- Stopping a recording, or closing the app during one, now waits until the file is saved
- Choosing WEBM no longer fails on videos that WEBM can't hold (H.264 or AAC); they are saved in a format that can
- New file browser on Linux that matches the app

## 1.0.0

First public release.

- Windows and Linux support, with a Start menu / app menu entry
- Downloads yt-dlp, Deno and ffmpeg on first run when they are missing, and checks their checksums
- Keeps yt-dlp up to date automatically, and tells you when a new version of the app is out
- `.deb` package with an apt repository for automatic updates, and a Windows installer
