[CmdletBinding()]
param()

# Build-machine workflow. For a prebuilt, install-free deployment use setup-workpc.ps1.

$ErrorActionPreference = "Stop"
$repo = $PSScriptRoot
Set-Location $repo

if (-not (Test-Path (Join-Path $repo "build.ps1"))) {
    throw "Lancez ce script depuis une copie clonée du dépôt OCR Local."
}

function Refresh-ProcessPath {
    $machinePath = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $userPath = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = @($machinePath, $userPath) -join ";"
}

function Install-WingetPackage([string]$Id) {
    $winget = Get-Command winget.exe -ErrorAction SilentlyContinue
    if (-not $winget) {
        throw "winget est requis pour installer $Id automatiquement. Installez-le ou demandez à votre service informatique."
    }
    Write-Host "Installation de $Id..." -ForegroundColor Cyan
    & $winget.Source install --id $Id --exact --interactive --accept-source-agreements --accept-package-agreements
    if ($LASTEXITCODE -ne 0) {
        throw "L'installation de $Id a échoué (code $LASTEXITCODE)."
    }
    Refresh-ProcessPath
}

function Find-TesseractHome {
    $candidates = @(
        $env:TESSERACT_HOME,
        (Join-Path $repo "vendor\tesseract"),
        (Join-Path $env:ProgramFiles "Tesseract-OCR"),
        (Join-Path ${env:ProgramFiles(x86)} "Tesseract-OCR"),
        (Join-Path $env:LOCALAPPDATA "Programs\Tesseract-OCR")
    ) | Where-Object { $_ }

    foreach ($candidate in $candidates) {
        if (Test-Path (Join-Path $candidate "tesseract.exe")) {
            return (Resolve-Path $candidate).Path
        }
    }

    $command = Get-Command tesseract.exe -ErrorAction SilentlyContinue
    if ($command -and $command.Source) {
        $candidate = Split-Path -Parent $command.Source
        if (Test-Path (Join-Path $candidate "tesseract.exe")) {
            return $candidate
        }
    }
    return $null
}

function Invoke-VerifiedDownload {
    param(
        [Parameter(Mandatory)][string]$Url,
        [Parameter(Mandatory)][string]$Path,
        [Parameter(Mandatory)][long]$ExpectedBytes,
        [Parameter(Mandatory)][string]$ExpectedSha256
    )

    if (Test-Path -LiteralPath $Path) {
        $existing = Get-Item -LiteralPath $Path
        if ($existing.Length -eq $ExpectedBytes) {
            $existingHash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
            if ($existingHash -eq $ExpectedSha256) {
                Write-Host "Déjà téléchargé et vérifié : $(Split-Path -Leaf $Path)" -ForegroundColor DarkGreen
                return
            }
        }
        Remove-Item -LiteralPath $Path -Force
    }

    $parent = Split-Path -Parent $Path
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    Write-Host "Téléchargement de $(Split-Path -Leaf $Path)..." -ForegroundColor Cyan
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & curl.exe --fail --location --retry 3 --progress-bar --output $Path $Url
        $curlExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($curlExitCode -ne 0) {
        throw "Téléchargement échoué : $(Split-Path -Leaf $Path) (code $curlExitCode)."
    }

    $downloaded = Get-Item -LiteralPath $Path
    $downloadedHash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
    if ($downloaded.Length -ne $ExpectedBytes -or $downloadedHash -ne $ExpectedSha256) {
        throw "Taille ou SHA-256 incorrect pour $(Split-Path -Leaf $Path). Le fichier a été conservé pour diagnostic."
    }
    Write-Host "SHA-256 vérifié : $(Split-Path -Leaf $Path)" -ForegroundColor DarkGreen
}

Write-Host "== Pré-requis Windows ==" -ForegroundColor Cyan

$pythonLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
$pythonReady = $false
if ($pythonLauncher) {
    & $pythonLauncher.Source -3.12 --version *> $null
    $pythonReady = $LASTEXITCODE -eq 0
}
if (-not $pythonReady) {
    Install-WingetPackage "Python.Python.3.12"
    $pythonLauncher = Get-Command py.exe -ErrorAction SilentlyContinue
    if (-not $pythonLauncher) {
        throw "Python a été installé, mais py.exe n'est pas visible. Fermez puis rouvrez PowerShell et relancez ce script."
    }
    & $pythonLauncher.Source -3.12 --version *> $null
    if ($LASTEXITCODE -ne 0) {
        throw "Python 3.12 n'est pas disponible dans cette session. Rouvrez PowerShell et relancez ce script."
    }
}

$tesseractHome = Find-TesseractHome
if (-not $tesseractHome) {
    Install-WingetPackage "UB-Mannheim.TesseractOCR"
    $tesseractHome = Find-TesseractHome
}
if (-not $tesseractHome) {
    throw "Tesseract est introuvable. Installez Tesseract OCR pour Windows puis relancez le script."
}

# Keep a local copy so the build is self-contained and does not require admin
# rights to add the French trained data file to Program Files.
$localTesseractHome = Join-Path $repo "vendor\tesseract"
$sourceFull = [IO.Path]::GetFullPath($tesseractHome).TrimEnd("\")
$targetFull = [IO.Path]::GetFullPath($localTesseractHome).TrimEnd("\")
if ($sourceFull -ne $targetFull) {
    New-Item -ItemType Directory -Force -Path $localTesseractHome | Out-Null
    Get-ChildItem -LiteralPath $tesseractHome -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $localTesseractHome -Recurse -Force
    }
}

$tesseractExe = Join-Path $localTesseractHome "tesseract.exe"
$tessdata = Join-Path $localTesseractHome "tessdata"
$frenchModel = Join-Path $tessdata "fra.traineddata"
if (-not (Test-Path $tesseractExe)) {
    throw "tesseract.exe est introuvable dans $localTesseractHome."
}
if (-not (Test-Path $frenchModel)) {
    New-Item -ItemType Directory -Force -Path $tessdata | Out-Null
    Write-Host "Téléchargement du modèle français Tesseract..." -ForegroundColor Cyan
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        & curl.exe --fail --location --retry 3 --output $frenchModel "https://raw.githubusercontent.com/tesseract-ocr/tessdata/main/fra.traineddata"
        $curlExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    if ($curlExitCode -ne 0 -or -not (Test-Path $frenchModel) -or (Get-Item $frenchModel).Length -lt 1000000) {
        throw "Impossible d'installer tessdata français (fra.traineddata)."
    }
}
$env:TESSERACT_HOME = $localTesseractHome

Write-Host "== Environnement Python, tests et EXE ==" -ForegroundColor Cyan
$venvPython = Join-Path $repo ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPython)) {
    & $pythonLauncher.Source -3.12 -m venv (Join-Path $repo ".venv")
    if ($LASTEXITCODE -ne 0) { throw "Création de l'environnement Python impossible." }
}
$venvScripts = Join-Path $repo ".venv\Scripts"
$env:Path = "$venvScripts;$env:Path"
& $venvPython -m pip install -r (Join-Path $repo "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Installation des dépendances Python échouée." }

& $venvPython -m unittest discover -s (Join-Path $repo "tests") -v
if ($LASTEXITCODE -ne 0) { throw "Les tests ont échoué ; l'EXE n'a pas été construit." }

$expectedExe = [IO.Path]::GetFullPath((Join-Path $repo "dist\OCRLocal.exe"))
$runningApps = @(Get-Process -Name "OCRLocal" -ErrorAction SilentlyContinue | Where-Object {
    $_.Path -and [IO.Path]::GetFullPath($_.Path).Equals($expectedExe, [StringComparison]::OrdinalIgnoreCase)
})
if ($runningApps.Count -gt 0) {
    $runningIds = ($runningApps | ForEach-Object { $_.Id }) -join ", "
    throw "Fermez OCR Local avant le build (PID : $runningIds), puis relancez setup-workpc.ps1. Le script ne ferme pas l'application à votre place."
}

& (Join-Path $repo "build.ps1")
if ($LASTEXITCODE -ne 0 -or -not (Test-Path (Join-Path $repo "dist\OCRLocal.exe"))) {
    throw "La génération de dist\OCRLocal.exe a échoué."
}

Write-Host "== Moteur vision et poids Qwen3-VL ==" -ForegroundColor Cyan
$aiDir = Join-Path $repo "dist\ai"
$modelDir = Join-Path $aiDir "models\qwen3vl-2b"
$runtimeDir = Join-Path $aiDir "llama\runtime"
$modelBaseUrl = "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/main"

Invoke-VerifiedDownload `
    -Url "$modelBaseUrl/Qwen3VL-2B-Instruct-Q4_K_M.gguf?download=true" `
    -Path (Join-Path $modelDir "Qwen3VL-2B-Instruct-Q4_K_M.gguf") `
    -ExpectedBytes 1107409952 `
    -ExpectedSha256 "089D75C52F4B7FFC56BA998FFC50AAE89FCAFC755F9E7208AACCA281DCA6C2AE"

Invoke-VerifiedDownload `
    -Url "$modelBaseUrl/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf?download=true" `
    -Path (Join-Path $modelDir "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf") `
    -ExpectedBytes 445053216 `
    -ExpectedSha256 "F9A68FABBA69C3B81E153367B2C7521030B0FA8BB0DE400C9599C8E6725F9C82"

$llamaServer = Join-Path $runtimeDir "llama-server.exe"
$llamaReady = $false
if (Test-Path $llamaServer) {
    $previousPreference = $ErrorActionPreference
    try {
        $ErrorActionPreference = "Continue"
        $null = & $llamaServer --version 2>&1
        $llamaExitCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $previousPreference
    }
    $llamaReady = $llamaExitCode -eq 0
}
if (-not $llamaReady) {
    $llamaZip = Join-Path $env:TEMP "llama-b13368-bin-win-cpu-x64.zip"
    Invoke-VerifiedDownload `
        -Url "https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-win-cpu-x64.zip" `
        -Path $llamaZip `
        -ExpectedBytes 27446602 `
        -ExpectedSha256 "6DDC1B22F4D41C191097CB1474E6CCC64D76F006C2B178CB04C61E64CDDC103F"

    $extractDir = Join-Path $env:TEMP ("ocr-llama-" + [Guid]::NewGuid().ToString("N"))
    New-Item -ItemType Directory -Force -Path $extractDir, $runtimeDir | Out-Null
    try {
        Expand-Archive -LiteralPath $llamaZip -DestinationPath $extractDir -Force
        $serverInArchive = Get-ChildItem -LiteralPath $extractDir -Filter "llama-server.exe" -File -Recurse | Select-Object -First 1
        if (-not $serverInArchive) { throw "llama-server.exe est absent de l'archive llama.cpp." }
        Get-ChildItem -LiteralPath $serverInArchive.Directory.FullName -Force | ForEach-Object {
            Copy-Item -LiteralPath $_.FullName -Destination $runtimeDir -Recurse -Force
        }
    }
    finally {
        if (Test-Path -LiteralPath $extractDir) { Remove-Item -LiteralPath $extractDir -Recurse -Force }
    }
    if (-not (Test-Path $llamaServer)) { throw "llama-server.exe n'a pas été installé dans $runtimeDir." }
}

$sidecarReadme = @"
OCR Local — sidecar IA hors ligne

Distribuer ce dossier ai\ entier à côté de dist\OCRLocal.exe.
Poids Qwen3-VL-2B-Instruct : licence Apache-2.0.
Moteur llama.cpp : licence MIT ; conserver les licences de l'archive.
L'exécution n'effectue aucun téléchargement et llama-server écoute sur 127.0.0.1.
"@
Set-Content -LiteralPath (Join-Path $aiDir "README.txt") -Value $sidecarReadme -Encoding UTF8

Write-Host ""
Write-Host "Terminé. À copier ensemble sur le PC hors ligne :" -ForegroundColor Green
Write-Host "  $repo\dist\OCRLocal.exe"
Write-Host "  $repo\dist\ai\"
Write-Host "Les poids sont séparés de l'EXE ; le premier traitement CNI peut prendre environ une minute sur CPU."
