"""Turns the documents that were found into an answer: in words by Qwen, or calculated from the table by code."""

from collections import defaultdict
from dataclasses import dataclass

from .conditions import show
from .llm import Qwen
from .plan import Plan
from .search import Found, Hit
from .store import Cell, Document, Passage

MAX_DOCUMENTS = 12  # in one prompt

RULES = """You answer a question using only the numbered documents you are given: the facts noted about each one, and passages from some of them.
After each statement, cite the document it comes from, like [2]. If the documents do not answer the question, say so. Be brief, and answer in the language of the question."""


def in_words(
    question: str, found: Found, passages: list[Passage], table: dict[str, dict[str, Cell]], qwen: Qwen
) -> tuple[str, list[Document]]:
    """Returns the answer, and the documents in the order in which it numbers them."""
    texts = defaultdict(list)
    for passage in passages:
        texts[passage.document_id].append(passage)
    with_passages = [hit.document for hit in found.hits if hit.document.id in texts]
    others = [hit.document for hit in found.hits if hit.document.id not in texts and hit.findings and hit.sure]
    documents = (with_passages + others)[:MAX_DOCUMENTS]

    blocks = []
    for number, document in enumerate(documents, 1):
        lines = [f"[{number}] {document.name}"]
        facts = [f"{name}: {show(c.value)}" for name, c in table[document.id].items() if c.value is not None]
        if facts:
            lines.append("Facts: " + "; ".join(facts))
        lines += [f"Passage: {p.text.strip()}" for p in sorted(texts[document.id], key=lambda p: p.start)]
        blocks.append("\n".join(lines))
    prompt = "\n\n".join(blocks) + f"\n\nQuestion: {question}"
    return qwen.text(RULES, prompt), documents


@dataclass
class Statistic:
    value: float | None
    used: list[Hit]  # for highest and lowest: the documents that have that value
    blank: list[Hit]  # meet the conditions, but the number is not known


def calculated(plan: Plan, found: Found, table: dict[str, dict[str, Cell]]) -> Statistic:
    """Arithmetic is done here and not by Qwen, and blanks are reported instead of being skipped silently."""
    values, blank = {}, []
    for number, hit in enumerate(found.hits):
        if hit.sure:
            cell = table[hit.document.id].get(plan.of.name)
            if cell is None or cell.value is None:
                blank.append(hit)
            else:
                values[number] = cell.value
    if not values:
        return Statistic(None, [], blank)
    if plan.result in ("highest", "lowest"):
        best = (max if plan.result == "highest" else min)(values.values())
        return Statistic(best, [found.hits[n] for n, value in values.items() if value == best], blank)
    total = sum(values.values())
    return Statistic(total / len(values) if plan.result == "average" else total, [found.hits[n] for n in values], blank)
