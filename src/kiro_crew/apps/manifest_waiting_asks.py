"""The manifest ``contributes.waitingAsks`` block: a store of waiting asks an app owns.

An app may name ONE store on disk that holds the questions its chats still wait
on the person for. The gateway reads two views of it read-only and writes nothing;
no app code runs in the gateway for it. This fork only (the fork's decision entry
on labelled questions that wait in an app's store).

What a declaration can and cannot do is decided here, before anything reads it:

- the block is one object with exactly the six keys below;
- ``path`` is the store's file, starting ``~/`` or ``/``, with no ``..`` part and none
  of the characters a ``file:`` URI reads as its own (``?``, ``#``, ``%``); it is
  expanded for the gateway's own user when the store is read, never here;
- ``format`` is ``sqlite`` and ``schema`` a whole number from 1 up (the reader says
  which it reads);
- ``chats`` and ``waiting`` are the two view names, lower-case identifiers, never
  equal: they are written into SQL, so the pattern is the guard;
- ``quietRoute`` is a plain path below the app's own API (the backend serves it as
  ``/api/<quietRoute>``), never a URL, that takes the person's "Not now" from the
  gateway alone; so the app needs a process backend.

A malformed block is kept with its errors: ``AppManifest.validate`` refuses the
install, and the reader reads nothing from a block that carries an error.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

WAITING_ASKS_PATH_MAX = 512
WAITING_ASKS_FORMATS = ("sqlite",)
WAITING_ASKS_VIEW_RE = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
#: A route below the app's own API, the shape a memory provider's route takes.
WAITING_ASKS_ROUTE_RE = re.compile(
    r"^/?[a-z0-9][a-z0-9_-]{0,63}(?:/[a-z0-9][a-z0-9_-]{0,63}){0,3}$"
)
_WAITING_ASKS_PATH_FORBIDDEN = ("\x00", "?", "#", "%")
_WAITING_ASKS_KEYS = ("path", "format", "schema", "chats", "waiting", "quietRoute")
_WAITING_ASKS_WHERE = "contributes.waitingAsks"


@dataclass(frozen=True)
class WaitingAsksDecl:
    path: str
    format: str
    schema: int
    chats: str
    waiting: str
    quiet_route: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "path": self.path,
            "format": self.format,
            "schema": self.schema,
            "chats": self.chats,
            "waiting": self.waiting,
            "quietRoute": "/" + self.quiet_route,
        }


def _waiting_asks_path_error(path: object) -> str:
    if not isinstance(path, str) or not path or len(path) > WAITING_ASKS_PATH_MAX:
        return f"{_WAITING_ASKS_WHERE}.path must be a string of 1 to {WAITING_ASKS_PATH_MAX} characters"
    if not (path.startswith("~/") or path.startswith("/")):
        return f"{_WAITING_ASKS_WHERE}.path must start with ~/ or /"
    if ".." in PurePosixPath(path).parts or any(
        char in path for char in _WAITING_ASKS_PATH_FORBIDDEN
    ):
        return f"{_WAITING_ASKS_WHERE}.path must have no '..' part and none of ? # % or NUL"
    return ""


@dataclass
class WaitingAsksConfig:
    decl: WaitingAsksDecl | None = None
    #: Problems found while reading; any one refuses the install. Not serialized.
    errors: list[str] = field(default_factory=list)
    present: bool = False

    @classmethod
    def from_value(cls, value: object) -> WaitingAsksConfig:
        if value is None:
            return cls()
        if not isinstance(value, dict):
            return cls(present=True, errors=[f"{_WAITING_ASKS_WHERE} must be an object"])
        errors: list[str] = []
        unknown = sorted(set(value) - set(_WAITING_ASKS_KEYS))
        if unknown:
            errors.append(f"{_WAITING_ASKS_WHERE} has unknown keys: {', '.join(unknown)}")
        missing = [key for key in _WAITING_ASKS_KEYS if key not in value]
        if missing:
            errors.append(f"{_WAITING_ASKS_WHERE} needs: {', '.join(missing)}")
            return cls(present=True, errors=errors)
        if path_error := _waiting_asks_path_error(value["path"]):
            errors.append(path_error)
        if value["format"] not in WAITING_ASKS_FORMATS:
            errors.append(
                f"{_WAITING_ASKS_WHERE}.format must be one of {list(WAITING_ASKS_FORMATS)}"
            )
        schema = value["schema"]
        if isinstance(schema, bool) or not isinstance(schema, int) or schema < 1:
            errors.append(f"{_WAITING_ASKS_WHERE}.schema must be a whole number from 1 up")
        views = [value["chats"], value["waiting"]]
        for key, view in zip(("chats", "waiting"), views):
            if not isinstance(view, str) or not WAITING_ASKS_VIEW_RE.fullmatch(view):
                errors.append(
                    f"{_WAITING_ASKS_WHERE}.{key} must match {WAITING_ASKS_VIEW_RE.pattern}"
                )
        if views[0] == views[1]:
            errors.append(f"{_WAITING_ASKS_WHERE}.chats and .waiting must name two views")
        route = value["quietRoute"]
        if not isinstance(route, str) or not WAITING_ASKS_ROUTE_RE.fullmatch(route):
            errors.append(
                f"{_WAITING_ASKS_WHERE}.quietRoute must be a plain path below the app's API"
            )
        elif PurePosixPath(route.lstrip("/")).parts[0] == "api":
            # The route is the part AFTER ``/api/``: the proxy compares that part, so a
            # declared ``/api/quiet`` would leave the backend's ``/api/quiet`` unfenced.
            errors.append(
                f"{_WAITING_ASKS_WHERE}.quietRoute is the part after /api/ (write /quiet for /api/quiet)"
            )
        if errors:
            return cls(present=True, errors=errors)
        return cls(
            present=True,
            decl=WaitingAsksDecl(
                path=value["path"],
                format=value["format"],
                schema=schema,
                chats=views[0],
                waiting=views[1],
                quiet_route=route.lstrip("/"),
            ),
        )

    def validate(self, process_backed: bool) -> list[str]:
        errors = list(self.errors)
        if self.decl is not None and not process_backed:
            errors.append(
                f"{_WAITING_ASKS_WHERE} needs a process backend (backend.entryPoint): "
                "the gateway calls quietRoute over the app's own backend"
            )
        return errors

    def usable(self) -> WaitingAsksDecl | None:
        """The declared store, or ``None``: a block with any error keeps no declaration."""
        return self.decl
