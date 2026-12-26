$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot

# Install every runtime dependency into the same Python environment used by PyInstaller.
python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "Unable to upgrade pip." }

python -m pip install --upgrade -r "requirements-build.txt"
if ($LASTEXITCODE -ne 0) { throw "Unable to install the PisoNet client build dependencies." }

# Fail early with a clear message instead of producing an incomplete EXE.
python -c "import requests, PIL, keyboard, comtypes, pycaw, pytz, ntplib, win32serviceutil, servicemanager"
if ($LASTEXITCODE -ne 0) { throw "A required Python module is still missing. Check requirements-build.txt and the Python environment." }

$release = Join-Path $PSScriptRoot "release"
$payload = Join-Path $PSScriptRoot ".installer_payload"
$work = Join-Path $PSScriptRoot ".build_work"

# The release folder contains only the single installer distributed to clients.
foreach ($path in @($release, $payload, $work)) {
    if (Test-Path $path) { Remove-Item $path -Recurse -Force }
}
New-Item -ItemType Directory -Path $release, $payload, $work | Out-Null

try {
    # Build the client as a self-contained EXE. Collect package submodules,
    # data files and binaries for libraries that use dynamic imports/native DLLs.
    python -m PyInstaller --noconfirm --clean --onefile --noconsole --name "SufyanPisoNetTimer" --distpath $payload --workpath (Join-Path $work "app") --specpath $work --hidden-import=win32timezone --hidden-import=pythoncom --hidden-import=pywintypes --collect-all=requests --collect-all=PIL --collect-all=keyboard --collect-all=comtypes --collect-all=pycaw --collect-all=pytz --collect-all=ntplib "PisoNetTimer.py"
    if ($LASTEXITCODE -ne 0) { throw "Failed to build PisoNetTimer application." }
    if (-not (Test-Path (Join-Path $payload "SufyanPisoNetTimer.exe"))) { throw "Client EXE was not created." }

    # Build the Windows watchdog service with its pywin32 dependencies.
    python -m PyInstaller --noconfirm --clean --onefile --console --name "SufyanPisoNetTimerService" --distpath $payload --workpath (Join-Path $work "service") --specpath $work --hidden-import=servicemanager --hidden-import=win32timezone --hidden-import=pythoncom --hidden-import=pywintypes --hidden-import=win32serviceutil --hidden-import=win32service --hidden-import=win32event --hidden-import=win32process --hidden-import=win32profile --hidden-import=win32security --hidden-import=win32ts "service.py"
    if ($LASTEXITCODE -ne 0) { throw "Failed to build PisoNetTimer Windows service." }
    if (-not (Test-Path (Join-Path $payload "SufyanPisoNetTimerService.exe"))) { throw "Service EXE was not created." }

    python -m PyInstaller --noconfirm --clean --onefile --noconsole --name "uninstall_helper" --distpath $payload --workpath (Join-Path $work "uninstaller") --specpath $work "uninstall_helper.py"
    if ($LASTEXITCODE -ne 0) { throw "Failed to build uninstaller helper." }

    Copy-Item "sufyan\*" $payload -Force

    python -m PyInstaller --noconfirm --clean --onefile --noconsole --uac-admin --name "PisoNetSetup" --distpath $release --workpath (Join-Path $work "installer") --specpath $work --add-binary "$payload\SufyanPisoNetTimer.exe;." --add-binary "$payload\SufyanPisoNetTimerService.exe;." --add-binary "$payload\uninstall_helper.exe;." --add-data "$payload\detail.json;." --add-data "$payload\wallpapersden.com_valorant-hd-gaming_1920x1080.jpg;." "installer.py"
    if ($LASTEXITCODE -ne 0) { throw "Failed to build PisoNetSetup.exe." }
    if (-not (Test-Path (Join-Path $release "PisoNetSetup.exe"))) { throw "Final installer was not created." }

    Write-Host ""
    Write-Host "Build completed. Final release contains one file:"
    Write-Host (Join-Path $release "PisoNetSetup.exe")
}
finally {
    if (Test-Path $payload) { Remove-Item $payload -Recurse -Force }
    if (Test-Path $work) { Remove-Item $work -Recurse -Force }
}
