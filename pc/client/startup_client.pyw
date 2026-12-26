"""Temporary Startup-folder launcher for the PisoNet client.

This launcher starts the existing packaged client directly.
It does NOT install a Windows service, modify Windows Firewall, or change
any client settings. Place this .pyw file in the current user's Startup folder.
"""

import os
import subprocess
import time
import traceback

APP_DIR = r"C:\sufyan"
APP_EXE = os.path.join(APP_DIR, "SufyanPisoNetTimer.exe")
LOG_DIR = os.path.join(APP_DIR, "logs")
LOG_FILE = os.path.join(LOG_DIR, "startup_launcher.log")


def log(message):
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as stream:
            stream.write(
                time.strftime("[%Y-%m-%d %H:%M:%S] ") + message + "\n"
            )
    except Exception:
        pass


def main():
    if not os.path.isfile(APP_EXE):
        log("ERROR: client executable not found: " + APP_EXE)
        return

    try:
        # The client has its own single-instance guard. If it is already
        # running, the second instance will exit without opening another UI.
        subprocess.Popen(
            [APP_EXE],
            cwd=APP_DIR,
            close_fds=True
        )
        log("PisoNet client launch requested successfully.")
    except Exception as exc:
        log("ERROR: " + repr(exc))
        log(traceback.format_exc())


if __name__ == "__main__":
    main()
