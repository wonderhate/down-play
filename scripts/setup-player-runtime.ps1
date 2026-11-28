[CmdletBinding()]
param([string]$MpvArchive)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$runtime = Join-Path $project 'runtime'
$licenses = Join-Path $runtime 'licenses'
$downloads = Join-Path $project 'build/downloads'
New-Item -ItemType Directory -Path $runtime, $licenses, $downloads -Force | Out-Null

function Test-Digest([string]$Path, [string]$Digest) {
    (Test-Path -LiteralPath $Path -PathType Leaf) -and
        ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash -eq $Digest)
}

function Get-RuntimeFile([string]$Uri, [string]$Path, [string]$Digest) {
    if ($Digest -and (Test-Digest $Path $Digest)) {
        return
    }
    if (-not $Digest -and (Test-Path -LiteralPath $Path -PathType Leaf)) {
        return
    }
    $partial = "$Path.part"
    & curl.exe --fail --silent --show-error --location --retry 2 --connect-timeout 15 --max-time 160 --output $partial $Uri
    if ($LASTEXITCODE -ne 0 -or ($Digest -and -not (Test-Digest $partial $Digest))) {
        throw "Could not download or verify $Uri"
    }
    Move-Item -LiteralPath $partial -Destination $Path -Force
}

$mpvTag = '2026-11-27-1eab28e7b5'
$mpvAsset = 'mpv-dev-lgpl-x86_64-20261127-git-1eab28e7b5.7z'
$archiveDigest = 'a9476cc15ab1b8d486307ba1fd5066a4e44ce40d86a103a51e9c0608f226d2ba'
$libraryDigest = '829d3598c4aa6d0bf604e126dc14ffa963925a049ee7b019d5185aef1e0bac7c'
$archive = Join-Path $downloads $mpvAsset
$library = Join-Path $runtime 'libmpv-2.dll'
if ($MpvArchive) {
    $archive = (Resolve-Path -LiteralPath $MpvArchive).Path
    if (-not (Test-Digest $archive $archiveDigest)) {
        throw 'The supplied libmpv archive does not match the pinned release.'
    }
}
if (-not (Test-Digest $library $libraryDigest)) {
    if (-not $MpvArchive) {
        Get-RuntimeFile "https://github.com/zhongfly/mpv-winbuild/releases/download/$mpvTag/$mpvAsset" $archive $archiveDigest
    }
    & tar.exe -xf $archive -C $runtime libmpv-2.dll
    if ($LASTEXITCODE -ne 0 -or -not (Test-Digest $library $libraryDigest)) {
        throw 'Could not extract and verify the libmpv DLL.'
    }
}

$modelRoot = 'opencv/opencv_zoo/2027dd2f5a8a5746b5d4964900a0465afc6d3a53/models/human_segmentation_pphumanseg'
$model = 'human_segmentation_pphumanseg_2023mar.onnx'
Get-RuntimeFile "https://media.githubusercontent.com/media/$modelRoot/$model" `
    (Join-Path $runtime $model) '552d8a984054e59b5d773d24b9b12022b22046ceb2bbc4c9aaeaceb36a9ddf24'
Get-RuntimeFile "https://raw.githubusercontent.com/$modelRoot/LICENSE" `
    (Join-Path $runtime 'PPHumanSeg-LICENSE.txt') 'd9cf3b547fa4232fb9285f2db52e909f10f00781aaf64a6d0bb90c55149f1363'

$mpv = 'https://raw.githubusercontent.com/mpv-player/mpv/1eab28e7b5adab874dbe3dc5bb3883ec34be3d94'
$ffmpeg = 'https://raw.githubusercontent.com/FFmpeg/FFmpeg/7fdb4c234'
$notices = @{
    'mpv-LICENSE.LGPL.txt' = "$mpv/LICENSE.LGPL"
    'mpv-Copyright.txt' = "$mpv/Copyright"
    'LGPL-3.0.txt' = "$ffmpeg/COPYING.LGPLv3"
    'GPL-3.0.txt' = "$ffmpeg/COPYING.GPLv3"
}
foreach ($name in $notices.Keys) {
    Get-RuntimeFile $notices[$name] (Join-Path $licenses $name)
}
