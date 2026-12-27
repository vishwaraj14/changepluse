"""Finding functions, classes and methods in one source file, with Tree-sitter.

This knows what is written where. It does not know what the code means. To add a language, add its
endings to ``languages.py`` and an entry to ``GRAMMARS`` here.

Only :mod:`changepulse.analysis.worker` runs this on repository files, in a separate process.
"""

from __future__ import annotations

import hashlib
import importlib
import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from changepulse.analysis.references import References, collect_references

if TYPE_CHECKING:
    from tree_sitter import Node, Parser

MAX_SYMBOLS = 5000
_NAME = re.compile(r"#?[^\W\d][\w$]{0,199}|\$[\w$]{0,199}")
_DOTTED = re.compile(r"[\w$]{1,100}(\.[\w$]{1,100}){1,5}")

Found = tuple[str, str]
"""A kind and a name."""


@dataclass(frozen=True, slots=True)
class Symbol:
    """``name`` includes the enclosing names, such as ``Cart.total``. Lines start at 1.

    ``head`` and ``own`` are checksums: of the declaration up to its body, and of everything except
    the symbols inside it.
    """

    name: str
    kind: str
    first_line: int
    last_line: int
    head: str
    own: str


@dataclass(frozen=True, slots=True)
class Parsed:
    symbols: tuple[Symbol, ...]
    syntax_errors: bool
    references: References | None = None


class TooManySymbolsError(Exception):
    pass


def _text(node: Node | None) -> str:
    return (node.text or b"").decode("utf-8", "replace") if node is not None else ""


def _python(node: Node) -> Found | None:
    kind = {"class_definition": "class", "function_definition": "function"}.get(node.type)
    return (kind, _text(node.child_by_field_name("name"))) if kind else None


_FUNCTIONS = {"arrow_function", "function_expression", "generator_function", "function"}
_JS_DECLARATIONS = {
    "class_declaration": "class", "abstract_class_declaration": "class",
    "function_declaration": "function", "generator_function_declaration": "function",
    "function_signature": "function", "method_definition": "function",
    "method_signature": "method", "abstract_method_signature": "method",
    "interface_declaration": "interface", "type_alias_declaration": "type",
    "enum_declaration": "enum", "internal_module": "namespace", "module": "namespace",
}  # fmt: skip
_JS_VALUES = {
    "variable_declarator": ("name", "value"), "public_field_definition": ("name", "value"),
    "field_definition": ("property", "value"), "pair": ("key", "value"),
    "assignment_expression": ("left", "right"),
}  # fmt: skip


def _javascript(node: Node) -> Found | None:
    if not node.is_named:
        return None
    kind = _JS_DECLARATIONS.get(node.type)
    if kind:
        return kind, _text(node.child_by_field_name("name"))
    fields = _JS_VALUES.get(node.type)
    if fields:
        name, value = (node.child_by_field_name(f) for f in fields)
        if value is not None and (value.type in _FUNCTIONS or value.type == "class"):
            return "class" if value.type == "class" else "function", _text(name)
    if node.type == "export_statement":  # export default function () {}
        value = node.child_by_field_name("value")
        if value is not None and (value.type in _FUNCTIONS or value.type == "class"):
            return "class" if value.type == "class" else "function", "default"
    return None


@dataclass(frozen=True, slots=True)
class Grammar:
    module: str
    factory: str
    find: Callable[[Node], Found | None]


GRAMMARS = {
    "python": Grammar("tree_sitter_python", "language", _python),
    "javascript": Grammar("tree_sitter_javascript", "language", _javascript),
    "typescript": Grammar("tree_sitter_typescript", "language_typescript", _javascript),
    "tsx": Grammar("tree_sitter_typescript", "language_tsx", _javascript),
}


def load_parser(language: str) -> Parser:
    """Raises :class:`ImportError` when the ``code-intelligence`` packages are not installed."""
    from tree_sitter import Language, Parser  # noqa: PLC0415 - an optional package

    grammar = GRAMMARS[language]
    factory = getattr(importlib.import_module(grammar.module), grammar.factory)
    return Parser(Language(factory()))


_WRAPPERS = {"decorated_definition", "export_statement", "ambient_declaration"}
_LISTS = {"lexical_declaration", "variable_declaration"}


def _whole(node: Node) -> Node:
    """The declaration with its decorators, ``export`` and ``const``."""
    parent = node.parent
    while parent is not None and (
        parent.type in _WRAPPERS or (parent.type in _LISTS and parent.named_child_count == 1)
    ):
        node, parent = parent, parent.parent
    return node


def _body_start(node: Node, whole: Node) -> int:
    for holder in (node, *(node.child_by_field_name(f) for f in ("value", "right"))):
        body = holder.child_by_field_name("body") if holder is not None else None
        if body is not None:
            return body.start_byte
    return whole.end_byte


def _checksum(pieces: list[bytes]) -> str:
    # Blank lines, line ends and separators left behind by the symbols inside are not counted, so
    # that adding or moving those does not look like a change of the outer one.
    lines = [line.rstrip() for piece in pieces for line in piece.split(b"\n")]
    kept = b"\n".join(line for line in lines if line.strip(b" \t;,"))
    return hashlib.sha256(kept).hexdigest()[:16]


@dataclass(slots=True)
class _Open:
    name: str
    kind: str
    start: int
    end: int
    first_line: int
    last_line: int
    body: int
    inner: list[tuple[int, int]]


def extract(
    language: str, source: bytes, parser: Parser | None = None, *, references: bool = False
) -> Parsed:
    """Every named symbol, in the order of the file, and on request what the file refers to."""
    root = (parser or load_parser(language)).parse(source).root_node
    find = GRAMMARS[language].find
    found: list[_Open] = []
    # A list instead of recursion, because a file can be nested deeper than Python allows.
    todo: list[tuple[Node, _Open | None]] = [(root, None)]
    while todo:
        node, outer = todo.pop()
        match = find(node)
        inside = outer
        if match and (_NAME.fullmatch(match[1]) or _DOTTED.fullmatch(match[1])):
            kind, name = match
            if kind == "function" and outer is not None and outer.kind in ("class", "interface"):
                kind = "method"
            whole = _whole(node)
            inside = _Open(
                f"{outer.name}.{name}" if outer else name, kind, whole.start_byte, whole.end_byte,
                whole.start_point[0] + 1, whole.end_point[0] + 1, _body_start(node, whole), [],
            )  # fmt: skip
            if outer is not None:
                outer.inner.append((inside.start, inside.end))
            found.append(inside)
            if len(found) > MAX_SYMBOLS:
                raise TooManySymbolsError
        todo += [(child, inside) for child in reversed(node.children)]
    symbols = []
    for item in found:
        pieces, at = [], item.start
        for start, end in sorted(item.inner):
            pieces.append(source[at:start])
            at = max(at, end)
        pieces.append(source[at : item.end])
        symbols.append(Symbol(
            item.name, item.kind, item.first_line, item.last_line,
            _checksum([source[item.start : item.body]]), _checksum(pieces),
        ))  # fmt: skip
    return Parsed(tuple(symbols), root.has_error,
                  collect_references(language, root) if references else None)  # fmt: skip
