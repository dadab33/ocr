$ErrorActionPreference = "Stop"

$repo = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $repo

if (-not (Get-Command python -ErrorAction SilentlyContinue)) {
    throw "Python 3.11+ est requis pour construire l’application."
}

python -c "import PyInstaller, pymupdf" 2>$null
if ($LASTEXITCODE -ne 0) {
    throw "Dépendances absentes. Installez-les depuis un dépôt de paquets local avec : python -m pip install --no-index --find-links .\wheelhouse -r requirements.txt"
}

$tesseractHome = $env:TESSERACT_HOME
if (-not $tesseractHome) {
    $tesseractHome = Join-Path $repo "vendor\tesseract"
}
$tesseractExe = Join-Path $tesseractHome "tesseract.exe"
$frenchModel = Join-Path $tesseractHome "tessdata\fra.traineddata"
if (-not (Test-Path $tesseractExe) -or -not (Test-Path $frenchModel)) {
    throw @"
Moteur OCR local incomplet. Placez une distribution Tesseract Windows dans vendor\tesseract
(avec tesseract.exe et tessdata\fra.traineddata), ou définissez TESSERACT_HOME.
Le binaire et les modèles sont embarqués dans l'EXE ; aucune connexion réseau n'est utilisée à l'exécution.
"@
}

$arguments = @(
    "-m", "PyInstaller", "--noconfirm", "--clean", "--onefile", "--noconsole",
    "--name", "OCRLocal",
    "--add-data", "web;web",
    "--add-data", "$($tesseractHome);tesseract",
    "--collect-all", "pymupdf",
    "--hidden-import", "pymupdf",
    "main.py"
)
python @arguments
if ($LASTEXITCODE -ne 0) {
    throw "La génération PyInstaller a échoué."
}

Write-Host "EXE créé : $repo\dist\OCRLocal.exe"
