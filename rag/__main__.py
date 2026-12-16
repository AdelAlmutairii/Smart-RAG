"""Starts the app. start.bat runs this."""

import argparse
import sys
from pathlib import Path

from .app import PORT, serve
from .config import ConfigError
from .workspace import ROOT, Workspace

if __name__ == "__main__":
    parser = argparse.ArgumentParser(prog="start.bat", description="Ask questions about your documents.")
    parser.add_argument("--data", metavar="FOLDER", type=Path, default=ROOT / "data", help="use another folder than data, for a second collection")
    parser.add_argument("--port", type=int, default=PORT)
    parser.add_argument("--no-browser", action="store_true", help="start without opening the page")
    args = parser.parse_args()
    try:
        workspace = Workspace(args.data)
        workspace.settings(), workspace.columns()  # shows a mistake that was made by hand
        serve(workspace, args.port, browser=not args.no_browser)
    except ConfigError as error:
        sys.exit(f"Error: {error}")
