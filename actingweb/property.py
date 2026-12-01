import logging
from typing import Any

from actingweb.db import get_actor, get_property, get_property_list
from actingweb.db.exceptions import DbError

from .identifiers import first_control_character
from .list_core import _V2_RANK_MARKER, ListNameTakenError, _v2_is_rank
from .property_list import _V1_INDEX_RE, ListProperty
from .property_list_span import aux_partition

logger = logging.getLogger(__name__)

# Passes of the side-partition sweep in Properties.delete(): see there.
_AUX_SWEEP_PASSES = 3


def rows_for(names: list[str], rows: dict[str, str]) -> dict[str, str]:
    """The subset of ``rows`` attributable to the given list ``names``.

    For narrowing a ``(names, rows)`` pair from ``list_all_with_rows()`` or
    ``list_prefix_with_rows()`` after pruning ``names`` -- the permission
    filter in ``interface/authenticated_views.py`` is the caller. It lives
    here, in the module that owns the row encoding, because ``interface/``
    must never parse a row name: ``list_all_with_rows()``'s own docstring
    declares the rows OPAQUE to callers.

    A bare ``name.startswith(f"list:{name}-")`` is WRONG and is the reason
    this exists. For list ``foo`` it also claims every row of a sibling
    named ``foo-old`` and ``foo-5``. Used to prune, that silently strips a
    PERMITTED sibling's item rows while keeping its ``-meta`` row, and
    ``to_list_from_rows()`` then returns ``[]`` -- a permitted list reported
    as empty, with nothing raised. So attribution uses the same two shape
    checks every reader in ``property_list.py`` uses: ``_V1_INDEX_RE`` for a
    v1 item row's ``-{digits}`` suffix and ``_v2_is_rank()`` for a v2 row's
    ``-#{rank}`` suffix, plus the exact ``-meta`` name.

    Rows that belong to no name in ``names`` are dropped, including rows of
    a list that simply was not asked for. Order is not meaningful.
    """
    if not names:
        return {}

    meta_names = {f"list:{name}-meta": name for name in names}
    # Longest first: for lists "foo" and "foo-5", row "list:foo-5-0" must be
    # tried against "foo-5" (where the suffix "0" passes _V1_INDEX_RE)
    # before "foo" (where the suffix "5-0" fails it). Trying the short one
    # first would reject and move on, which is correct here but only by
    # accident -- ordering makes it correct by construction.
    item_prefixes = sorted(
        ((f"list:{name}-", name) for name in names),
        key=lambda pair: len(pair[0]),
        reverse=True,
    )

    result: dict[str, str] = {}
    for row_name, value in rows.items():
        if row_name in meta_names:
            result[row_name] = value
            continue
        for prefix, _name in item_prefixes:
            if not row_name.startswith(prefix):
                continue
            suffix = row_name[len(prefix) :]
            if suffix.startswith(_V2_RANK_MARKER):
                if _v2_is_rank(suffix[1:]):
                    result[row_name] = value
                    break
            elif _V1_INDEX_RE.match(suffix):
                result[row_name] = value
                break
    return result


class PropertyListStore:
    """
    Explicit interface for managing list properties.

    Used when the application knows it's working with list data.
    """

    def __init__(self, actor_id: str | None = None, config: Any | None = None) -> None:
        self._actor_id = actor_id
        self._config = config
        self.__initialised = True

    def exists(self, name: str) -> bool:
        """Check if a list property exists without creating it."""
        if not self._config:
            return False
        db = get_property(self._config)
        meta = db.get(actor_id=self._actor_id, name=f"list:{name}-meta")
        return meta is not None

    def list_all(self) -> list[str]:
        """List all existing list property names."""
        list_names: list[str] = []
        if not self._config:
            return list_names
        db_list = get_property_list(self._config)
        all_props = db_list.fetch_all_including_lists(actor_id=self._actor_id) or {}
        for prop_name in all_props.keys():
            if prop_name.startswith("list:") and prop_name.endswith("-meta"):
                # "list:name-meta" -> "name"
                list_names.append(prop_name[5:-5])
        return list_names

    def list_all_with_rows(self) -> tuple[list[str], dict[str, str]]:
        """List all existing list property names, alongside the raw rows
        the names were derived from.

        `list_all()` already pays for `fetch_all_including_lists()` -- the
        actor's WHOLE partition, item rows included -- and discards it.
        This returns that dump too, so a caller who needs both the names
        and each list's contents can prime every list from rows already in
        hand (`ListProperty.prime_from_rows()` /
        `to_list_from_rows()`) instead of paying a second whole-list Query
        per list.

        The dump never includes a spanned item's body rows or a key row:
        those live in the actor's side partition. `to_list_from_rows()`
        therefore pays one paged body read per spanned item it resolves
        (none with `resolve=False`).

        The rows are a point-in-time snapshot, stale the moment a mutation
        lands, and OPAQUE: feed them to `prime_from_rows()` /
        `to_list_from_rows()` and never inspect or parse a row name -- the
        encoding (`list:{name}-meta`, `list:{name}-{index}` or
        `list:{name}-#{rank}`) is a storage detail the next major
        version's key-prefix scheme will change.

        If you only need ONE namespace of lists, see
        `list_prefix_with_rows()`, which reads just that namespace. Note
        the cost contrast carefully, because it does not go the way the
        names suggest: on a measured account this dump was 1,361.0 RCU
        over 11 queries, and the five scoped reads that together cover the
        same lists were 1,363.5 RCU over 15. Replacing one dump with
        several scoped reads is marginally WORSE. The scoped method pays
        when you want one namespace and were dumping the partition to get
        it -- and the latency win from issuing several of them is the
        CALLER's, from issuing them concurrently.

        A fault raises `DbError` (4.0; it answered `([], {})`, which read a
        fault as "no lists"), as `list_prefix_with_rows()` and `list_all()`
        do.
        """
        list_names: list[str] = []
        rows: dict[str, str] = {}
        if self._config:
            db_list = get_property_list(self._config)
            rows = db_list.fetch_all_including_lists(actor_id=self._actor_id) or {}
            for prop_name in rows.keys():
                if prop_name.startswith("list:") and prop_name.endswith("-meta"):
                    list_names.append(prop_name[5:-5])
        return list_names, rows

    def list_prefix_with_rows(self, prefix: str) -> tuple[list[str], dict[str, str]]:
        """List properties whose name begins with `prefix`, and their rows.

        The scoped counterpart of `list_all_with_rows()`: ONE namespace of
        the actor's lists instead of the whole partition. Both halves of
        the return are scoped -- `names` holds only the matching lists, and
        `rows` only their rows -- so the pair stays internally consistent.
        That is worth reading twice, because it is where a migration from
        `list_all_with_rows()` goes wrong SILENTLY: code that swaps the
        method and keeps iterating `names` simply stops seeing every list
        outside the prefix, with nothing raised.

        `prefix` is a PREFIX, not a namespace. It matches every list whose
        name begins with it -- including a list named exactly `prefix`, and
        siblings such as `{prefix}-old`. If you mean a namespace, pass the
        delimiter: `"memory_"`, not `"memory"`.

        Cost, honestly: this is not universally cheaper than the dump. Five
        scoped reads covering the same lists measured 1,363.5 RCU / 15
        queries against the dump's 1,361.0 / 11 -- summing all of them is
        marginally worse. It pays when you want ONE namespace, or when you
        can issue several concurrently: the library is synchronous and
        spends one query per call, so any latency win is the caller's to
        take.

        Reads are EVENTUALLY consistent, matching what
        `fetch_all_including_lists()` already does on DynamoDB (PynamoDB's
        `Model.query()` default), and halving the read capacity -- which is
        what decides whether scoping pays at all. Do not call this to read
        back a write you just made.

        There is deliberately no names-only `list_prefix()` sibling. A
        keys-only projection saves no DynamoDB read capacity (a projection
        still pays for the whole item; measured 1,361.0 either way), so it
        would break the `list_all`/`list_all_with_rows` pairing for nothing.

        Rows are OPAQUE and a point-in-time snapshot, exactly as for
        `list_all_with_rows()`, and never include spanned items' body rows
        (see there). Different lists in one result may reflect
        different instants; there is no snapshot isolation across them.

        Args:
            prefix: The list-name prefix, without the storage `list:`
                prefix. Pass `"memory_"` to reach lists `memory_a`,
                `memory_b`, ...

        Returns:
            `(names, rows)`. Both empty when nothing matches -- which for a
            scoped read is a common, ordinary answer.

            `names` is derived from `-meta` rows, exactly as in
            `list_all_with_rows()`. A damaged list whose meta row was lost
            therefore contributes rows attributed to no name, rather than
            having those rows dropped -- matching the sibling method, and
            leaving recoverable data visible. Use `rows_for()` when you
            need only the rows belonging to a known set of names.

        Raises:
            ValueError: If `prefix` is empty. An empty prefix would be the
                whole-partition dump under a name promising the opposite;
                call `list_all_with_rows()` when that is what you want.
            DbError: On a backend fault, as `list_all_with_rows()` raises
                too (4.0). For a scoped read "nothing here" is the common
                answer, so swallowing would render a throttled query as
                "you have no memories" and the caller could not tell.
        """
        if not prefix:
            raise ValueError(
                "list_prefix_with_rows() needs a non-empty prefix; an empty "
                "one would read the actor's whole partition under a name "
                "promising otherwise. Call list_all_with_rows() for that."
            )
        if not self._config:
            return [], {}

        rows = get_property(self._config).get_prefix(
            actor_id=self._actor_id,
            prefix=f"list:{prefix}",
            consistent_read=False,
        )
        list_names = [
            row_name[5:-5]
            for row_name in rows
            if row_name.startswith("list:") and row_name.endswith("-meta")
        ]
        return list_names, rows

    def __getattr__(self, k: str) -> ListProperty:
        """Return a ListProperty for the requested list name."""
        if k.startswith("_"):
            raise AttributeError(
                f"'{self.__class__.__name__}' object has no attribute '{k}'"
            )

        # Validate actor_id is not None before creating ListProperty
        if self._actor_id is None:
            raise RuntimeError("Cannot create ListProperty without a valid actor_id")

        # A list name with a control character cannot be created (see
        # identifiers.py). One that already exists stays reachable so its
        # owner can still read it and delete it.
        bad = first_control_character(k)
        if bad is not None and not self.exists(k):
            raise ValueError(
                f"Cannot create list property {k!r}: name contains the "
                f"control character {bad}"
            )

        # Return a ListProperty - don't add "list:" prefix here, ListProperty will handle it
        return ListProperty(self._actor_id, k, self._config)


#: The store's own instance attributes: never a cached property value.
_STORE_SLOTS = frozenset({"_actor_id", "_config", "_db", "_PropertyStore__initialised"})


class PropertyStore:
    @classmethod
    def _cacheable(cls, name: str) -> bool:
        """Whether a property value may be cached under ``name`` in the
        instance dict: not one of the store's own attributes, and not a name
        the class defines (a cached value would hide the method)."""
        # The class's own MRO, as instance lookup sees it (not the metaclass).
        return name not in _STORE_SLOTS and not any(
            name in vars(klass) for klass in cls.__mro__
        )

    def __init__(self, actor_id: str | None = None, config: Any | None = None) -> None:
        self._actor_id = actor_id
        self._config = config
        self.__initialised = True

    def __getitem__(self, k: str) -> Any:
        # Block access to list: prefixed keys - use property_lists instead
        if k.startswith("list:"):
            raise ValueError(
                f"Cannot access list properties via [] operator. "
                f"Use property_lists.{k[5:]} instead."
            )
        return self.__getattr__(k)

    def __setitem__(self, k: str, v: Any) -> None:
        # Block access to list: prefixed keys - use property_lists instead
        if k.startswith("list:"):
            raise ValueError(
                f"Cannot access list properties via [] operator. "
                f"Use property_lists.{k[5:]} instead."
            )
        return self.__setattr__(k, v)

    def __setattr__(self, k: str, v: Any) -> None:
        if "_PropertyStore__initialised" not in self.__dict__:
            return object.__setattr__(self, k, v)
        if v is None:
            if k in self.__dict__ and self._cacheable(k):
                self.__delattr__(k)
        else:
            # A property name with a control character is refused at write
            # time (see identifiers.py). Deletion (v is None) is not guarded
            # so an owner can still remove one that predates the check.
            bad = first_control_character(k)
            if bad is not None:
                raise ValueError(
                    f"Cannot create property {k!r}: name contains the "
                    f"control character {bad}"
                )
            # Check for list collision - error if list exists. Only needed
            # when the property is not already known as an existing simple
            # property in this store (collision checks in both directions
            # guarantee a name cannot be both) — skipping it saves one
            # metadata read on every repeat write. A cached None (missed
            # read) must NOT skip the check.
            if self.__dict__.get(k) is None and self.__dict__.get("_config"):
                list_store = PropertyListStore(
                    actor_id=self.__dict__.get("_actor_id"),
                    config=self.__dict__["_config"],
                )
                if list_store.exists(k):
                    raise ListNameTakenError(
                        f"Cannot create property '{k}': a list with this name already exists. "
                        f"Delete the list first or use a different name."
                    )

            if self._cacheable(k):
                self.__dict__[k] = v
        # Re-init property to avoid overwrite
        self.__dict__["_db"] = get_property(self.__dict__["_config"])
        # set() will retrieve an attribute and delete it if value = None
        self.__dict__["_db"].set(actor_id=self.__dict__["_actor_id"], name=k, value=v)

    def __getattr__(self, k: str) -> Any:
        if k in self.__dict__ and self._cacheable(k):
            return self.__dict__[k]
        self.__dict__["_db"] = get_property(self.__dict__["_config"])
        value = self.__dict__["_db"].get(actor_id=self.__dict__["_actor_id"], name=k)
        if self._cacheable(k):
            self.__dict__[k] = value
        return value

    # --- Conditional writes (4.1) -------------------------------------------
    #
    # The property counterparts of the attribute calls
    # (``Attributes.conditional_update_attr`` and friends). Each is one
    # conditional backend call; none maintains the reverse-lookup table, so
    # an indexed name is refused. ``expected`` is the stored string, as
    # ``store[name]`` returns it. ``False`` covers "holds something else"
    # and "does not exist" alike. A fault raises ``DbError``.

    def _check_conditional_write(
        self,
        name: Any,
        *,
        value: Any = None,
        expected: Any = None,
        check_value: bool = False,
        check_expected: bool = False,
    ) -> str | None:
        """Refuse a conditional write before anything is read or written.

        Returns the encoded ``value`` when ``check_value`` is set.

        Raises:
            ValueError: ``name`` is not a non-empty string, is a ``list:``
                name, carries a control character or is reverse-lookup
                indexed; ``value`` is one a write stores as a delete
                (``None``, ``""``); ``expected`` is not a string.
        """
        from actingweb.db.utils import serialize_property_value

        if not isinstance(name, str) or not name:
            raise ValueError("A property name must be a non-empty string")
        if name.startswith("list:"):
            raise ValueError(
                f"Cannot write list properties conditionally: use "
                f"property_lists.{name[5:]} instead."
            )
        bad = first_control_character(name)
        if bad is not None:
            raise ValueError(
                f"Cannot write property {name!r}: name contains the control "
                f"character {bad}"
            )
        indexed = list(getattr(self.__dict__.get("_config"), "indexed_properties", []))
        if name in indexed:
            raise ValueError(
                f"Property {name!r} is reverse-lookup indexed; a conditional "
                f"write does no lookup maintenance, so it is refused. Use a "
                f"plain write."
            )
        if check_expected and not isinstance(expected, str):
            raise ValueError(
                "expected must be the stored string, as store[name] returns it"
            )
        if not check_value:
            return None
        encoded = serialize_property_value(value)
        if encoded is None:
            raise ValueError(
                f"A conditional write of {value!r} would delete property "
                f"{name!r}; use delete_if_equal()"
            )
        return encoded

    def replace_if_equal(self, name: str, expected: str, value: Any) -> bool:
        """Store ``value`` when ``name`` holds ``expected``; say whether it
        wrote. ``False`` leaves the stored value as it is and drops the
        cached value, so the next read is from the store."""
        encoded = self._check_conditional_write(
            name, value=value, expected=expected, check_value=True, check_expected=True
        )
        db = get_property(self.__dict__["_config"])
        wrote = bool(
            db.set_if_value_equals(
                actor_id=self.__dict__["_actor_id"],
                name=name,
                expected=expected,
                value=encoded,
            )
        )
        self._after_conditional(name, encoded if wrote else None, wrote)
        return wrote

    def set_if_absent(self, name: str, value: Any) -> bool:
        """Store ``value`` when ``name`` does not exist; say whether it
        wrote.

        Raises:
            ListNameTakenError: a list of that name exists.
        """
        encoded = self._check_conditional_write(name, value=value, check_value=True)
        config = self.__dict__.get("_config")
        if config is not None:
            list_store = PropertyListStore(
                actor_id=self.__dict__.get("_actor_id"), config=config
            )
            if list_store.exists(name):
                raise ListNameTakenError(
                    f"Cannot create property '{name}': a list with this name "
                    f"already exists. Delete the list first or use a "
                    f"different name."
                )
        db = get_property(self.__dict__["_config"])
        wrote = bool(
            db.create_if_not_exists(
                actor_id=self.__dict__["_actor_id"], name=name, value=encoded
            )
        )
        self._after_conditional(name, encoded if wrote else None, wrote)
        return wrote

    def delete_if_equal(self, name: str, expected: str) -> bool:
        """Delete ``name`` when it holds ``expected``; say whether it
        deleted."""
        self._check_conditional_write(name, expected=expected, check_expected=True)
        db = get_property(self.__dict__["_config"])
        deleted = bool(
            db.delete_if_value_equals(
                actor_id=self.__dict__["_actor_id"], name=name, value=expected
            )
        )
        self._after_conditional(name, None, False)
        return deleted

    def _after_conditional(self, name: str, value: Any, wrote: bool) -> None:
        """Cache the stored string after a write, drop the cached value after
        a lost compare (the next read is from the store)."""
        if not self._cacheable(name):
            return
        if wrote:
            self.__dict__[name] = value
        else:
            self.__dict__.pop(name, None)

    def get_all(self) -> dict[str, Any]:
        """Fetch all properties from the database and return as dictionary."""
        if not self._actor_id or not self._config:
            return {}
        db_list = get_property_list(self._config)
        props = db_list.fetch(actor_id=self._actor_id)
        if isinstance(props, dict):
            return props
        return {}


class Property:
    """
    property is the main entity keeping a property.

    It needs to be initalised at object creation time.

    """

    def get(self) -> Any:
        """Retrieves the property from the database"""
        if not self.dbprop:
            # New property after a delete()
            if self.config:
                self.dbprop = get_property(self.config)
            else:
                self.dbprop = None
            self.value = None
        if self.dbprop:
            self.value = self.dbprop.get(actor_id=self.actor_id, name=self.name)
        else:
            self.value = None
        return self.value

    def set(self, value: Any) -> bool:
        """Sets a new value for this property"""
        if not self.dbprop:
            # New property after a delete()
            if self.config:
                self.dbprop = get_property(self.config)
            else:
                self.dbprop = None
        if not self.actor_id or not self.name:
            return False
        # Make sure we have made a dip in db to avoid two properties
        # with same name
        if self.dbprop:
            db_value = self.dbprop.get(actor_id=self.actor_id, name=self.name)
        else:
            db_value = None
        if db_value == value:
            return True
        self.value = value
        if self.dbprop:
            return self.dbprop.set(actor_id=self.actor_id, name=self.name, value=value)
        return False

    def delete(self) -> bool | None:
        """Deletes the property in the database"""
        if not self.dbprop:
            return
        if self.dbprop.delete():
            self.value = None
            self.dbprop = None
            return True
        else:
            return False

    def get_actor_id(self) -> str | None:
        return self.actor_id

    def __init__(
        self,
        actor_id: str | None = None,
        name: str | None = None,
        value: Any | None = None,
        config: Any | None = None,
    ) -> None:
        """A property must be initialised with actor_id and name or
        name and value (to find an actor's property of a certain value)
        """
        self.config = config
        if self.config:
            self.dbprop = get_property(self.config)
        else:
            self.dbprop = None
        self.name = name
        if not actor_id and name and len(name) > 0 and value and len(value) > 0:
            if self.dbprop:
                self.actor_id = self.dbprop.get_actor_id_from_property(
                    name=name, value=value
                )
            else:
                self.actor_id = None
            if not self.actor_id:
                return
            self.value = value
        else:
            self.actor_id = actor_id
            self.value = None
            if name and len(name) > 0:
                self.get()


class Properties:
    """Handles all properties of a specific actor_id

    Access the properties
    in .props as a dictionary
    """

    def fetch(self, strict: bool = True) -> dict[str, Any] | bool:
        """The actor's plain properties. A read fault raises ``DbError``;
        ``strict=False`` answers False instead (and caches nothing)."""
        if not self.actor_id:
            return False
        if not self.list:
            return False
        if self.props is not None:
            return self.props
        try:
            self.props = self.list.fetch(actor_id=self.actor_id)
        except DbError:  # folds DbError: strict=False read, the caller asked
            if strict:
                raise
            return False
        return self.props if self.props is not None else False

    def delete(self) -> bool:
        """Delete every property row of the actor: its own partition, then
        the property-list side partition (spanned items' body rows and key
        rows, under ``{actor_id}$aux``).

        The side partition is swept last and repeatedly, until a prefix
        read finds it empty, at most ``_AUX_SWEEP_PASSES`` passes: a
        spanned write that lands between passes is caught, one that lands
        after the last is a leaked row ``verify_orphans`` reports under the
        raw ``{actor_id}$aux`` key. Actor deletion assumes the actor is
        quiescent. A ``DbError`` propagates.
        """
        if not self.list:
            return False
        if self.props is None:
            self.fetch()  # strict: the list deletes the rows it fetched
        self.list.delete()
        self._delete_side_partition()
        return True

    def _delete_side_partition(self) -> None:
        if not self.actor_id or "$" in self.actor_id or not self.config:
            return
        aux = aux_partition(self.actor_id)
        db = get_property(self.config)
        names = list(db.get_prefix(actor_id=aux, prefix="list:", keys_only=True))
        if not names:
            return  # the common case: no spanned or keyed item, no extra read
        # An actor id with "$" is refused since 4.0, but a consumer could
        # have created "{id}$aux" before then: that partition is another
        # actor's own properties, never this actor's side partition.
        if get_actor(self.config).get(actor_id=aux) is not None:
            logger.error(
                "Not sweeping partition %r after deleting actor %s: an actor "
                "with that id exists (created before 4.0 refused '$' in "
                "actor ids). Any spanned-item rows of %s are left for "
                "actingweb-verify-orphans to report.",
                aux,
                self.actor_id,
                self.actor_id,
            )
            return
        for _ in range(_AUX_SWEEP_PASSES):
            if not names:
                return
            db.batch_delete(actor_id=aux, names=names)
            names = list(db.get_prefix(actor_id=aux, prefix="list:", keys_only=True))
        if names:
            logger.warning(
                "Actor %s: its property-list side partition %r still had rows "
                "after %d sweep passes (a write landed during the delete); "
                "actingweb-verify-orphans reports them under that key.",
                self.actor_id,
                aux,
                _AUX_SWEEP_PASSES,
            )

    def __init__(self, actor_id: str | None = None, config: Any | None = None) -> None:
        """Properties must always be initialised with an actor_id"""
        self.config = config
        if not actor_id:
            self.list = None
            return
        if self.config:
            self.list = get_property_list(self.config)
        else:
            self.list = None
        self.actor_id = actor_id
        self.props = None
        # The caller's own fetch() decides: a failed read caches nothing,
        # so fetch() re-reads and raises, or folds with strict=False. A
        # strict read here made every strict=False fold on this list
        # unreachable.
        try:
            self.fetch()
        except DbError:  # folds DbError: the caller's fetch() re-reads and decides
            pass
