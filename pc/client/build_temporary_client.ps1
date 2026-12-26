$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Build only the interactive client EXE for temporary Startup-folder use.
# This does not install a Windows service or modify Windows Firewall.
python -m pip install --upgrade -r "requirements-build.txt"
if ($LASTEXITCODE -ne 0) { throw "Unable to install the PisoNet build dependencies." }

python -c "import requests, PIL, keyboard, comtypes, pycaw, pytz, ntplib"
if ($LASTEXITCODE -ne 0) { throw "A required client module is missing from the build Python environment." }

$output = Join-Path $PSScriptRoot "release-temp"
$work = Join-Path $PSScriptRoot ".build_temp_work"
if (Test-Path $output) { Remove-Item $output -Recurse -Force }
if (Test-Path $work) { Remove-Item $work -Recurse -Force }
New-Item -ItemType Directory -Path $output, $work | Out-Null

python -m PyInstaller --noconfirm --clean --onefile --noconsole --name "SufyanPisoNetTimer" --distpath $output --workpath $work --specpath $work --hidden-import=win32timezone --hidden-import=pythoncom --hidden-import=pywintypes --collect-all=requests --collect-all=PIL --collect-all=keyboard --collect-all=comtypes --collect-all=pycaw --collect-all=pytz --collect-all=ntplib "PisoNetTimer.py"
if ($LASTEXITCODE -ne 0) { throw "Failed to build the temporary client EXE." }

$exe = Join-Path $output "SufyanPisoNetTimer.exe"
if (-not (Test-Path $exe)) { throw "Client EXE was not created." }

if (Test-Path $work) { Remove-Item $work -Recurse -Force }
Write-Host ""
Write-Host "Temporary client EXE created:"
Write-Host $exe
Write-Host "Copy this EXE to C:\sufyan on the client PC, replacing the old one."
Write-Host "Then put startup_client.bat in the user's shell:startup folder."
