"""``kiro_crew.dashboard_verify`` keeps the patch seams and the surface the one module had.

``kiro_crew.dashboard_verify`` is a mirror facade (:mod:`kiro_crew._facade_mirror`) over
the ``dashboard_verify_*.py`` owners beside it: ``dashboard_verify_browser`` holds which
browser and launcher Python may run, and in what environment. The facade binds those names by
import for its own code (``verify_page`` calls the two lookups and quotes the two candidate
lists in its skip reasons), and the owner reads them as its own globals, so a patch
through the facade reaches both only because the mirror writes it into every module
holding the name.

``test/test_facade_mirror_guards.py`` holds every mirror facade to the shared contract.
These tests pin what is particular to this one: every name the test trees patch through
it reaches every module holding it; the owners are exactly the ``dashboard_verify_*.py``
siblings, in layer order; the moved names stay bound on the facade as the owner's
objects; and the owner logs under the facade's name.
"""

from __future__ import annotations

import ast
import functools
import importlib
import sys
from pathlib import Path
from types import ModuleType

import facade_mirror_scan
import pytest
import source_corpus

from kiro_crew import _facade_mirror, dashboard_verify, github_runner, platform_compat

pytestmark = pytest.mark.xdist_group(name="tree_scan_dashboard_verify_facade")

#: Checks ``test_facade_shared_checks.py`` runs against this module's helpers; each is
#: the same for every facade, so it is written once there and parametrized per module.
SHARED_FACADE_CHECKS = (
    "corpus_gate",
    "known_seams",
    "home_manifest",
    "owners_log_as_facade",
    "logger_scan_can_fail",
)

FACADE = "kiro_crew.dashboard_verify"
#: The spellings ``test_facade_shared_checks.py`` reads the facade by.
_FACADE = FACADE
facade = dashboard_verify
SRC_DIR = Path(dashboard_verify.__file__).resolve().parent

#: The owners, lowest layer first: each imports only owners listed before it.
OWNERS = ("kiro_crew.dashboard_verify_browser",)

#: Names the owner defines that the facade's own code reads, so it binds each by import.
_MOVED = frozenset({"_SYSTEM_BROWSERS", "_SYSTEM_PYTHONS", "find_browser", "find_launcher_python"})

#: Names the test trees are known to patch through the facade, one per kind of seam: the
#: two candidate lists the owner's lookups read and the facade's skip reasons quote, the
#: two lookups ``verify_page`` calls, a function the facade keeps and a stdlib module it
#: reads. The scan must find all of them, so a scanner that stops matching goes red
#: instead of passing over nothing.
_KNOWN_SEAMS = frozenset(
    {
        "_SYSTEM_BROWSERS",
        "_SYSTEM_PYTHONS",
        "find_browser",
        "find_launcher_python",
        "_drive",
        "time",
    }
)


def _index() -> _facade_mirror.MirrorIndex:
    return vars(dashboard_verify)[_facade_mirror.INDEX_ATTRIBUTE]


def _family() -> list[ModuleType]:
    return [dashboard_verify, *(sys.modules[name] for name in _index().owners)]


def _tree(module: ModuleType) -> ast.Module:
    return ast.parse(Path(module.__file__ or "").read_text(encoding="utf-8"))


def _logger_names(tree: ast.Module) -> list[str]:
    """The argument of every ``logging.getLogger(...)`` call, unparsed."""
    return [
        ast.unparse(node.args[0]) if node.args else ""
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and ast.unparse(node.func) == "logging.getLogger"
    ]


def _home_imports() -> dict[str, tuple[str, str]]:
    """Served names an owner imports from a project module outside the family."""
    found: dict[str, tuple[str, str]] = {}
    for owner in OWNERS:
        for node in _tree(sys.modules[owner]).body:
            if isinstance(node, ast.ImportFrom) and node.module and not node.level:
                if not node.module.startswith("kiro_crew") or node.module in OWNERS:
                    continue
                for alias in node.names:
                    found.setdefault(alias.asname or alias.name, (node.module, alias.name))
    return found


def _home_manifest() -> dict[str, tuple[str, str]]:
    """The facade's ``TYPE_CHECKING`` imports from outside the family."""
    out: dict[str, tuple[str, str]] = {}
    for node in _tree(dashboard_verify).body:
        if isinstance(node, ast.If) and ast.unparse(node.test) == "TYPE_CHECKING":
            for stmt in node.body:
                if isinstance(stmt, ast.ImportFrom) and stmt.module not in OWNERS:
                    for alias in stmt.names:
                        out[alias.asname or alias.name] = (stmt.module or "", alias.name)
    return out


def _test_tree_files() -> list[Path]:
    root = source_corpus.repo_root()
    found = []
    for path in source_corpus.repo_files_named(".py"):
        rel = path.relative_to(root).as_posix()
        if rel == "conftest.py" or rel.startswith("test/"):
            found.append(path)
        elif rel.startswith("src/kiro_crew/apps/builtins/") and (
            "/tests/" in rel or path.name.startswith("test_") or path.name == "conftest.py"
        ):
            found.append(path)
    return found


@functools.lru_cache(maxsize=1)
def _corpus_patched_names() -> frozenset[str]:
    """Every name the test trees patch through the facade, read by both readers."""
    spellings = {FACADE: FACADE}
    names: set[str] = set()
    for path in _test_tree_files():
        text = path.read_text(encoding="utf-8", errors="replace")
        if not facade_mirror_scan._mentions(text, spellings):
            continue
        names |= facade_mirror_scan.text_patched_names(text, spellings).get(FACADE, set())
        if facade_mirror_scan.needs_syntax_tree(text, spellings):
            try:
                events = facade_mirror_scan.patch_events(text, spellings)
            except SyntaxError:
                continue
            names |= facade_mirror_scan.names_by_target(events, {FACADE}).get(FACADE, set())
    return frozenset(names)


def test_a_facade_patch_of_every_scanned_name_reaches_every_module_holding_it() -> None:
    """The reach the one module had: a write to ``dashboard_verify.<name>`` was what every
    reader of the name read. Every member of the family that binds a patched name sees
    the patched object, and the undo leaves the family one object per name again."""
    family = _family()
    missed: dict[str, list[str]] = {}
    checked = 0
    for name in sorted(_corpus_patched_names()):
        if not hasattr(dashboard_verify, name):
            continue  # a test that creates the name with raising=False
        holders = [module for module in family if name in vars(module)]
        sentinel = object()
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(dashboard_verify, name, sentinel)
            stale = [m.__name__ for m in holders if vars(m).get(name) is not sentinel]
            if getattr(dashboard_verify, name) is not sentinel:
                stale.append(FACADE)
        checked += 1
        if stale:
            missed[name] = stale
    assert missed == {}
    assert checked >= len(_KNOWN_SEAMS)
    assert _index().divergent() == ()


def test_a_patch_of_a_candidate_list_reaches_the_lookup_and_the_facade_reads_it() -> None:
    """``monkeypatch.setattr(dashboard_verify, "_SYSTEM_BROWSERS", ...)`` changes what the
    owner's ``find_browser`` searches and what the facade's skip reason quotes."""
    owner = sys.modules[OWNERS[0]]
    original = owner._SYSTEM_BROWSERS
    with pytest.MonkeyPatch.context() as patch:
        # Only the Linux lookup reads this list.
        patch.setattr(platform_compat, "IS_LINUX", True)
        patch.setattr(platform_compat, "IS_MACOS", False)
        patch.setattr(dashboard_verify, "_SYSTEM_BROWSERS", ())
        assert vars(owner)["_SYSTEM_BROWSERS"] == ()
        assert vars(dashboard_verify)["_SYSTEM_BROWSERS"] == ()
        assert dashboard_verify.find_browser() is None
    assert vars(owner)["_SYSTEM_BROWSERS"] is original
    assert vars(dashboard_verify)["_SYSTEM_BROWSERS"] is original


def test_a_patch_of_a_lookup_reaches_the_facade_code_that_calls_it() -> None:
    """``verify_page`` reads ``find_browser`` from the facade's own namespace, so a patch
    through the facade must land there as well as in the owner that defines it."""
    owner = sys.modules[OWNERS[0]]
    original = owner.find_browser

    def stand_in() -> str | None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(dashboard_verify, "find_browser", stand_in)
        assert vars(dashboard_verify)["find_browser"] is stand_in
        assert vars(owner)["find_browser"] is stand_in
    assert vars(dashboard_verify)["find_browser"] is original
    assert vars(owner)["find_browser"] is original


def test_the_owners_are_the_dashboard_verify_siblings_in_layer_order() -> None:
    """``_OWNERS`` names every ``dashboard_verify_*.py`` owner beside the facade, and each
    owner imports only owners listed before it and never the facade."""
    owners = list(_index().owners)
    assert owners == list(OWNERS) == list(dashboard_verify._OWNERS)
    on_disk = {f"kiro_crew.{p.stem}": p for p in SRC_DIR.glob("dashboard_verify_*.py")}
    assert sorted(on_disk) == sorted(owners)
    late: dict[str, list[str]] = {}
    for position, owner in enumerate(owners):
        tree = ast.parse(on_disk[owner].read_text(encoding="utf-8"))
        imported = {n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
        later = sorted(m for m in imported if m in owners and owners.index(m) >= position)
        if FACADE in imported:
            later.append(FACADE)
        if later:
            late[owner] = later
    assert late == {}


def test_every_moved_name_is_bound_on_the_facade_as_the_owner_object() -> None:
    """``from kiro_crew.dashboard_verify import find_browser`` keeps working and is the
    owner's object, and the facade's own code reads the names it binds."""
    owner = sys.modules[OWNERS[0]]
    assert _MOVED <= _facade_mirror._defined_names(_tree(owner))
    for name in sorted(_MOVED):
        assert vars(dashboard_verify)[name] is vars(owner)[name], name
        assert name in _index().holders, name


def test_the_facade_serves_github_runner_from_the_owner_and_forwards_no_table() -> None:
    """Only the owner's lookups use ``github_runner`` now, so the facade serves it from
    there, as the project's own module object."""
    index = _index()
    assert dict(index.forwards) == {}
    assert index.forward_reads == "sys_modules_first"
    assert index.exports.get("github_runner") == OWNERS[0]
    assert dashboard_verify.github_runner is github_runner
    assert importlib.import_module(OWNERS[0]).github_runner is github_runner


def test_the_owner_logs_under_the_facade_name() -> None:
    """The moved lookups log as the one module did: an owner's ``__name__`` would be a
    logger no filter, level or capture names (``caplog.at_level(logger=...)``)."""
    names = [n for owner in OWNERS for n in _logger_names(_tree(sys.modules[owner]))]
    assert names == [repr(FACADE)]
    assert all(vars(m)["logger"] is dashboard_verify.logger for m in _family())
