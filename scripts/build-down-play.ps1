[CmdletBinding()]
param(
    [string]$MpvArchive,
    [string]$InnoCompiler,
    [switch]$ReuseBinary
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $project 'runtime'
$binary = Join-Path $project 'build/windows/DownPlay'
$dist = Join-Path $project 'dist'

if (-not $InnoCompiler) {
    $inno = Get-Command ISCC.exe -ErrorAction SilentlyContinue
    $InnoCompiler = if ($inno) { $inno.Source } else { Join-Path $env:ProgramFiles 'Inno Setup 7/ISCC.exe' }
}
if (-not (Test-Path -LiteralPath $InnoCompiler -PathType Leaf)) {
    throw 'Install Inno Setup 7 or pass -InnoCompiler with the path to ISCC.exe.'
}

Push-Location -LiteralPath $project
try {
    & (Join-Path $PSScriptRoot 'setup-player-runtime.ps1') -MpvArchive $MpvArchive
    uv sync --locked --group build --python 3.13
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the locked Python dependencies.' }
    $python = Join-Path $project '.venv/Scripts/python.exe'
    'import sys, sysconfig; sys.exit(int(sysconfig.get_platform() != "win-amd64"))' | & $python -
    if ($LASTEXITCODE -ne 0) { throw 'The build requires Windows x64 Python.' }
    $version = & $python -c 'from app.config.constants import APP_VERSION; print(APP_VERSION)'
    if (-not $ReuseBinary) {
        & $python (Join-Path $PSScriptRoot 'bundle-down-play.py')
        if ($LASTEXITCODE -ne 0) { throw 'The Down Play build failed.' }
    }
    if (-not (Test-Path -LiteralPath (Join-Path $binary 'DownPlay.exe') -PathType Leaf)) {
        throw 'The standalone build is missing.'
    }

    $cmake = (Get-Command cmake.exe -ErrorAction SilentlyContinue).Source
    if (-not $cmake) {
        $vswhere = Join-Path ${env:ProgramFiles(x86)} 'Microsoft Visual Studio/Installer/vswhere.exe'
        $cmake = & $vswhere -latest -products '*' -find 'Common7\IDE\CommonExtensions\Microsoft\CMake\CMake\bin\cmake.exe'
    }
    if (-not $cmake) { throw 'CMake is required to build the bundled ghd command-line tool.' }
    $cliWork = Join-Path $project 'build/ghd'
    & $cmake -S (Join-Path $project 'tools/ghd') -B $cliWork -A x64
    if ($LASTEXITCODE -ne 0) { throw 'Could not configure the ghd build.' }
    & $cmake --build $cliWork --config Release
    if ($LASTEXITCODE -ne 0) { throw 'Could not build ghd.' }

    $danmakuWork = Join-Path $project 'build/danmaku'
    & $cmake -S (Join-Path $project 'tools/danmaku') -B $danmakuWork -A x64
    if ($LASTEXITCODE -ne 0) { throw 'Could not configure the danmaku compositor.' }
    & $cmake --build $danmakuWork --config Release
    if ($LASTEXITCODE -ne 0) { throw 'Could not build the danmaku compositor.' }
    Copy-Item -LiteralPath (Join-Path $danmakuWork 'Release/downplay-danmaku.dll') -Destination $runtime

    $bundleRuntime = Join-Path $binary 'runtime'
    $bundleLicenses = Join-Path $binary 'licenses'
    $bundleBin = Join-Path $binary 'bin'
    New-Item -ItemType Directory -Path $bundleRuntime, $bundleLicenses, $bundleBin -Force | Out-Null
    Copy-Item -LiteralPath (Join-Path $cliWork 'Release/ghd.exe') -Destination $bundleBin
    $allparseBin = Join-Path $project 'bin/allparse-server.exe'
    if (-not (Test-Path -LiteralPath $allparseBin -PathType Leaf)) {
        & (Join-Path $PSScriptRoot 'build-allparse.ps1')
    }
    if (Test-Path -LiteralPath $allparseBin -PathType Leaf) {
        Copy-Item -LiteralPath $allparseBin -Destination $bundleBin
    } else {
        throw 'Missing bin/allparse-server.exe sidecar binary.'
    }
    foreach ($file in 'libmpv-2.dll', 'downplay-danmaku.dll', 'human_segmentation_pphumanseg_2023mar.onnx') {
        Copy-Item -LiteralPath (Join-Path $runtime $file) -Destination $bundleRuntime
    }
    Copy-Item -LiteralPath (Join-Path $runtime 'PPHumanSeg-LICENSE.txt') -Destination $bundleLicenses
    Get-ChildItem -LiteralPath (Join-Path $runtime 'licenses') -File | Copy-Item -Destination $bundleLicenses

    foreach ($file in 'README.md', 'LICENSE', 'THIRD_PARTY.md') {
        Copy-Item -LiteralPath (Join-Path $project $file) -Destination $binary
    }
    $pythonLicense = 'from pathlib import Path; from sys import base_prefix; print(Path(base_prefix) / "LICENSE.txt")' | & $python -
    if (Test-Path -LiteralPath $pythonLicense -PathType Leaf) {
        Copy-Item -LiteralPath $pythonLicense -Destination (Join-Path $bundleLicenses 'Python-LICENSE.txt')
    }
    $sitePackages = Join-Path $project '.venv/Lib/site-packages'
    foreach ($file in 'LICENSE', 'ThirdPartyNotices.txt') {
        Copy-Item -LiteralPath (Join-Path $sitePackages "onnxruntime/$file") `
            -Destination (Join-Path $bundleLicenses "ONNXRuntime-$file.txt")
    }
    foreach ($metadata in Get-ChildItem -LiteralPath $sitePackages -Directory -Filter '*.dist-info') {
        if ($metadata.Name -match '^(pytest|pluggy|iniconfig|types_libtorrent)[_-]') { continue }
        $notices = Get-ChildItem -LiteralPath $metadata.FullName |
            Where-Object { $_.Name -match '^(licen[cs]e|copying|notice)' }
        if ($notices) {
            $packageName = $metadata.Name -replace '\.dist-info$', ''
            $target = Join-Path $bundleLicenses $packageName
            New-Item -ItemType Directory -Path $target -Force | Out-Null
            Copy-Item -LiteralPath $notices.FullName -Destination $target -Recurse -Force
        }
    }

    & $InnoCompiler "/DAppVersion=$version" "/DPayload=$binary" "/O$dist" `
        (Join-Path $PSScriptRoot 'DownPlay.iss')
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the installer.' }
    New-Item -ItemType Directory -Path (Join-Path $binary 'DownPlay') -Force | Out-Null
    $archive = Join-Path $dist "DownPlay-$version-win-x64-portable.zip"
    & tar.exe -a -cf $archive -C $binary .
    if ($LASTEXITCODE -ne 0) { throw 'Could not create the portable ZIP.' }

    $installer = Join-Path $dist "DownPlay-$version-win-x64-setup.exe"
    Get-FileHash -LiteralPath $installer, $archive -Algorithm SHA256 |
        ForEach-Object { "$($_.Hash.ToLowerInvariant()) *$(Split-Path -Leaf $_.Path)" } |
        Set-Content -LiteralPath (Join-Path $dist 'SHA256SUMS.txt') -Encoding ascii
    Get-Item -LiteralPath $installer, $archive | Select-Object FullName, Length
} finally {
    Pop-Location
}
