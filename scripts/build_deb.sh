#!/usr/bin/env bash
# Build dist/yt-dlp-studio_<version>_all.deb (needs only dpkg-deb, present on every Debian/Ubuntu).
#
#   scripts/build_deb.sh                 version comes from ytdlp_studio/__init__.py
#
# Optional environment:
#   APT_PUBLIC_KEY   binary OpenPGP public key of the apt repo. When given, it is shipped in the
#                    package and a fresh install adds the apt repository automatically.
#   APT_REPO_URL     defaults to https://<owner>.github.io/<repo>/apt
#   DEB_MAINTAINER   defaults to "<owner> <<owner>@users.noreply.github.com>"
set -euo pipefail
cd "$(dirname "$0")/.."

meta() { python3 -c "import ytdlp_studio as m; print(m.$1)"; }
VERSION=$(meta __version__)
REPO=$(meta GITHUB_REPO)
OWNER=${REPO%%/*}
NAME=${REPO#*/}
REPO_URL=${APT_REPO_URL:-https://${OWNER,,}.github.io/${NAME}/apt}
MAINTAINER=${DEB_MAINTAINER:-"$OWNER <$OWNER@users.noreply.github.com>"}

PKG=yt-dlp-studio
ROOT=build/deb/$PKG
rm -rf build/deb
mkdir -p "$ROOT/DEBIAN" "$ROOT/usr/bin" "$ROOT/usr/share/$PKG" "$ROOT/usr/share/applications" \
         "$ROOT/usr/share/icons/hicolor/scalable/apps" "$ROOT/usr/share/icons/hicolor/256x256/apps" \
         "$ROOT/usr/share/doc/$PKG"

# Application code (no caches)
tar --exclude=__pycache__ --exclude='*.pyc' -cf - ytdlp_studio | tar -xf - -C "$ROOT/usr/share/$PKG"
install -m 0755 packaging/linux/yt-dlp-studio "$ROOT/usr/bin/$PKG"
install -m 0644 packaging/linux/yt-dlp-studio.desktop "$ROOT/usr/share/applications/$PKG.desktop"
install -m 0644 ytdlp_studio/assets/icon.svg "$ROOT/usr/share/icons/hicolor/scalable/apps/$PKG.svg"
install -m 0644 ytdlp_studio/assets/icon-256.png "$ROOT/usr/share/icons/hicolor/256x256/apps/$PKG.png"
{
    echo "Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/"
    echo "Upstream-Name: yt-dlp Studio"
    echo "Source: https://github.com/$REPO"
    echo
    echo "Files: *"
    echo "Copyright: yt-dlp Studio contributors"
    echo "License: MIT"
    sed 's/^$/./; s/^/ /' LICENSE
} > "$ROOT/usr/share/doc/$PKG/copyright"

if [ -n "${APT_PUBLIC_KEY:-}" ]; then
    mkdir -p "$ROOT/usr/share/keyrings"
    install -m 0644 "$APT_PUBLIC_KEY" "$ROOT/usr/share/keyrings/$PKG.gpg"
fi

for s in postinst prerm postrm; do
    sed "s#@REPO_URL@#$REPO_URL#" "packaging/linux/$s" > "$ROOT/DEBIAN/$s"
    chmod 0755 "$ROOT/DEBIAN/$s"
done

chmod 0755 "$ROOT" "$ROOT/DEBIAN"
find "$ROOT/usr" -type d -exec chmod 0755 {} +
find "$ROOT/usr/share" -type f -exec chmod 0644 {} +

cat > "$ROOT/DEBIAN/control" <<CONTROL
Package: $PKG
Version: $VERSION
Architecture: all
Maintainer: $MAINTAINER
Installed-Size: $(du -sk "$ROOT/usr" | cut -f1)
Depends: python3 (>= 3.10), python3-tk, ffmpeg, ca-certificates
Recommends: python3-pil, libnotify-bin
Section: video
Priority: optional
Homepage: https://github.com/$REPO
Description: friendly desktop app for downloading video and audio with yt-dlp
 Paste a link from YouTube or thousands of other sites, preview it, pick the
 quality or audio format you want and queue it up. Playlists, subtitles,
 SponsorBlock, clips and more, without touching the command line.
 .
 On first start the app downloads its own copy of yt-dlp (and Deno, which
 YouTube needs) and keeps yt-dlp up to date automatically.
CONTROL

mkdir -p dist
OUT=dist/${PKG}_${VERSION}_all.deb
dpkg-deb --root-owner-group -Zxz --build "$ROOT" "$OUT" >/dev/null
echo "$OUT"
