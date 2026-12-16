# Build from the tools\framesift folder using a 64-bit Windows Python environment.
[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string] $HlaeZip,
    [Parameter(Mandatory=$true)][string] $Destination,
    [string] $Python = "python"
)
$ErrorActionPreference = "Stop"
if ([Environment]::OSVersion.Platform -ne "Win32NT") { throw "Use Windows to build FrameSift." }
$sha256 = "44eec643c4abbe2965b17a0b5e0a9afce5cb77f437b1907a5dd359c021e0dd86"
$zipFile = (Resolve-Path -LiteralPath $HlaeZip).Path
if ((Get-FileHash -LiteralPath $zipFile -Algorithm SHA256).Hash -ne $sha256) {
    throw "Expected the official hlae_2_193_2.zip release. Check the SHA-256 hash."
}
$ffmpeg = & $Python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())"
if ($LASTEXITCODE -ne 0 -or !(Test-Path -LiteralPath $ffmpeg -PathType Leaf)) { throw "Install imageio-ffmpeg." }
if ((Get-FileHash -LiteralPath $ffmpeg -Algorithm SHA256).Hash -ne "2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3") {
    throw "Expected FFmpeg from the Windows x64 wheel of imageio-ffmpeg 0.6.0."
}
$build = [IO.Path]::GetFullPath($ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination))
$app = Join-Path $build "FrameSift"
if (Test-Path -LiteralPath $app) { throw "Choose a new destination for the build." }
$stage = Join-Path $build "build"
New-Item -Path $stage -ItemType Directory -Force | Out-Null
& $Python -m PyInstaller --onedir --windowed --noupx --name FrameSift --log-level WARN `
    --paths $PSScriptRoot --distpath $build --workpath $stage --specpath $stage `
    --hidden-import pandas --hidden-import pyarrow --hidden-import polars --collect-all _polars_runtime_32 `
    --collect-all demoparser2 --collect-all awpy --collect-all av --collect-all websockets `
    --add-data "$PSScriptRoot\framesift\record.js;framesift" "$PSScriptRoot\desktop.py"
if ($LASTEXITCODE -ne 0) { throw "Packaging failed" }
$renderer = Join-Path $app "HLAE"
Expand-Archive -LiteralPath $zipFile -DestinationPath $renderer
$bin = Join-Path $renderer "ffmpeg\bin"
New-Item -ItemType Directory -Path $bin -Force | Out-Null
Copy-Item -LiteralPath $ffmpeg -Destination (Join-Path $bin "ffmpeg.exe")
Copy-Item -LiteralPath "$PSScriptRoot\WINDOWS.md", "$PSScriptRoot\..\..\LICENSE" -Destination $app
& $Python "$PSScriptRoot\collect_licenses.py" $app
if ($LASTEXITCODE -ne 0) { throw "Could not collect bundled licence notices." }
Write-Host "Portable app ready in $app"
