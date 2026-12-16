"""Finds the documents for a question by combining the filled columns with the meaning of the text.

1. Columns   Every document is compared with the conditions in the question. A contradiction drops it.
2. Meaning   The vector database ranks the rest by how close their passages are to the question.
3. Blanks    Where a column the question needs is blank, Qwen looks again at just the passages of that
             document that are nearest in meaning. What is still blank after that stays in, but counts for less.

Qwen is never asked "does this document meet the condition?". A 4B model says yes to that far too often,
even when its own quote shows the opposite. It reads out the value, and code does the comparing.
"""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field

from .conditions import NO, UNKNOWN, YES, Condition, check, matching_items, show
from .config import Column, Search
from .embed import Embedder
from .fill import in_text, read_again
from .llm import BadReply, Qwen
from .plan import ANSWER, Plan
from .store import Cell, Document, Passage, Store

PASSAGES_PER_CHECK = 5


@dataclass
class Finding:
    """What is known about one condition for one document."""

    outcome: str  # YES, NO or UNKNOWN
    evidence: str = ""  # the value or the words that settled it; if UNKNOWN, a doubtful value
    by_meaning: bool = False  # settled by looking at the nearest passages, not by the table


@dataclass
class Hit:
    document: Document
    findings: dict[str, Finding]  # by condition, as text
    similarity: float  # of its passage closest to the question
    weight: float = 1.0  # lower if a condition stays undecided

    @property
    def score(self) -> float:
        return self.similarity * self.weight

    @property
    def contradicted(self) -> bool:
        return any(finding.outcome == NO for finding in self.findings.values())

    @property
    def sure(self) -> bool:
        return not self.undecided

    @property
    def undecided(self) -> list[str]:
        """The conditions that this document says nothing certain about."""
        return [condition for condition, finding in self.findings.items() if finding.outcome == UNKNOWN]


@dataclass
class Found:
    hits: list[Hit]  # best first
    dropped: list[Hit] = field(default_factory=list)
    unchecked: int = 0  # documents with a needed blank that were not looked at again


def search(
    question: str, plan: Plan, store: Store, columns: list[Column], embedder: Embedder, qwen: Qwen, settings: Search
) -> Found:
    table = store.cells(columns)
    similarity = store.similarities(embedder.question(question))
    hits = []
    # Leaves out what was added after the first line, or is being indexed again at this moment.
    for document in (d for d in store.documents() if d.id in table and d.id in similarity):
        findings = {str(c): _from_table(c, table[document.id].get(c.column.name)) for c in plan.conditions}
        hits.append(Hit(document, findings, similarity[document.id]))
    hits.sort(key=lambda hit: hit.similarity, reverse=True)

    # A topic only needs a verdict when documents are listed or counted. For an answer, ranking is enough.
    topic = plan.topic if plan.result != ANSWER else None
    if topic:
        for hit in hits:
            hit.findings[_about(topic)] = Finding(UNKNOWN)

    unchecked = _check_by_meaning(question, hits, plan, topic, table, store, columns, embedder, qwen, settings.max_checks)
    for hit in hits:
        hit.weight = settings.blank_weight ** len(hit.undecided)
    kept, dropped = [h for h in hits if not h.contradicted], [h for h in hits if h.contradicted]
    kept.sort(key=lambda hit: (hit.sure, hit.score) if plan.result != ANSWER else hit.score, reverse=True)
    return Found(kept, dropped, unchecked)


def passages_for(question: str, found: Found, store: Store, embedder: Embedder, limit: int) -> list[Passage]:
    """The best passages for writing an answer. A passage counts for less if its document has a needed blank."""
    weight = {hit.document.id: hit.weight for hit in found.hits}
    passages = store.search(embedder.question(question), limit * 5, list(weight))
    return sorted(passages, key=lambda p: p.similarity * weight[p.document_id], reverse=True)[:limit]


def _about(topic: str) -> str:
    return f"about {topic}"


def _from_table(condition: Condition, cell: Cell | None) -> Finding:
    if cell is None:
        return Finding(UNKNOWN)
    outcome = check(condition, cell.value, cell.doubtful)
    if cell.value is None:
        return Finding(outcome, "" if cell.doubtful is None else show(cell.doubtful))
    if condition.column.type == "list":
        return Finding(outcome, show(matching_items(condition, cell.value)))
    return Finding(outcome, show(cell.value))


def _check_by_meaning(question, hits, plan, topic, table, store, columns, embedder, qwen, max_checks) -> int:
    """Settles unknown findings, nearest documents first. Returns how many documents were left unchecked."""
    vectors = {}  # what to look for in a document, as a vector
    jobs, checked, unchecked = [], 0, 0
    for hit in hits:
        if hit.contradicted:
            continue
        todo = []  # (name of the finding, the condition, text to find the right passages with)
        for condition in plan.conditions:
            cell = table[hit.document.id].get(condition.column.name)
            if hit.findings[str(condition)].outcome == UNKNOWN:
                if condition.column.type == "list":
                    todo.append((str(condition), condition, condition.wanted))
                elif cell and not cell.read_again:
                    todo.append((str(condition), condition, condition.column.question))
        if topic:
            todo.append((_about(topic), None, question))
        if not todo:
            continue
        if checked == max_checks:
            # Topics and list items are only looked for in the nearest documents: the rest are not about them.
            for key, condition, _ in todo:
                if condition is None or condition.column.type == "list":
                    hit.findings[key] = Finding(NO, "not among the nearest in meaning", True)
            unchecked += not hit.contradicted
            continue
        checked += 1
        work = []
        for key, condition, looking_for in todo:
            if looking_for not in vectors:
                vectors[looking_for] = embedder.question(looking_for)
            passages = store.search(vectors[looking_for], PASSAGES_PER_CHECK, [hit.document.id])
            work.append((key, condition, [p.text for p in sorted(passages, key=lambda p: p.start)]))
        jobs.append((hit, store.text(hit.document.id), work))

    def look(job):
        hit, text, work = job
        cells = {}
        for key, condition, passages in work:
            if condition is None or condition.column.type == "list":
                subject = topic if condition is None else condition.wanted
                hit.findings[key] = _is_about(hit.document.name, passages, subject, qwen)
            else:
                cell = read_again(hit.document.name, text, passages, condition.column, qwen)
                if cell:
                    cells[condition.column.name] = cell
                    hit.findings[key] = _from_table(condition, cell)
                    hit.findings[key].by_meaning = True
            if hit.findings[key].outcome == NO:
                break
        return hit, cells

    with ThreadPoolExecutor(qwen.parallel) as pool:
        for hit, cells in pool.map(look, jobs):
            store.save_cells(hit.document.id, columns, cells)  # so that the next question does not ask again
    return unchecked


TOPIC_RULES = """You check whether a document is about a topic, using only the passages you are given.
Copy the words that show it into "quote", then give the verdict: "yes" if the passages are about the topic or clearly mention it, "no" if they are not."""


def _is_about(name: str, passages: list[str], topic: str, qwen: Qwen) -> Finding:
    text = "\n[...]\n".join(passages)
    prompt = (
        f"Document: {name}\nPassages:\n{text}\n\nTopic: {topic}\n\n"
        'Reply in JSON, for example: {"quote": "words copied from a passage", "verdict": "yes"}\n'
        'or, when nothing in the passages is about the topic: {"quote": null, "verdict": "no"}'
    )
    fields = {
        "quote": {"anyOf": [{"type": "null"}, {"type": "string", "maxLength": 300}]},
        "verdict": {"type": "string", "enum": ["yes", "no"]},
    }
    schema = {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
    try:
        reply = qwen.json(TOPIC_RULES, prompt, schema, 400)
    except BadReply:
        return Finding(UNKNOWN)
    quote = reply["quote"] or ""
    if reply["verdict"] == "yes" and quote and in_text(quote, text):
        return Finding(YES, quote, True)
    return Finding(NO, quote, True)
