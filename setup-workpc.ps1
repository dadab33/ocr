[CmdletBinding()]
param(
    [string]$Repository = "dadab33/ocr",
    [string]$ReleaseTag = "latest",
    [string]$ExeUrl = $env:OCRLOCAL_EXE_URL,
    [string]$ExeSha256 = $env:OCRLOCAL_EXE_SHA256,
    [string]$Destination = (Join-Path $env:LOCALAPPDATA "Programs\OCRLocal")
)

$ErrorActionPreference = "Stop"
$deployScript = Join-Path $PSScriptRoot "deploy-workpc.ps1"
if (-not (Test-Path -LiteralPath $deployScript)) {
    throw "deploy-workpc.ps1 est absent du dépôt. Re-télécharge le dépôt ou le script complet."
}

& $deployScript @PSBoundParameters
