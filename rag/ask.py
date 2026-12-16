"""Answers one question from start to finish. The page and the command line both use this."""

from collections import Counter
from dataclasses import dataclass, field, replace

from .answer import Statistic, calculated, in_words
from .config import Column, Search
from .embed import Embedder
from .llm import Qwen
from .plan import ANSWER, Plan, make_plan
from .search import Found, Hit, passages_for, search
from .store import Passage, Store


@dataclass
class Reply:
    conditions: list[str]  # what the question asks of the columns
    topic: str | None  # what it asks for beyond that
    result: str  # answer, list, count, or a calculation such as average
    found: Found
    set_aside: bool = False  # no document met the conditions, so the answer goes by meaning alone
    text: str = ""  # an answer in words, which cites `sources` by number, starting at 1
    sources: list[Hit] = field(default_factory=list)
    passages: list[Passage] = field(default_factory=list)  # what the answer was written from
    notes: list[str] = field(default_factory=list)
    statistic: Statistic | None = None
    of: str = ""  # the column that was calculated with


def ask(
    question: str, columns: list[Column], store: Store, qwen: Qwen, embedder: Embedder, settings: Search, only: str | None = None
) -> Reply:
    """`only` is "columns" or "meaning", to compare one half with the combination."""
    plan = Plan([], None) if only == "meaning" else make_plan(question, columns, known_values(store, columns), qwen)
    if only == "columns":
        plan.topic, settings = None, replace(settings, max_checks=0)
    found = search(question, plan, store, columns, embedder, qwen, settings)
    if only == "columns":
        found.hits = [hit for hit in found.hits if hit.sure]
    reply = Reply([str(c) for c in plan.conditions], plan.topic, plan.result, found)

    if not found.hits and plan.result == ANSWER:
        reply.set_aside = True
        found = reply.found = search(question, Plan([], None), store, columns, embedder, qwen, settings)
    if plan.of and sum(hit.sure for hit in found.hits) < 2:
        reply.result = ANSWER  # a calculation over one document is just a question about that document

    table = store.cells(columns)
    if reply.result == ANSWER:
        reply.passages = passages_for(question, found, store, embedder, settings.passages)
        reply.text, documents = in_words(question, found, reply.passages, table, qwen)
        hits = {hit.document.id: hit for hit in found.hits}
        reply.sources = [hits[document.id] for document in documents]
        for number, hit in enumerate(reply.sources, 1):
            if hit.undecided and f"[{number}]" in reply.text:  # a small model forgets to say this, so code does
                reply.notes.append(f"[{number}] does not say whether {' or '.join(hit.undecided)}")
    elif plan.of:
        reply.statistic, reply.of = calculated(plan, found, table), plan.of.name
    return reply


def known_values(store: Store, columns: list[Column]) -> dict[str, list[str]]:
    """What the text and list columns hold, most common first."""
    counts = {column.name: Counter() for column in columns if column.type in ("text", "list")}
    for row in store.cells(columns).values():
        for name, counter in counts.items():
            if name in row and row[name].value is not None:
                value = row[name].value
                counter.update(value if isinstance(value, list) else [value])
    return {name: [value for value, _ in counter.most_common()] for name, counter in counts.items()}
