"""The real ContextRetriever: indexer + import graph + text search + budget.

``RepoRetriever`` answers a ``ContextRequest`` for one repository on disk. It
gathers candidates from three sources, gives each a fixed score, and lets
``select_within_budget`` keep, in that order, what fits:

1. the target itself (score 1.0): a symbol's exact lines from
   ``PythonIndexer``, the symbol or a window around a target line, or the
   whole file;
2. its neighbours in the ``ImportGraph``: the project files the target
   imports (0.6), then the files that import it (0.5). When the target is a
   symbol, only the relevant parts of them: the definitions the symbol uses,
   and the functions that call it;
3. lines that mention the words of ``query``, found by ``textsearch``
   (0.1 to 0.4, higher when more of the query's words match).

Fixed weights are the MVP choice (step 5 of the plan in ``CLAUDE.local.md``):
they are easy to explain in every item's ``reason`` and need no training data.
Content is read from disk on every request, so uncommitted edits are visible.
"""

import asyncio
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from context_engine.imports import ImportGraph
from context_engine.indexer import PythonIndexer, Symbol
from context_engine.models import ContextItem, ContextRequest, ContextResponse, Target
from context_engine.selection import select_within_budget
from context_engine.textsearch import RIPGREP, FileHits, query_terms, search

TARGET_SCORE = 1.0
IMPORTED_SCORE = 0.6
"""A file the target imports: the target cannot be understood without it."""
IMPORTER_SCORE = 0.5
"""A file that imports the target: what may break if the target changes."""
TEXT_MIN_SCORE = 0.1
TEXT_MAX_SCORE = 0.4
"""Text matches always rank below the import graph, whatever they match."""

LINE_WINDOW = 15
"""Lines kept on each side of a target line that is not inside a symbol."""
HIT_WINDOW = 3
"""Lines kept on each side of a text match that is not inside a symbol."""
MAX_SYMBOL_LINES = 80
"""A text match inside a longer symbol gets a window, not the whole symbol."""
MAX_TEXT_FILES = 20
MAX_ITEMS_PER_FILE = 3


def _uses(name: str) -> re.Pattern[str]:
    """A pattern for ``name`` as a whole identifier: ``run`` but not ``runner``."""
    # (?<!...) and (?!...) are lookarounds: they check the character before
    # and after the name without making it part of the match.
    return re.compile(rf"(?<![A-Za-z0-9_]){re.escape(name)}(?![A-Za-z0-9_])")


@dataclass(frozen=True, slots=True)
class _Range:
    """A 1-based inclusive line range in one file, before content is read."""

    path: str
    start: int
    end: int

    def contains(self, other: "_Range") -> bool:
        return (
            self.path == other.path
            and self.start <= other.start
            and other.end <= self.end
        )


class RepoRetriever:
    """Retrieves context from the repository under ``root``.

    It satisfies the ``ContextRetriever`` protocol structurally, like
    ``MockRetriever``: it has a matching ``retrieve`` and inherits nothing.
    The indexer is kept between requests so unchanged files are not parsed
    again; the import graph is rebuilt for every request, as in the server.
    """

    def __init__(
        self,
        root: Path,
        *,
        indexer: PythonIndexer | None = None,
        rg: str | None = RIPGREP,
    ) -> None:
        # `x or y`: reuse the caller's indexer (and its cache), else make one.
        self._indexer = indexer or PythonIndexer(root)
        self.root = self._indexer.root
        self._rg = rg

    async def retrieve(self, request: ContextRequest) -> ContextResponse:
        """Return the most relevant code for the request, within its budget.

        Raises ValueError if the target path is not a file under the root.
        """
        # The work is blocking (file reads, a ripgrep subprocess), so it runs
        # in a worker thread; the caller's event loop keeps serving others.
        return await asyncio.to_thread(self.retrieve_sync, request)

    def retrieve_sync(self, request: ContextRequest) -> ContextResponse:
        """Blocking version of ``retrieve``, for the CLI and for tests."""
        return select_within_budget(self.candidates(request), request.token_budget)

    def candidates(self, request: ContextRequest) -> list[ContextItem]:
        """Every candidate item, most relevant first, before the budget cut."""
        items: list[ContextItem] = []
        # Ranges already taken; a later candidate inside one of them adds
        # nothing new, so it is dropped instead of spending budget twice.
        covered: list[_Range] = []

        def add(rng: _Range, kind: str, score: float, reason: str) -> None:
            if any(c.contains(rng) for c in covered):
                return
            covered.append(rng)
            items.append(self._item(rng, kind, score, reason))

        if request.target is not None:
            path = self._check_path(request.target.path)
            rng, kind, reason, focus = self._target_range(request.target, path)
            add(rng, kind, TARGET_SCORE, reason)
            if path.endswith(".py"):
                target_code = "".join(self._lines(path)[rng.start - 1 : rng.end])
                for item in self._import_neighbours(path, focus, target_code):
                    add(*item)

        if request.query is not None:
            for rng, kind, score, reason in self._text_matches(request.query):
                add(rng, kind, score, reason)

        return items

    # ---------- the target ----------

    def _check_path(self, path: str) -> str:
        """Return ``path`` normalised, or raise ValueError if it is not usable.

        A path that leaves the root (``../secret``) is refused, so a model
        cannot read files outside the project through this tool.
        """
        relative = path.strip().replace("\\", "/").removeprefix("./")
        file = (self.root / relative).resolve()
        if not file.is_relative_to(self.root):
            msg = f"'{path}' is outside the project"
            raise ValueError(msg)
        if not file.is_file():
            msg = f"'{path}' is not a file in the project"
            raise ValueError(msg)
        return file.relative_to(self.root).as_posix()

    def _target_range(
        self, target: Target, path: str
    ) -> tuple[_Range, str, str, Symbol | None]:
        """Narrow the target down to a symbol, a window or the whole file.

        Returns the range, its kind, the reason and the symbol it is, if any.
        """
        is_python = path.endswith(".py")
        if target.symbol is not None and is_python:
            symbol = self._find_symbol(path, target.symbol)
            if symbol is not None:
                return (
                    self._symbol_range(symbol),
                    symbol.kind,
                    f"target {symbol.kind} {symbol.name}",
                    symbol,
                )
            # Fall through: an unknown symbol still gets the whole file, and
            # the reason says why, instead of failing the whole request.
            return (
                self._whole_file(path),
                "file",
                f"target file; symbol '{target.symbol}' was not found in it",
                None,
            )

        if target.line is not None:
            symbol = self._indexer.symbol_at(path, target.line) if is_python else None
            if symbol is not None:
                return (
                    self._symbol_range(symbol),
                    symbol.kind,
                    f"target line {target.line} is in {symbol.kind} {symbol.name}",
                    symbol,
                )
            total = self._line_count(path)
            line = min(target.line, max(total, 1))
            rng = _Range(
                path, max(1, line - LINE_WINDOW), max(1, min(total, line + LINE_WINDOW))
            )
            return rng, "snippet", f"lines around target line {target.line}", None

        return self._whole_file(path), "file", "target file", None

    def _find_symbol(self, path: str, name: str) -> Symbol | None:
        """Exact qualified name first, then a unique-ending match (``run``)."""
        exact = self._indexer.find(path, name)
        if exact is not None:
            return exact
        suffix = "." + name
        return next(
            (s for s in self._indexer.symbols_in(path) if s.name.endswith(suffix)),
            None,
        )

    # ---------- the import graph ----------

    def _import_neighbours(
        self, path: str, focus: Symbol | None, target_code: str
    ) -> Iterable[tuple[_Range, str, float, str]]:
        """Candidates from the files the target imports and that import it.

        Without a ``focus`` symbol the neighbours come as whole files. With
        one, whole files would mostly be noise (and often too big for the
        budget), so only the parts that touch the symbol are kept.
        """
        graph = ImportGraph.build(self._indexer)
        for imported in graph.imports_of(path):
            if focus is None:
                why = f"imported by the target ({path})"
                yield self._whole_file(imported), "file", IMPORTED_SCORE, why
                continue
            # Top-level definitions of the imported file that the target's
            # code mentions by name: what it calls, instantiates or extends.
            used = [
                s
                for s in self._indexer.symbols_in(imported)
                if "." not in s.name and _uses(s.name).search(target_code)
            ]
            for symbol in used[:MAX_ITEMS_PER_FILE]:
                why = f"defines {symbol.name}, which the target uses"
                yield self._symbol_range(symbol), symbol.kind, IMPORTED_SCORE, why

        for importer in graph.importers_of(path):
            if focus is None:
                why = f"imports the target ({path})"
                yield self._whole_file(importer), "file", IMPORTER_SCORE, why
                continue
            # The last part of "Worker.run" is what callers write: w.run().
            short = focus.name.rpartition(".")[2]
            pattern = _uses(short)
            lines = [
                number
                for number, text in enumerate(self._lines(importer), start=1)
                if pattern.search(text)
            ]
            hits = FileHits(importer, lines=lines)
            for rng, kind in self._hit_ranges(hits):
                why = f"imports the target and uses {short}"
                yield rng, kind, IMPORTER_SCORE, why

    # ---------- text matches ----------

    def _text_matches(self, query: str) -> Iterable[tuple[_Range, str, float, str]]:
        terms = query_terms(query)
        hits = search(self.root, terms, rg=self._rg)
        # More of the query's words first, then more matching lines; the path
        # breaks ties so the order is the same on every run.
        ranked = sorted(
            hits.values(), key=lambda h: (-len(h.terms), -len(h.lines), h.path)
        )
        for file_hits in ranked[:MAX_TEXT_FILES]:
            share = len(file_hits.terms) / len(terms)
            score = TEXT_MIN_SCORE + (TEXT_MAX_SCORE - TEXT_MIN_SCORE) * share
            matched = ", ".join(f"'{t}'" for t in sorted(file_hits.terms))
            count = len(file_hits.lines)
            reason = (
                f"mentions {matched} ({count} matching line{'s' if count != 1 else ''}"
                " in the file)"
            )
            for rng, kind in self._hit_ranges(file_hits):
                yield rng, kind, round(score, 2), reason

    def _hit_ranges(self, file_hits: FileHits) -> list[tuple[_Range, str]]:
        """Turn the matching lines of one file into at most a few ranges."""
        path = file_hits.path
        total = self._line_count(path)
        ranges: list[tuple[_Range, str]] = []
        for line in sorted(file_hits.lines):
            symbol = self._symbol_at(path, line)
            if symbol is not None:
                rng, kind = self._symbol_range(symbol), str(symbol.kind)
            else:
                start = max(1, line - HIT_WINDOW)
                rng, kind = (
                    _Range(path, start, min(total, line + HIT_WINDOW)),
                    "snippet",
                )
            if any(r.contains(rng) for r, _ in ranges):
                continue
            # Two snippet windows that overlap or touch become one, instead of
            # three items that repeat the same lines (1-4, 1-6, 1-7).
            if ranges and kind == "snippet" and ranges[-1][1] == "snippet":
                last = ranges[-1][0]
                if rng.start <= last.end + 1:
                    ranges[-1] = (_Range(path, last.start, rng.end), "snippet")
                    continue
            if len(ranges) == MAX_ITEMS_PER_FILE:
                break
            ranges.append((rng, kind))
        return ranges

    def _symbol_at(self, path: str, line: int) -> Symbol | None:
        """The symbol around a text match, unless it is too long to be useful."""
        if not path.endswith(".py"):
            return None
        try:
            symbol = self._indexer.symbol_at(path, line)
        except FileNotFoundError:
            return None
        if symbol is None or symbol.end_line - symbol.start_line >= MAX_SYMBOL_LINES:
            return None
        return symbol

    # ---------- reading content ----------

    @staticmethod
    def _symbol_range(symbol: Symbol) -> _Range:
        return _Range(symbol.path, symbol.start_line, symbol.end_line)

    def _whole_file(self, path: str) -> _Range:
        return _Range(path, 1, max(1, self._line_count(path)))

    def _lines(self, path: str) -> list[str]:
        # errors="replace": a stray non-UTF-8 byte must not fail the request.
        text = (self.root / path).read_text(encoding="utf-8", errors="replace")
        return text.splitlines(keepends=True)

    def _line_count(self, path: str) -> int:
        return len(self._lines(path))

    def _item(self, rng: _Range, kind: str, score: float, reason: str) -> ContextItem:
        content = "".join(self._lines(rng.path)[rng.start - 1 : rng.end])
        # Pydantic validates `kind` against ItemKind, so a typo fails here.
        return ContextItem.model_validate(
            {
                "path": rng.path,
                "start_line": rng.start,
                "end_line": rng.end,
                "kind": kind,
                "content": content,
                "score": score,
                "reason": reason,
            }
        )
