"""What a source file imports and which names it uses, with line numbers.

Like ``syntax.py``, this runs on repository files only inside the parser process. It records what is
written. Whether an import leads to a file of the repository is decided in ``resolve.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, TypeVar

if TYPE_CHECKING:
    from tree_sitter import Node

T = TypeVar("T")
_MAX_NAMES = 20_000
_MAX_LINES = 500
_MAX_TEXT = 300


@dataclass(frozen=True, slots=True)
class Import:
    """``local`` is the name in this file. ``name`` is ``None`` when it stands for the module."""

    local: str
    module: str
    name: str | None
    line: int


@dataclass(slots=True)
class References:
    """``uses`` has whole chains, such as ``shop.Cart``. ``attributes`` has the names after a dot,
    each with its line and what is before the dot, if that is a plain chain or a call of one.
    ``bindings`` say what a name stands for: ``cart = shop.Cart()``, a parameter's type, or the
    base of a class."""

    imports: list[Import] = field(default_factory=list)
    stars: list[tuple[str, int]] = field(default_factory=list)  # everything of a module
    uses: dict[str, list[int]] = field(default_factory=dict)
    attributes: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    bindings: dict[str, list[tuple[int, str]]] = field(default_factory=dict)
    default: str | None = None  # the name of a JavaScript default export


def _text(node: Node | None) -> str:
    return (node.text or b"").decode("utf-8", "replace")[:_MAX_TEXT] if node is not None else ""


def _line(node: Node) -> int:
    return int(node.start_point[0]) + 1


def _note(where: dict[str, list[T]], name: str, item: T) -> None:
    if name not in where and len(where) >= _MAX_NAMES:
        return
    items = where.setdefault(name, [])
    if len(items) < _MAX_LINES and (not items or items[-1] != item):
        items.append(item)


_CHAINS = {"attribute": ("object", "attribute"), "member_expression": ("object", "property")}
_NAMES = {"identifier", "type_identifier", "shorthand_property_identifier"}
_SCOPES = {"function_definition", "lambda", "function_declaration", "function_expression",
           "generator_function", "generator_function_declaration", "arrow_function",
           "method_definition"}  # fmt: skip
_BOUND = {"identifier", "shorthand_property_identifier_pattern"}
_DEFINES_NAME = {
    "function_definition", "class_definition", "keyword_argument", "variable_declarator",
    "function_declaration", "generator_function_declaration", "class_declaration",
    "abstract_class_declaration", "interface_declaration", "type_alias_declaration",
    "enum_declaration", "function_signature", "class", "function_expression",
}  # fmt: skip


def _chain(node: Node) -> str | None:
    """``a.b.c`` when it is made of plain names only."""
    parts: list[str] = []
    while node.type in _CHAINS:
        first, last = (node.child_by_field_name(f) for f in _CHAINS[node.type])
        if first is None or last is None or len(parts) > 6:
            return None
        parts.append(_text(last))
        node = first
    return ".".join([_text(node), *reversed(parts)]) if node.type == "identifier" else None


_CALLS = {"call": "function", "call_expression": "function", "new_expression": "constructor"}
_WRAPPERS = {"await", "await_expression", "parenthesized_expression", "type", "type_annotation",
             "expression_statement"}  # fmt: skip


def _origin(node: Node | None) -> str:
    """``shop.Cart`` for ``shop.Cart()``, ``new shop.Cart()`` and ``shop.Cart``."""
    for _ in range(6):
        if node is None:
            break
        if node.type in _WRAPPERS:
            node = next(iter(node.named_children), None)
        elif node.type in _CALLS:
            node = node.child_by_field_name(_CALLS[node.type])
            if node is not None and node.type in _CALLS:  # calling what a call returned
                break
        elif node.type == "type_identifier":
            return _text(node)
        else:
            return _chain(node) or ("this" if node.type == "this" else "")
    return ""


def _bindings(node: Node) -> Iterator[tuple[str, str]]:
    """The names this node gives a meaning, and the chain each stands for."""
    fields = ("left", "right", "type", "name", "value", "pattern", "alias", "superclasses")
    named = {f: node.child_by_field_name(f) for f in fields}
    pairs: list[tuple[Node | None, Node | None]] = []
    if node.type == "assignment":
        pairs = [(named["left"], named["right"]), (named["left"], named["type"])]
    elif node.type == "variable_declarator":
        pairs = [(named["name"], named["value"]), (named["name"], named["type"])]
    elif node.type == "as_pattern" and named["alias"] is not None:  # with Cart() as cart
        pairs = [(next(iter(named["alias"].named_children), None),
                  next(iter(node.named_children), None))]  # fmt: skip
    elif node.type in ("typed_parameter", "typed_default_parameter"):
        pairs = [(named["name"] or next(iter(node.named_children), None), named["type"])]
    elif node.type in ("required_parameter", "optional_parameter"):
        pairs = [(named["pattern"], named["type"])]
    elif node.type == "class_definition" and named["superclasses"] is not None:
        pairs = [(named["name"], base) for base in named["superclasses"].named_children]
    elif node.type in ("class_declaration", "class"):
        heritage = next((c for c in node.children if c.type == "class_heritage"), None)
        inner = heritage.named_children if heritage is not None else []
        bases = [b for c in inner for b in (c.named_children if "clause" in c.type else [c])]
        pairs = [(named["name"], base) for base in bases[:1]]
    for target, value in pairs:
        if target is not None and target.type in {"identifier", "type_identifier", *_CHAINS}:
            name, origin = _origin(target), _origin(value)
            if name and origin:
                yield name, origin


def _parameters(node: Node) -> frozenset[str]:
    """Names that mean something else inside this function than outside."""
    names = set()
    single = node.child_by_field_name("parameter")
    listed = node.child_by_field_name("parameters")
    todo = [single] if single else list(listed.children) if listed else []
    while todo:
        item = todo.pop()
        if item.type in _BOUND:
            names.add(_text(item))
            continue
        skipped = {n.id for f in ("type", "value", "right") if (n := item.child_by_field_name(f))}
        todo += [c for c in item.children if c.id not in skipped]
    return frozenset(names)


def _python_import(node: Node, found: References) -> bool:
    if node.type == "import_statement":
        for item in node.children_by_field_name("name"):
            module = _text(item.child_by_field_name("name") or item)
            local = _text(item.child_by_field_name("alias")) or module
            found.imports.append(Import(local, module, None, _line(node)))
            if local == module and "." in module:  # "import a.b" also makes "a" usable
                first = module.split(".", 1)[0]
                found.imports.append(Import(first, first, None, _line(node)))
        return True
    if node.type != "import_from_statement":
        return False
    module = _text(node.child_by_field_name("module_name"))
    for item in node.children_by_field_name("name"):
        name = _text(item.child_by_field_name("name") or item)
        local = _text(item.child_by_field_name("alias")) or name
        found.imports.append(Import(local, module, name, _line(node)))
    if any(c.type == "wildcard_import" for c in node.children):
        found.stars.append((module, _line(node)))
    return True


def _string(node: Node | None) -> str:
    return _text(node).strip("'\"`") if node is not None and node.type == "string" else ""


def _specifiers(node: Node, module: str, line: int) -> Iterator[Import]:
    """``D, {a as b}`` and ``* as ns``, in imports and re-exports."""
    todo = list(node.children)
    while todo:
        item = todo.pop()
        if item.type in ("import_specifier", "export_specifier"):
            name = _text(item.child_by_field_name("name"))
            yield Import(_text(item.child_by_field_name("alias")) or name, module, name, line)
        elif item.type in ("namespace_import", "namespace_export"):
            local = next((c for c in item.children if c.type == "identifier"), None)
            yield Import(_text(local), module, None, line)
        elif item.type == "identifier":
            yield Import(_text(item), module, "default", line)
        elif item.type in ("import_clause", "named_imports", "export_clause"):
            todo += item.children


def _required(node: Node, found: References) -> bool:
    """``const {a} = require("./m")``."""
    value, name = node.child_by_field_name("value"), node.child_by_field_name("name")
    if value is None or name is None or value.type != "call_expression":
        return False
    arguments = value.child_by_field_name("arguments")
    if _text(value.child_by_field_name("function")) != "require" or arguments is None:
        return False
    module = _string(next(iter(arguments.named_children), None))
    if not module:
        return False
    if name.type == "identifier":
        found.imports.append(Import(_text(name), module, None, _line(node)))
    for item in name.named_children if name.type == "object_pattern" else ():
        if item.type == "shorthand_property_identifier_pattern":
            found.imports.append(Import(_text(item), module, _text(item), _line(node)))
        elif item.type == "pair_pattern":
            local, key = (_text(item.child_by_field_name(f)) for f in ("value", "key"))
            found.imports.append(Import(local, module, key, _line(node)))
    return True


def _javascript_import(node: Node, found: References) -> bool:
    if node.type == "variable_declarator":
        return _required(node, found)
    if node.type not in ("import_statement", "export_statement"):
        return False
    module = _string(node.child_by_field_name("source"))
    if module:
        found.imports += _specifiers(node, module, _line(node))
        if node.type == "export_statement" and any(c.type == "*" for c in node.children):
            found.stars.append((module, _line(node)))
        return True
    if any(c.type == "default" for c in node.children):
        declared = node.child_by_field_name("declaration")
        value = node.child_by_field_name("value")
        if declared is not None:
            found.default = _text(declared.child_by_field_name("name")) or None
        elif value is not None and value.type == "identifier":
            found.default = _text(value)
    return False


def collect_references(language: str, root: Node) -> References:
    found = References()
    read_import = _python_import if language == "python" else _javascript_import
    todo: list[tuple[Node, frozenset[str]]] = [(root, frozenset())]
    while todo:
        node, hidden = todo.pop()
        if read_import(node, found):
            continue
        if node.type in _NAMES or node.type in _CHAINS:
            chain = _chain(node) if node.type in _CHAINS else _text(node)
            if chain is not None and chain.split(".", 1)[0] not in hidden:
                _note(found.uses, chain, _line(node))
        if node.type in _CHAINS:
            last = node.child_by_field_name(_CHAINS[node.type][1])
            first = node.child_by_field_name(_CHAINS[node.type][0])
            if last is not None:
                _note(found.attributes, _text(last), (_line(last), _origin(first)))
            if first is not None and first.type != "identifier":
                todo.append((first, hidden))
            continue
        for bound, origin in _bindings(node):
            _note(found.bindings, bound, (_line(node), origin))
        if node.type in _SCOPES:
            hidden |= _parameters(node)
        name = node.child_by_field_name("name") if node.type in _DEFINES_NAME else None
        skip = name.id if name is not None and name.type in _NAMES else None
        todo += [(c, hidden) for c in reversed(node.children) if c.id != skip]
    return found
