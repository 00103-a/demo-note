"""Validation for the version-1 editor contract extracted from V01-05."""

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, field_validator

CONTRACT = json.loads(Path(__file__).with_name("editor-schema-v1.json").read_text(encoding="utf-8"))
NODES = CONTRACT["nodes"]
MARKS = CONTRACT["marks"]
VERSION = 1
MAX_DEPTH = 128


def require(condition: bool) -> None:
    if not condition:
        raise ValueError("document does not conform to editor schema v1")


def check_child_types(expression: str, children: list[dict]) -> None:
    offset = 0
    for term in expression.split():
        repeating = term.endswith(("*", "+"))
        kind = term[:-1] if repeating else term
        start = offset
        while offset < len(children):
            name = children[offset]["type"]
            if name != kind and kind not in NODES[name].get("group", "").split():
                break
            offset += 1
            if not repeating:
                break
        require(term.endswith("*") or offset > start)
    require(offset == len(children))


def check_node(value: Any, *, marks_allowed: bool = False, depth: int = 0) -> None:
    require(
        depth <= MAX_DEPTH
        and isinstance(value, dict)
        and set(value) <= {"type", "attrs", "content", "marks", "text"}
        and isinstance(value.get("type"), str)
        and value["type"] in NODES
    )
    name = value["type"]
    rule = NODES[name]
    attrs = value.get("attrs", {})
    require(isinstance(attrs, dict) and set(attrs) <= set(rule.get("attrs", {})))
    if "level" in attrs:
        require(type(attrs["level"]) is int and 1 <= attrs["level"] <= 3)
    if "language" in attrs:
        require(attrs["language"] is None or isinstance(attrs["language"], str))
    if "start" in attrs:
        require(type(attrs["start"]) is int and abs(attrs["start"]) <= 2**53 - 1)
    if "type" in attrs:
        require(attrs["type"] is None or attrs["type"] in ("1", "a", "A", "i", "I"))

    if name == "text":
        require(
            isinstance(value.get("text"), str) and bool(value["text"]) and "content" not in value
        )
    else:
        require("text" not in value)

    marks = value.get("marks", [])
    require(isinstance(marks, list) and (not marks or marks_allowed))
    used = set()
    for mark in marks:
        require(
            isinstance(mark, dict)
            and set(mark) <= {"type", "attrs"}
            and isinstance(mark.get("type"), str)
            and mark["type"] in MARKS
            and mark.get("attrs", {}) == {}
            and mark["type"] not in used
        )
        used.add(mark["type"])
    require(len(used) <= 1 or all(MARKS[mark] != "_" for mark in used))

    children = value.get("content", [])
    require(isinstance(children, list))
    expression = rule.get("content", "")
    for child in children:
        check_node(child, marks_allowed=expression == "inline*", depth=depth + 1)
    check_child_types(expression, children)


class Snapshot(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", revalidate_instances="always")
    version: Literal[1]
    document: dict[str, Any]

    @field_validator("version", mode="before")
    @classmethod
    def strict_version(cls, value: Any) -> Any:
        if type(value) is not int:
            raise ValueError("expected a document schema version integer")
        return value

    @field_validator("document")
    @classmethod
    def editor_document(cls, value: dict) -> dict:
        require(value.get("type") == "doc")
        check_node(value)
        # Reject lone UTF-16 surrogates before writing; preserve valid JSON exactly.
        json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return value
