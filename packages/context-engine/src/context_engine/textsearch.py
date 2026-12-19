"""Lexical search over the project's files, used as a source of candidates.

When a request has a ``query`` (free text such as a task description), the
retriever needs files that mention its words. This module turns the query
into search terms and finds the lines that contain them, with ripgrep when it
is installed and with a slower pure-Python scan otherwise.

It is internal on purpose (D6 in ``docs/decisions.md``): OpenCode already
gives the model a ``grep`` tool, so exposing ripgrep over MCP would only
duplicate it. Here it only feeds ``RepoRetriever``, which ranks the hits below
the target and its imports.
"""

import os
import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

# Words that appear in almost every task description and would match half of
# any repository. The list is short on purpose: identifiers are what we want.
_STOPWORDS = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "that",
        "this",
        "from",
        "into",
        "when",
        "what",
        "why",
        "how",
        "does",
        "not",
        "are",
        "was",
        "can",
        "should",
        "would",
        "could",
        "will",
        "add",
        "fix",
        "make",
        "use",
        "using",
        "code",
        "file",
        "files",
        "test",
        "tests",
        "function",
        "method",
        "class",
        "please",
        "where",
        "which",
        "there",
        "their",
        "have",
        "has",
    }
)

# An identifier-like word of at least three characters: "run" and "parse_args"
# qualify, "a" and "if" do not.
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}")

MAX_TERMS = 8
"""More terms make the search slower and the ranking noisier."""

MAX_HITS_PER_FILE = 20
"""Enough to rank a file; a file with 500 hits is not 25 times more relevant."""

RIPGREP = shutil.which("rg")
"""Path of the ripgrep executable, or None when it is not installed."""

# Same pruning as PythonIndexer.python_files, for the pure-Python fallback.
_SKIPPED_DIRS = frozenset({"__pycache__", "node_modules", "build", "dist"})


def query_terms(query: str) -> list[str]:
    """Return the distinct search terms in ``query``, lowercased, in order.

    ``"Why does parse_args crash on empty input?"`` gives
    ``["parse_args", "crash", "empty", "input"]``.
    """
    terms: list[str] = []
    for word in _WORD.findall(query):
        lowered = word.lower()
        if lowered not in _STOPWORDS and lowered not in terms:
            terms.append(lowered)
    return terms[:MAX_TERMS]


# field(default_factory=...) gives every instance its own empty dict; a plain
# `= {}` default would be one dict shared by all instances.
@dataclass(slots=True)
class FileHits:
    """The lines of one file that matched, and which terms they contained."""

    path: str
    lines: list[int] = field(default_factory=list)
    terms: set[str] = field(default_factory=set)


type SearchHits = dict[str, FileHits]
"""Hits keyed by path relative to the search root."""


def search(root: Path, terms: list[str], *, rg: str | None = RIPGREP) -> SearchHits:
    """Find the lines under ``root`` that contain any of ``terms``.

    Matching is case-insensitive and on whole words, so ``run`` does not match
    ``runner``. Unlike ripgrep's ``--word-regexp``, ``_`` separates words, so
    ``budget`` matches ``select_within_budget``: queries are written in plain
    words, code in snake_case. Paths in the result are relative to ``root`` with forward
    slashes. ``rg`` is the ripgrep executable, found on PATH at import time
    by default; with None the slower pure-Python fallback runs instead.
    """
    if not terms:
        return {}
    patterns = {t: re.compile(_word_regex(t), re.IGNORECASE) for t in terms}
    lines = (
        _ripgrep(rg, root, terms)
        if rg is not None
        else _python_scan(root, list(patterns.values()))
    )

    hits: SearchHits = {}
    for path, line_no, text in lines:
        entry = hits.setdefault(path, FileHits(path))
        if len(entry.lines) >= MAX_HITS_PER_FILE:
            continue
        entry.lines.append(line_no)
        entry.terms.update(t for t, p in patterns.items() if p.search(text))
    return hits


def _word_regex(term: str) -> str:
    """A regex for ``term`` between non-alphanumeric characters (or line ends).

    Written without lookarounds, which ripgrep's default regex engine lacks,
    so the same pattern works in ripgrep and in Python's ``re``.
    """
    return rf"(?:^|[^A-Za-z0-9]){re.escape(term)}(?:$|[^A-Za-z0-9])"


def _ripgrep(
    executable: str, root: Path, terms: list[str]
) -> Iterator[tuple[str, int, str]]:
    """Yield ``(path, line, text)`` for every matching line, using ripgrep."""
    command = [
        executable,
        "--ignore-case",
        "--line-number",
        "--with-filename",
        "--no-heading",
        "--null",  # a NUL byte after the path, so a ":" in a path is safe
        "--color=never",
        "--max-count",
        str(MAX_HITS_PER_FILE),
        # One "-e" per term: ripgrep matches a line that has any of them.
        *(arg for term in terms for arg in ("-e", _word_regex(term))),
        ".",
    ]
    # cwd=root and the "." above make ripgrep print paths relative to root.
    # check=False: ripgrep exits with 1 when nothing matched, which is not an
    # error for us; 2 means a real error, which we report.
    result = subprocess.run(
        command, cwd=root, capture_output=True, text=True, check=False
    )
    if result.returncode not in (0, 1):
        msg = f"ripgrep failed: {result.stderr.strip()}"
        raise RuntimeError(msg)

    for raw in result.stdout.splitlines():
        path, _, rest = raw.partition("\0")
        line_no, _, text = rest.partition(":")
        if line_no.isdigit():
            yield path.removeprefix("./"), int(line_no), text


def _python_scan(
    root: Path, patterns: list[re.Pattern[str]]
) -> Iterator[tuple[str, int, str]]:
    """Slow fallback for machines without ripgrep; same output as ``_ripgrep``.

    Unlike ripgrep it does not read ``.gitignore``; it only skips hidden and
    build directories, like ``PythonIndexer``.
    """
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(
            d for d in dirnames if not d.startswith(".") and d not in _SKIPPED_DIRS
        )
        for filename in sorted(filenames):
            if filename.startswith("."):
                continue
            file = Path(dirpath) / filename
            try:
                text = file.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue  # binary or unreadable: ripgrep skips these too
            relative = file.relative_to(root).as_posix()
            for line_no, line in enumerate(text.splitlines(), start=1):
                if any(p.search(line) for p in patterns):
                    yield relative, line_no, line


def project_files(root: Path, *, rg: str | None = RIPGREP) -> list[str]:
    """Every file a search would look at, relative to ``root`` and sorted.

    With ripgrep this honours ``.gitignore``; the fallback walks the tree
    with the same pruning as ``_python_scan``.
    """
    if rg is not None:
        result = subprocess.run(
            [rg, "--files", "."], cwd=root, capture_output=True, text=True, check=False
        )
        if result.returncode == 0:
            return sorted(
                line.removeprefix("./") for line in result.stdout.splitlines()
            )
    files: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            d for d in dirnames if not d.startswith(".") and d not in _SKIPPED_DIRS
        ]
        files.extend(
            (Path(dirpath) / f).relative_to(root).as_posix()
            for f in filenames
            if not f.startswith(".")
        )
    return sorted(files)
