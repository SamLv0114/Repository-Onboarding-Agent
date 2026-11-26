"""Best-effort Python call graph built from source without importing it.

Edges cover calls in top-level functions and methods that resolve to a definition
in the supplied files. Dynamic dispatch, inheritance, nested function bodies and
comprehensions are out of scope. Ambiguous bindings are left unresolved.
"""

import ast
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path, PurePosixPath

Function = ast.FunctionDef | ast.AsyncFunctionDef
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)


@dataclass(frozen=True, order=True)
class FunctionDefinition:
    qualified_name: str
    path: str
    start_line: int
    end_line: int


@dataclass(frozen=True, order=True)
class CallEdge:
    caller: str
    callee: str
    path: str
    line: int


@dataclass(frozen=True)
class CallGraph:
    definitions: tuple[FunctionDefinition, ...] = ()
    edges: tuple[CallEdge, ...] = ()

    def as_dict(self) -> dict:
        return {
            "definitions": [asdict(definition) for definition in self.definitions],
            "edges": [asdict(edge) for edge in self.edges],
        }


def _join(*pieces: str) -> str:
    return ".".join(piece for piece in pieces if piece)


def _dotted(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute) and (base := _dotted(node.value)):
        return _join(base, node.attr)
    return None


class _Bindings(ast.NodeVisitor):
    """Known bindings and names shadowed by assignments or uncertain imports."""

    def __init__(self, package: tuple[str, ...]):
        self.package = package
        self.names: dict[str, str | None] = {}
        self.star_import = False

    def bind(self, name: str, target: str | None = None) -> None:
        if self.names.setdefault(name, target) != target:
            self.names[name] = None

    def add_body(self, body: list[ast.stmt], owner: str | None = None) -> None:
        for statement in body:
            if isinstance(statement, (ast.Import, ast.ImportFrom)):
                self._imports(statement, direct=True)
            elif owner is not None and isinstance(
                statement, (*FUNCTIONS, ast.ClassDef)
            ):
                name = statement.name
                self.bind(name, _join(owner, name) if name not in self.names else None)
            else:
                self.visit(statement)

    def _imports(self, node: ast.Import | ast.ImportFrom, *, direct: bool) -> None:
        if isinstance(node, ast.Import):
            for alias in node.names:
                name = alias.asname or alias.name.split(".", 1)[0]
                target = alias.name if alias.asname else name
                self.bind(name, target if direct else None)
            return

        module = node.module or ""
        if node.level:
            if node.level > len(self.package):
                direct = False
            else:
                parent = _join(*self.package[: len(self.package) - node.level + 1])
                module = _join(parent, module)
        for alias in node.names:
            if alias.name == "*":
                self.star_import = True
            else:
                self.bind(
                    alias.asname or alias.name,
                    _join(module, alias.name) if direct else None,
                )

    def visit_Import(self, node: ast.Import) -> None:
        self._imports(node, direct=False)

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        self._imports(node, direct=False)

    def visit_Name(self, node: ast.Name) -> None:
        if isinstance(node.ctx, (ast.Store, ast.Del)):
            self.bind(node.id)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.bind(node.name)

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef

    def visit_Lambda(self, node: ast.Lambda) -> None:
        pass

    def visit_Global(self, node: ast.Global) -> None:
        for name in node.names:
            self.bind(name)

    visit_Nonlocal = visit_Global

    def visit_ExceptHandler(self, node: ast.ExceptHandler) -> None:
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    def visit_MatchAs(self, node: ast.MatchAs) -> None:
        if node.name:
            self.bind(node.name)
        self.generic_visit(node)

    visit_MatchStar = visit_MatchAs

    def visit_MatchMapping(self, node: ast.MatchMapping) -> None:
        if node.rest:
            self.bind(node.rest)
        self.generic_visit(node)

    def visit_comprehension(self, node: ast.comprehension) -> None:
        # Its target is scoped to the comprehension; := in an expression is not.
        self.visit(node.iter)
        for condition in node.ifs:
            self.visit(condition)


@dataclass(frozen=True)
class _Module:
    path: str
    name: str
    package: tuple[str, ...]
    tree: ast.Module
    bindings: _Bindings


def _read_source(root: Path, path: str) -> str:
    source = root / path
    if source.is_symlink() or not source.resolve().is_relative_to(root):
        raise ValueError("Python source must be inside the repository")
    return source.read_text(encoding="utf-8")


def _modules(
    files: Iterable[str], read_source: Callable[[str], str]
) -> dict[str, _Module]:
    paths = sorted({path for path in files if path.endswith(".py")})
    src_layout = "src/__init__.py" not in paths
    modules: dict[str, _Module] = {}
    collisions: set[str] = set()
    for path in paths:
        relative = PurePosixPath(path)
        if relative.is_absolute() or ".." in relative.parts:
            continue
        parts = relative.with_suffix("").parts
        strips_src = src_layout and len(parts) > 1 and parts[0] == "src"
        if strips_src:
            parts = parts[1:]
        is_package = parts[-1] == "__init__"
        name = ".".join(parts[:-1] if is_package else parts)
        package = parts[:-1]
        if strips_src and not package:
            # A top-level src module can also be imported under the src namespace.
            package = ("",)
        try:
            tree = ast.parse(read_source(path).removeprefix("\ufeff"), filename=path)
        except (OSError, SyntaxError, UnicodeError, ValueError):
            continue
        if name in modules:
            collisions.add(name)
        bindings = _Bindings(package)
        bindings.add_body(tree.body, owner=name)
        modules[name] = _Module(path, name, package, tree, bindings)
    return {name: module for name, module in modules.items() if name not in collisions}


def _functions(module: _Module) -> Iterable[tuple[str, Function, str | None]]:
    for node in module.tree.body:
        if not isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            continue
        name = _join(module.name, node.name)
        if module.bindings.star_import or module.bindings.names.get(node.name) != name:
            continue
        if isinstance(node, FUNCTIONS):
            yield name, node, None
            continue
        members = _Bindings(module.package)
        members.add_body(node.body, owner=name)
        for method in node.body:
            if not isinstance(method, FUNCTIONS):
                continue
            qualified_name = _join(name, method.name)
            if members.names.get(method.name) == qualified_name:
                yield qualified_name, method, name


def _local_bindings(
    function: Function, package: tuple[str, ...], owner: str | None
) -> _Bindings:
    bindings = _Bindings(package)
    arguments = function.args
    positional = arguments.posonlyargs + arguments.args
    for arg in positional + arguments.kwonlyargs:
        bindings.bind(arg.arg)
    for arg in (arguments.vararg, arguments.kwarg):
        if arg:
            bindings.bind(arg.arg)
    decorators = {_dotted(decorator) for decorator in function.decorator_list}
    if owner and positional and decorators <= {"classmethod", "builtins.classmethod"}:
        # Ordinary methods and recognized class methods have a class receiver.
        # Other decorators might turn the function into a static method or descriptor.
        bindings.names[positional[0].arg] = owner
    bindings.add_body(function.body)
    return bindings


class _CallSites(ast.NodeVisitor):
    def __init__(self):
        self.sites: list[tuple[str, int]] = []

    def visit_Call(self, node: ast.Call) -> None:
        if name := _dotted(node.func):
            self.sites.append((name, node.lineno))
        self.generic_visit(node)

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        pass

    visit_AsyncFunctionDef = visit_FunctionDef
    visit_ClassDef = visit_FunctionDef
    visit_Lambda = visit_FunctionDef
    visit_ListComp = visit_FunctionDef
    visit_SetComp = visit_FunctionDef
    visit_DictComp = visit_FunctionDef
    visit_GeneratorExp = visit_FunctionDef


def _resolve(
    name: str, modules: dict[str, _Module], definitions: dict[str, FunctionDefinition]
) -> str | None:
    visited: set[tuple[str, str]] = set()
    while True:
        if name in definitions:
            return name
        parts = name.split(".")
        # Check whether the symbol is re-exported by a package or module.
        for size in range(len(parts) - 1, -1, -1):
            module = modules.get(".".join(parts[:size]))
            if module is not None:
                break
        else:
            return None
        symbol = parts[size]
        key = (module.name, symbol)
        target = module.bindings.names.get(symbol)
        if target is None or module.bindings.star_import or key in visited:
            return None
        visited.add(key)
        name = _join(target, *parts[size + 1 :])


def build_call_graph(
    root: Path,
    files: Iterable[str],
    *,
    read_source: Callable[[str], str] | None = None,
) -> CallGraph:
    """Analyze the supplied Python paths, optionally reading immutable Git blobs."""
    modules = _modules(files, read_source or partial(_read_source, root.resolve()))
    definitions: dict[str, FunctionDefinition] = {}
    bodies: list[tuple[str, _Module, Function, str | None]] = []
    for module in modules.values():
        for name, function, owner in _functions(module):
            definitions[name] = FunctionDefinition(
                name,
                module.path,
                min(node.lineno for node in (function, *function.decorator_list)),
                function.end_lineno or function.lineno,
            )
            bodies.append((name, module, function, owner))

    edges: set[CallEdge] = set()
    for caller, module, function, owner in bodies:
        locals_ = _local_bindings(function, module.package, owner)
        if locals_.star_import:
            continue
        sites = _CallSites()
        for statement in function.body:
            sites.visit(statement)
        for name, line in sites.sites:
            head, _, tail = name.partition(".")
            if head in locals_.names:
                target = locals_.names[head]
            else:
                target = module.bindings.names.get(head)
            if target and (
                callee := _resolve(_join(target, tail), modules, definitions)
            ):
                edges.add(CallEdge(caller, callee, module.path, line))
    return CallGraph(tuple(sorted(definitions.values())), tuple(sorted(edges)))
