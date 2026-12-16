"""Brings the store up to date with a folder of documents. Only new or changed work is done."""

import hashlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from .config import Column, Settings
from .documents import CONVERTED, PLAIN, read, spans
from .embed import Embedder
from .fill import fill_document
from .llm import Qwen
from .store import Document, Store


@dataclass(frozen=True)
class Unreadable:
    id: str
    file: Path
    name: str
    reason: str


def index(folder: Path, store: Store, settings: Settings, embedder: Callable[[], Embedder], say) -> list[Unreadable]:
    """Puts the passages of every document in the vector database. Returns the files that could not be read."""
    folder, size = folder.resolve(), settings.reading.passage_chars
    indexed_with = f"{settings.embedding.model}, {size} characters"
    known = {document.id: document for document in store.documents()}
    present, changed, unreadable = set(), False, []
    for file in sorted(p for p in folder.rglob("*") if p.is_file() and not _is_clutter(p.name)):
        name, path = file.relative_to(folder).as_posix(), store.path_of(file)
        document_id = hashlib.sha1(path.encode()).hexdigest()[:16]
        content = hashlib.sha1(file.read_bytes()).hexdigest()
        old = known.get(document_id)
        if old and (old.content, old.indexed_with) == (content, indexed_with):
            present.add(document_id)
            continue
        text, reason = _read(file)
        if reason:
            unreadable.append(Unreadable(document_id, file, name, reason))
            say(f"skipped {name}: {reason}")
            continue
        present.add(document_id)
        passages = [(start, text[start:end]) for start, end in spans(text, size)]
        # The file name often says what a passage is about when the passage itself does not.
        vectors = embedder().passages([f"{name}\n{passage}" for _, passage in passages])
        store.save_document(Document(document_id, path, name, content, indexed_with), text, passages, vectors)
        changed = True
        say(f"indexed {name} ({len(passages)} passage{'s' * (len(passages) != 1)})")
    for document in known.values():
        if document.id not in present and store.file_of(document).is_relative_to(folder):
            store.remove_document(document.id)
            say(f"removed {document.name}: no longer there, or no longer readable")
    if changed:
        store.compact()
    return unreadable


def _is_clutter(name: str) -> bool:
    """Hidden files, the lock files of Office, and what Windows puts in folders."""
    return name.startswith((".", "~$")) or name.lower() in ("thumbs.db", "desktop.ini")


def _read(file: Path) -> tuple[str, str]:
    """Returns the text, or the reason why there is none."""
    if file.suffix.lower() not in PLAIN | CONVERTED:
        return "", f"cannot read {file.suffix or 'files without an extension'}"
    try:
        text = read(file)
    except ImportError:
        raise  # a problem with the installation, not with the file
    except Exception as error:  # converters raise many kinds of error on damaged files
        return "", f"cannot be opened, it may be damaged or password-protected ({type(error).__name__})"
    return text, "" if text else "no text found. If it is a scan, run text recognition (OCR) on it first"


def fill(store: Store, columns: list[Column], qwen: Qwen, settings: Settings, say) -> int:
    """Has Qwen fill every cell it has not answered yet. Returns how many cells could not be read."""
    table, jobs, failures = store.cells(columns), [], 0
    for document in store.documents():
        missing = [column for column in columns if column.name not in table[document.id]]
        if missing:
            jobs.append((document, missing))
    pool = ThreadPoolExecutor(qwen.parallel)
    try:
        futures = {}
        for document, missing in jobs:
            future = pool.submit(fill_document, document.name, store.text(document.id), missing, qwen, settings.reading)
            futures[future] = (document, missing)
        for done, future in enumerate(as_completed(futures), 1):
            document, missing = futures[future]
            cells, unread = future.result()
            store.save_cells(document.id, missing, cells)
            failures += len(unread)
            filled = sum(cell.value is not None for cell in cells.values())
            note = f", could not read: {', '.join(unread)}" if unread else ""
            say(f"{document.name}: {filled} filled, {len(cells) - filled} blank{note} ({done} of {len(jobs)} documents)")
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    return failures
