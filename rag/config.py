"""Reads and checks the settings (how to run) and the columns (what to ask of every document)."""

import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

TYPES = ("text", "description", "number", "date", "yes_no", "choice", "list")


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Column:
    """One question Qwen answers about every document. The answers become a column."""

    name: str
    type: str
    question: str
    options: tuple[str, ...] = ()

    @property
    def version(self) -> str:
        """Changes when the question changes, so cells answered under the old wording are refilled."""
        return hashlib.sha1(json.dumps([self.type, self.question, self.options]).encode()).hexdigest()[:12]


# The settings. To change one, write it in data/settings.yaml, for example:
#
#   search:
#     max_checks: 20


@dataclass
class LLM:
    base_url: str = "auto"  # auto looks on this computer for Ollama, LM Studio, llama.cpp and vLLM
    model: str = "auto"  # auto takes the Qwen model that the server offers, a 4B first, then the newest
    api_key: str = "none"
    parallel: int = 4  # requests sent at the same time
    timeout_seconds: int = 1800  # long, because requests wait in line on a computer without a graphics card


@dataclass
class Embedding:
    model: str = "Qwen/Qwen3-Embedding-0.6B"  # downloaded once (1.2 GB), then runs on this computer


@dataclass
class Reading:
    passage_chars: int = 1000  # size of the passages in the vector database
    window_chars: int = 6000  # how much of a document Qwen reads at a time when filling columns
    columns_per_call: int = 5  # how many questions it answers at a time


@dataclass
class Search:
    passages: int = 6  # how many passages Qwen gets to write an answer
    blank_weight: float = 0.6  # how much a document counts if a needed column stays blank (1 = like a match, 0 = not)
    max_checks: int = 10  # at most this many documents are checked by meaning per question


@dataclass
class Settings:
    llm: LLM = field(default_factory=LLM)
    embedding: Embedding = field(default_factory=Embedding)
    reading: Reading = field(default_factory=Reading)
    search: Search = field(default_factory=Search)


def _read(path: Path) -> dict:
    try:
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f"{path.name}, line {mark.line + 1}" if mark else path.name
        problem = getattr(error, "problem", None) or "not valid YAML"
        raise ConfigError(f'{where}: {problem}. Text that contains ": " or other special characters needs quotes.') from None


def load_settings(path: Path) -> Settings:
    settings = Settings()
    for section, values in (_read(path) if path.exists() else {}).items():
        if not hasattr(settings, section):
            raise ConfigError(f"{path.name}: unknown section {section!r}")
        if not isinstance(values or {}, dict):
            raise ConfigError(f"{path.name}: {section!r} needs its settings on indented lines below it")
        for name, value in (values or {}).items():
            if not hasattr(getattr(settings, section), name):
                raise ConfigError(f"{path.name}: unknown setting {name!r} under {section!r}")
            setattr(getattr(settings, section), name, value)
    return settings


def load_columns(path: Path) -> list[Column]:
    data = _read(path)
    entries = data.get("columns") if isinstance(data, dict) else None
    if not isinstance(entries, list) or not all(isinstance(entry, dict) for entry in entries):
        raise ConfigError(f'{path.name}: needs "columns:" with a list of entries that start with "- name: ..."')
    try:
        return make_columns(entries)
    except ConfigError as error:
        raise ConfigError(f"{path.name}: {error}") from None


def make_columns(entries: list[dict]) -> list[Column]:
    columns = []
    for entry in entries:
        name = str(entry.get("name", ""))
        if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
            raise ConfigError(f"column name {name!r} must be lowercase letters, digits and underscores")
        if name in {c.name for c in columns}:
            raise ConfigError(f"column {name!r} is defined twice")
        if entry.get("type") not in TYPES:
            raise ConfigError(f"column {name!r} needs a type, one of: {', '.join(TYPES)}")
        question = " ".join(str(entry.get("question") or "").split())
        if not question:
            raise ConfigError(f"column {name!r} needs a question")
        # YAML reads an unquoted yes or no as true or false.
        options = tuple({True: "yes", False: "no"}[o] if isinstance(o, bool) else str(o) for o in entry.get("options") or ())
        if (entry["type"] == "choice") != bool(options):
            raise ConfigError(f"column {name!r}: options go with the type 'choice', and only with that")
        columns.append(Column(name, entry["type"], question, options))
    return columns


def save_columns(path: Path, columns: list[Column]) -> None:
    entries = []
    for column in columns:
        entry = {"name": column.name, "type": column.type, "question": column.question}
        entries.append(entry | ({"options": list(column.options)} if column.options else {}))
    note = "# Saved by the app. You can also edit this by hand.\n"
    path.write_text(note + yaml.safe_dump({"columns": entries}, allow_unicode=True, sort_keys=False, width=100), "utf-8")
