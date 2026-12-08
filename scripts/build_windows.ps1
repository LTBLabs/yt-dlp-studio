# Build the Windows app and installer:
#   dist\pyinstaller\yt-dlp Studio\yt-dlp Studio.exe   (the app)
#   dist\yt-dlp-Studio-Setup-<version>.exe             (the installer)
#
# Needs Python 3.10+ (python.org build, which includes Tk) and Inno Setup 6.3+ (iscc.exe).
#   powershell -ExecutionPolicy Bypass -File scripts\build_windows.ps1
$ErrorActionPreference = "Stop"
Set-Location (Join-Path $PSScriptRoot "..")

$version = (python -c "import ytdlp_studio as m; print(m.__version__)").Trim()
$repo = (python -c "import ytdlp_studio as m; print(m.GITHUB_REPO)").Trim()
Write-Host "Building yt-dlp Studio $version"

python -m pip install --upgrade --quiet pyinstaller pillow
if ($LASTEXITCODE) { throw "pip install failed" }

$root = (Get-Location).Path  # absolute paths: PyInstaller resolves relative ones against --specpath
python -m PyInstaller --noconfirm --clean --windowed `
    --name "yt-dlp Studio" `
    --paths "$root" `
    --icon "$root\ytdlp_studio\assets\icon.ico" `
    --add-data "$root\ytdlp_studio\assets;ytdlp_studio\assets" `
    --collect-submodules ytdlp_studio `
    --distpath "$root\dist\pyinstaller" --workpath "$root\build\pyinstaller" --specpath "$root\build" `
    "$root\packaging\windows\launch.py"
if ($LASTEXITCODE) { throw "PyInstaller failed" }

$iscc = (Get-Command iscc.exe -ErrorAction SilentlyContinue).Source
if (-not $iscc) {
    $iscc = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe",
              "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe") | Where-Object { Test-Path $_ } | Select-Object -First 1
}
if (-not $iscc) { throw "Inno Setup not found. Install it with: winget install JRSoftware.InnoSetup" }

$src = (Resolve-Path "dist\pyinstaller\yt-dlp Studio").Path
& $iscc /Q "/DAppVersion=$version" "/DRepo=$repo" "/DSourceDir=$src" "packaging\windows\yt-dlp-studio.iss"
if ($LASTEXITCODE) { throw "Inno Setup failed" }
Write-Host "Done: dist\yt-dlp-Studio-Setup-$version.exe"
