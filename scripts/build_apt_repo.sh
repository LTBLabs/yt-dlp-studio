#!/usr/bin/env bash
# Add .deb files to a signed, flat apt repository inside a GitHub Pages folder.
#
#   GPG_KEY_ID=<fingerprint> scripts/build_apt_repo.sh <site-dir> <package.deb>...
#
# Result:  <site-dir>/apt/{pool/*.deb,Packages,Packages.gz,Release,InRelease,Release.gpg}
#          <site-dir>/apt/yt-dlp-studio.gpg   (public key users install)
# Needs apt-ftparchive (package apt-utils) and the signing key in gpg. Set GPG_PASSPHRASE if
# the key has one. The five newest versions are kept.
set -euo pipefail
SITE=$1; shift
: "${GPG_KEY_ID:?set GPG_KEY_ID to the signing key fingerprint}"
APT=$SITE/apt
mkdir -p "$APT/pool"
cp "$@" "$APT/pool/"
ls -1 "$APT"/pool/yt-dlp-studio_*_all.deb | sort -V | head -n -5 | xargs -r rm -f

SIGN=(gpg --batch --yes --local-user "$GPG_KEY_ID")
if [ -n "${GPG_PASSPHRASE:-}" ]; then
    SIGN+=(--pinentry-mode loopback --passphrase "$GPG_PASSPHRASE")
fi

cd "$APT"
rm -f Packages Packages.gz Release InRelease Release.gpg
apt-ftparchive packages pool > Packages
gzip -9kn Packages
apt-ftparchive \
    -o APT::FTPArchive::Release::Origin="yt-dlp Studio" \
    -o APT::FTPArchive::Release::Label="yt-dlp Studio" \
    -o APT::FTPArchive::Release::Suite=stable \
    -o APT::FTPArchive::Release::Codename=stable \
    -o APT::FTPArchive::Release::Architectures="all amd64 arm64 armhf i386" \
    release . > Release.tmp
mv Release.tmp Release
"${SIGN[@]}" --clearsign -o InRelease Release
"${SIGN[@]}" --detach-sign -o Release.gpg Release
gpg --batch --yes --export "$GPG_KEY_ID" > yt-dlp-studio.gpg
echo "apt repository updated in $APT"
