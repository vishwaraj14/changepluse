"""The separate process that parses repository files. Started only by ``parsing.py``.

Tree-sitter is compiled C code and the files are untrusted, so a crash, a hang or a file that
needs endless memory ends this process and not ChangePlus. The limits below bound what it can use.
They are not a sandbox.

Input: for each file a JSON line with ``language``, ``size`` and ``references`` (whether they are
wanted), then that many bytes.
Output: one JSON line for each file, in the same order.
"""

import dataclasses
import json
import sys

_MEMORY = 1024 * 1024 * 1024


def _limit() -> None:
    try:
        import resource  # noqa: PLC0415 - does not exist on Windows
    except ImportError:
        return
    for what, most in (
        (resource.RLIMIT_AS, _MEMORY),
        (resource.RLIMIT_CORE, 0),
        (resource.RLIMIT_FSIZE, 0),  # it has no reason to write a file
    ):
        _, hard = resource.getrlimit(what)
        limit = most if hard == resource.RLIM_INFINITY else min(most, hard)
        try:
            resource.setrlimit(what, (limit, limit))
        except (OSError, ValueError):
            # macOS counts reserved addresses too and can refuse this one. The time limit remains.
            if what != resource.RLIMIT_AS or sys.platform.startswith("linux"):
                raise


def main() -> None:
    _limit()
    from changeplus.analysis import syntax  # noqa: PLC0415 - sys.path is set below

    parsers = {}
    source = sys.stdin.buffer
    while line := source.readline():
        item = json.loads(line)
        language, content = item["language"], source.read(item["size"])
        try:
            if language not in parsers:
                parsers[language] = syntax.load_parser(language)
            parsed = syntax.extract(
                language, content, parsers[language], references=item["references"]
            )
            answer = {
                "errors": parsed.syntax_errors,
                "symbols": [[s.name, s.kind, s.first_line, s.last_line, s.head, s.own]
                            for s in parsed.symbols],
            }  # fmt: skip
            if parsed.references is not None:
                answer["references"] = dataclasses.asdict(parsed.references)
        except syntax.TooManySymbolsError:
            answer = {"failed": "too_many_symbols"}
        except Exception as exc:  # noqa: BLE001 - one bad file must not end the others
            missing = isinstance(exc, ImportError)
            answer = {"failed": "parser_not_installed" if missing else "parser_failed"}
        sys.stdout.write(json.dumps(answer) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    sys.path[:] = json.loads(sys.argv[1])
    main()
