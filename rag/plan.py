"""Qwen turns a question into a plan: conditions on columns, and a topic to look for by meaning."""

import json
from dataclasses import dataclass, replace
from datetime import date

from rapidfuzz import fuzz, process

from .conditions import OPERATORS, Condition, days, same_text, show
from .config import Column
from .llm import BadReply, Qwen

ANSWER, LIST, COUNT = "answer", "list", "count"
STATISTICS = ("average", "total", "highest", "lowest")


@dataclass
class Plan:
    conditions: list[Condition]
    topic: str | None  # what the documents must be about beyond the conditions
    result: str = ANSWER
    of: Column | None = None  # the number column that a statistic is about


RULES = """You turn a question about a collection of documents into a search plan. Each document is one row of a table with these columns:
{columns}

Reply in JSON with:
- "conditions": what the question requires of a column, each with "column", "operator" and "value". Only add what the question already states. Never add what it wants to find out: "Was anyone hurt in the Cairo flood?" is about Cairo and a flood, and whether anyone was hurt is the unknown. Take the value from the question: the values in the table only show what a column holds. A range needs two conditions: "between 2021 and 2023" is "from" 2021 and "until" 2023. Use an empty list if no column fits.
- "topic": what the documents must be about that no column covers, in a few words. Use null if the conditions cover the whole question.
- "result": "list" if the question asks which documents or events, "count" if it asks how many, {statistics}"answer" for everything else: why, how, what, who, or a yes-or-no question.
{of}
Today is {today}."""


def make_plan(question: str, columns: list[Column], known_values: dict[str, list[str]], qwen: Qwen) -> Plan:
    """`known_values` holds what is in the text and list columns, most common first."""
    usable = [c for c in columns if c.type in OPERATORS]
    numbers = [c for c in usable if c.type == "number"]
    rules = RULES.format(
        columns="\n".join(_describe(c, known_values, question) for c in usable),
        statistics='"average", "total", "highest" or "lowest" if it compares or adds up a number column over several documents, '
        if numbers
        else "",
        of='- "of_column": the number column that "result" is about, or null.\n' if numbers else "",
        today=date.today().isoformat(),
    )
    try:
        reply = qwen.json(rules, f"Question: {question}", _schema(usable, numbers), 600)
    except BadReply:
        return Plan([], question)
    by_name = {c.name: c for c in columns}
    conditions = []
    for c in reply.get("conditions", []):
        condition = Condition(by_name[c["column"]], c["operator"], (c["value"],))
        if condition not in conditions and _makes_sense(condition):
            conditions.append(condition)
    conditions = [_with_spellings(c, known_values.get(c.column.name, []), qwen) for c in _with_alternatives(conditions)]
    of = by_name.get(reply.get("of_column"))
    result = reply["result"] if of or reply["result"] not in STATISTICS else ANSWER
    return Plan(conditions, reply["topic"], result, of if result in STATISTICS else None)


def _with_alternatives(conditions: list[Condition]) -> list[Condition]:
    """ "In Riyadh or Jeddah" comes back as two conditions. One cell cannot meet both, so either one will do."""
    merged = {}
    for number, c in enumerate(conditions):
        key = (c.column, c.operator) if c.operator in ("is", "in", "exactly") else number
        merged[key] = replace(merged[key], values=merged[key].values + c.values) if key in merged else c
    return list(merged.values())


def _likely(values: list[str], hint: str, limit: int) -> list[str]:
    """A long column does not fit in a prompt: take the values that look most like the hint, then the most common."""
    if len(values) <= limit:
        return values
    alike = [match[0] for match in process.extract(hint, values, scorer=fuzz.partial_ratio, limit=limit // 2)]
    return list(dict.fromkeys(alike + values))[:limit]


def _with_spellings(condition: Condition, values: list[str], qwen: Qwen) -> Condition:
    """Finds the values in the table that mean the same as the one asked for. Without this, a question about
    "Saudi Arabia" would drop every document where the column says "KSA"."""
    others = [v for v in values if not any(same_text(v, show(wanted)) for wanted in condition.values)]
    if not others:
        return condition
    labels = _likely(others, condition.wanted, 40)
    rules = (
        "You compare short labels from a table. Pick the labels that name what is asked for: other spellings, "
        "abbreviations, translations, or a more exact form or kind of it. A different thing of the same sort does not count."
    )
    prompt = (
        f"The labels answer the question: {condition.column.question}\nAsked for: {condition.wanted}\n"
        f"Labels: {json.dumps(labels, ensure_ascii=False)}\n\n"
        'Reply in JSON, for example: {"same": ["a label"]}. Use an empty list if none fits.'
    )
    same = {"type": "array", "items": {"type": "string", "enum": labels}, "maxItems": len(labels)}
    schema = {"type": "object", "properties": {"same": same}, "required": ["same"], "additionalProperties": False}
    try:
        return replace(condition, same_as=frozenset(qwen.json(rules, prompt, schema, 1000)["same"]))
    except BadReply:
        return condition


def _describe(column: Column, known_values: dict[str, list[str]], question: str) -> str:
    # Only for names: shown the items of a list column, Qwen narrows "batteries" down to one exact item.
    values = _likely(known_values.get(column.name, []), question, 20) if column.type == "text" else []
    detail = {"choice": f"one of: {', '.join(column.options)}", "yes_no": "true or false", "date": "YYYY, YYYY-MM or YYYY-MM-DD"}
    line = f"- {column.name} ({detail.get(column.type, column.type)}; operators: {', '.join(OPERATORS[column.type])}): {column.question}"
    return line + (f" Values in the table: {', '.join(values)}." if values else "")


def _makes_sense(condition: Condition) -> bool:
    if condition.column.type != "date":
        return condition.values != ("",)
    try:
        return bool(days(condition.values[0]))
    except ValueError:
        return False


def _schema(usable: list[Column], numbers: list[Column]) -> dict:
    """Only allows columns that exist, with operators and values that fit their type."""
    blank = {"type": "null"}
    fields = {
        "topic": {"anyOf": [blank, {"type": "string", "maxLength": 150}]},
        "result": {"type": "string", "enum": [LIST, COUNT, *(STATISTICS if numbers else ()), ANSWER]},
    }
    if usable:
        conditions = {"type": "array", "maxItems": 5, "items": {"anyOf": [_condition_schema(c) for c in usable]}}
        fields = {"conditions": conditions, **fields}
    if numbers:
        fields["of_column"] = {"anyOf": [blank, {"type": "string", "enum": [c.name for c in numbers]}]}
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def _condition_schema(column: Column) -> dict:
    value = {
        "number": {"type": "number"},
        "yes_no": {"type": "boolean"},
        "date": {"type": "string", "pattern": "^[0-9]{4}(-[0-9]{2}(-[0-9]{2})?)?$"},
        "choice": {"type": "string", "enum": list(column.options)},
    }.get(column.type, {"type": "string", "maxLength": 80})
    fields = {
        "column": {"type": "string", "enum": [column.name]},
        "operator": {"type": "string", "enum": list(OPERATORS[column.type])},
        "value": value,
    }
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}
