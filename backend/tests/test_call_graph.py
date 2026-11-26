from pathlib import Path
from textwrap import dedent

from app.onboarding.call_graph import CallEdge, FunctionDefinition, build_call_graph


def write_sources(root: Path, sources: dict[str, str]) -> None:
    for path, source in sources.items():
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dedent(source).lstrip(), encoding="utf-8")


def test_src_layout_resolves_imports_and_reexports_without_execution(tmp_path):
    sources = {
        "src/pkg/__init__.py": "from .helpers import prepare as exported\n",
        "src/pkg/helpers.py": """
            raise RuntimeError('Loading this source would execute repository code')
            def prepare():
                return 1
        """,
        "src/pkg/nested/worker.py": """
            import pkg.helpers
            from .. import helpers as helpers
            from ..helpers import prepare as run
            from pkg import exported

            def work():
                pkg.helpers.prepare()
                helpers.prepare()
                run()
                exported()
        """,
    }
    write_sources(tmp_path, sources)

    graph = build_call_graph(tmp_path, sources)

    path = "src/pkg/nested/worker.py"
    assert graph.definitions == (
        FunctionDefinition("pkg.helpers.prepare", "src/pkg/helpers.py", 2, 3),
        FunctionDefinition("pkg.nested.worker.work", path, 6, 10),
    )
    assert graph.edges == tuple(
        CallEdge("pkg.nested.worker.work", "pkg.helpers.prepare", path, line)
        for line in range(7, 11)
    )
    assert graph.as_dict() == build_call_graph(tmp_path, reversed(sources)).as_dict()


def test_same_module_and_method_calls_respect_local_shadowing(tmp_path):
    sources = {
        "tasks.py": """
            def prepare():
                return 1

            class Worker:
                async def check(self):
                    return prepare()

                async def run(self):
                    return await self.check()

                @classmethod
                def build(cls):
                    return cls.setup()

                @classmethod
                def setup(cls):
                    return prepare()

            def start():
                return Worker.build()

            def with_callback(prepare):
                return prepare()

            def with_reassigned_name():
                prepare = lambda: None
                return prepare()

            def with_nested_function():
                def inner():
                    return prepare()
                return inner()
        """,
    }
    write_sources(tmp_path, sources)

    graph = build_call_graph(tmp_path, sources)

    assert {(edge.caller, edge.callee) for edge in graph.edges} == {
        ("tasks.Worker.build", "tasks.Worker.setup"),
        ("tasks.Worker.check", "tasks.prepare"),
        ("tasks.Worker.run", "tasks.Worker.check"),
        ("tasks.Worker.setup", "tasks.prepare"),
        ("tasks.start", "tasks.Worker.build"),
    }
    assert (
        FunctionDefinition("tasks.Worker.build", "tasks.py", 11, 13)
        in graph.definitions
    )


def test_source_reader_can_supply_another_snapshot_and_skip_unreadable_files(tmp_path):
    sources = {
        "src.py": "from helper import prepare\ndef run():\n    return prepare()\n",
        "helper.py": "def prepare():\n    return None\n",
        "broken.py": "def invalid(\n",
    }
    write_sources(tmp_path, {"src.py": "raise RuntimeError('working tree differs')\n"})

    def read_source(path: str) -> str:
        if path not in sources:
            raise FileNotFoundError(path)
        return sources[path]

    graph = build_call_graph(
        tmp_path, [*sources, "missing.py"], read_source=read_source
    )

    assert graph.edges == (CallEdge("src.run", "helper.prepare", "src.py", 3),)
    assert {definition.path for definition in graph.definitions} == {
        "src.py",
        "helper.py",
    }


def test_relative_import_in_flat_src_namespace(tmp_path):
    sources = {
        "src/auth.py": "def require_user():\n    return 1\n",
        "src/routes.py": (
            "from .auth import require_user\n\n"
            "def profile():\n    return require_user()\n"
        ),
    }
    write_sources(tmp_path, sources)

    assert build_call_graph(tmp_path, sources).edges == (
        CallEdge("routes.profile", "auth.require_user", "src/routes.py", 4),
    )
