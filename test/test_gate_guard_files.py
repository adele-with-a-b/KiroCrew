"""``test/gate-guard-files.txt`` names every guard file of the known shapes.

``scripts/local-gate.py`` runs the listed files on every non-empty diff, because a guard
that pins a list of names or keys reaches the module it pins by a computed name or a
discovery walk, and the diff-related set never finds it. Three such guards were red on
GitHub after a green local run: ``test_sections_facade.py`` builds its owner names with an
f-string, ``test_facade_mirror_guards.py`` discovers its facades, and
``test_autonudge_handlers_cov80.py`` pins a key set filtered from ``fields(NudgeLoop)``.

The shapes are read from the file name and text, so a new guard of a known shape fails
here until it is listed. A guard of another shape can be listed by hand; it is kept as
long as the file exists.
"""

from __future__ import annotations

import importlib
import re
from pathlib import Path

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[1]
_LIST = _REPO_ROOT / "test" / "gate-guard-files.txt"

# Facade bindings and mirror manifests: the facade mirror and its synthetic family.
_MIRROR = re.compile(r"\b(?:_facade_mirror|facade_mirror_helpers)\b")
# Exact key sets and export lists, by what the test says it pins.
_PINNED = re.compile(r"def test_\w*(?:exactly_\w*(?:keys|fields|names)|every_exported_name)")


def _listed() -> list[str]:
    lines = _LIST.read_text(encoding="utf-8").splitlines()
    return [line.strip() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def shape_of(name: str, text: str) -> str | None:
    """The known guard shape a test file has, or None."""
    if "facade" in name:
        return "facade in the file name"
    if "composition_contract" in name:
        return "composition contract in the file name"
    if _MIRROR.search(text):
        return "uses the facade mirror"
    if _PINNED.search(text):
        return "a test named for an exact key set or export list"
    return None


def _backend_test_files(monkeypatch: pytest.MonkeyPatch) -> tuple[str, ...]:
    """Every collectable backend test file, walked as the gate's selector walks them."""
    monkeypatch.syspath_prepend(str(_REPO_ROOT / "scripts"))
    selector = importlib.import_module("run_scoped_tests")
    return selector._tree_files(
        _REPO_ROOT, selector._BACKEND_TEST_ROOTS, selector._BACKEND_TEST_NAME
    )


def test_every_guard_file_of_a_known_shape_is_listed(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = set(_listed())
    missing = []
    for rel in _backend_test_files(monkeypatch):
        shape = shape_of(
            Path(rel).name, (_REPO_ROOT / rel).read_text(encoding="utf-8", errors="replace")
        )
        if shape and rel not in listed:
            missing.append(f"{rel} ({shape})")
    assert not missing, (
        "add these guard files to test/gate-guard-files.txt, so scripts/local-gate.py runs "
        "them on every diff:\n" + "\n".join(missing)
    )


def test_every_listed_line_names_a_test_file_once(monkeypatch: pytest.MonkeyPatch) -> None:
    listed = _listed()
    assert len(listed) == len(set(listed)), "a path is listed twice"
    files = set(_backend_test_files(monkeypatch))
    assert [
        p for p in listed if p not in files
    ] == [], "listed paths that are not backend test files"


def test_this_check_is_on_its_own_list() -> None:
    """A new guard file arrives in a diff that names no listed file, so the check that
    catches it must itself run on every diff."""
    assert "test/test_gate_guard_files.py" in _listed()


@pytest.mark.parametrize(
    ("name", "text", "shape"),
    [
        ("test_sections_facade.py", "", "facade in the file name"),
        ("test_x_composition_contract.py", "", "composition contract in the file name"),
        ("test_x.py", "from kiro_crew import _facade_mirror\n", "uses the facade mirror"),
        (
            "test_x.py",
            "def test_row_carries_exactly_the_entitled_keys():\n",
            "a test named for an exact key set or export list",
        ),
        (
            "test_x.py",
            "def test_the_type_checker_sees_every_exported_name(self):\n",
            "a test named for an exact key set or export list",
        ),
        ("test_x.py", "def test_mirror_is_fine():\n    assert facade_mirror_helper\n", None),
    ],
)
def test_the_shapes_read_the_name_and_the_text(name: str, text: str, shape: str | None) -> None:
    assert shape_of(name, text) == shape
