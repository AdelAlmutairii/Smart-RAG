"""Qwen reads a document and fills in its row of the table, leaving a blank where the document does not say.

A 4B model makes mistakes that a larger one would not, so every value has to come with the words it was
taken from, and code checks those words. A value that fails a check becomes a blank, not a wrong fact.
"""

import json
import math
import re
from concurrent.futures import ThreadPoolExecutor
from itertools import batched, product

from rapidfuzz import fuzz

from .conditions import days, same_text, show, words
from .config import Column, Reading
from .documents import spans
from .llm import BadReply, Qwen
from .store import Cell

RULES = """You fill in one row of a table by reading a document.
For each column, copy the words of the document that answer its question into "quote", then give the answer in "value".
Give values in the language of the question, even if the document is in another language.
Use only what the document says about its main subject. Other cases that it mentions for comparison do not count.
If it does not answer a question, set both "quote" and "value" to null, or leave the list empty. A blank is better than a guess."""

KINDS = {
    "text": "text",
    "description": "a short description",
    "number": "number",
    "date": "date, YYYY-MM-DD, or only YYYY-MM or YYYY if the day or month is not given",
    "yes_no": "true or false",
    "list": "list",
}

NUMBER_WORDS = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve".split(), 1)}

NOT_AN_ANSWER = {"", "null", "none", "n a", "unknown", "not stated", "not mentioned", "not specified"}


def fill_document(
    name: str, text: str, columns: list[Column], qwen: Qwen, reading: Reading
) -> tuple[dict[str, Cell], list[str]]:
    """Returns the cells, and the names of columns that could not be read because Qwen's replies were unusable."""
    windows = spans(text, reading.window_chars)
    batches = list(batched(columns, reading.columns_per_call))

    def read(job):
        (number, (start, end)), batch = job
        part = f"Part {number} of {len(windows)}" if len(windows) > 1 else ""
        prompt = _prompt(batch, name, text, part, text[start:end])
        try:
            return batch, qwen.json(RULES, prompt, _schema(batch), 2000)
        except BadReply:
            return batch, None

    found = {column.name: [] for column in columns}
    unread = set()
    with ThreadPoolExecutor(qwen.parallel) as pool:
        for batch, reply in pool.map(read, product(enumerate(windows, 1), batches)):
            if reply is None:
                unread.update(column.name for column in batch)
                continue
            for column in batch:
                answers = reply[column.name] if column.type == "list" else [reply[column.name]]
                found[column.name] += [_accept(column, answer, text) for answer in answers]

    found = {c: _combine(c, found[c.name], name, text, qwen) for c in columns if c.name not in unread}
    # Not for a choice: there, the second look threw away more good values than bad ones when tried.
    for types in (("text", "yes_no"), ("list",)):
        _second_look([(c, cell) for c, cells in found.items() if c.type in types for cell in cells], text, qwen)
    return {c.name: _as_list(cells) if c.type == "list" else cells[0] for c, cells in found.items()}, sorted(unread)


def read_again(name: str, text: str, passages: list[str], column: Column, qwen: Qwen) -> Cell | None:
    """A closer look at one blank: a single question, and only the passages nearest to it in meaning.
    Returns None if Qwen's reply was unusable."""
    prompt = _prompt([column], name, text, "Passages from it", "\n[...]\n".join(passages))
    try:
        reply = qwen.json(RULES, prompt, _schema([column]))
    except BadReply:
        return None
    cell = _accept(column, reply[column.name], text)
    if column.type != "choice":
        _second_look([(column, cell)], text, qwen)
    if cell.value is not None and not _about_main_case(text, cell.quote, qwen):
        cell.reject("the quote is about another case that the document mentions")
    cell.read_again = True
    return cell


def _about_main_case(text: str, quote: str, qwen: Qwen) -> bool:
    """Passages taken out of a long document lose their context, so "the older report on the Dubai branch
    mentions an outage of 40 hours" looks like an answer. Asked directly, Qwen can tell the difference."""
    rules = (
        "A document is about one main case, and may mention other cases for comparison. You are given how the document "
        'opens, and a sentence from further on. Decide whether the sentence is about the "main" case or about an "other" case.'
    )
    prompt = (
        f'The document opens with:\n{text[:500]}\n\nSentence: "{quote}"\n\n'
        'Reply in JSON, for example: {"about": "main"} or {"about": "other"}'
    )
    about = {"type": "string", "enum": ["main", "other"]}
    schema = {"type": "object", "properties": {"about": about}, "required": ["about"], "additionalProperties": False}
    try:
        return qwen.json(rules, prompt, schema, 50)["about"] == "main"
    except BadReply:
        return False


def _prompt(columns, name: str, text: str, part: str, window: str) -> str:
    """`part` says which part of the document the window is; empty if it is all of it."""
    lines = []
    for column in columns:
        kind = f"one of: {', '.join(column.options)}" if column.type == "choice" else KINDS[column.type]
        lines.append(f"- {column.name} ({kind}): {column.question}")
    example = {}
    for column in columns:
        filled = {"quote": "words copied from the document", "value": "the answer"}
        if column.type == "list":
            example[column.name] = [filled | {"value": "first item"}, filled | {"value": "second item"}]
        elif not example:
            example[column.name] = filled
        else:
            example[column.name] = {"quote": None, "value": None}
    where = f"Document ({name})"
    if part:
        where += f' opens with:\n{text[:300]}\n\n{part}'
    return (
        "Columns:\n" + "\n".join(lines) + f"\n\nReply in JSON, for example:\n{json.dumps(example)}\n\n{where}:\n{window}"
    )


def _schema(columns) -> dict:
    cells = {column.name: _cell_schema(column) for column in columns}
    return {"type": "object", "properties": cells, "required": list(cells), "additionalProperties": False}


def _cell_schema(column: Column) -> dict:
    value = {
        "number": {"type": "number"},
        "yes_no": {"type": "boolean"},
        "date": {"type": "string", "pattern": "^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?$"},
        "choice": {"type": "string", "enum": list(column.options)},
        "description": {"type": "string", "maxLength": 250},
    }.get(column.type, {"type": "string", "maxLength": 100})
    quote = {"type": "string", "maxLength": 300}
    if column.type != "list":
        blank = {"type": "null"}
        quote, value = {"anyOf": [blank, quote]}, {"anyOf": [blank, value]}
    cell = {
        "type": "object",
        "properties": {"quote": quote, "value": value},
        "required": ["quote", "value"],
        "additionalProperties": False,
    }
    return {"type": "array", "items": cell, "maxItems": 20} if column.type == "list" else cell


# Checks done in code


def _accept(column: Column, reply: dict, text: str) -> Cell:
    """Turns one answer into a cell, or into a blank with a note if the document does not back it up."""
    value, quote = reply["value"], reply["quote"] or ""
    if value is None or (isinstance(value, str) and words(value) in NOT_AN_ANSWER):
        return Cell()
    if not quote or not in_text(quote, text):
        return Cell(None, quote, value, "the quote is not in the document")
    if column.type == "number" and not number_in_quote(value, quote):
        return Cell(None, quote, value, "the number is not in the quote")
    if column.type == "date":
        if not date_in_text(value, quote, text):
            return Cell(None, quote, value, "the document does not give this date")
        value = as_precise_as(value, quote)
    return Cell(value, quote)


def in_text(quote: str, text: str) -> bool:
    """Is the quote in the text? Small slips in copying, spacing and case are fine."""
    quote, text = " ".join(quote.lower().split()), " ".join(text.lower().split())
    return quote in text or fuzz.partial_ratio(quote, text, score_cutoff=90) > 0


def number_in_quote(value: float, quote: str) -> bool:
    """Small models are bad at arithmetic, so the number has to be in the quote itself, give or take a unit
    ("47 minutes" for 0.78 hours). A quote without any digits cannot be checked this way and is let through."""
    if not re.search(r"\d", quote):
        return True
    found = {number for word, number in NUMBER_WORDS.items() if word in words(quote).split()}
    for digits in re.findall(r"\d+(?:[.,]\d+)*", quote):
        for version in (digits.replace(",", ""), digits.replace(",", ".")):
            try:
                found.add(float(version))
            except ValueError:  # "1.234.567" and the like
                continue
    units = (1, 60, 24, 100, 1000, 1_000_000)
    value = abs(value)
    return any(
        math.isclose(value * unit, number, rel_tol=0.01) or math.isclose(value, number * unit, rel_tol=0.01)
        for number in found
        for unit in units
    )


def date_in_text(value: str, quote: str, text: str) -> bool:
    """The date has to exist, and the document has to mention its year."""
    try:
        days(value)
    except ValueError:
        return False
    return value[:4] in text or value[2:4] in re.findall(r"\d+", quote)


def as_precise_as(value: str, quote: str) -> str:
    """Qwen likes to write 2011-01-01 where the document only says 2011. Cuts off what the quote does not give."""
    numbers = {int(digits) for digits in re.findall(r"\d+", quote)}
    if len(value) == 10 and int(value[8:]) not in numbers:
        value = value[:7]
    if value[4:] == "-01" and 1 not in numbers and not re.search("jan|يناير", quote.lower()):
        value = value[:4]
    return value


# Questions back to Qwen


def _combine(column: Column, found: list[Cell], name: str, text: str, qwen: Qwen) -> list[Cell]:
    """Merges what the parts of a long document said about one column. Returns one cell, or for a list one per item."""
    different = []
    for cell in found:
        if cell.value is None:
            continue
        same = next((n for n, other in enumerate(different) if _same_value(cell.value, other.value)), None)
        if same is None:
            different.append(cell)
        elif column.type == "date" and len(cell.value) > len(different[same].value):
            different[same] = cell  # "2025-02-11" says more than "2025"
    if column.type == "list":
        return different
    if not different:
        return [next((cell for cell in found if cell.note), Cell())]
    different = different[:12]  # keeps the prompt short; the main subject comes up early in a document
    if len(different) == 1:
        return different
    options = "\n".join(f'{n}. {show(cell.value)} - from "{cell.quote}"' for n, cell in enumerate(different, 1))
    prompt = (
        f'A document ({name}) opens with: "{text[:500]}"\n\nQuestion: {column.question}\n\n'
        f"Different parts of the document gave different answers:\n{options}\n\n"
        'Which answer is about the main subject of the document? Reply in JSON, for example: {"choice": 1}'
    )
    number = {"type": "integer", "enum": list(range(1, len(different) + 1))}
    schema = {"type": "object", "properties": {"choice": number}, "required": ["choice"], "additionalProperties": False}
    try:
        return [different[qwen.json("You choose the right answer from a short list.", prompt, schema, 50)["choice"] - 1]]
    except BadReply:
        return different[:1]


def _same_value(a, b) -> bool:
    return same_text(a, b) if isinstance(a, str) and isinstance(b, str) else a == b


def _as_list(items: list[Cell]) -> Cell:
    items = [item for item in items if item.value is not None]
    quotes = dict.fromkeys(item.quote for item in items)
    return Cell([item.value for item in items] or None, " | ".join(quotes))


def _second_look(answers: list[tuple[Column, Cell]], text: str, qwen: Qwen) -> None:
    """Code cannot tell that "Olaya tower" is not a city, or that a sentence about the canteen does not show
    that nobody was hurt. Asking again about just the question, the words and the answer catches most of these."""
    for some in batched([(column, cell) for column, cell in answers if cell.value is not None], 10):
        numbered = {str(number): answer for number, answer in enumerate(some, 1)}
        entries = "\n".join(
            f'{number}. question: {column.question}\n   text: "{_evidence(column, cell, text)}"\n   answer given: {show(cell.value)}'
            for number, (column, cell) in numbered.items()
        )
        verdicts = {number: {"type": "string", "enum": ["yes", "no"]} for number in numbered}
        schema = {"type": "object", "properties": verdicts, "required": list(verdicts), "additionalProperties": False}
        rules = (
            "You check the work of someone who filled in a table from a document. For each entry, decide whether "
            'the text really gives that answer to the question. Answer "yes" or "no".'
        )
        try:
            reply = qwen.json(rules, f'{entries}\n\nReply in JSON, for example: {{"1": "yes"}}', schema)
        except BadReply:
            continue
        for number, (_, cell) in numbered.items():
            if reply[number] == "no":
                cell.reject("on a second look, the quote does not give this answer")


def _evidence(column: Column, cell: Cell, text: str) -> str:
    """The quote for an item, number or date is often just "SW-02" or "47 minutes", so it gets the words around it."""
    if column.type in ("text", "yes_no"):
        return cell.quote
    place = fuzz.partial_ratio_alignment(cell.quote.lower(), text.lower())
    return f"...{' '.join(text[max(0, place.dest_start - 60) : place.dest_end + 60].split())}..."
