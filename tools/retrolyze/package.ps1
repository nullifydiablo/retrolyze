# Assemble an offline Windows package from a compiled application and local dependencies.
[CmdletBinding()]
param(
    [Parameter(Mandatory)][string] $Executable,
    [Parameter(Mandatory)][string] $Destination,
    [Parameter(Mandatory)][string] $HlaeZip,
    [Parameter(Mandatory)][string] $FFmpeg,
    [Parameter(Mandatory)][string] $NodeExe,
    [Parameter(Mandatory)][string] $ParserDir,
    [string] $GeometryZip,
    [string[]] $Notices,
    # Node.js 22.14.0 for Windows x64. Supply a verified digest for another build.
    [string] $NodeSha256 = '33b1bc1a8aca11fd5a4f2699e51019c63c0af30cf437701d07af69be7706771b'
)
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne 'Win32NT') { throw 'Use Windows for packaging.' }

function Resolve-PackageFile([string] $File, [string] $Digest) {
    if (!(Test-Path -LiteralPath $File -PathType Leaf)) { throw "Missing file $File" }
    $path = (Resolve-Path -LiteralPath $File).ProviderPath
    if ($Digest -and (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $Digest) {
        throw "SHA-256 mismatch for $path"
    }
    return $path
}

$app = $ExecutionContext.SessionState.Path.GetUnresolvedProviderPathFromPSPath($Destination)
if (Test-Path -LiteralPath $app) { throw 'Choose a new package destination.' }
if ($NodeSha256 -notmatch '^[a-f0-9]{64}$') { throw 'Expected a SHA-256 digest for Node.js.' }
$exe = Resolve-PackageFile $Executable
$hlae = Resolve-PackageFile $HlaeZip '44eec643c4abbe2965b17a0b5e0a9afce5cb77f437b1907a5dd359c021e0dd86'
$video = Resolve-PackageFile $FFmpeg '2ce797a0f88d7f067180338fb227f7b1928ea727bd9a4d7a1d022f7c52af71a3'
$node = Resolve-PackageFile $NodeExe $NodeSha256
$manifest = Resolve-PackageFile (Join-Path $ParserDir 'package.json')
$pkg = Get-Content -LiteralPath $manifest -Raw | ConvertFrom-Json
if ($pkg.name -cne '@laihoe/demoparser2-win32-x64-msvc' -or $pkg.version -ne '0.42.3' -or
    $pkg.main -cne 'demoparser2.win32-x64-msvc.node') { throw 'Expected demoparser2 for Windows x64 0.42.3.' }
$binding = Resolve-PackageFile (Join-Path $ParserDir $pkg.main) 'a047191097baff5d935f2dac42a21d102227c28c4807564b6b80c3d6d8a4d66a'
if ($GeometryZip) {
    $geometry = Resolve-PackageFile $GeometryZip '1460297816a380a87ac11ef74fa844647ff9e70eb9110bf1cae7675e5706b827'
}

$parser = Join-Path $app 'parser'
$module = Join-Path $parser 'node_modules\@laihoe\demoparser2-win32-x64-msvc'
[IO.Directory]::CreateDirectory($module) | Out-Null
Copy-Item -LiteralPath $exe -Destination (Join-Path $app 'retrolyze.exe')
Copy-Item -LiteralPath "$PSScriptRoot\record.js", "$PSScriptRoot\README.md", "$PSScriptRoot\..\..\LICENSE" -Destination $app
Copy-Item -LiteralPath $node -Destination (Join-Path $parser 'node.exe')
Copy-Item -LiteralPath "$PSScriptRoot\parser.cjs" -Destination $parser
Copy-Item -LiteralPath $manifest, $binding -Destination $module
foreach ($name in 'README.md', 'LICENSE') {
    $file = Join-Path $ParserDir $name
    if (Test-Path -LiteralPath $file -PathType Leaf) { Copy-Item -LiteralPath $file -Destination $module }
}

Expand-Archive -LiteralPath $hlae -DestinationPath (Join-Path $app 'HLAE')
$bin = Join-Path $app 'HLAE\ffmpeg\bin'
[IO.Directory]::CreateDirectory($bin) | Out-Null
Copy-Item -LiteralPath $video -Destination (Join-Path $bin 'ffmpeg.exe')
$maps = Join-Path $app 'maps\2000952\geometry'
[IO.Directory]::CreateDirectory($maps) | Out-Null
if ($GeometryZip) {
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    $archive = [IO.Compression.ZipFile]::OpenRead($geometry)
    try {
        foreach ($entry in $archive.Entries) {
            if ($entry.FullName -cmatch '^[a-zA-Z0-9_-]+\.mesh$') {
                [IO.Compression.ZipFileExtensions]::ExtractToFile($entry, (Join-Path $maps $entry.Name))
            }
        }
    } finally { $archive.Dispose() }
}
if ($Notices) {
    $folder = Join-Path $app 'notices'
    [IO.Directory]::CreateDirectory($folder) | Out-Null
    Copy-Item -LiteralPath $Notices -Destination $folder -Recurse
}
Write-Host "Portable app ready in $app"
