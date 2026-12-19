"""Aether's skills: what the built-in agent can do on this PC.

A skill is a plain function with type hints and a docstring. Nothing maps phrases to
skills: the models read each skill's name, description and parameters and decide what to
call, with what arguments, and in what order. To add a capability, drop a module in this
folder with functions decorated by @skill; it is picked up on the next start.

risk:
  "read"    looks only (search, read a file, check the battery)
  "change"  changes something easy to change back (volume, brightness, open an app)
  "act"     acts in other apps (click, type); the user can stop it with Esc, and the skill asks
            confirm() before anything that sends, deletes, buys or installs
quick: a single, self-contained action that the small router model (Needle) may run on its
own when it is confident. Everything else goes through the reasoning model (LFM).
"""
from __future__ import annotations

import importlib
import pkgutil
from dataclasses import dataclass
from typing import Any, Callable


@dataclass
class Skill:
    fn: Callable[..., Any]
    name: str
    risk: str
    quick: bool
    schema: dict
    call: Callable[[dict], Any]


_REGISTRY: dict[str, Skill] = {}

# Set by whoever runs the skills (the brain, the MCP bridge): asks the user a yes/no question
# and returns their answer. With no one to ask, the answer is no.
ask_user: Callable[[str], bool] | None = None


def confirm(question: str) -> bool:
    return bool(ask_user and ask_user(question))


def skill(risk: str = "read", quick: bool = False):
    def wrap(fn):
        fn._aether_skill = (risk, quick)
        return fn
    return wrap


def load() -> dict[str, Skill]:
    """Imports every module in this package and registers its @skill functions."""
    if _REGISTRY:
        return _REGISTRY
    from cactus.agent.tools import tool_spec  # pydantic schemas from type hints + docstrings
    for mod in pkgutil.iter_modules(__path__):
        module = importlib.import_module(f"{__name__}.{mod.name}")
        for value in vars(module).values():
            meta = getattr(value, "_aether_skill", None)
            if meta and callable(value):
                # `call` validates the arguments against the signature, then runs the function.
                schema, call = tool_spec(value)
                _REGISTRY[schema["name"]] = Skill(value, schema["name"], meta[0], meta[1], schema, call)
    return _REGISTRY
