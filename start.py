"""Starts the app on Windows. The first time, and after an update, it installs the libraries the app needs.

Double-click start.bat, which looks for a suitable Python and runs this file.
"""

import os
import subprocess
import sys
import sysconfig
from pathlib import Path

APP = Path(__file__).resolve().parent
# The libraries do not go in the app's own folder: a path can have 259 characters on Windows, and they need 137.
LIBRARIES = Path.home() / ".data-management-rag"
PYTHON = LIBRARIES / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
INSTALLED = LIBRARIES / "installed.txt"


def is_suitable():
    """Some libraries have no version for 32-bit Windows, for Windows on ARM, or for other versions of Python."""
    return (3, 12) <= sys.version_info < (3, 15) and sysconfig.get_platform() not in ("win32", "win-arm64")


def install():
    wanted = (APP / "requirements.txt").read_text("utf-8")
    works = PYTHON.exists() and subprocess.call([str(PYTHON), "-c", ""]) == 0
    if works and INSTALLED.exists() and INSTALLED.read_text("utf-8") == wanted:
        return
    print("Installing the libraries. This happens only once and takes a few minutes.\n", flush=True)
    if not works:
        subprocess.check_call([sys.executable, "-m", "venv", "--clear", str(LIBRARIES)])
    pip = [str(PYTHON), "-m", "pip", "install", "--disable-pip-version-check"]
    subprocess.check_call(pip + ["-r", "requirements.txt"], cwd=str(APP))
    INSTALLED.write_text(wanted, "utf-8")


def main():
    os.environ["PYTHONUTF8"] = "1"  # for names with Arabic letters, for example
    if "--check" in sys.argv:
        sys.exit(not is_suitable())
    if not is_suitable():
        sys.exit("This app needs Python 3.12, 3.13 or 3.14 in the 64-bit (x64) version.")
    try:
        install()
    except (OSError, subprocess.CalledProcessError) as error:
        sys.exit(f"\nInstalling the libraries did not work ({error}).\nCheck the internet connection and the free disk space, and start the app again.")
    try:
        sys.exit(subprocess.call([str(PYTHON), "-m", "rag"] + sys.argv[1:], cwd=str(APP)))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
