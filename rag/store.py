"""Keeps everything on disk, in one folder:

  table.db   SQLite: the documents, the columns Qwen filled in, and the chats
  vectors/   LanceDB, the vector database: every passage with its embedding
"""

import json
import re
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

import lancedb
import pyarrow as pa

from .config import Column

TABLES = """
CREATE TABLE IF NOT EXISTS documents (
    id TEXT PRIMARY KEY, path TEXT NOT NULL, name TEXT NOT NULL, text TEXT NOT NULL,
    content TEXT NOT NULL,       -- hash of the file: if it changes, the columns have to be filled again
    indexed_with TEXT NOT NULL); -- embedding settings: if they change, only the passages have to be redone
CREATE TABLE IF NOT EXISTS cells (
    document_id TEXT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    column_name TEXT NOT NULL, column_version TEXT NOT NULL,
    value TEXT,  -- JSON; NULL is a blank: Qwen read the document and found no answer
    quote TEXT NOT NULL, doubtful TEXT, note TEXT NOT NULL, read_again INTEGER NOT NULL,
    PRIMARY KEY (document_id, column_name));
CREATE TABLE IF NOT EXISTS questions (  -- those with the same chat_id are one chat
    id INTEGER PRIMARY KEY AUTOINCREMENT, -- never given out twice: a chat can be removed while its answer is on the way
    chat_id TEXT NOT NULL, question TEXT NOT NULL,
    only_by TEXT,         -- columns or meaning; NULL for both
    asked REAL NOT NULL,  -- when, in seconds since 1970
    reply TEXT);          -- JSON, as the page shows it; NULL while the question is being answered
"""


@dataclass(frozen=True)
class Document:
    id: str
    path: str
    name: str
    content: str
    indexed_with: str


@dataclass
class Cell:
    value: object = None  # None is a blank
    quote: str = ""  # the words of the document that the value comes from
    doubtful: object = None  # a value that Qwen suggested but that failed a check
    note: str = ""  # which check it failed
    read_again: bool = False  # a question needed this cell while it was blank, so Qwen had a second, closer look

    def reject(self, note: str) -> None:
        self.value, self.doubtful, self.note = None, self.value, note


@dataclass(frozen=True)
class Passage:
    document_id: str
    start: int
    text: str
    similarity: float


class Store:
    def __init__(self, folder: Path, embedding_model: str):
        self.folder = folder.resolve()
        self.folder.mkdir(parents=True, exist_ok=True)
        self._sql = sqlite3.connect(folder / "table.db")
        self._sql.execute("PRAGMA foreign_keys = ON")
        self._sql.executescript(TABLES)
        self._lance = lancedb.connect(folder / "vectors")
        # Vectors from different embedding models cannot be compared, so each model has its own table.
        self._vectors_name = "passages_" + re.sub(r"\W+", "_", embedding_model.lower())

    # Documents and passages

    def path_of(self, file: Path) -> str:
        """How a file is remembered: relative to this folder if it is inside, so that the folder can be moved."""
        return file.relative_to(self.folder).as_posix() if file.is_relative_to(self.folder) else str(file)

    def file_of(self, document: Document) -> Path:
        return self.folder / document.path  # a path that is already complete stays as it is

    def documents(self) -> list[Document]:
        query = "SELECT id, path, name, content, indexed_with FROM documents ORDER BY name"
        return [Document(*row) for row in self._sql.execute(query)]

    def text(self, document_id: str) -> str:
        return self._sql.execute("SELECT text FROM documents WHERE id = ?", (document_id,)).fetchone()[0]

    def save_document(self, document: Document, text: str, passages: list[tuple[int, str]], vectors) -> None:
        """Adds or replaces a document. Its filled cells are kept if the file itself has not changed."""
        with self._sql:
            # If this is interrupted half-way, the next ingest sees that the document is not indexed and redoes it.
            self._sql.execute("UPDATE documents SET indexed_with = '' WHERE id = ?", (document.id,))
            self._sql.execute(
                "DELETE FROM cells WHERE document_id IN (SELECT id FROM documents WHERE id = ? AND content != ?)",
                (document.id, document.content),
            )
        self._remove_passages(document.id)
        rows = [
            {"document_id": document.id, "start": start, "text": text, "vector": vector}
            for (start, text), vector in zip(passages, vectors, strict=True)
        ]
        vector_type = pa.list_(pa.float32(), len(vectors[0]))
        schema = pa.schema(
            [("document_id", pa.string()), ("start", pa.int64()), ("text", pa.string()), ("vector", vector_type)]
        )
        self._lance.create_table(self._vectors_name, schema=schema, exist_ok=True).add(rows)
        with self._sql:
            self._sql.execute(
                "INSERT INTO documents VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT (id) DO UPDATE SET path = excluded.path, "
                "name = excluded.name, text = excluded.text, content = excluded.content, indexed_with = excluded.indexed_with",
                (document.id, document.path, document.name, text, document.content, document.indexed_with),
            )

    def remove_document(self, document_id: str) -> None:
        with self._sql:
            self._sql.execute("DELETE FROM documents WHERE id = ?", (document_id,))
        self._remove_passages(document_id)

    def _remove_passages(self, document_id: str) -> None:
        if vectors := self._vectors():
            vectors.delete(f"document_id = '{document_id}'")

    def compact(self) -> None:
        if vectors := self._vectors():
            vectors.optimize()

    def _vectors(self):
        try:
            return self._lance.open_table(self._vectors_name)
        except ValueError:  # nothing has been indexed yet
            return None

    def search(self, vector, limit: int, document_ids: list[str] | None = None) -> list[Passage]:
        """The passages closest in meaning, optionally only from some documents."""
        vectors = self._vectors()
        if vectors is None or document_ids == []:
            return []
        query = vectors.search(vector).distance_type("cosine").limit(limit)
        if document_ids is not None:
            query = query.where("document_id IN ({})".format(", ".join(f"'{i}'" for i in document_ids)), prefilter=True)
        return [Passage(r["document_id"], r["start"], r["text"], 1 - r["_distance"]) for r in query.to_list()]

    def similarities(self, vector) -> dict[str, float]:
        """For every document, how close its nearest passage is."""
        vectors = self._vectors()
        if vectors is None:
            return {}
        query = vectors.search(vector).distance_type("cosine").select(["document_id", "_distance"])
        nearest = query.limit(vectors.count_rows()).to_arrow().group_by("document_id").aggregate([("_distance", "min")])
        return {row["document_id"]: 1 - row["_distance_min"] for row in nearest.to_pylist()}

    # Filled columns

    def cells(self, columns: list[Column]) -> dict[str, dict[str, Cell]]:
        """Filled and blank cells by document, then column. A column that is missing has not been read yet."""
        table = {document_id: {} for (document_id,) in self._sql.execute("SELECT id FROM documents")}
        versions = {column.name: column.version for column in columns}
        query = "SELECT document_id, column_name, column_version, value, quote, doubtful, note, read_again FROM cells"
        for document_id, name, version, value, quote, doubtful, note, read_again in self._sql.execute(query):
            if versions.get(name) == version:
                table[document_id][name] = Cell(_load(value), quote, _load(doubtful), note, bool(read_again))
        return table

    def save_cells(self, document_id: str, columns: list[Column], cells: dict[str, Cell]) -> None:
        versions = {column.name: column.version for column in columns}
        with self._sql:
            self._sql.executemany(
                # Nothing to save if the document was removed while Qwen was reading it.
                "INSERT OR REPLACE INTO cells SELECT id, ?, ?, ?, ?, ?, ?, ? FROM documents WHERE id = ?",
                [
                    (name, versions[name], _dump(c.value), c.quote, _dump(c.doubtful), c.note, c.read_again, document_id)
                    for name, c in cells.items()
                ],
            )

    # Chats

    def chats(self) -> list[dict]:
        """The chat that was used last comes first. A chat is called after its first question."""
        chats = {}
        # Not grouped by SQLite, which would copy every reply to do so. The page asks for this every second at times.
        query = "SELECT chat_id, substr(question, 1, 100), reply IS NULL FROM questions ORDER BY id"
        for chat_id, name, waiting in self._sql.execute(query):
            name = name if len(name) < 100 else f"{name[:99]}…"
            chat = chats.pop(chat_id, None) or {"id": chat_id, "name": name, "questions": 0, "waiting": 0}
            chat["questions"] += 1
            chat["waiting"] += waiting
            chats[chat_id] = chat  # at the end again
        return list(reversed(chats.values()))

    def chat(self, chat_id: str) -> list[dict]:
        query = "SELECT id, question, only_by, asked, reply FROM questions WHERE chat_id = ? ORDER BY id"
        return [
            {"id": question_id, "question": question, "only": only, "asked": asked, "reply": _load(reply)}
            for question_id, question, only, asked, reply in self._sql.execute(query, (chat_id,))
        ]

    def add_question(self, chat_id: str, question: str, only: str | None) -> int:
        with self._sql:
            query = "INSERT INTO questions (chat_id, question, only_by, asked) VALUES (?, ?, ?, ?)"
            return self._sql.execute(query, (chat_id, question, only, time.time())).lastrowid

    def ask_again(self, question_id: int) -> tuple[str, str | None] | None:
        """Clears the reply and returns the question. Returns None if it is being answered already, or gone."""
        with self._sql:
            query = "UPDATE questions SET reply = NULL, asked = ? WHERE id = ? AND reply IS NOT NULL RETURNING question, only_by"
            rows = self._sql.execute(query, (time.time(), question_id)).fetchall()
        return rows[0] if rows else None

    def save_reply(self, question_id: int, reply: dict) -> None:
        with self._sql:  # nothing to save if the chat was removed meanwhile
            self._sql.execute("UPDATE questions SET reply = ? WHERE id = ?", (_dump(reply), question_id))

    def close_open_questions(self, reply: dict) -> None:
        with self._sql:
            self._sql.execute("UPDATE questions SET reply = ? WHERE reply IS NULL", (_dump(reply),))

    def remove_chat(self, chat_id: str) -> None:
        with self._sql:
            self._sql.execute("DELETE FROM questions WHERE chat_id = ?", (chat_id,))


def _dump(value) -> str | None:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _load(value: str | None):
    return None if value is None else json.loads(value)
