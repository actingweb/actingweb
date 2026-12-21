"""``actingweb-versions``: report and purge version history (4.1).

Version history lives in each actor's hidden partition ``{actor_id}$ver``
(see :mod:`actingweb.versions`). This command works with versioning on or
off and never needs the application's builder:

- ``report [--actor ID]``: per actor, its items, versions, content bytes and
  orphan body rows (rows a take that faulted left), and whether it has a
  cut-off floor row (4.2, printed apart: it is no version). Without ``--actor`` every
  actor with a version partition is listed (one scan of the properties
  table).
- ``purge (--actor ID | --ids-file F) [--live] [--apply]``: remove every
  version of the named actors. Each id is printed as live or gone; a live
  actor is purged only with ``--live`` (erasure on request). Without
  ``--apply`` nothing is written.

Exit status 0 when done (or a dry run found nothing to do), 1 when a dry run
found something or an id was skipped, 2 when the store could not be read or
a write was refused.
"""

from __future__ import annotations

import argparse
import logging
import os
import sys
from typing import Any

from actingweb.maintenance._common import backend, preflight

PROG = "actingweb-versions"
logger = logging.getLogger(PROG)

VER_SUFFIX = "$ver"


def make_config() -> Any:
    from actingweb.config import Config

    return Config(database=backend(), unique_creator=False)


def version_actor_ids(database: str) -> list[str]:
    """Every actor id with a version partition: one scan."""
    if database == "postgresql":
        from actingweb.db.postgresql.connection import get_connection

        with get_connection() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT DISTINCT id FROM properties WHERE right(id, 4) = %s",
                (VER_SUFFIX,),
            )
            ids = [str(row[0]) for row in cur.fetchall()]
    else:
        from actingweb.db.dynamodb.property import Property

        ids = sorted(
            {
                str(item.id)
                for item in Property.scan(page_size=100, attributes_to_get=["id"])
                if str(item.id).endswith(VER_SUFFIX)
            }
        )
    return sorted(i[: -len(VER_SUFFIX)] for i in ids)


def _live(config: Any, actor_id: str) -> bool:
    from actingweb.db import get_actor

    return get_actor(config).get(actor_id=actor_id) is not None


def cmd_report(args: argparse.Namespace) -> int:
    from actingweb.versions import VersionStore

    config = make_config()
    ids = [_actor_id(args.actor)] if args.actor else version_actor_ids(config.database)
    print("actor\tstate\titems\tversions\tbytes\torphan_bodies\tfloor")
    for actor_id in ids:
        counts = VersionStore(actor_id, config).report()
        state = "live" if _live(config, actor_id) else "gone"
        print(
            f"{actor_id}\t{state}\t{counts['items']}\t{counts['versions']}\t"
            f"{counts['bytes']}\t{counts['orphan_bodies']}\t{counts['floor']}"
        )
    if not ids:
        print("No actor has versions.")
    return 0


def _actor_id(raw: str) -> str:
    """An actor id as given, or as ``actingweb-verify-orphans`` reports its
    version partition (``{actor_id}$ver``)."""
    return raw[: -len(VER_SUFFIX)] if raw.endswith(VER_SUFFIX) else raw


def _ids(args: argparse.Namespace) -> list[str]:
    if args.actor:
        return [_actor_id(args.actor.strip())]
    ids: list[str] = []
    with open(args.ids_file, encoding="utf-8") as f:
        for line in f:
            stripped = line.strip()
            if stripped and not stripped.startswith("#"):
                ids.append(_actor_id(stripped))
    return ids


def cmd_purge(args: argparse.Namespace) -> int:
    from actingweb.versions import VersionStore

    config = make_config()
    status = 0
    for actor_id in _ids(args):
        live = _live(config, actor_id)
        store = VersionStore(actor_id, config)
        if live and not args.live:
            print(
                f"{actor_id}: live, skipped (pass --live to erase a live actor's history)"
            )
            status = 1
            continue
        state = "live" if live else "gone"
        if not args.apply:
            counts = store.report()
            # A live actor keeps its floor (4.2): only a gone one loses it.
            gone_floor = bool(counts["floor"]) and not live
            floor = ", and the floor row" if gone_floor else ""
            print(
                f"{actor_id}: {state}, would remove {counts['versions']} versions "
                f"of {counts['items']} items ({counts['orphan_bodies']} orphan "
                f"bodies){floor}"
            )
            if (
                counts["versions"]
                or counts["items"]
                or counts["orphan_bodies"]
                or gone_floor
            ):
                status = 1
            continue
        # A live actor keeps its cut-off floor (4.2); a gone one loses it.
        removed = store.purge(keep_floor=live)
        print(f"{actor_id}: {state}, removed {removed} versions")
    return status


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG, description=(__doc__ or "").strip().split("\n\n")[0]
    )
    sub = parser.add_subparsers(dest="command", required=True)
    report = sub.add_parser("report", help="items, versions and bytes per actor")
    report.add_argument("--actor", default=None, help="one actor id")
    purge = sub.add_parser("purge", help="remove every version of actors")
    target = purge.add_mutually_exclusive_group(required=True)
    target.add_argument("--actor", default=None, help="one actor id")
    target.add_argument(
        "--ids-file", default=None, help="a file of actor ids, one per line"
    )
    purge.add_argument("--live", action="store_true", help="also purge live actors")
    purge.add_argument("--apply", action="store_true", help="write (default: dry run)")
    return parser


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=os.getenv("LOG_LEVEL", "WARNING"),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    args = _build_parser().parse_args(argv)
    refused = preflight(PROG, writing=bool(getattr(args, "apply", False)))
    if refused is not None:
        return refused
    handlers = {"report": cmd_report, "purge": cmd_purge}
    try:
        return handlers[args.command](args)
    except Exception as e:  # folds DbError: exit 2
        from actingweb.db.exceptions import DbError

        if not isinstance(e, DbError):
            raise
        print(f"{PROG}: the store could not be read: {e}", file=sys.stderr)
        return 2
    finally:
        if backend() == "postgresql":
            from actingweb.db.postgresql.connection import close_pool

            close_pool()


if __name__ == "__main__":
    sys.exit(main())
