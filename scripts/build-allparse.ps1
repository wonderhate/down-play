[CmdletBinding()]
param(
    [string]$Source,
    [string]$OutFile,
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$project = Split-Path -Parent $PSScriptRoot
$python = Join-Path $project '.venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $python -PathType Leaf)) {
    $python = 'python'
}

$argsList = @((Join-Path $PSScriptRoot 'build-allparse.py'))
if ($Source) { $argsList += @('--source', $Source) }
if ($OutFile) { $argsList += @('--outfile', $OutFile) }
if ($SkipInstall) { $argsList += '--skip-install' }

& $python @argsList
if ($LASTEXITCODE -ne 0) {
    throw "ALLParse build failed with exit code $LASTEXITCODE."
}
