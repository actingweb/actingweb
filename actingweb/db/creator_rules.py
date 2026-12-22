"""The creator-uniqueness rules, in one place.

``with_unique_creator()`` makes the database hold one actor per creator. The
same rules apply in the PostgreSQL index predicate, the DynamoDB write path and
the ``actingweb-unique-creators`` command; each of them imports them from here.

- **Exempt** values (``trustee``, ``creator``, the empty string, compared
  case-insensitively) are shared by many actors and never enforced.
- Non-exempt values compare on the stored value. Values containing ``@`` are
  lowercased before they are stored; provider ids keep their case.
- **Reserved** values begin with ``#`` (the DynamoDB ``creators`` table keeps
  its metadata under ``#meta#…``) or contain ``#dup-`` (the suffix
  ``resolve`` gives a renamed duplicate), checked on the value as stored.
  ``Actor.create``, the factory and ``PUT /<id>/trust/trustee`` refuse them.
- **System** creators (``system``, ``oauth2-system``) belong to the fixed-id
  system actors; the factory and ``PUT /<id>/trust/trustee`` refuse them, so
  nobody can take them before the system actor is bootstrapped.
- **Parked** values (``#closed-`` and 32 lowercase hex digits, 4.2) are the
  creator of an account whose deferred deletion began: reserved by their
  ``#``, never recorded, and refused by every path that authenticates.
"""

import hashlib
import re
import secrets

from ..migration_guide import guide_section

EXEMPT_CREATORS = frozenset({"trustee", "creator", ""})
DUP_MARKER = "#dup-"
PARKED_PREFIX = "#closed-"
_PARKED_RE = re.compile(r"#closed-[0-9a-f]{32}")
RESERVED_PREFIX = "#"
BACKFILL_KEY = "#meta#backfill"
SYSTEM_CREATORS = frozenset({"system", "oauth2-system"})
UNIQUE_INDEX_NAME = "ux_actors_creator"
# The PostgreSQL partial index predicate; the literal list is EXEMPT_CREATORS.
UNIQUE_INDEX_PREDICATE = "lower(creator) NOT IN ('trustee', 'creator', '')"


def missing_enforcement_message(what: str) -> str:
    """The ERROR an enforced actor write logs when enforcement is absent.

    ``what`` names the missing piece (the DynamoDB table or the PostgreSQL
    index) as a sentence fragment.
    """
    return (
        f"Creator uniqueness is on but {what}, so the actor write was "
        "refused. Run `actingweb-unique-creators enable --apply`, or call "
        "`ActingWebApp.check_ready()` before creating actors; see "
        f"{guide_section('Creator uniqueness')}."
    )


def normalise_creator(creator: str | None) -> str:
    """The value as stored: ``@`` values lowercased, others unchanged."""
    value = creator or ""
    return value.lower() if "@" in value else value


def is_exempt(creator: str | None) -> bool:
    """Whether many actors may share this creator."""
    return (creator or "").lower() in EXEMPT_CREATORS


def is_system_actor(actor_id: str | None, creator: str | None) -> bool:
    """Whether this is one of the library's system actors at its fixed id
    with its own creator (``_actingweb_system``/``system``,
    ``_actingweb_oauth2``/``oauth2-system``). Such an actor is created on
    first use, possibly before an empty store is enabled, and may then be
    written without a creator record; the enable records it."""
    from actingweb.constants import ACTINGWEB_SYSTEM_ACTOR, OAUTH2_SYSTEM_ACTOR

    return (actor_id, normalise_creator(creator)) in (
        (ACTINGWEB_SYSTEM_ACTOR, "system"),
        (OAUTH2_SYSTEM_ACTOR, "oauth2-system"),
    )


def is_reserved(creator: str | None) -> bool:
    """Whether a caller may not choose this creator: ``#…`` or ``#dup-`` in
    the value as stored (an ``@`` value is lowercased first, so ``#DUP-``
    counts)."""
    value = normalise_creator(creator)
    return value.startswith(RESERVED_PREFIX) or DUP_MARKER in value


def is_refused_from_callers(creator: str | None) -> bool:
    """What the factory and ``PUT /<id>/trust/trustee`` refuse: the reserved
    values and the system actors' creators."""
    return is_reserved(creator) or normalise_creator(creator).lower() in (
        SYSTEM_CREATORS
    )


def dup_value(creator: str, actor_id: str) -> str:
    """The creator a renamed duplicate gets: unique per actor, stable."""
    digest = hashlib.sha256(actor_id.encode("utf-8")).hexdigest()[:8]
    return f"{creator}{DUP_MARKER}{digest}"


def parked_value() -> str:
    """A new parked creator (4.2): ``#closed-`` and 32 lowercase hex digits
    from :func:`secrets.token_hex`. It holds no address and no actor id."""
    return PARKED_PREFIX + secrets.token_hex(16)


def is_parked(creator: object) -> bool:
    """Whether ``creator`` is a parked creator: the whole value has the form
    of :func:`parked_value`. False for anything that is not a ``str``.

    Matched exactly, never through :func:`is_reserved`: a ``#dup-`` value
    is a live account's."""
    return isinstance(creator, str) and _PARKED_RE.fullmatch(creator) is not None
