[CmdletBinding()]
param(
    [string]$Repository = "dadab33/ocr",
    [string]$ReleaseTag = "latest",
    [string]$ExeUrl = $env:OCRLOCAL_EXE_URL,
    [string]$ExeSha256 = $env:OCRLOCAL_EXE_SHA256,
    [string]$Destination = (Join-Path $env:LOCALAPPDATA "Programs\OCRLocal")
)

$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

if (-not $env:LOCALAPPDATA) {
    throw "Ce script est prévu pour Windows avec un profil utilisateur connecté."
}
if (-not (Get-Command curl.exe -ErrorAction SilentlyContinue)) {
    throw "curl.exe est requis (inclus avec les versions récentes de Windows). Aucun outil ne sera installé."
}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$destinationPath = [IO.Path]::GetFullPath($Destination)
$exePath = Join-Path $destinationPath "OCRLocal.exe"
$aiDir = Join-Path $destinationPath "ai"
$modelDir = Join-Path $aiDir "models\qwen3vl-2b"
$runtimeDir = Join-Path $aiDir "llama\runtime"
$stagingDir = Join-Path $env:TEMP ("OCRLocal-deploy-" + [Guid]::NewGuid().ToString("N"))

$modelBaseUrl = "https://huggingface.co/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/main"
$modelFile = "Qwen3VL-2B-Instruct-Q4_K_M.gguf"
$projectorFile = "mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf"
$modelBytes = 1107409952L
$modelSha256 = "089D75C52F4B7FFC56BA998FFC50AAE89FCAFC755F9E7208AACCA281DCA6C2AE"
$projectorBytes = 445053216L
$projectorSha256 = "F9A68FABBA69C3B81E153367B2C7521030B0FA8BB0DE400C9599C8E6725F9C82"
$runtimeUrl = "https://github.com/ggml-org/llama.cpp/releases/download/b13368/llama-b13368-bin-win-cpu-x64.zip"
$runtimeBytes = 27446602L
$runtimeSha256 = "6DDC1B22F4D41C191097CB1474E6CCC64D76F006C2B178CB04C61E64CDDC103F"
$releaseExeBytes = 224220674L
$releaseExeSha256 = "0B1292F77E1679723A8D22A09260B77E0468A8C64401FF570C5F549A64A957C1"
$previousReleases = @{
    "v0.1.1" = @{ Bytes = 224217842L; Sha256 = "25060306B8F7FF876B73AE9B4619AAC2DB078C7F935A7748EDBEC1C3A4F7EBF6" }
    "v0.1.0" = @{ Bytes = 224205884L; Sha256 = "B85C0BCC7A9BB27E7F9C02B349F726CE0AC3F0B45BBF763CF9A1DE32983D19F7" }
}

function Test-ProcessAtPath([string]$Name, [string]$Path) {
    $fullPath = [IO.Path]::GetFullPath($Path)
    return @(
        Get-CimInstance Win32_Process -Filter "name='$Name'" -ErrorAction SilentlyContinue |
            Where-Object {
                $_.ExecutablePath -and
                [IO.Path]::GetFullPath($_.ExecutablePath).Equals($fullPath, [StringComparison]::OrdinalIgnoreCase)
            }
    )
}

function Download-VerifiedFile(
    [string]$Url,
    [string]$Path,
    [long]$ExpectedBytes,
    [string]$ExpectedSha256
) {
    if (Test-Path -LiteralPath $Path) {
        $existing = Get-Item -LiteralPath $Path
        $existingHash = (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash
        if ($existing.Length -eq $ExpectedBytes -and $existingHash -eq $ExpectedSha256) {
            Write-Host "Déjà présent et vérifié : $(Split-Path -Leaf $Path)" -ForegroundColor DarkGreen
            return
        }
        throw "Le fichier existe mais ne correspond pas à l’empreinte officielle : $Path. Il n’a pas été remplacé."
    }

    $stagedPath = Join-Path $stagingDir ([Guid]::NewGuid().ToString("N") + "-" + (Split-Path -Leaf $Path))
    Write-Host "Téléchargement : $(Split-Path -Leaf $Path)" -ForegroundColor Cyan
    & curl.exe --fail --location --retry 3 --progress-bar --output $stagedPath $Url
    if ($LASTEXITCODE -ne 0) {
        throw "Échec du téléchargement de $(Split-Path -Leaf $Path) (curl $LASTEXITCODE)."
    }

    $download = Get-Item -LiteralPath $stagedPath
    $downloadHash = (Get-FileHash -LiteralPath $stagedPath -Algorithm SHA256).Hash
    if ($download.Length -ne $ExpectedBytes -or $downloadHash -ne $ExpectedSha256) {
        throw "Taille ou SHA-256 incorrect pour $(Split-Path -Leaf $Path). Le fichier temporaire est conservé dans $stagingDir."
    }
    Move-Item -LiteralPath $stagedPath -Destination $Path
    Write-Host "SHA-256 vérifié : $(Split-Path -Leaf $Path)" -ForegroundColor DarkGreen
}

function Download-Exe([string]$Path, [string]$DirectUrl, [string]$DirectSha256) {
    $expectedBytes = $null
    $expectedHash = $DirectSha256
    $downloadUrl = $DirectUrl

    if (-not $downloadUrl) {
        if ($ReleaseTag -eq "latest") {
            $downloadUrl = "https://github.com/$Repository/releases/latest/download/OCRLocal.exe"
        } else {
            $escapedTag = [Uri]::EscapeDataString($ReleaseTag)
            $downloadUrl = "https://github.com/$Repository/releases/download/$escapedTag/OCRLocal.exe"
        }

        if (-not $expectedHash -and ($ReleaseTag -eq "latest" -or $ReleaseTag -eq "v0.1.2")) {
            $expectedBytes = $releaseExeBytes
            $expectedHash = $releaseExeSha256
        } elseif (-not $expectedHash -and $previousReleases.ContainsKey($ReleaseTag)) {
            $expectedBytes = $previousReleases[$ReleaseTag].Bytes
            $expectedHash = $previousReleases[$ReleaseTag].Sha256
        }
    }

    $stagedPath = Join-Path $stagingDir "OCRLocal.exe.download"
    Write-Host "Téléchargement de l’EXE..." -ForegroundColor Cyan
    try {
        Invoke-WebRequest -Uri $downloadUrl -OutFile $stagedPath -UseBasicParsing -UserAgent "OCRLocal-deploy"
    } catch {
        throw "Échec du téléchargement de l’EXE depuis $downloadUrl : $($_.Exception.Message)"
    }

    $download = Get-Item -LiteralPath $stagedPath
    if ($download.Length -lt 20000000) {
        throw "Le fichier téléchargé est trop petit pour être l’EXE attendu ($($download.Length) octets). Vérifie la Release ou OCRLOCAL_EXE_URL."
    }
    if ($null -ne $expectedBytes -and $download.Length -ne $expectedBytes) {
        throw "Taille incorrecte pour l’EXE : $($download.Length), attendu $expectedBytes."
    }

    $stream = [IO.File]::OpenRead($stagedPath)
    try {
        $signature = New-Object byte[] 2
        [void]$stream.Read($signature, 0, 2)
    } finally { $stream.Dispose() }
    if ($signature[0] -ne 0x4D -or $signature[1] -ne 0x5A) {
        throw "Le téléchargement ne ressemble pas à un exécutable Windows (signature MZ absente)."
    }

    $actualHash = (Get-FileHash -LiteralPath $stagedPath -Algorithm SHA256).Hash
    if ($expectedHash -and $actualHash -ne $expectedHash.ToUpperInvariant()) {
        throw "SHA-256 incorrect pour l’EXE. Le fichier n’a pas été installé dans le dossier cible."
    }
    Move-Item -LiteralPath $stagedPath -Destination $Path -Force
    Write-Host "EXE téléchargé. SHA-256 : $actualHash" -ForegroundColor DarkGreen
}

if ($ExeUrl -and ([Uri]$ExeUrl).Scheme -ne "https") {
    throw "ExeUrl doit utiliser HTTPS."
}

$runningExe = Test-ProcessAtPath -Name "OCRLocal.exe" -Path $exePath
if ($runningExe.Count -gt 0) {
    throw "Ferme OCRLocal.exe depuis $destinationPath avant la mise à jour. Le script ne ferme jamais l’application à ta place."
}
$existingServer = Join-Path $runtimeDir "llama-server.exe"
$runningServer = Test-ProcessAtPath -Name "llama-server.exe" -Path $existingServer
if ($runningServer.Count -gt 0) {
    throw "Ferme l’application OCR qui utilise le moteur IA dans $destinationPath avant la mise à jour."
}

New-Item -ItemType Directory -Force -Path $destinationPath,$modelDir,$runtimeDir,$stagingDir | Out-Null
$success = $false
try {
    Download-Exe -Path $exePath -DirectUrl $ExeUrl -DirectSha256 $ExeSha256

    Download-VerifiedFile `
        -Url "$modelBaseUrl/$modelFile?download=true" `
        -Path (Join-Path $modelDir $modelFile) `
        -ExpectedBytes $modelBytes `
        -ExpectedSha256 $modelSha256

    Download-VerifiedFile `
        -Url "$modelBaseUrl/$projectorFile?download=true" `
        -Path (Join-Path $modelDir $projectorFile) `
        -ExpectedBytes $projectorBytes `
        -ExpectedSha256 $projectorSha256

    $runtimeReady = $false
    if (Test-Path -LiteralPath $existingServer) {
        $versionOutput = (& $existingServer --version 2>&1 | Out-String)
        $runtimeReady = $LASTEXITCODE -eq 0 -and $versionOutput -match "build 13368"
        if (-not $runtimeReady) {
            throw "Le llama-server présent n’est pas le runtime b13368 attendu. Déplace le dossier $runtimeDir avant de relancer."
        }
        Write-Host "Moteur llama.cpp déjà présent : $($versionOutput.Trim())" -ForegroundColor DarkGreen
    }

    if (-not $runtimeReady) {
        $runtimeZip = Join-Path $stagingDir "llama-b13368-bin-win-cpu-x64.zip"
        Download-VerifiedFile -Url $runtimeUrl -Path $runtimeZip -ExpectedBytes $runtimeBytes -ExpectedSha256 $runtimeSha256
        $extractDir = Join-Path $stagingDir "llama-extracted"
        New-Item -ItemType Directory -Force -Path $extractDir | Out-Null
        Expand-Archive -LiteralPath $runtimeZip -DestinationPath $extractDir -Force
        $serverInArchive = Get-ChildItem -LiteralPath $extractDir -Filter "llama-server.exe" -File -Recurse | Select-Object -First 1
        if (-not $serverInArchive) { throw "llama-server.exe absent de l’archive llama.cpp vérifiée." }
        Get-ChildItem -LiteralPath $serverInArchive.Directory.FullName -Force |
            ForEach-Object { Copy-Item -LiteralPath $_.FullName -Destination $runtimeDir -Recurse -Force }
        if (-not (Test-Path -LiteralPath $existingServer)) { throw "Installation portable de llama.cpp incomplète dans $runtimeDir." }
        $versionOutput = (& $existingServer --version 2>&1 | Out-String)
        if ($LASTEXITCODE -ne 0 -or $versionOutput -notmatch "build 13368") { throw "Le moteur llama.cpp extrait n’est pas le runtime b13368 attendu : $versionOutput" }
        Write-Host "Moteur portable prêt : $($versionOutput.Trim())" -ForegroundColor DarkGreen
    }

    $sidecarReadme = @"
OCR Local — modèle IA local, sans installation

Lancer OCRLocal.exe en gardant le dossier ai à côté.
Le modèle Qwen3-VL et le moteur llama.cpp sont stockés localement.
L’application ne télécharge rien au démarrage et le moteur écoute sur 127.0.0.1.
Qwen3-VL : licence Apache-2.0. llama.cpp : licence MIT.
"@
    Set-Content -LiteralPath (Join-Path $aiDir "README.txt") -Value $sidecarReadme -Encoding UTF8
    $manifest = [ordered]@{
        exe = "OCRLocal.exe"
        exe_sha256 = (Get-FileHash -LiteralPath $exePath -Algorithm SHA256).Hash
        model = $modelFile
        model_sha256 = $modelSha256
        projector = $projectorFile
        projector_sha256 = $projectorSha256
        llama_runtime = "b13368 Windows CPU x64"
    }
    Set-Content -LiteralPath (Join-Path $destinationPath "deployment-manifest.json") -Value ($manifest | ConvertTo-Json -Depth 4) -Encoding UTF8
    $success = $true
} finally {
    if ($success -and (Test-Path -LiteralPath $stagingDir)) {
        Remove-Item -LiteralPath $stagingDir -Recurse -Force
    }
}

Write-Host ""
Write-Host "Déploiement terminé dans : $destinationPath" -ForegroundColor Green
Write-Host "À lancer : $exePath"
Write-Host "Modèle IA : $aiDir (à conserver à côté de l’EXE)"
Write-Host "Aucune installation Windows, modification du PATH ou écriture au registre n’a été effectuée."
