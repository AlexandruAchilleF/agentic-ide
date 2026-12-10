"""Tests for import extraction and the import graph between project files."""

from pathlib import Path

import pytest

from context_engine.imports import Import, ImportGraph, extract_imports
from context_engine.indexer import PythonIndexer


def test_extracts_plain_from_and_relative_imports() -> None:
    source = b"""\
import a.b, c as d
from . import x
from ..pkg.m import y as z, w
from e import *
from .m import (q,)
"""

    assert extract_imports(source) == [
        Import(module="a.b", level=0, names=(), line=1),
        Import(module="c", level=0, names=(), line=1),
        Import(module="", level=1, names=("x",), line=2),
        Import(module="pkg.m", level=2, names=("y", "w"), line=3),
        Import(module="e", level=0, names=(), line=4),
        Import(module="m", level=1, names=("q",), line=5),
    ]


def test_finds_nested_imports_and_skips_future_imports() -> None:
    source = b"""\
from __future__ import annotations

if TYPE_CHECKING:
    import typed

def lazy():
    import heavy
"""

    modules = [imp.module for imp in extract_imports(source)]

    assert modules == ["typed", "heavy"]


def write(root: Path, files: dict[str, str]) -> PythonIndexer:
    """Create ``files`` under ``root`` and return an indexer for it."""
    for relative, content in files.items():
        file = root / relative
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content)
    return PythonIndexer(root)


@pytest.fixture
def graph(tmp_path: Path) -> ImportGraph:
    # A small src-layout project: absolute imports name the package
    # ("app.models"), not the path ("src/app/models.py").
    indexer = write(
        tmp_path,
        {
            "src/app/__init__.py": "from app.models import User\n",
            "src/app/models.py": "import json\n",
            "src/app/service.py": "from . import models\nfrom .util import slug\n",
            "src/app/util.py": "",
            "src/app/api/__init__.py": "",
            "src/app/api/routes.py": "from ..service import run\nimport app\n",
            "tests/test_service.py": "from app import service\n",
        },
    )
    return ImportGraph.build(indexer)


def test_resolves_absolute_imports_in_a_src_layout(graph: ImportGraph) -> None:
    assert graph.imports_of("src/app/__init__.py") == ["src/app/models.py"]


def test_ignores_imports_outside_the_project(graph: ImportGraph) -> None:
    assert graph.imports_of("src/app/models.py") == []


def test_resolves_relative_imports_of_modules_and_names(graph: ImportGraph) -> None:
    # "from . import models" names a module; "from .util import slug" names
    # a function, so the edge goes to the module that defines it.
    assert graph.imports_of("src/app/service.py") == [
        "src/app/models.py",
        "src/app/util.py",
    ]


def test_resolves_parent_relative_imports_and_packages(graph: ImportGraph) -> None:
    assert graph.imports_of("src/app/api/routes.py") == [
        "src/app/__init__.py",
        "src/app/service.py",
    ]


def test_from_package_import_submodule_points_at_the_submodule(
    graph: ImportGraph,
) -> None:
    assert graph.imports_of("tests/test_service.py") == ["src/app/service.py"]


def test_importers_of_follows_edges_backwards(graph: ImportGraph) -> None:
    assert graph.importers_of("src/app/service.py") == [
        "src/app/api/routes.py",
        "tests/test_service.py",
    ]


def test_unknown_paths_have_no_neighbours(graph: ImportGraph) -> None:
    assert graph.imports_of("missing.py") == []
    assert graph.importers_of("missing.py") == []


def test_relative_import_above_the_root_is_ignored(tmp_path: Path) -> None:
    indexer = write(tmp_path, {"top.py": "from .... import nothing\n"})

    assert ImportGraph.build(indexer).imports_of("top.py") == []
