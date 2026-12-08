# Releasing yt-dlp Studio

Releases are built by GitHub Actions ([release.yml](../.github/workflows/release.yml)) when you
push a version tag. Do the one-time setup first.

## One-time setup

### 1. Repository

1. Create an empty public repository called `yt-dlp-studio` on GitHub.
2. Run `scripts/set_owner.sh <your-github-username>` and commit the result. It fills in the
   username in the app's update checker, the README and the installer.
3. Push `main`. The **CI** workflow builds the `.deb` and the Windows installer on every push.

### 2. apt signing key (Linux auto-updates)

apt only trusts a repository signed with an OpenPGP key. Make a key just for this, with no
passphrase (GitHub Actions can't type one; the key lives in an encrypted repository secret):

```bash
gpg --batch --passphrase '' --quick-gen-key "yt-dlp Studio apt repository" rsa4096 sign never
```

```bash
gpg --armor --export-secret-keys "yt-dlp Studio apt repository" > apt-signing-key.asc
```

1. On GitHub: **Settings → Secrets and variables → Actions → New repository secret**.
   Name: `APT_GPG_PRIVATE_KEY`. Value: the whole contents of `apt-signing-key.asc`.
2. Store `apt-signing-key.asc` somewhere safe and offline (a password manager works), then
   delete it from your computer. **If you lose this key, every Linux user has to re-add the
   repository by hand**, so keep a backup.

Your private key never needs to be in the repository. If you'd rather protect the key with a
passphrase, add it as a second secret, `APT_GPG_PASSPHRASE`.

### 3. GitHub Pages (hosts the apt repository)

After the first release has run, a `gh-pages` branch exists. Go to **Settings → Pages**, set
**Source: Deploy from a branch**, **Branch: gh-pages / (root)** and save. The apt repository is
then at `https://<username>.github.io/yt-dlp-studio/apt`.

### 4. winget (optional, Windows auto-updates)

winget's first submission is done by hand; later versions are submitted automatically.

1. After your first release, on Windows run:

   ```powershell
   winget install Microsoft.WingetCreate
   ```

   ```powershell
   wingetcreate new https://github.com/<username>/yt-dlp-studio/releases/download/v1.0.0/yt-dlp-Studio-Setup-1.0.0.exe
   ```

   Use the package identifier `<username>.YtDlpStudio` and let it open the pull request to
   [microsoft/winget-pkgs](https://github.com/microsoft/winget-pkgs). A reviewer merges it,
   usually within a few days.
2. Create a classic GitHub personal access token with the `public_repo` scope.
3. Add it as the repository secret `WINGET_TOKEN`, and add a repository **variable**
   `WINGET_PACKAGE_ID` = `<username>.YtDlpStudio`.

From then on every release opens the winget update pull request for you.

### 5. Code signing (optional)

The Windows installer is unsigned, so SmartScreen shows "Windows protected your PC" until
enough people have run it. Open-source projects can get free signing from
[SignPath Foundation](https://signpath.org/). It requires an application, so it isn't wired up yet.

## Making a release

1. Update `__version__` in `ytdlp_studio/__init__.py` (e.g. `1.1.0`).
2. Add a section to `CHANGELOG.md`.
3. Commit, then tag and push:

   ```bash
   git tag v1.1.0
   ```

   ```bash
   git push origin main v1.1.0
   ```

The workflow checks that the tag matches `__version__`, then:

| Job | Result |
|-----|--------|
| `deb`, `windows` | Builds both packages and starts the Windows app once as a check |
| `github-release` | Publishes a release with the `.deb`, the installer, fixed-name copies for the README links, and `SHA256SUMS.txt` |
| `apt-repo` | Adds the `.deb` to the signed apt repository on `gh-pages` (keeps the five newest) |
| `winget` | Opens the winget update pull request (if set up) |

Users on Linux get the update through their Software Updater. Users on Windows see a button in
the app within a day, or get it from `winget upgrade`.
