"""Import graph between the Python files of a project.

Reads the ``import`` statements of every file the ``PythonIndexer`` finds and
builds a directed graph: an edge ``a.py -> b.py`` means "a.py imports b.py".
The future ContextRetriever ranks files by their distance from the target in
this graph (target > its imports > text matches), and the MCP server can
answer "who imports this file?" with ``importers_of``.

Scope (MVP): only imports between files of the project. Standard library and
third-party imports have no file in the project, so they are dropped. There
is no call graph. The graph is a snapshot: callers build a new one when they
need fresh data, which is cheap for a student-sized repository.
"""

from dataclasses import dataclass
from pathlib import PurePosixPath

import networkx as nx
from tree_sitter import Node

# _PARSER is private to the package, not to indexer.py: sharing it avoids
# building a second Parser for the same grammar.
from context_engine.indexer import _PARSER, PythonIndexer


@dataclass(frozen=True, slots=True)
class Import:
    """One imported module, as written in the source.

    ``level`` counts the leading dots of a relative import: 0 for
    ``import a.b``, 1 for ``from . import x``, 2 for ``from ..pkg import y``.
    ``module`` is the dotted name after the dots and may be empty
    (``from . import x``). ``names`` lists what a ``from`` import takes from
    the module; it is empty for ``import a.b`` and for ``from a import *``.
    ``import a, b`` yields two ``Import`` objects, one per module.
    """

    module: str
    level: int
    names: tuple[str, ...]
    line: int


def extract_imports(source: bytes) -> list[Import]:
    """Return every import in ``source``, in file order.

    Imports nested in functions or ``if TYPE_CHECKING:`` blocks count too:
    they still make the file depend on the imported one.
    ``from __future__ import ...`` is a compiler switch, not a dependency, and
    Tree-sitter gives it its own node type, so it is skipped.
    """
    imports: list[Import] = []
    # An explicit stack instead of recursion: we visit every node of the tree
    # and a deep file must not hit Python's recursion limit.
    stack = [_PARSER.parse(source).root_node]
    while stack:
        node = stack.pop()
        if node.type == "import_statement":
            imports.extend(_plain_imports(node))
        elif node.type == "import_from_statement":
            imports.append(_from_import(node))
        else:
            # reversed() so that pop() visits children in source order.
            stack.extend(reversed(node.named_children))
    return imports


def _plain_imports(node: Node) -> list[Import]:
    """``import a.b, c as d`` -> one Import per module, aliases dropped."""
    line = node.start_point.row + 1
    return [
        Import(module=_dotted(name), level=0, names=(), line=line)
        for name in node.children_by_field_name("name")
    ]


def _from_import(node: Node) -> Import:
    """``from ..pkg import y as z, w`` -> Import("pkg", 2, ("y", "w"))."""
    module_node = node.child_by_field_name("module_name")
    module, level = "", 0
    if module_node is not None and module_node.type == "relative_import":
        # A relative_import holds an import_prefix (the dots) and, unless it
        # is just dots, a dotted_name.
        for child in module_node.named_children:
            if child.type == "import_prefix":
                level = child.text.count(b".") if child.text else 0
            elif child.type == "dotted_name":
                module = _dotted(child)
    elif module_node is not None:
        module = _dotted(module_node)

    # "from a import *" has a wildcard_import child and no "name" fields,
    # so names stays empty, the same as for a plain "import a".
    names = tuple(_dotted(n) for n in node.children_by_field_name("name"))
    return Import(module, level, names, line=node.start_point.row + 1)


def _dotted(node: Node) -> str:
    """Return the dotted name in a ``dotted_name`` or ``aliased_import``."""
    if node.type == "aliased_import":
        inner = node.child_by_field_name("name")
        if inner is not None:
            node = inner
    return node.text.decode("utf-8", errors="replace") if node.text else ""


class ImportGraph:
    """Directed graph of imports between the Python files of one project.

    Nodes are paths relative to the indexer's root, with forward slashes,
    like ``Target.path``.
    """

    def __init__(self, graph: "nx.DiGraph[str]") -> None:
        # The annotation is a string because networkx classes cannot be
        # subscripted at runtime; only mypy (via types-networkx) reads it.
        self._graph = graph

    # A classmethod used as a named constructor: it does the I/O and parsing,
    # while __init__ only stores a ready graph, which keeps tests and future
    # callers (e.g. a cached graph) free to build one in other ways.
    @classmethod
    def build(cls, indexer: PythonIndexer) -> "ImportGraph":
        """Parse every Python file under the indexer's root and link imports."""
        files = list(indexer.python_files())
        resolver = _Resolver(files)
        graph: nx.DiGraph[str] = nx.DiGraph()
        # Every file is a node, so a file with no imports still exists in the
        # graph and importers_of can be asked about it.
        graph.add_nodes_from(files)
        for path in files:
            source = (indexer.root / path).read_bytes()
            for imp in extract_imports(source):
                for target in resolver.resolve(imp, path):
                    # A package's __init__.py can import its own names via
                    # "from . import x"; a self-loop adds nothing useful.
                    if target != path:
                        graph.add_edge(path, target)
        return cls(graph)

    def imports_of(self, path: str) -> list[str]:
        """Return the project files that ``path`` imports, sorted."""
        if path not in self._graph:
            return []
        return sorted(self._graph.successors(path))

    def importers_of(self, path: str) -> list[str]:
        """Return the project files that import ``path``, sorted."""
        if path not in self._graph:
            return []
        return sorted(self._graph.predecessors(path))


class _Resolver:
    """Maps an ``Import`` to the project files it refers to."""

    def __init__(self, files: list[str]) -> None:
        self._files = set(files)
        # Absolute imports name modules, not paths, and we do not know the
        # project's source roots (a src layout adds "src/", a monorepo adds
        # "packages/x/src/"). So every file is registered under each suffix
        # of its path: "src/app/models.py" is reachable as "src.app.models",
        # "app.models" and "models". The last one can also match an unrelated
        # "import models"; for the MVP that rare false edge is acceptable.
        self._modules: dict[str, list[str]] = {}
        for path in sorted(files):
            parts = list(PurePosixPath(path).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()  # a package is named by its directory
            for start in range(len(parts)):
                name = ".".join(parts[start:])
                self._modules.setdefault(name, []).append(path)

    def resolve(self, imp: Import, importer: str) -> list[str]:
        """Return the files ``imp`` refers to (empty for external modules)."""
        if imp.level == 0:
            lookup = self._absolute
        else:
            base = self._relative_base(importer, imp.level)
            if base is None:
                return []

            # A nested function that remembers `base`; it has the same shape
            # as self._absolute, so the code below works for both kinds.
            def lookup(module: str) -> list[str]:
                return self._relative(base, module)

        found: list[str] = []
        # "from pkg import name" is ambiguous: name can be a submodule
        # (pkg/name.py) or something defined in pkg. Try the submodule first
        # and fall back to pkg itself.
        needs_module = not imp.names
        for name in imp.names:
            submodule = lookup(f"{imp.module}.{name}" if imp.module else name)
            found.extend(submodule)
            needs_module = needs_module or not submodule
        if needs_module:
            found.extend(lookup(imp.module))
        # dict.fromkeys removes duplicates and, unlike set(), keeps the order.
        return list(dict.fromkeys(found))

    def _absolute(self, module: str) -> list[str]:
        return self._modules.get(module, [])

    @staticmethod
    def _relative_base(importer: str, level: int) -> tuple[str, ...] | None:
        """Directory a relative import starts from, or None if above root.

        One dot is the importer's own directory; each extra dot goes up one.
        """
        directory = PurePosixPath(importer).parent.parts
        up = level - 1
        if up > len(directory):
            return None
        return directory[: len(directory) - up]

    def _relative(self, base: tuple[str, ...], module: str) -> list[str]:
        parts = [*base, *module.split(".")] if module else list(base)
        stem = "/".join(parts)
        # A module is either a file (stem.py) or a package (stem/__init__.py).
        # An empty stem ("from . import x" at the root) can only be a package.
        candidates = [f"{stem}.py", f"{stem}/__init__.py"] if stem else ["__init__.py"]
        return [c for c in candidates if c in self._files]
