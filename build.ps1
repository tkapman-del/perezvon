# Builds dist\Perezvon.exe and release\Perezvon-<version>.zip
# First time:  python -m venv .venv ; .venv\Scripts\pip install -r requirements.txt
$ErrorActionPreference = 'Continue'  # PyInstaller logs to stderr
Set-Location $PSScriptRoot
$py = if (Test-Path .venv\Scripts\python.exe) { '.venv\Scripts\python.exe' } elseif (Test-Path ..\.venv\Scripts\python.exe) { '..\.venv\Scripts\python.exe' } else { 'python' }
$ver = (& $py -c "import core; print(core.VERSION)").Trim()
& $py -m PyInstaller --noconfirm --clean Perezvon.spec
if ($LASTEXITCODE -or -not (Test-Path dist\Perezvon.exe)) { throw 'PyInstaller failed' }
$ErrorActionPreference = 'Stop'
$stage = "release\Perezvon"
if (Test-Path release) { Remove-Item release -Recurse -Force }
New-Item -ItemType Directory -Force $stage | Out-Null
Copy-Item dist\Perezvon.exe, README.txt, perezvon.config.example.json $stage
Copy-Item dist\Perezvon.exe release\
Compress-Archive -Path $stage -DestinationPath "release\Perezvon-$ver.zip"
Write-Host "Done: version $ver -> release\"
