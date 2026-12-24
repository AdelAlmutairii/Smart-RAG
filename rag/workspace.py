"""The folder with everything that is yours: documents, columns, the filled table, the vectors and the chats.

It is data/, which git ignores, so nothing in it ends up on GitHub.
"""

import csv
import time
from collections.abc import Callable
from pathlib import Path
from typing import TextIO

import yaml

from .conditions import show
from .config import Column, ConfigError, Settings, load_columns, load_settings, save_columns
from .store import Store

ROOT = Path(__file__).resolve().parent.parent


class Workspace:
    def __init__(self, folder: Path = ROOT / "data"):
        self.folder = folder.resolve()
        self.documents = self.folder / "documents"
        self.documents.mkdir(parents=True, exist_ok=True)
        self._columns, self._settings = self.folder / "columns.yaml", self.folder / "settings.yaml"

    def settings(self) -> Settings:
        return load_settings(self._settings)

    def columns(self) -> list[Column]:
        return load_columns(self._columns) if self._columns.exists() else []

    def store(self) -> Store:
        """Every thread needs its own: SQLite does not share a connection between threads."""
        return Store(self.folder, self.settings().embedding.model)

    def save_columns(self, columns: list[Column]) -> None:
        save_columns(self._columns, columns)

    def save_connection(self, base_url: str, model: str) -> None:
        saved = (yaml.safe_load(self._settings.read_text("utf-8")) if self._settings.exists() else None) or {}
        saved["llm"] = (saved.get("llm") or {}) | {"base_url": base_url or "auto", "model": model or "auto"}
        note = "# Saved by the app. rag/config.py shows what else can be set here.\n"
        self._settings.write_text(note + yaml.safe_dump(saved, sort_keys=False), "utf-8")


def delete(file: Path) -> None:
    _patiently(lambda: file.unlink(missing_ok=True), file)


def put_in_place(part: Path, file: Path) -> None:
    _patiently(lambda: part.replace(file), file)


def _patiently(action: Callable, file: Path) -> None:
    """Windows does not let go of a file while something reads it, and the app may be doing just that."""
    for _ in range(40):
        try:
            action()
            return
        except PermissionError:
            time.sleep(0.25)
    raise ConfigError(f"{file.name} is in use. Close it in other programs and try again.")


def write_csv(file: TextIO, store: Store, columns: list[Column]) -> None:
    rows, writer = store.cells(columns), csv.writer(file)
    writer.writerow(["document", *(column.name for column in columns)])
    for document in store.documents():
        values = [cell.value if (cell := rows[document.id].get(column.name)) else None for column in columns]
        writer.writerow(_safe(text) for text in (document.name, *("" if v is None else _plain(v) for v in values)))


def _plain(value) -> str:
    """Numbers keep all their digits here; on screen they are rounded."""
    return f"{value:.15g}" if isinstance(value, float) else show(value)


def _safe(text: str) -> str:
    """A cell that starts with "=" would run as a formula in Excel, and the text comes from documents."""
    is_number = text.removeprefix("-").replace(".", "", 1).isdigit()
    return f"'{text}" if text.startswith(("=", "+", "-", "@", "\t", "\r")) and not is_number else text
