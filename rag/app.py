"""The app: a page in the browser that talks to this program on the same computer.

Slow work (finding Qwen, loading the search model, reading documents, answering questions) happens in the
background. The page asks for the status meanwhile.
"""

import io
import json
import mimetypes
import os
import re
import shutil
import socket
import threading
import time
import traceback
import urllib.request
import uuid
import webbrowser
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlsplit

import openai
import uvicorn
from fastapi import FastAPI, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import ingest
from .ask import Reply, ask
from .conditions import show
from .config import ConfigError, make_columns
from .documents import CONVERTED, PLAIN
from .embed import Embedder
from .llm import Qwen, explain
from .search import Hit
from .store import Cell
from .workspace import Workspace, delete, put_in_place, write_csv

PORT = 8421
WEB = Path(__file__).parent / "web"

# Windows sometimes has these wrong, and then the browser refuses to run the page.
for kind, ending in (("text/javascript", ".js"), ("text/css", ".css"), ("image/svg+xml", ".svg")):
    mimetypes.add_type(kind, ending)


class Interrupted(Exception):
    """Reading was paused, or has to start over because something changed."""


class InBackground:
    """Something that takes a while to get ready, such as a model."""

    def __init__(self, make: Callable, then: Callable[[], None] = lambda: None):
        self._make, self._then = make, then
        self._lock, self._settled, self._attempt = threading.Lock(), threading.Event(), 0
        self.value, self.problem, self._busy = None, "", False

    @property
    def state(self) -> str:
        return "ready" if self.value is not None else "missing" if self.problem else "loading"

    def start(self, again: bool = False) -> None:
        with self._lock:
            if not again and (self._busy or self.value is not None):
                return
            if again:
                self.value, self.problem = None, ""
            self._busy, self._attempt = True, self._attempt + 1
            self._settled.clear()
            threading.Thread(target=self._run, args=(self._attempt,), daemon=True).start()

    def wait(self):
        self.start()
        self._settled.wait()
        if self.value is None:
            raise RuntimeError(self.problem)
        return self.value

    def _run(self, attempt: int) -> None:
        value, problem = None, ""
        try:
            value = self._make()
        except Exception as error:
            problem = explain(error)
        with self._lock:
            if attempt != self._attempt:
                return  # started again since, with other settings
            self.value, self.problem, self._busy = value, problem, False
            self._settled.set()
        if value is not None:
            self._then()


class Service:
    """Everything the page can ask for."""

    def __init__(self, workspace: Workspace, connect: Callable = Qwen, load: Callable = Embedder):
        self.workspace = workspace
        self.qwen = InBackground(lambda: connect(workspace.settings().llm), then=self.read)
        self.embedder = InBackground(lambda: load(workspace.settings().embedding.model))
        self.unreadable: list[ingest.Unreadable] = []
        self.message = self.problem = ""
        self.paused = False
        self._lock, self._reading, self._again = threading.Lock(), False, False

    def start(self) -> None:
        self.workspace.store().close_open_questions({"problem": "The app was closed before this was answered."})
        self.qwen.start()
        self.embedder.start()
        self.read()

    # Reading documents

    def read(self) -> None:
        """Brings the table up to date. If that is already going on, it starts over, to see what is new.
        Nothing is read twice: what is finished has been saved."""
        with self._lock:
            self._again, self.paused = True, False
            if not self._reading:
                self._reading = True
                threading.Thread(target=self._read, daemon=True).start()

    def pause(self) -> None:
        self.paused = True

    def _read(self) -> None:
        while True:
            with self._lock:
                if not self._again:
                    self._reading, self.message = False, ""
                    return
                self._again, self.problem = False, ""
            try:
                self._bring_up_to_date()
            except Interrupted:
                continue
            except openai.APIConnectionError:
                self.qwen.start(again=True)  # reading goes on when it is back
            except Exception as error:
                self.problem = explain(error)

    def _bring_up_to_date(self) -> None:
        store, settings = self.workspace.store(), self.workspace.settings()
        self.unreadable = ingest.index(self.workspace.documents, store, settings, self.embedder.wait, self._say)
        if self.qwen.value is not None:
            failures = ingest.fill(store, self.workspace.columns(), self.qwen.value, settings, self._say)
            if failures:
                self.problem = f"Qwen gave no usable answer for {failures} cells."

    def _say(self, text: str) -> None:
        self.message = text
        if self._again or self.paused:
            raise Interrupted

    # What the page shows

    def status(self) -> dict:
        self.qwen.start()  # does nothing if it is there, else has another look
        settings, qwen = self.workspace.settings(), self.qwen.value
        store, columns = self.workspace.store(), self.workspace.columns()
        rows = store.cells(columns)
        return {
            "folder": str(self.workspace.folder),
            "qwen": {
                "state": self.qwen.state,
                "problem": self.qwen.problem,
                "name": qwen.model if qwen else "",
                "found_at": qwen.url if qwen else "",
                "slow": bool(qwen and qwen.thinks_first),
                "base_url": settings.llm.base_url,
                "model": settings.llm.model,
            },
            "embedder": {"state": self.embedder.state, "problem": self.embedder.problem},
            "reading": {
                "running": self._reading,
                "message": self.message,
                "problem": self.problem,
                "paused": self.paused,
            },
            "documents": len(rows),
            "columns": len(columns),
            "cells": {"read": sum(map(len, rows.values())), "total": len(rows) * len(columns)},
            "chats": store.chats(),
        }

    def table(self) -> dict:
        store, columns = self.workspace.store(), self.workspace.columns()
        rows = store.cells(columns)
        return {
            "columns": [_column(column) for column in columns],
            "documents": [
                {"id": d.id, "name": d.name, "cells": {name: _cell(cell) for name, cell in rows[d.id].items()}}
                for d in store.documents()
                if d.id in rows
            ],
            "unreadable": [{"id": u.id, "name": u.name, "reason": u.reason} for u in self.unreadable],
        }

    # Chats

    def ask(self, question: str, only: str | None, chat_id: str | None) -> dict:
        """Returns at once: the question is saved, and the page finds the reply in the chat when it is there.
        So the page can show another chat meanwhile, or be closed."""
        chat_id = chat_id or uuid.uuid4().hex
        question_id = self.workspace.store().add_question(chat_id, question, only)
        threading.Thread(target=self._answer, args=(question_id, question, only), daemon=True).start()
        return {"chat": chat_id}

    def ask_again(self, question_id: int) -> None:
        if asked := self.workspace.store().ask_again(question_id):
            threading.Thread(target=self._answer, args=(question_id, *asked), daemon=True).start()

    def _answer(self, question_id: int, question: str, only: str | None) -> None:
        try:
            reply = self._reply_to(question, only)
        except (openai.OpenAIError, RuntimeError, ConfigError) as error:  # RuntimeError: the search model could not be loaded
            if isinstance(error, openai.APIConnectionError) and not isinstance(error, openai.APITimeoutError):
                self.qwen.start(again=True)
            reply = {"problem": explain(error)}
        except Exception:
            traceback.print_exc()
            reply = {"problem": "Something went wrong. The window in which the app runs shows the details."}
        self.workspace.store().save_reply(question_id, reply)

    def _reply_to(self, question: str, only: str | None) -> dict:
        if self.qwen.value is None:
            return {"problem": "Qwen is not connected yet."}
        started, columns, store = time.time(), self.workspace.columns(), self.workspace.store()
        search = self.workspace.settings().search
        reply = ask(question, columns, store, self.qwen.value, self.embedder.wait(), search, only)
        unread = sum(len(columns) - len(row) for row in store.cells(columns).values())
        return _reply(reply) | {"unread": unread, "seconds": round(time.time() - started, 1)}

    def chat(self, chat_id: str) -> list[dict]:
        if chat := self.workspace.store().chat(chat_id):
            return chat
        raise HTTPException(404, "This chat is not there any more.")

    def remove_chat(self, chat_id: str) -> None:
        self.workspace.store().remove_chat(chat_id)

    # What the page can change

    def add(self, files: list[UploadFile]) -> dict:
        """A file with the name of one that is there replaces it. Returns what was not accepted."""
        refused = []
        for file in files:
            name = safe_name(file.filename or "")
            if name.suffix.lower() not in PLAIN | CONVERTED:
                refused.append(file.filename)
                continue
            # Written under a hidden name first, so that a file is never read while it is half there.
            target, part = self.workspace.documents / name, self.workspace.documents / f".{uuid.uuid4().hex}"
            target.parent.mkdir(parents=True, exist_ok=True)
            with part.open("wb") as copy:
                shutil.copyfileobj(file.file, copy)
            put_in_place(part, target)
        self.read()
        return {"refused": refused}

    def remove(self, document_id: str) -> None:
        store = self.workspace.store()
        files = {d.id: store.file_of(d) for d in store.documents()} | {u.id: u.file for u in self.unreadable}
        if document_id not in files:
            raise HTTPException(404, "This document is not there any more.")
        # Only the copy made when it was added. A file that was read from another folder is not touched.
        if files[document_id].is_relative_to(self.workspace.documents):
            delete(files[document_id])
        store.remove_document(document_id)
        self.read()

    def text(self, document_id: str) -> dict:
        store = self.workspace.store()
        if document_id not in {d.id for d in store.documents()}:
            raise HTTPException(404, "This document is not there any more.")
        return {"text": store.text(document_id)}

    def change_columns(self, entries: list[dict]) -> None:
        self.workspace.save_columns(make_columns(entries))
        self.read()

    def change_connection(self, address: str, model: str) -> None:
        self.workspace.save_connection(full_address(address), model.strip())
        self.qwen.start(again=True)


def safe_name(name: str) -> Path:
    """Keeps the subfolders of an added folder, but nothing that leads out of the documents folder."""
    parts = [re.sub(r'[<>:"|?*\x00-\x1f]', "_", part).strip(" .") for part in re.split(r"[/\\]", name)]
    return Path(*filter(None, parts))


def full_address(text: str) -> str:
    """Accepts "192.168.1.20:1234" for http://192.168.1.20:1234/v1."""
    text = text.strip().rstrip("/")
    if text in ("", "auto"):
        return "auto"
    if "://" not in text:
        text = f"http://{text}"
    return text if urlsplit(text).path else f"{text}/v1"


def _column(column) -> dict:
    return {"name": column.name, "type": column.type, "question": column.question, "options": list(column.options)}


def _cell(cell: Cell) -> dict:
    value, doubtful = (None if v is None else show(v) for v in (cell.value, cell.doubtful))
    return {"value": value, "doubtful": doubtful, "quote": cell.quote, "note": cell.note}


def _hit(hit: Hit) -> dict:
    findings = [
        {"condition": condition, "outcome": f.outcome, "evidence": " ".join(f.evidence.split()), "by_meaning": f.by_meaning}
        for condition, f in hit.findings.items()
    ]
    return {"id": hit.document.id, "name": hit.document.name, "closeness": round(hit.similarity, 2), "findings": findings}


def _reply(reply: Reply) -> dict:
    found, statistic = reply.found, None
    if reply.statistic:
        statistic = {
            "of": reply.of,
            "value": None if reply.statistic.value is None else show(float(reply.statistic.value)),
            "used": [hit.document.name for hit in reply.statistic.used],
            "blank": [hit.document.name for hit in reply.statistic.blank],
        }
    return {
        "conditions": reply.conditions,
        "topic": reply.topic,
        "result": reply.result,
        "set_aside": reply.set_aside,
        "text": reply.text,
        "notes": reply.notes,
        "statistic": statistic,
        "sources": [
            _hit(hit) | {"passages": [p.text.strip() for p in reply.passages if p.document_id == hit.document.id]}
            for hit in reply.sources
        ],
        "found": [_hit(hit) for hit in found.hits if hit.sure],
        "undecided": [_hit(hit) for hit in found.hits if not hit.sure],
        "left_out": [_hit(hit) for hit in sorted(found.dropped, key=lambda h: h.similarity, reverse=True)],
        "unchecked": found.unchecked,
    }


class Question(BaseModel):
    question: str
    only: str | None = None
    chat: str | None = None  # None starts a new one


class ColumnEntry(BaseModel):
    name: str
    type: str
    question: str
    options: list[str] = []


class Connection(BaseModel):
    address: str = ""
    model: str = ""


def create_app(service: Service, port: int = PORT) -> FastAPI:
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    own_addresses = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def only_this_page(request: Request, call_next):
        """Other websites that are open in the browser must not be able to reach the documents."""
        host, origin = request.headers.get("host"), request.headers.get("origin")
        if host not in own_addresses or origin not in (None, f"http://{host}"):
            return PlainTextResponse("Only the app's own page can use this address.", 403)
        response = await call_next(request)
        response.headers["Cache-Control"] = "no-cache"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        return response

    @app.exception_handler(ConfigError)
    async def mistake_in_settings(request: Request, error: ConfigError):
        return JSONResponse({"detail": str(error)}, 400)

    @app.get("/api/status")
    def status() -> dict:
        return service.status()

    @app.post("/api/ask")
    def answer(body: Question) -> dict:
        if not body.question.strip():
            raise HTTPException(400, "Type a question first.")
        return service.ask(body.question.strip(), body.only or None, body.chat)

    @app.post("/api/questions/{question_id}/again")
    def answer_again(question_id: int) -> dict:
        service.ask_again(question_id)
        return {}

    @app.get("/api/chats/{chat_id}")
    def chat(chat_id: str) -> list[dict]:
        return service.chat(chat_id)

    @app.delete("/api/chats/{chat_id}")
    def remove_chat(chat_id: str) -> dict:
        service.remove_chat(chat_id)
        return {}

    @app.get("/api/table")
    def table() -> dict:
        return service.table()

    @app.get("/api/table.csv")
    def table_as_csv() -> Response:
        file = io.StringIO(newline="")
        write_csv(file, service.workspace.store(), service.workspace.columns())
        headers = {"Content-Disposition": 'attachment; filename="documents.csv"'}
        return Response(file.getvalue().encode("utf-8-sig"), media_type="text/csv", headers=headers)  # so that Excel sees UTF-8

    @app.post("/api/documents")
    def add(files: list[UploadFile]) -> dict:
        return service.add(files)

    @app.get("/api/documents/{document_id}/text")
    def text(document_id: str) -> dict:
        return service.text(document_id)

    @app.delete("/api/documents/{document_id}")
    def remove(document_id: str) -> dict:
        service.remove(document_id)
        return {}

    @app.put("/api/columns")
    def change_columns(columns: list[ColumnEntry]) -> dict:
        service.change_columns([column.model_dump() for column in columns])
        return {}

    @app.put("/api/connection")
    def change_connection(body: Connection) -> dict:
        service.change_connection(body.address, body.model)
        return {}

    @app.post("/api/read")
    def read() -> dict:
        service.read()
        return {}

    @app.post("/api/pause")
    def pause() -> dict:
        service.pause()
        return {}

    app.mount("/", StaticFiles(directory=WEB, html=True))
    return app


def serve(workspace: Workspace, port: int = PORT, browser: bool = True) -> None:
    while (folder := _app_at(port)) is not None:
        if folder == str(workspace.folder):
            print(f"The app is already running at http://127.0.0.1:{port}")
            if browser:
                webbrowser.open(f"http://127.0.0.1:{port}")
            return
        port += 1
    while not _is_free(port):
        port += 1
    service = Service(workspace)
    service.start()
    config = uvicorn.Config(
        create_app(service, port),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        timeout_graceful_shutdown=1,
        # Longer than browsers keep a connection they do not use. After the usual 5 seconds, the app could
        # close one on a busy computer just as the next request was coming in.
        timeout_keep_alive=600,
    )
    print(f"\nThe app is running at http://127.0.0.1:{port}\nKeep this window open. To stop the app, close it or press Ctrl+C.\n", flush=True)
    if browser:
        threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{port}"]).start()
    try:
        uvicorn.Server(config).run()
    finally:
        os._exit(0)  # do not wait for the documents that Qwen is still reading; what is finished has been saved


def _is_free(port: int) -> bool:
    """Windows reserves some ports for itself, although no program answers there."""
    with socket.socket() as probe:
        if os.name != "nt":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _app_at(port: int) -> str | None:
    """None if the port is free, the data folder if this app is there, "" if it is another program."""
    with socket.socket() as probe:
        probe.settimeout(1)
        if probe.connect_ex(("127.0.0.1", port)) != 0:
            return None
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=5) as reply:
            return json.load(reply)["folder"]
    except Exception:
        return ""
