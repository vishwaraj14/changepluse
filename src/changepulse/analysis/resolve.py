"""Following imports to files of the same repository, without running anything.

An import that could mean several files, or none, leads nowhere. That loses some relationships and
invents none.
"""

from __future__ import annotations

import posixpath
import sys
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field

from changepulse.analysis.languages import SUFFIXES, language_of
from changepulse.analysis.references import References
from changepulse.analysis.syntax import Parsed

_ROOTS = ("", "src/", "lib/")
_PYTHON = (".py", "/__init__.py", ".pyi", "/__init__.pyi")
_SCRIPTS = tuple(s for s, language in SUFFIXES.items() if language != "python")
_DEPTH = 6

Target = tuple[str, str]
"""A file, and a name in it. The name is empty for the file itself."""


@dataclass(slots=True)
class Tree:
    """The source files of one commit, and what is known about those that were parsed."""

    files: Mapping[str, str]  # path -> content id
    parsed: Mapping[str, Parsed] = field(default_factory=dict)
    _by_name: dict[str, list[str]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        names: dict[str, list[str]] = defaultdict(list)
        for path in self.files:
            if language_of(path) == "python":
                module = path.rsplit(".", 1)[0].removesuffix("/__init__")
                names[module.rsplit("/", 1)[-1]].append(path)
        self._by_name = dict(names)

    def references(self, path: str) -> References | None:
        parsed = self.parsed.get(path)
        return parsed.references if parsed else None

    # -- modules ------------------------------------------------------------------

    def module(self, importer: str, name: str) -> str | None:
        """The file that ``name`` means in ``importer``."""
        if language_of(importer) == "python":
            return self._python(importer, name)
        return self._script(importer, name)

    def _first(self, stems: Iterable[str], endings: Collection[str]) -> str | None:
        return next((s + e for s in stems for e in endings if s + e in self.files), None)

    def _python(self, importer: str, name: str) -> str | None:
        folder = posixpath.dirname(importer)
        if name.startswith("."):
            rest = name.lstrip(".")
            for _ in range(len(name) - len(rest) - 1):
                if not folder:
                    return None
                folder = posixpath.dirname(folder)
            path = posixpath.join(folder, rest.replace(".", "/")) if rest else folder
            return self._first([path], _PYTHON)
        path = name.replace(".", "/")
        near = self._first([*(root + path for root in _ROOTS), posixpath.join(folder, path)],
                           _PYTHON)  # fmt: skip
        if near is not None or name.split(".", 1)[0] in sys.stdlib_module_names:
            return near
        endings = tuple(f"/{path}{e}" for e in _PYTHON)
        found = [p for p in self._by_name.get(path.rsplit("/", 1)[-1], ()) if p.endswith(endings)]
        # A single name such as "utils" is too common, unless it is a package.
        packaged = "/" in path or all("/__init__." in p for p in found)
        return found[0] if len(found) == 1 and packaged else None

    def _script(self, importer: str, name: str) -> str | None:
        if not name.startswith("."):
            return None  # a package, or an alias from a build setting that is not read
        path = posixpath.normpath(posixpath.join(posixpath.dirname(importer), name))
        if path.startswith(".."):
            return None
        stem, ending = posixpath.splitext(path)
        stems = [path, *([stem] if ending in _SCRIPTS else [])]  # "./a.js" can mean a.ts
        return self._first(stems, ("", *_SCRIPTS, *(f"/index{s}" for s in _SCRIPTS)))

    # -- names ----------------------------------------------------------------------

    def targets(self, path: str, chain: str) -> dict[Target, int]:
        """What ``chain`` in ``path`` can lead to through imports, with the line of the import."""
        references = self.references(path)
        if references is None:
            return {}
        found: dict[Target, int] = {}
        for item in references.imports:
            if chain != item.local and not chain.startswith(f"{item.local}."):
                continue
            rest = chain[len(item.local) + 1 :]
            name = ".".join(p for p in (item.name, rest) if p)
            for target in self._follow(path, item.module, item.name, name, 0):
                found.setdefault(target, item.line)
        for module, line in references.stars:
            for target in self._follow(path, module, None, chain, 0):
                found.setdefault(target, line)
        return found

    def _follow(
        self, importer: str, module: str, imported: str | None, name: str, depth: int
    ) -> set[Target]:
        if depth > _DEPTH:
            return set()
        if imported is not None and language_of(importer) == "python":
            # "from auth import session" can name a file.
            joined = f"{module}{imported}" if module.endswith(".") else f"{module}.{imported}"
            inner = self.module(importer, joined)
            if inner is not None:
                return self._inside(inner, name[len(imported) + 1 :], depth)
        file = self.module(importer, module)
        return self._inside(file, name, depth) if file is not None else set()

    def _inside(self, file: str, name: str, depth: int) -> set[Target]:
        """``name`` in ``file``, or where that file itself gets it from."""
        references = self.references(file)
        found = {(file, name)}
        if references is None or not name:
            return found
        first, _, rest = name.partition(".")
        if first == "default" and references.default:
            name = ".".join(p for p in (references.default, rest) if p)
            return {(file, name)}
        # "import a.b" makes "a.b.c" the file a/b and the name c.
        package = file.removesuffix("/__init__.py").removesuffix("/__init__.pyi")
        if package != file and rest:
            inner = self._first([f"{package}/{first}"], _PYTHON)
            if inner is not None:
                found |= self._inside(inner, rest, depth + 1)
        if any(s.name == first for s in self.parsed[file].symbols):
            return found  # defined here, so an import of the same name elsewhere is another one
        for item in references.imports:
            if item.local == first:
                further = ".".join(p for p in (item.name, rest) if p)
                found |= self._follow(file, item.module, item.name, further, depth + 1)
        for module, _ in references.stars:
            found |= self._follow(file, module, None, name, depth + 1)
        return found


def is_index(path: str) -> bool:
    """Files that mostly pass on names of other files, so they are needed to follow imports."""
    return posixpath.basename(path).rsplit(".", 1)[0] in ("__init__", "index")


def plain(name: str) -> str:
    """The name others use for something assigned to ``exports``."""
    return name.removeprefix("module.").removeprefix("exports.")


@dataclass(frozen=True, slots=True)
class Mention:
    """Where a file uses a symbol of another file.

    ``exact`` is false when only the class or function around the symbol is used, or when it is
    not clear on what a method is called (``called``).
    """

    exact: bool
    lines: tuple[int, ...]
    import_line: int
    through: str | None = None  # the class whose method is called
    called: bool = False


class View:
    """One file's uses, resolved. Built once and asked about many symbols."""

    def __init__(self, tree: Tree, path: str) -> None:
        self._tree, self._path = tree, path
        self._parsed = tree.parsed[path]
        self._uses: dict[str, list[tuple[str, list[int], int]]] = defaultdict(list)
        references = self._parsed.references or References()
        for chain, lines in references.uses.items():
            for (file, name), line in tree.targets(path, chain).items():
                if file != path:
                    self._uses[file].append((name, lines, line))
        self._attributes = references.attributes
        self._bindings = references.bindings
        self._targets: dict[str, Collection[Target]] = {}

    @property
    def files(self) -> Collection[str]:
        return self._uses.keys()

    def _block(self, line: int) -> tuple[int, int] | None:
        """The outermost function or class around a line."""
        outer = (s for s in self._parsed.symbols if "." not in s.name)
        return next(((s.first_line, s.last_line) for s in outer
                     if s.first_line <= line <= s.last_line), None)  # fmt: skip

    def enclosing(self, line: int) -> str | None:
        """The innermost symbol around a line."""
        around = [s for s in self._parsed.symbols if s.first_line <= line <= s.last_line]
        return min(around, key=lambda s: s.last_line - s.first_line).name if around else None

    def _is(self, chain: str, line: int, wanted: Target, depth: int = 0) -> bool:
        """Whether ``chain`` at this line stands for a class of another file, or an instance."""
        if not chain or depth > 4:
            return False
        if chain not in self._targets:
            self._targets[chain] = self._tree.targets(self._path, chain).keys()
        if wanted in self._targets[chain]:
            return True
        if chain in ("self", "cls", "this", "super"):
            around = [s for s in self._parsed.symbols
                      if s.kind == "class" and s.first_line <= line <= s.last_line]  # fmt: skip
            if not around:
                return False
            chain = min(around, key=lambda s: s.last_line - s.first_line).name.rsplit(".", 1)[-1]
        # A name set in another function is another name. Classes are known everywhere.
        places = (None, self._block(line))
        known = any(s.name == chain and s.kind == "class" for s in self._parsed.symbols)
        return any(self._is(origin, at, wanted, depth + 1)
                   for at, origin in self._bindings.get(chain, ())
                   if known or self._block(at) in places)  # fmt: skip

    def mention(
        self, file: str, symbol: str, only: Collection[int] | None = None
    ) -> Mention | None:
        """How this file uses ``symbol`` of ``file``, looking at the lines in ``only``."""
        symbol = plain(symbol)

        def used(name: str) -> tuple[set[int], int]:
            lines: set[int] = set()
            imported = 0
            for found, where, line in self._uses.get(file, ()):
                if found == name or found.startswith(f"{name}."):
                    lines |= set(where)
                    imported = imported or line
            return lines, imported

        def chosen(lines: Iterable[int]) -> tuple[int, ...]:
            return tuple(sorted(n for n in lines if only is None or n in only))

        direct, imported = used(symbol)
        if chosen(direct):
            return Mention(True, chosen(direct), imported)
        if "." not in symbol:
            return None
        outer, last = symbol.rsplit(".", 1)
        around, imported = used(outer)
        if not around:
            return None
        if last in ("__init__", "constructor"):
            return Mention(True, chosen(around), imported, outer) if chosen(around) else None
        return self._member(last, (file, outer), around, imported, only)

    def _member(
        self, name: str, owner: Target, around: Collection[int], imported: int,
        only: Collection[int] | None,
    ) -> Mention | None:  # fmt: skip
        """A method of ``owner``, which is used in the lines ``around``."""

        def chosen(lines: Iterable[int]) -> tuple[int, ...]:
            return tuple(sorted({n for n in lines if only is None or n in only}))

        places = self._attributes.get(name, ())
        calls = chosen(n for n, receiver in places if self._is(receiver, n, owner))
        blocks = {self._block(n) for n in around}
        near = chosen(n for n, _ in places if self._block(n) in blocks)
        if calls or near:
            return Mention(bool(calls), calls or near, imported, owner[1], called=True)
        return Mention(False, chosen(around), imported, owner[1]) if chosen(around) else None
