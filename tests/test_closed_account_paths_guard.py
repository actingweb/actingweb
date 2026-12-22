"""Guard: every site that loads an actor was reviewed for a closed account.

A closed account (4.2: its deferred deletion began, its creator is parked)
refuses every caller and is never found by a lookup
(thoughts/plans/2026-12-21-deferred-deletion-and-version-cutoff.md, Phase
2). The refusal is tested on the row a path already loaded, so a path that
loads an actor and forgets the check lets a closed account answer.

Every ``Actor(...)`` (also ``actor.Actor``, ``actor_module.Actor``,
``CoreActor``), ``.get_from_creator(`` and ``_load_actor(`` call under
``actingweb/`` must carry, on one of its lines:

- ``# closed: checked`` - the site refuses a closed account (an
  ``is_parked`` test, a creator compare a parked value cannot pass, a
  lookup that never returns one, or an ``Auth`` that refuses it); or
- ``# closed: internal`` - the site loads a closed account on purpose (the
  finisher, the hooks, the operator, a load by id that is documented to
  work, a system actor).

``actingweb/db/`` is excluded: it is the store, below every refusal. The
marker proves a site was reviewed; the per-path tests prove it refuses.
"""

from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "actingweb"
MARKERS = ("# closed: checked", "# closed: internal")
CONSTRUCTORS = {"Actor", "CoreActor"}
METHODS = {"get_from_creator", "_load_actor"}


def _is_site(node: ast.Call) -> bool:
    func = node.func
    if isinstance(func, ast.Name):
        return func.id in CONSTRUCTORS or func.id in METHODS
    if isinstance(func, ast.Attribute):
        return func.attr in CONSTRUCTORS or func.attr in METHODS
    return False


def _unmarked() -> list[str]:
    found: list[str] = []
    for path in sorted(ROOT.rglob("*.py")):
        if "db" in path.relative_to(ROOT).parts[:1]:
            continue
        source = path.read_text(encoding="utf-8")
        lines = source.splitlines()
        tree = ast.parse(source)
        parents = {
            child: parent
            for parent in ast.walk(tree)
            for child in ast.iter_child_nodes(parent)
        }
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call) or not _is_site(node):
                continue
            # The marker may sit on any line of the outermost expression
            # around the call: the formatter moves a trailing comment to the
            # line of the closing parenthesis.
            top: ast.AST = node
            while isinstance(parents.get(top), ast.expr | ast.keyword):
                top = parents[top]
            first = node.lineno
            last = getattr(top, "end_lineno", None) or node.end_lineno or first
            span = lines[getattr(top, "lineno", first) - 1 : last]
            if not any(m in line for line in span for m in MARKERS):
                found.append(f"{path.relative_to(ROOT.parent)}:{first}")
    return found


def test_every_actor_load_is_marked() -> None:
    unmarked = _unmarked()
    assert not unmarked, (
        "Actor loads without '# closed: checked' or '# closed: internal' "
        "(see this module's docstring):\n" + "\n".join(unmarked)
    )


def test_the_guard_sees_a_site() -> None:
    """The scan finds the sites it is about (it is not vacuous)."""
    tree = ast.parse("x = Actor(a, config=c)\ny = actor_module.Actor(config=c)\n")
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and _is_site(n)]
    assert len(calls) == 2
