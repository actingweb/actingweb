import dataclasses
import json
import logging
from collections.abc import Callable
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from actingweb import auth
from actingweb.handlers import base_handler

from ..db.exceptions import DbError
from ..permission_evaluator import glob_has_wildcard, glob_match

if TYPE_CHECKING:
    from actingweb.aw_proxy import AwProxy
    from actingweb.interface.actor_interface import ActorInterface
    from actingweb.remote_storage import RemotePeerStore
    from actingweb.subscription_config import SubscriptionProcessingConfig

logger = logging.getLogger(__name__)


# Callback names the library dispatches itself. On the generic branch
# (``/callbacks/<name>``) they answer 403, so the hooks registered under them
# only ever receive data the library built.
RESERVED_CALLBACK_NAMES = frozenset(
    {"permissions", "subscription", "subscriptions", "www"}
)

# The largest body an anonymous webhook POST may carry (4.0); larger answers
# 413. An authenticated caller is not limited here.
ANONYMOUS_CALLBACK_MAX_BYTES = 1024 * 1024
# Left out of the headers a callback hook is given (see _request_headers).
_CREDENTIAL_HEADERS = frozenset({"authorization", "cookie"})

# How far ahead of the receiver's clock a permission callback's timestamp may
# be: ordinary clock skew. Further ahead answers 400.
PERMISSION_TIMESTAMP_SKEW = timedelta(minutes=5)
# How often a permission callback reads and tries its conditional write
# again when concurrent callbacks from the same peer keep winning.
PERMISSION_STORE_ATTEMPTS = 5

# The callback types the subscription path accepts; an absent type is a diff.
ACCEPTED_SUBSCRIPTION_CALLBACK_TYPES = frozenset({"diff", "resync"})


def is_reserved_callback_name(name: str) -> bool:
    """Whether ``name`` (its first path segment) is one of the library's own
    callback hook names: ``RESERVED_CALLBACK_NAMES`` or any ``resource_*``."""
    first = (name or "").split("/", 1)[0].lower()
    return first in RESERVED_CALLBACK_NAMES or first.startswith("resource_")


def low_granularity_fetch_url(
    baseuri: str, own_id: str, subscription_id: str, sequence: int
) -> str:
    """The diff a low-granularity callback announces, under the publisher's
    stored base URI: ``<baseuri>/subscriptions/<own id>/<subid>/<sequence>``.

    The callback body's ``url`` is never fetched: the receiver sends the
    trust's secret with the fetch, so the host it goes to must be the one the
    trust was made with."""
    return f"{baseuri.rstrip('/')}/subscriptions/{own_id}/{subscription_id}/{sequence}"


def _has_wildcard(pattern: str) -> bool:
    """Whether a pattern must go through the glob matcher rather than be
    read as one exact name: it holds an unescaped wildcard, or a backslash
    (so ``a\\*b`` is matched as the name ``a*b``, not fetched literally)."""
    return glob_has_wildcard(pattern) or "\\" in pattern


def _still_granted(permissions: Any, names: list[str]) -> list[str]:
    """The replica ``names`` that ``permissions`` (a stored copy, or None)
    still lets the subscriber read, by the publisher's matcher and path
    rules: what a losing callback deleted that is fetched again."""
    from actingweb.replica_revocation import still_readable

    # Names, not patterns: escaped so a name holding ``*``, ``?`` or ``\``
    # is fetched as itself, never as a glob over other names.
    return [
        name.replace("\\", "\\\\").replace("*", "\\*").replace("?", "\\?")
        for name in still_readable(permissions, names)
    ]


_HOOK_TASKS: set[Any] = set()


def _hook_task_done(task: Any) -> None:
    """A data hook run as a task finished: drop the reference and log an
    error it raised (folded, as a synchronous hook's error is)."""
    _HOOK_TASKS.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error(f"Error in subscription_data_hook: {error}")


def run_subscription_data_hooks(
    config: Any,
    actor_interface: Any,
    peer_id: str,
    target: str,
    data: Any,
    sequence: int,
    callback_type: str,
) -> None:
    """Run the application's subscription data hooks for one applied
    change: the target's own, then the wildcard ones. A hook's error is
    logged and folded (at most once: it must not get the change applied
    twice). Shared by the callback handler and the poll (4.0: a gap resync's
    poll ran none)."""
    hooks = getattr(config, "subscription_data_hooks", None) or {}
    if not hooks:
        return
    import asyncio
    import inspect

    for name in (target, "*"):
        for hook in hooks.get(name, []):
            try:
                args = (actor_interface, peer_id, target, data, sequence, callback_type)
                if inspect.iscoroutinefunction(hook):
                    try:
                        loop = asyncio.get_running_loop()
                    except RuntimeError:
                        loop = None
                    if loop is None:
                        # Can't await in sync context, run via asyncio.run
                        asyncio.run(hook(*args))
                    else:
                        # A poll run on the loop: the hook is a task, kept
                        # until done.
                        task = loop.create_task(hook(*args))
                        _HOOK_TASKS.add(task)
                        task.add_done_callback(_hook_task_done)
                else:
                    hook(*args)
            except Exception as e:  # folds DbError: consumer data hook, at-most-once; its error must not get the diff applied twice
                logger.error(
                    f"Error in subscription_data_hook "
                    f"{'wildcard' if name == '*' else 'for ' + target}: {e}"
                )


class CallbacksHandler(base_handler.BaseHandler):
    """``/<actor>/callbacks/<name>``.

    Every request is authenticated (401 with a challenge when it carries no
    credentials), except a ``POST`` to a name whose hook was registered with
    ``allow_anonymous=True`` (4.0), which that hook authenticates itself. The two peer branches, ``subscriptions/<peer>/<subid>`` and
    ``permissions/<peer>``, admit only the peer they name (403 for anyone
    else, the creator and an ``admin`` peer included). The generic branch
    admits any authenticated caller to the application's callback hook,
    except for the library's own hook names (``is_reserved_callback_name``),
    which answer 403.
    """

    def _authenticate_callback(
        self, actor_id: str, name: str
    ) -> "base_handler.AuthResult | None":
        """Authenticate a callback request; answer and return None on failure.

        A request without an ``Authorization`` header answers 401 with a
        challenge, whatever else it carries (a web UI session cookie that
        would redirect to a login, or fail, included: a callback is never a
        browser navigation); credentials that match nobody answer 403; an
        unknown actor 404."""
        auth_result = self._authenticate_dual_context(
            actor_id, "callbacks", "callbacks", name, add_response=False
        )
        if not auth_result.actor or not auth_result.auth_obj:
            if self.response:
                self.response.set_status(404, "Actor not found")
            return None
        auth_obj = auth_result.auth_obj
        code = auth_obj.response["code"]
        if getattr(auth_obj, "closed", False) is True:
            # Closed (4.2): 403, with or without a credential.
            if self.response:
                self.response.set_status(403, "Forbidden")
            return None
        if code == 200 and auth_obj.acl["authenticated"]:
            return auth_result
        headers = getattr(self.request, "headers", None) or {}
        if code in (200, 302) or "Authorization" not in headers:
            auth_obj.response["code"] = 401
            auth_obj.response["text"] = "Authentication required"
            auth_obj.response["headers"]["WWW-Authenticate"] = (
                f'Basic realm="{getattr(self.config, "auth_realm", "")}"'
            )
        auth.add_auth_response(appreq=self, auth_obj=auth_obj)
        return None

    def _refuse_reserved_name(self, name: str) -> bool:
        """Answer 403 for a library hook name on the generic branch."""
        if not is_reserved_callback_name(name):
            return False
        logger.debug(f"Refused callback to the reserved name {name!r}")
        if self.response:
            self.response.set_status(403, "Forbidden")
        return True

    def _hears_a_rebuild(self, config: Any, target: str | None) -> bool:
        """Whether a rebuild of a subscription to ``target`` has work on the
        callback path: a replica or a data hook (``rebuilds_for``), or the
        legacy ``subscription`` callback hook (a ``"*"`` callback hook
        counts, as ``execute_callback_hooks`` runs it for subscriptions)."""
        from ..interface.subscription_manager import rebuilds_for

        legacy = bool(self.hooks and self.hooks.has_callback_hook("subscription"))
        return legacy or rebuilds_for(config, target)

    def _run_rebuild_answer(
        self,
        config: Any,
        actor_interface: Any,
        peer_id: str,
        subscription_id: str,
        subscription: dict[str, Any],
    ) -> None:
        """Run the rebuild the processor answered REBUILD for (this
        callback's out-of-step list diff, or one owed from before) and tell
        its settled baseline to the hooks, unless another subscription's
        replica covers it (4.0: a settled rebuild always tells; the hooks
        may hear this callback's diff first). With nothing to rebuild and
        nobody to tell, the debt is dropped instead; one that failed stays
        owed. The callback answers as processed either way: the delivered
        callback heads the batch it is claimed in, so its own change is
        applied (or it waits in the queue), and queued callbacks a stop
        dropped behind it are carried by the rebuild."""
        from ..callback_processor import CallbackProcessor
        from ..interface.subscription_manager import SubscriptionManager

        target = subscription.get("target", "properties")
        try:
            if not self._hears_a_rebuild(config, target):
                if not CallbackProcessor(actor_interface).settle_rebuild(
                    peer_id, subscription_id, rebuilt=True
                ):
                    logger.warning(
                        f"Dropping the rebuild of {peer_id}:{subscription_id} "
                        "lost every compare-and-swap; it may still be owed"
                    )
                return
            rebuilt = SubscriptionManager(
                actor_interface._core_actor  # noqa: SLF001
            ).rebuild_subscription(peer_id, subscription_id, config=config)
            if not rebuilt.success:
                logger.warning(
                    f"Rebuild of {peer_id}:{subscription_id} failed: "
                    f"{rebuilt.error or 'unknown error'}; it stays owed"
                )
                return
            if not rebuilt.baseline_skipped:
                self._tell_subscription_hooks(
                    config,
                    actor_interface,
                    peer_id,
                    subscription_id,
                    subscription,
                    rebuilt.baseline,
                    rebuilt.final_sequence,
                    "resync",
                )
        except DbError:
            raise
        except Exception as e:
            logger.error(f"Error during the replica rebuild: {e}", exc_info=True)

    def _resync_fetch_failed(
        self,
        actor_interface: Any,
        peer_id: str,
        subscription_id: str,
        *,
        owe: bool = True,
    ) -> None:
        """A resync whose baseline could not be fetched: answer 503 with
        ``Retry-After`` (the handler's retry-later answer) and mark the
        rebuild owed (4.0), when it has work (``owe``: a replica or a hook
        that hears it)."""
        from ..callback_processor import CallbackProcessor

        self._callback_retry_later = True
        if not owe:
            return
        try:
            if not CallbackProcessor(actor_interface).settle_rebuild(
                peer_id, subscription_id, rebuilt=False, restart_interval=False
            ):
                logger.warning(
                    f"Marking the rebuild of {peer_id}:{subscription_id} owed "
                    "after a failed resync fetch lost every compare-and-swap; "
                    "it may not be owed"
                )
        except DbError as e:  # folds DbError: the 503 stands; logged
            logger.error(
                f"Could not mark the rebuild of {peer_id}:{subscription_id} "
                f"owed after a failed resync fetch: {e}"
            )

    @staticmethod
    def _sweep_after_resync(
        processor: Any,
        store: Any,
        peer_id: str,
        subscription_id: str,
        level: dict[str, Any],
        baseline: Any,
        applied: Any,
    ) -> bool:
        """After a pushed resync's baseline: remove from the replica what the
        baseline no longer has (4.0, specification 1.5), under the rebuild's
        limit of one attempt a minute per subscription, since it lists the
        replica. False when the limit holds it back."""
        from ..interface.subscription_manager import sweep_after_baseline

        if not processor.begin_rebuild(peer_id, subscription_id):
            return False
        owed = processor.rebuild_state(peer_id, subscription_id)["lists"]
        sweep_after_baseline(
            store._actor._core_actor,  # noqa: SLF001
            store,
            peer_id=peer_id,
            target=level["target"],
            subtarget=level["subtarget"],
            resource=level["resource"],
            baseline=baseline,
            applied=applied,
            owed=owed,
        )
        return True

    def _refuse_unhandled_name(self, name: str) -> bool:
        """403 for an authenticated request to a callback name no hook is
        registered for (4.0, specification 1.5; it answered 200 with
        ``false``). A hook that ran and returned a falsy value is not this:
        it keeps its answer."""
        if self.hooks is not None and self.hooks.has_callback_hook(name):
            return False
        if self.response:
            self.response.set_status(403, "Forbidden")
        return True

    def _anonymous_webhook(self, name: str, method: str) -> bool:
        """Whether this request is an anonymous webhook (4.0): a POST that
        arrived as a POST (no ``_method`` override on either side), with no
        ``Authorization`` header, to a callback name whose hook was
        registered with ``allow_anonymous=True``."""
        if method != "POST" or getattr(self, "_via_override", False):
            return False
        if self.request.get("_method"):
            return False
        headers = getattr(self.request, "headers", None) or {}
        if "Authorization" in headers or "authorization" in headers:
            return False
        return bool(
            self.hooks is not None and self.hooks.allows_anonymous_callback(name)
        )

    def _request_headers(self) -> dict[str, str]:
        """The request's headers for a callback hook, without the caller's
        credentials (``Authorization``, ``Cookie``): a provider signs
        neither, and a hook does not need them."""
        headers = getattr(self.request, "headers", None) or {}
        try:
            return {
                str(k): str(v)
                for k, v in dict(headers).items()
                if str(k).lower() not in _CREDENTIAL_HEADERS
            }
        except (TypeError, ValueError):
            return {}

    def _request_hook_data(
        self, raw: bytes, method: str, anonymous: bool
    ) -> dict[str, Any]:
        """A callback hook's ``data``: the body's JSON object, then what the
        library sets from the request itself, which a body cannot override
        (4.0, verification M1: an authenticated caller's JSON supplied
        ``headers`` and ``raw_body``)."""
        hook_data = self._hook_data(raw)
        hook_data["method"] = method
        hook_data["anonymous"] = anonymous
        hook_data["headers"] = self._request_headers()
        hook_data["raw_body"] = raw
        return hook_data

    def _raw_body(self) -> bytes:
        body = self.request.body
        if body is None:
            return b""
        if isinstance(body, bytes):
            return body
        return str(body).encode("utf-8")

    def _hook_data(self, raw: bytes) -> dict[str, Any]:
        """The JSON object a body holds, or an empty dict for any other body
        (4.0: a JSON array or scalar raised, a 500)."""
        try:
            parsed = json.loads(raw.decode("utf-8", "ignore") or "{}")
        except (TypeError, ValueError, RecursionError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _post_anonymous(self, actor_id: str, name: str) -> None:
        """An anonymous webhook POST (``allow_anonymous=True``): only the
        hooks registered under this exact name with the flag run, never the
        ``"*"`` hooks; no access row is consulted (there is no caller). The
        hook verifies its caller from ``headers`` and ``raw_body``."""
        from ..actor import Actor

        headers = self._request_headers()
        declared = {k.lower(): v for k, v in headers.items()}.get("content-length", "")
        if declared.isdigit() and int(declared) > ANONYMOUS_CALLBACK_MAX_BYTES:
            if self.response:
                self.response.set_status(413, "Payload Too Large")
            return
        raw = self._raw_body()
        if len(raw) > ANONYMOUS_CALLBACK_MAX_BYTES:
            if self.response:
                self.response.set_status(413, "Payload Too Large")
            return
        from ..db.creator_rules import is_parked

        myself = Actor(actor_id, config=self.config)  # closed: checked
        if not myself.id:
            if self.response:
                self.response.set_status(404, "Actor not found")
            return
        if is_parked(myself.creator):
            # Closed (4.2): the hook is not called.
            if self.response:
                self.response.set_status(403, "Forbidden")
            return
        actor_interface = self._get_actor_interface(myself)
        if not actor_interface or self.hooks is None:
            if self.response:
                self.response.set_status(500, "Internal error")
            return
        hook_data = self._request_hook_data(raw, "POST", anonymous=True)
        hook_result = self.hooks.execute_callback_hooks(
            name, actor_interface, hook_data, anonymous=True
        )
        if not hook_result:
            # The hook refused the caller, or raised (logged by the registry):
            # a provider retries on a non-2xx, and a forger learns nothing.
            if self.response:
                self.response.set_status(403, "Forbidden")
            return
        if self.response:
            self.response.set_status(200, "OK")
            self.response.headers["Content-Type"] = "application/json"
            self.response.write(json.dumps(hook_result))

    def _peer_segments(self, path: list[str], count: int) -> list[str] | None:
        """The ``count`` segments after the branch name, all non-empty, or
        None after answering 400."""
        segments = path[1 : 1 + count]
        if len(segments) < count or not all(segments):
            if self.response:
                self.response.set_status(400, "Missing peer or subscription id")
            return None
        return segments

    def get(self, actor_id, name):
        """Handles GETs to callbacks"""
        # A GET with a _method override changes state: refuse one a
        # page on another site started (see BaseHandler).
        if self._refuse_cross_site_override():
            return
        if self.request.get("_method") == "PUT":
            self._via_override = True
            self.put(actor_id, name)
            return
        if self.request.get("_method") == "POST":
            self._via_override = True
            self.post(actor_id, name)
            return
        auth_result = self._authenticate_callback(actor_id, name)
        if auth_result is None:
            return
        myself = auth_result.actor
        if self._refuse_reserved_name(name):
            return
        if not auth_result.authorize("GET", "callbacks", name):
            return
        if self._refuse_unhandled_name(name):
            return
        # Execute callback hook for GET
        hook_result = None
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                hook_result = self.hooks.execute_callback_hooks(
                    name, actor_interface, {"method": "GET"}
                )

        if hook_result is not None:
            if self.response:
                self.response.set_status(200, "OK")
                self.response.headers["Content-Type"] = "application/json"
                self.response.write(json.dumps(hook_result))
        else:
            self.response.set_status(403, "Forbidden")

    def put(self, actor_id, name):
        """PUT requests are handled like POST, but authorised as PUT: an
        access row admits the method a request performs."""
        self.post(actor_id, name, method="PUT")

    def delete(self, actor_id, name):
        """Handles deletion of callbacks, like subscriptions"""
        auth_result = self._authenticate_callback(actor_id, name)
        if auth_result is None:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        path = name.split("/")
        if path[0] == "subscriptions":
            segments = self._peer_segments(path, 2)
            if segments is None:
                return
            peerid, subid = segments
            if not check.check_authorisation(
                path="callbacks",
                subpath="subscriptions",
                method="DELETE",
                peerid=peerid,
                path_peer=peerid,
                peer_caller_only=True,
            ):
                if self.response:
                    self.response.set_status(403, "Forbidden")
                return

            # Use developer API to delete callback subscription
            actor_interface = self._get_actor_interface(myself)
            if not actor_interface:
                if self.response:
                    self.response.set_status(500, "Internal error")
                return

            # Get subscription data before deletion for lifecycle hook
            sub_data = {}
            if self.hooks:
                from ..subscription import Subscription

                # The publisher ends our subscription to it: the row is the
                # one we made (callback=True), the one delete_callback_
                # subscription removes.
                sub_obj = Subscription(
                    actor_id=actor_id,
                    peerid=peerid,
                    subid=subid,
                    callback=True,
                    config=myself.config,
                )
                sub_data = sub_obj.subscription if sub_obj.subscription else {}

            if actor_interface.subscriptions.delete_callback_subscription(
                peer_id=peerid, subscription_id=subid
            ):
                # Execute lifecycle hook after successful deletion
                # A peer-initiated deletion: the publisher ended our
                # subscription to it
                if self.hooks and peerid:
                    try:
                        logger.info(
                            f"Executing subscription_deleted hook for peer {peerid}, initiated_by_peer=True"
                        )
                        self.hooks.execute_lifecycle_hooks(
                            "subscription_deleted",
                            actor=actor_interface,
                            peer_id=peerid,
                            subscription_id=subid,
                            subscription_data=sub_data,
                            initiated_by_peer=True,
                        )
                        logger.info(
                            f"Successfully executed subscription_deleted hook for {peerid}"
                        )
                    except Exception as e:  # folds DbError: notification after the subscription was deleted
                        logger.warning(
                            f"Error executing subscription_deleted hook: {e}",
                            exc_info=True,
                        )

                self.response.set_status(204, "Deleted")
                return
            self.response.set_status(404, "Not found")
            return
        if self._refuse_reserved_name(name):
            return
        if not check.check_authorisation(
            path="callbacks", subpath=name, method="DELETE"
        ):
            if self.response:
                self.response.set_status(403, "Forbidden")
            return
        if self._refuse_unhandled_name(name):
            return
        # Execute callback hook for DELETE
        hook_result = None
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                hook_result = self.hooks.execute_callback_hooks(
                    name, actor_interface, {"method": "DELETE"}
                )

        if hook_result is not None:
            if self.response:
                self.response.set_status(200, "OK")
                self.response.headers["Content-Type"] = "application/json"
                self.response.write(json.dumps(hook_result))
        else:
            self.response.set_status(403, "Forbidden")

    def post(self, actor_id: str, name: str, method: str = "POST") -> None:
        """Handles POST callbacks (and PUT, authorised as ``method``)"""
        if self._anonymous_webhook(name, method):
            self._post_anonymous(actor_id, name)
            return
        auth_result = self._authenticate_callback(actor_id, name)
        if auth_result is None:
            return
        myself = auth_result.actor
        check = auth_result.auth_obj
        path = name.split("/")

        # Handle permission callbacks: /callbacks/permissions/{granting_actor_id}
        if path[0] == "permissions" and len(path) >= 2:
            segments = self._peer_segments(path, 1)
            if segments is None:
                return
            granting_actor_id = segments[0]

            # Only the granting peer itself, before anything is read.
            if not check.check_authorisation(
                path="callbacks",
                subpath="permissions",
                method=method,
                peerid=granting_actor_id,
                path_peer=granting_actor_id,
                peer_caller_only=True,
            ):
                if self.response:
                    self.response.set_status(403, "Forbidden")
                return

            actor_interface = self._get_actor_interface(myself)
            if not actor_interface:
                self.response.set_status(404, "Not found")
                return

            # Parse request body
            try:
                body: str | bytes | None = self.request.body
                if body is None:
                    body_str = "{}"
                elif isinstance(body, bytes):
                    body_str = body.decode("utf-8", "ignore")
                else:
                    body_str = body
                params = json.loads(body_str)
            except (TypeError, ValueError, KeyError, RecursionError):
                self.response.set_status(400, "Error in json body")
                return
            if not isinstance(params, dict) or not isinstance(
                params.get("data", {}), dict
            ):
                self.response.set_status(400, "Error in json body")
                return

            # Store permissions in PeerPermissionStore
            permission_changes: dict = {}
            success = False
            try:
                from datetime import UTC, datetime

                from actingweb.peer_permissions import (
                    SENDER_TIMESTAMP_KEY,
                    PeerPermissions,
                    _parsed_time,
                    detect_permission_changes,
                    get_peer_permission_store,
                    normalize_property_permission,
                )

                perm_data = params.get("data", {})
                timestamp, refusal = self._accepted_permission_timestamp(
                    params.get("timestamp"), granting_actor_id
                )
                if timestamp is None:
                    self.response.set_status(400, refusal)
                    return

                peer_perms = PeerPermissions(
                    actor_id=actor_id,
                    peer_id=granting_actor_id,
                    properties=normalize_property_permission(
                        perm_data.get("properties")
                    ),
                    methods=perm_data.get("methods"),
                    actions=perm_data.get("actions"),
                    tools=perm_data.get("tools"),
                    resources=perm_data.get("resources"),
                    prompts=perm_data.get("prompts"),
                    # This receiver's clock, as a copy fetched by query has:
                    # the store orders every copy by it.
                    fetched_at=datetime.now(UTC).isoformat(),
                    # The sender's own timestamp orders its callbacks among
                    # themselves (its clock, compared only with itself).
                    extra_attributes=(
                        {SENDER_TIMESTAMP_KEY: timestamp}
                        if params.get("timestamp") is not None
                        else {}
                    ),
                )

                store = get_peer_permission_store(myself.config)
                current = peer_perms.extra_attributes.get(SENDER_TIMESTAMP_KEY)

                # Read, decide, delete, then store only if the row is still
                # the one read: two callbacks handled at once (a grant and its
                # revocation, say) never both win, and the loser decides again
                # against the winner's row. What a losing attempt deleted and
                # the copy finally stored still grants is fetched again from
                # the granting peer (best effort; a failure is logged).
                deleted: list[str] = []
                for _attempt in range(PERMISSION_STORE_ATTEMPTS):
                    expected, old_permissions = store.read_stored_permissions(
                        actor_id, granting_actor_id
                    )

                    # A callback older, by the sender's clock, than the
                    # sender's last stored callback changes nothing: no
                    # deletion of revoked data, no sync, no hook. Only
                    # callbacks are compared, each by its sender's own clock
                    # (a copy fetched by query keeps the last callback's), so
                    # a slow sender's next callback is never taken for older.
                    previous = (
                        (old_permissions.extra_attributes or {}).get(
                            SENDER_TIMESTAMP_KEY
                        )
                        if old_permissions
                        else None
                    )
                    if (
                        isinstance(previous, str)
                        and isinstance(current, str)
                        and _parsed_time(current) < _parsed_time(previous)
                    ):
                        logger.info(
                            f"Ignored a permission callback from {granting_actor_id} "
                            f"older than its last one ({current} < {previous})"
                        )
                        if (
                            old_permissions is None
                            or old_permissions.properties != peer_perms.properties
                        ):
                            # Two sender instances with skewed clocks can make
                            # a revocation look older than the grant before
                            # it: the peer's current permissions decide.
                            self._reconcile_with_granting_peer(
                                myself, actor_interface, actor_id, granting_actor_id
                            )
                            # Restore against the copy the reconcile left.
                            _, old_permissions = store.read_stored_permissions(
                                actor_id, granting_actor_id
                            )
                        self._sync_permitted_patterns(
                            myself,
                            actor_interface,
                            granting_actor_id,
                            _still_granted(old_permissions, deleted),
                        )
                        self.response.set_status(204, "No Content")
                        return

                    permission_changes = detect_permission_changes(
                        old_permissions, peer_perms
                    )

                    # Delete the revoked peer data first, strictly, then store
                    # the new permissions: a fault answers 503 with the old
                    # permissions still stored, so the retried callback sees
                    # the revocation again and finishes the deletion.
                    deleted.extend(
                        self._clean_replica(
                            myself,
                            actor_interface,
                            granting_actor_id,
                            old_permissions,
                            peer_perms,
                            permission_changes,
                        )
                    )

                    # A callback without a timestamp keeps the last one's, so
                    # a later resend of an older callback stays older.
                    to_store = peer_perms
                    if current is None and isinstance(previous, str):
                        to_store = dataclasses.replace(
                            peer_perms,
                            extra_attributes={
                                **peer_perms.extra_attributes,
                                SENDER_TIMESTAMP_KEY: previous,
                            },
                        )
                    success = store.replace_permissions(to_store, expected)
                    if success:
                        break
                else:
                    # Concurrent writers won every time (a fault raises
                    # DbError in replace_permissions, with the row read still
                    # stored, so the resend repeats this revocation). The
                    # sender resends (503) and decides again; what was deleted
                    # and the copy now stored grants is fetched meanwhile.
                    _, stored_now = store.read_stored_permissions(
                        actor_id, granting_actor_id
                    )
                    self._sync_permitted_patterns(
                        myself,
                        actor_interface,
                        granting_actor_id,
                        _still_granted(stored_now, deleted),
                    )
                    logger.warning(
                        f"A permission callback from {granting_actor_id} lost "
                        f"{PERMISSION_STORE_ATTEMPTS} concurrent writes in a row; "
                        "answered 503 for the sender to resend"
                    )
                    self.response.set_status(503, "Service Unavailable")
                    self.response.headers["Retry-After"] = "1"
                    return

                logger.debug(
                    f"Stored permission callback from {granting_actor_id} "
                    f"for actor {actor_id}: success={success}, "
                    f"has_properties={peer_perms.properties is not None}"
                )

                # Fetch what was newly granted, and what an earlier, losing
                # attempt deleted that the stored copy grants, with an
                # incremental sync (only those patterns).
                to_sync = list(
                    dict.fromkeys(
                        [
                            *permission_changes.get("granted_patterns", []),
                            *_still_granted(peer_perms, deleted),
                        ]
                    )
                )
                self._sync_permitted_patterns(
                    myself, actor_interface, granting_actor_id, to_sync
                )

            except DbError:
                raise
            except Exception as e:
                # A 503, not a 500: the sender resends only a 503, and a
                # failed deletion of revoked data must be retried (the
                # permissions were not stored, so the resend sees the
                # revocation again).
                logger.error(f"Error storing permission callback: {e}")
                self.response.set_status(503, "Service Unavailable")
                self.response.headers["Retry-After"] = "1"
                return

            # Execute permission callback hook for app-specific handling, only
            # for an update the store accepted (an older one is ignored).
            if self.hooks and success:
                hook_data = params.copy()
                hook_data["granting_actor_id"] = granting_actor_id
                hook_data["method"] = method
                hook_data["permission_changes"] = permission_changes
                self.hooks.execute_callback_hooks(
                    "permissions", actor_interface, hook_data
                )

            self.response.set_status(204, "No Content")
            return

        if path[0] == "subscriptions":
            segments = self._peer_segments(path, 2)
            if segments is None:
                return
            peerid, subid = segments

            # Only the publisher the path names, before the subscription is
            # looked up, so another caller cannot tell a real id from an
            # unknown one.
            if not check.check_authorisation(
                path="callbacks",
                subpath="subscriptions",
                method=method,
                peerid=peerid,
                path_peer=peerid,
                peer_caller_only=True,
            ):
                if self.response:
                    self.response.set_status(403, "Forbidden")
                return

            # Use developer API to get callback subscription
            actor_interface = self._get_actor_interface(myself)
            if not actor_interface:
                self.response.set_status(404, "Not found")
                return

            # Only a subscription this actor made (callback true): a peer
            # cannot post to its publisher under its own subscription id.
            sub_info = actor_interface.subscriptions.get_callback_subscription(
                peer_id=peerid, subscription_id=subid
            )
            if sub_info:
                # Convert to dict for hook compatibility
                sub = sub_info.to_dict()
                logger.debug(f"Found subscription {subid} for peer {peerid}")
                try:
                    body: str | bytes | None = self.request.body
                    if body is None:
                        body_str = "{}"
                    elif isinstance(body, bytes):
                        body_str = body.decode("utf-8", "ignore")
                    else:
                        body_str = body
                    params = json.loads(body_str)
                except (TypeError, ValueError, KeyError, RecursionError):
                    self.response.set_status(400, "Error in json body")
                    return
                if not isinstance(params, dict):
                    self.response.set_status(400, "Error in json body")
                    return
                callback_type = params.get("type", "diff")
                if callback_type not in ACCEPTED_SUBSCRIPTION_CALLBACK_TYPES:
                    logger.warning(
                        f"Refused subscription callback from {peerid} for {subid}: "
                        f"type {callback_type!r} is not diff or resync"
                    )
                    self.response.set_status(400, "Unsupported callback type")
                    return

                # Process subscription callback internally FIRST (if configured)
                # Check if subscription processing is enabled
                subscription_config = getattr(
                    myself.config, "_subscription_config", None
                )

                result = False
                if (
                    subscription_config
                    and subscription_config.enabled
                    and subscription_config.auto_sequence
                ):
                    # Internal library processing: CallbackProcessor + RemotePeerStore
                    # Hooks are invoked inside the internal handler after validation
                    result = self._process_subscription_callback_internal(
                        actor_interface=actor_interface,
                        peer_id=peerid,
                        subscription_id=subid,
                        subscription=sub,
                        params=params,
                        config=subscription_config,
                    )
                elif self.hooks:
                    # Legacy fallback: just invoke user hooks directly (no internal processing)
                    hook_data = params.copy()
                    hook_data.update({"subscription": sub, "peerid": peerid})
                    hook_result = self.hooks.execute_callback_hooks(
                        "subscription", actor_interface, hook_data
                    )
                    result = bool(hook_result) if hook_result is not None else False
                    # @app.subscription_hook registers here; nothing previously
                    # invoked it (see hooks.py:execute_subscription_hooks).
                    subscription_hook_result = self.hooks.execute_subscription_hooks(
                        actor_interface, sub, peerid, params.get("data", {})
                    )
                    result = result or subscription_hook_result

                if result:
                    self.response.set_status(204, "Found")
                elif getattr(self, "_callback_retry_later", False):
                    from ..constants import CALLBACK_IN_PROGRESS_CODE, ERROR_CODE_HEADER

                    self.response.headers["Retry-After"] = "5"
                    if getattr(self, "_callback_in_progress", False):
                        self.response.headers[ERROR_CODE_HEADER] = (
                            CALLBACK_IN_PROGRESS_CODE
                        )
                    self.response.set_status(503, "Callback not processed yet")
                else:
                    self.response.set_status(400, "Processing error")
                return
            self.response.set_status(403, "Forbidden")
            return
        if self._refuse_reserved_name(name):
            return
        if not auth_result.authorize(method, "callbacks", name):
            return
        if self._refuse_unhandled_name(name):
            return
        # Execute callback hook for POST
        hook_result = None
        if self.hooks:
            actor_interface = self._get_actor_interface(myself)
            if actor_interface:
                hook_data = self._request_hook_data(
                    self._raw_body(), method, anonymous=False
                )
                hook_result = self.hooks.execute_callback_hooks(
                    name, actor_interface, hook_data
                )

        if hook_result is not None:
            if self.response:
                self.response.set_status(200, "OK")
                self.response.headers["Content-Type"] = "application/json"
                self.response.write(json.dumps(hook_result))
        else:
            self.response.set_status(403, "Forbidden")

    def _accepted_permission_timestamp(
        self, value: Any, granting_actor_id: str
    ) -> tuple[str | None, str]:
        """The ``fetched_at`` to store for a permission callback, or None and
        the reason it is refused (the caller answers 400).

        The sender's own timestamp, in UTC, so updates keep the sender's
        order even when they arrive out of order; absent, it is now. A
        timestamp more than ``PERMISSION_TIMESTAMP_SKEW`` ahead of this
        receiver's clock is refused: stored, it would make every later
        update look older and be ignored."""
        from datetime import UTC, datetime

        now = datetime.now(UTC)
        if value is None:
            return now.isoformat(), ""
        if not isinstance(value, str):
            return None, "Invalid timestamp"
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=UTC)
            parsed = parsed.astimezone(UTC)
        except (ValueError, OverflowError):
            return None, "Invalid timestamp"
        if parsed > now + PERMISSION_TIMESTAMP_SKEW:
            logger.warning(
                f"Refused a permission callback from {granting_actor_id}: its "
                f"timestamp {parsed.isoformat()} is more than "
                f"{int(PERMISSION_TIMESTAMP_SKEW.total_seconds())} s ahead of this "
                f"receiver's clock ({now.isoformat()}); check the sender's clock"
            )
            return None, "Timestamp in the future"
        return parsed.isoformat(), ""

    def _tell_subscription_hooks(
        self,
        config: "SubscriptionProcessingConfig",
        actor_interface: Any,
        peer_id: str,
        subscription_id: str,
        subscription: dict[str, Any],
        data: Any,
        sequence: int,
        callback_type: str,
    ) -> bool:
        """Tell the application's hooks one applied change: the
        subscription data hooks, then the legacy ``subscription`` callback
        hook. False, and no hook told, for a whole properties target whose
        data is not an object (malformed; not stored either)."""
        target = subscription.get("target", "properties")
        if (
            target == "properties"
            and not subscription.get("subtarget")
            and not isinstance(data, dict)
        ):
            # A whole properties target's callback is a set of keys: a
            # malformed one is not stored (see RemotePeerStore) and reaches
            # none of the hooks (target, wildcard or legacy), which read it
            # as an object. Another target's hooks get what the publisher
            # sent.
            logger.warning(
                f"Callback from {peer_id} for {subscription_id}: the data of a "
                "whole properties target is not an object; not passed to the "
                "hooks"
            )
            return False
        run_subscription_data_hooks(
            config,
            actor_interface,
            peer_id,
            target,
            data,
            sequence,
            callback_type,
        )
        # Legacy callback hooks (for backward compatibility)
        if self.hooks:
            self.hooks.execute_callback_hooks(
                "subscription",
                actor_interface,
                {
                    "peerid": peer_id,
                    "subscription": subscription,
                    "data": data,
                    "sequence": sequence,
                    "type": callback_type,
                },
            )
        return True

    def _process_subscription_callback_internal(
        self,
        actor_interface: "ActorInterface",
        peer_id: str,
        subscription_id: str,
        subscription: dict,
        params: dict,
        config: "SubscriptionProcessingConfig",
    ) -> bool:
        """
        Process subscription callback through CallbackProcessor (internal library logic).

        This is the internal processing that happens BEFORE user hooks are invoked.
        It handles sequence validation, gap detection, deduplication, storage, and
        sequence number updates.

        Args:
            actor_interface: ActorInterface for the receiving actor
            peer_id: ID of the peer sending the callback
            subscription_id: ID of the subscription
            subscription: Subscription info dict
            params: Parsed callback request body
            config: Subscription processing configuration

        Returns:
            True if processed successfully, False otherwise
        """
        from actingweb.callback_processor import (
            CallbackProcessor,
            CallbackType,
            ProcessResult,
        )
        from actingweb.remote_storage import RemotePeerStore

        if not config.enabled:
            return False

        # Extract callback data
        # Check for callbacks with URL but no data (per ActingWeb spec v1.4)
        # This handles both:
        # 1. Low-granularity callbacks (granularity="low", url, no type)
        # 2. Resync callbacks (type="resync", url, no data)
        callback_url = params.get("url")
        callback_data = params.get("data")
        callback_type = params.get("type", "diff")

        # Track if we need to send PUT acknowledgment after processing
        # Per ActingWeb spec: high-granularity with data in body → 204 clears diff
        # But low-granularity/resync with URL only → must send PUT to acknowledge
        fetched_from_url = bool(callback_url and not callback_data)

        if "data" in params and callback_type != "resync":
            carried_seq = params.get("sequence")
            if not isinstance(carried_seq, int) or isinstance(carried_seq, bool):
                # A diff with data and no sequence (4.0, specification 1.5):
                # 400, as a low-granularity one without a sequence is; it was
                # taken as sequence 0, a duplicate, and dropped with 204.
                logger.warning(
                    f"Callback from {peer_id} for {subscription_id}: data "
                    "without an integer sequence"
                )
                return False

        from ..interface.subscription_manager import rebuilds_for

        sub_target = subscription.get("target", "properties")
        # The legacy ``subscription`` callback hook hears a rebuild's
        # baseline on this path too (not on a poll's).
        legacy_hook = bool(self.hooks and self.hooks.has_callback_hook("subscription"))
        if callback_type != "resync" and (
            legacy_hook or rebuilds_for(config, sub_target)
        ):
            # An owed rebuild that is due runs on the next callback, whatever
            # its sequence (4.0): after a resync whose fetch failed, the
            # next diff arrives behind a gap and would otherwise wait. The
            # baseline is read after the publisher stored this callback's
            # change, so the rebuild carries it. Also without a replica when
            # a hook hears it: a behind poll's failed rebuild, or a resync
            # whose fetch failed, left it owed.
            from ..interface.subscription_manager import SubscriptionManager

            mgr = SubscriptionManager(actor_interface._core_actor)  # noqa: SLF001
            if mgr._rebuild_owed_and_due(  # noqa: SLF001
                peer_id,
                subscription_id,
                config,
                target=sub_target,
                told_elsewhere=legacy_hook,
            ):
                rebuilt = mgr.rebuild_subscription(
                    peer_id, subscription_id, config=config
                )
                if rebuilt.success:
                    # The hooks are told the baseline that answered for this
                    # callback, as a resync, once the rebuild settled (4.0,
                    # verification B1: no hook saw this callback's change),
                    # unless another subscription's replica covers it: that
                    # subscription's callbacks tell the same change.
                    if rebuilt.baseline_skipped:
                        return True
                    self._tell_subscription_hooks(
                        config,
                        actor_interface,
                        peer_id,
                        subscription_id,
                        subscription,
                        rebuilt.baseline,
                        rebuilt.final_sequence,
                        "resync",
                    )
                    return True
                self._callback_retry_later = True
                return False

        if fetched_from_url and callback_type != "resync":
            fetched_seq = params.get("sequence")
            if not isinstance(fetched_seq, int) or isinstance(fetched_seq, bool):
                logger.warning(
                    f"Callback from {peer_id} for {subscription_id}: "
                    "the sequence is not an integer"
                )
                return False
            # Decide a duplicate or an in-progress sequence before the fetch:
            # the publisher deletes a low-granularity diff when it is fetched,
            # so a redelivery of an applied sequence would find it gone (and
            # answer 503 for ever), and a delivery inside a live claim would
            # consume it before learning it must not process it.
            early = CallbackProcessor(
                actor_interface,
                gap_timeout_seconds=config.gap_timeout_seconds,
                max_pending=config.max_pending,
            ).precheck(peer_id, subscription_id, fetched_seq)
            if early == ProcessResult.DUPLICATE:
                return True
            if early == ProcessResult.IN_PROGRESS:
                self._callback_in_progress = True
                self._callback_retry_later = True
                return False

        if callback_url and not callback_data:
            # Need to fetch data from URL
            fetch_type = (
                callback_type if callback_type == "resync" else "low-granularity"
            )
            logger.debug(
                f"{fetch_type.capitalize()} callback, fetching data from {callback_url}"
            )

            if callback_type == "resync":
                # Resync callback - use shared baseline fetch method for consistency
                # This ensures proper handling of ?metadata=true and property list transformations
                # At the stored subscription's level, not the body's (4.0):
                # the fetch and the sweep after it have one scope.
                target = subscription.get("target") or params.get(
                    "target", "properties"
                )
                subtarget = subscription.get("subtarget") or None
                resource = subscription.get("resource") or None

                try:
                    # Use SubscriptionManager's baseline fetch helper
                    # This handles metadata expansion, property list transformations, etc.
                    # A replica already holding the subtarget as a list needs
                    # no probe to read an array as that list's items (a list
                    # turned scalar is caught by its next diff, out of step).
                    known_list = bool(
                        target == "properties"
                        and subtarget
                        and not resource
                        and RemotePeerStore(
                            actor_interface, peer_id, validate_peer_id=False
                        )._list_exists(subtarget)  # noqa: SLF001
                    )
                    callback_data = (
                        actor_interface.subscriptions._fetch_and_transform_baseline(
                            peer_id=peer_id,
                            target=target,
                            subtarget=subtarget,
                            resource=resource,
                            known_list=known_list,
                        )
                    )
                    if callback_data is not None:
                        # A list's items arrive wrapped as a list by the fetch
                        # (it asks the publisher); a bare array is a scalar's.
                        logger.debug(
                            f"Fetched resync baseline for {target}"
                            f"{f'/{subtarget}' if subtarget else ''}: "
                            f"{len(callback_data) if isinstance(callback_data, dict | list | str) else 1} "
                            f"{'keys' if isinstance(callback_data, dict) else 'items'}"
                        )
                    else:
                        # A failed fetch (4.0): not applied as an empty
                        # baseline. 503 with Retry-After, the sequence not
                        # written, and the rebuild owed so the next callback
                        # or sync rebuilds the replica.
                        logger.warning(f"Failed to fetch resync baseline for {target}")
                        self._resync_fetch_failed(
                            actor_interface,
                            peer_id,
                            subscription_id,
                            owe=self._hears_a_rebuild(config, target),
                        )
                        return False
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error fetching resync baseline: {e}")
                    self._resync_fetch_failed(
                        actor_interface,
                        peer_id,
                        subscription_id,
                        owe=self._hears_a_rebuild(config, target),
                    )
                    return False
            else:
                # Low-granularity diff callback - fetch from subscription diff endpoint
                try:
                    import httpx

                    from actingweb.trust import Trust

                    # Get trust relationship for authentication
                    trust = Trust(
                        actor_id=actor_interface._core_actor.id,
                        peerid=peer_id,
                        config=actor_interface._core_actor.config,
                    )
                    trust_data = trust.get()
                    secret = trust_data.get("secret", "") if trust_data else ""
                    baseuri = trust_data.get("baseuri", "") if trust_data else ""
                    if not baseuri:
                        logger.warning(
                            f"Cannot fetch the low-granularity diff from {peer_id}: "
                            "the trust has no base URI"
                        )
                        self._callback_retry_later = True
                        return False
                    # The stored base URI, never the body's url (the bearer
                    # goes with the request).
                    fetch_url = low_granularity_fetch_url(
                        baseuri,
                        actor_interface._core_actor.id or "",
                        subscription_id,
                        params["sequence"],
                    )

                    with httpx.Client(timeout=10.0) as client:
                        response = client.get(
                            fetch_url,
                            headers={
                                "Authorization": f"Bearer {secret}",
                            },
                        )
                    if response.status_code == 200:
                        url_data = response.json()
                        # Low-granularity: URL points to subscription diff endpoint
                        # Response is a single diff object: {"data": {...}, "sequence": N, ...}
                        callback_data = url_data.get("data", {})
                        logger.debug(
                            "Fetched low-granularity data: "
                            f"{len(callback_data) if isinstance(callback_data, dict | list | str) else 1} "
                            f"{'keys' if isinstance(callback_data, dict) else 'items'}"
                        )
                    else:
                        # Not an empty diff: the data is unknown (another
                        # delivery's GET may have taken it). Answer 503 and
                        # process nothing, so the sequence does not advance
                        # past data that was never applied.
                        logger.warning(
                            f"Failed to fetch low-granularity data from {peer_id}'s "
                            f"stored base URI: {response.status_code} (if the peer "
                            "moved, update the trust's base URI)"
                        )
                        self._callback_retry_later = True
                        return False
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error fetching low-granularity callback data: {e}")
                    self._callback_retry_later = True
                    return False
        elif callback_data is None:
            # Only a missing body is empty: a subtarget's value may be falsy
            # (0, false, and "" which deletes it).
            callback_data = {}

        if (
            not subscription.get("subtarget")
            and not isinstance(callback_data, dict)
            and not callback_data
        ):
            # A target-level "" is everything deleted (DELETE /properties):
            # an empty set of keys, as before 4.0.
            callback_data = {}

        sequence = params.get("sequence", 0)

        logger.debug(
            f"Processing subscription callback: peer={peer_id}, "
            f"sub={subscription_id}, seq={sequence}, type={callback_type}"
        )

        try:
            # Create processor
            processor = CallbackProcessor(
                actor_interface,
                gap_timeout_seconds=config.gap_timeout_seconds,
                max_pending=config.max_pending,
            )

            # Define handler for processed callbacks
            def handler(cb):
                """Handler invoked by CallbackProcessor after validation."""
                # Auto-storage: store data in RemotePeerStore, at the
                # subscription's level. A list diff the replica cannot apply
                # is reported to the processor after the hooks (it does not
                # raise: the hooks below run as for any callback).
                out_of_step = None
                if config.auto_storage:
                    store = RemotePeerStore(
                        actor_interface, peer_id, validate_peer_id=False
                    )
                    level = {
                        "subtarget": subscription.get("subtarget") or None,
                        "resource": subscription.get("resource") or None,
                        "target": subscription.get("target") or "properties",
                    }
                    if cb.callback_type == CallbackType.RESYNC:
                        applied = store.apply_resync_data(cb.data, **level)
                        if not applied.failed and not self._sweep_after_resync(
                            processor,
                            store,
                            peer_id,
                            subscription_id,
                            level,
                            cb.data,
                            applied,
                        ):
                            # Inside the rebuild interval: applied without the
                            # sweep, and the rebuild stays owed (it sweeps).
                            out_of_step = {
                                "list": "",
                                "operation": "resync",
                                "why": "the sweep waits for the rebuild interval",
                            }
                        # A baseline settles an owed rebuild only when every
                        # entry was stored and it carried each list owed
                        # (one it lacks may be stale); otherwise it stays
                        # owed and the rebuild deletes what is stale.
                        owed = processor.rebuild_state(peer_id, subscription_id)[
                            "lists"
                        ]
                        missing = [n for n in owed if n not in applied]
                        if not applied.skipped and (applied.failed or missing):
                            out_of_step = {
                                "list": (applied.failed or missing)[0],
                                "operation": "resync",
                                "why": "the baseline did not settle the replica",
                            }
                    else:
                        applied = store.apply_callback_data(cb.data, **level)
                        out_of_step = applied.out_of_step

                if not self._tell_subscription_hooks(
                    config,
                    actor_interface,
                    peer_id,
                    subscription_id,
                    subscription,
                    cb.data,
                    cb.sequence,
                    cb.callback_type.value,
                ):
                    cb.out_of_step = out_of_step
                    return

                cb.out_of_step = out_of_step

            # Process through CallbackProcessor
            result = processor.process_callback_sync(
                peer_id=peer_id,
                subscription_id=subscription_id,
                sequence=sequence,
                data=callback_data,
                callback_type=callback_type,
                handler=handler,
            )

            # Accept PENDING and RESYNC_TRIGGERED as success
            # PENDING: callback queued due to sequence gap (waiting for missing callbacks)
            # RESYNC_TRIGGERED: gap timeout exceeded, subscriber needs to sync from publisher
            # Per ActingWeb protocol, receiver handles gaps via polling, sender should not retry
            success = result in (
                ProcessResult.PROCESSED,
                ProcessResult.DUPLICATE,
                ProcessResult.PENDING,
                ProcessResult.RESYNC_TRIGGERED,
                ProcessResult.REBUILD,
            )
            # Another delivery of this sequence is still running its handler:
            # answer 503, not 204. A publisher that deletes a diff on 204 (as
            # the protocol allows) then keeps it in case that delivery fails.
            # This library's publisher keeps a high-granularity diff until a
            # poll or an acknowledgement clears it, so a poll (which stops at
            # an in-progress sequence) or a gap resync brings it back; a
            # low-granularity diff is deleted by the subscriber's own fetch.
            self._callback_in_progress = result == ProcessResult.IN_PROGRESS
            self._callback_retry_later = self._callback_in_progress

            if success:
                logger.debug(
                    f"Subscription callback processed: peer={peer_id}, "
                    f"sub={subscription_id}, seq={sequence}, result={result.value}"
                )
            else:
                logger.warning(
                    f"Subscription callback rejected: peer={peer_id}, "
                    f"sub={subscription_id}, seq={sequence}, result={result.value}"
                )

            # Send PUT acknowledgment for low-granularity callbacks only
            # Per ActingWeb spec:
            # - High-granularity (data in body) → 204 auto-clears diff
            # - Low-granularity (URL only) → must send PUT to clear diff
            # - Resync (type="resync") → 204 means accepted baseline resync, NO diff to clear
            if (
                result == ProcessResult.PROCESSED
                and fetched_from_url
                and callback_type != "resync"
            ):
                logger.debug(
                    f"Sending PUT acknowledgment for low-granularity callback "
                    f"seq={sequence} to {peer_id}"
                )
                try:
                    from ..aw_proxy import AwProxy

                    # Create proxy to send PUT acknowledgment to peer
                    peer_target = {
                        "id": actor_interface._core_actor.id,
                        "peerid": peer_id,
                        "passphrase": None,
                    }
                    proxy = AwProxy(
                        peer_target=peer_target,
                        config=actor_interface._core_actor.config,
                    )
                    if proxy.trust:
                        # PUT /subscriptions/{our_actor_id}/{subscription_id} {"sequence": N}
                        path = f"subscriptions/{actor_interface._core_actor.id}/{subscription_id}"
                        ack_response = proxy.change_resource(
                            path=path, params={"sequence": sequence}
                        )
                        if ack_response is None or "error" in (ack_response or {}):
                            status = proxy.last_response_code
                            log = logger.error if status == 403 else logger.warning
                            log(
                                f"Failed to send PUT acknowledgment to {peer_id} "
                                f"for subscription {subscription_id} seq={sequence}: "
                                f"{status}"
                                + (
                                    " (refused: the publisher's access rows must "
                                    "admit PUT on subscriptions/<id>/<subid>)"
                                    if status == 403
                                    else ""
                                )
                            )
                        else:
                            logger.debug(
                                f"Successfully acknowledged low-granularity callback "
                                f"seq={sequence} to {peer_id}, diff cleared on publisher"
                            )
                except Exception as e:  # folds DbError: ack after the callback was applied; the publisher keeps the diff for the next poll
                    logger.error(
                        f"Error sending PUT acknowledgment to {peer_id}: {e}",
                        exc_info=True,
                    )

            # A list diff the replica could not apply, and a rebuild is due:
            # replace the replica from a baseline (never sync_subscription(),
            # which would apply the retained diffs again first).
            if result == ProcessResult.REBUILD:
                self._run_rebuild_answer(
                    config, actor_interface, peer_id, subscription_id, subscription
                )

            # If resync was triggered, actively sync from publisher to resolve gap
            if result == ProcessResult.RESYNC_TRIGGERED:
                logger.info(
                    f"Gap timeout triggered resync for {peer_id}:{subscription_id}, "
                    f"initiating sync from publisher"
                )
                try:
                    from ..interface.subscription_manager import SubscriptionManager

                    mgr = SubscriptionManager(actor_interface._core_actor)
                    # With the application's configuration (4.0): its data
                    # hooks run for each change the poll applies.
                    sync_result = mgr.sync_subscription(
                        peer_id, subscription_id, config=config
                    )
                    if sync_result.success:
                        logger.info(
                            f"Resync completed: {sync_result.diffs_processed} diffs, "
                            f"sequence now at {sync_result.final_sequence}"
                        )
                        if (
                            isinstance(sequence, int)
                            and sync_result.final_sequence < sequence
                        ):
                            # The poll did not bring the change that triggered
                            # it (4.0: it was dropped): apply it now. A
                            # REBUILD answer is run as on first delivery.
                            replayed = processor.process_callback_sync(
                                peer_id=peer_id,
                                subscription_id=subscription_id,
                                sequence=sequence,
                                data=callback_data,
                                callback_type=callback_type,
                                handler=handler,
                            )
                            if replayed == ProcessResult.REBUILD:
                                self._run_rebuild_answer(
                                    config,
                                    actor_interface,
                                    peer_id,
                                    subscription_id,
                                    subscription,
                                )
                    else:
                        logger.warning(
                            f"Resync failed: {sync_result.error or 'unknown error'}"
                        )
                except DbError:
                    raise
                except Exception as e:
                    logger.error(f"Error during automatic resync: {e}", exc_info=True)

            return success

        except DbError:
            raise
        except Exception as e:
            logger.error(
                f"Error processing subscription callback: peer={peer_id}, "
                f"sub={subscription_id}, seq={sequence}, error={e}",
                exc_info=True,
            )
            return False

    def _reconcile_with_granting_peer(
        self,
        myself: Any,
        actor_interface: "ActorInterface",
        actor_id: str,
        peer_id: str,
    ) -> None:
        """An ignored callback would have revoked part of the stored copy:
        ask the peer for its current permissions (synchronously, before the
        callback is answered), delete what they revoke (when
        ``auto_delete_on_revocation`` is on), then store them, in the order
        the callback's own path uses. A storage fault raises ``DbError`` (the
        callback answers 503 and its resend repeats this); a newer copy stored
        meanwhile wins, and what it still grants of the deleted data is
        fetched again. A peer that does not answer is logged."""
        from actingweb.peer_permissions import (
            _parsed_time,
            detect_permission_changes,
            fetch_peer_permissions,
            get_peer_permission_store,
        )

        logger.warning(
            f"A permission callback from {peer_id} that revokes access was older "
            "than the last one (sender clocks may differ); asking the peer for "
            "its current permissions"
        )
        try:
            fetched = fetch_peer_permissions(actor_id, peer_id, myself.config)
        except DbError:
            raise
        except Exception as e:
            logger.warning(f"Could not ask {peer_id} for its permissions: {e}")
            return
        if fetched.fetch_error:
            logger.warning(
                f"Could not ask {peer_id} for its permissions: {fetched.fetch_error}"
            )
            return
        store = get_peer_permission_store(myself.config)
        _, stored = store.read_stored_permissions(actor_id, peer_id)
        changes = detect_permission_changes(stored, fetched)
        revoked = self._clean_replica(
            myself, actor_interface, peer_id, stored, fetched, changes
        )
        if store.store_permissions(fetched):
            return
        _, now = store.read_stored_permissions(actor_id, peer_id)
        try:
            newer = bool(
                now
                and now.fetched_at
                and fetched.fetched_at
                and _parsed_time(now.fetched_at) > _parsed_time(fetched.fetched_at)
            )
        except (TypeError, ValueError):
            newer = False
        if not newer:
            # Refused for another reason (the answer did not validate, or
            # every attempt lost): the deletion stands, nothing is restored.
            logger.warning(
                f"The permissions {peer_id} answered were not stored; the "
                "revoked data stays deleted"
            )
            return
        # A newer copy was stored meanwhile: it decides, and what it still
        # grants of the data just deleted is fetched again.
        logger.info(
            f"A newer permission copy for {peer_id} was stored during the "
            "reconcile; it is kept"
        )
        self._sync_permitted_patterns(
            myself, actor_interface, peer_id, _still_granted(now, revoked)
        )

    def _sync_permitted_patterns(
        self,
        myself: Any,
        actor_interface: "ActorInterface",
        peer_id: str,
        patterns: list[str],
    ) -> None:
        """Fetch ``patterns`` from the granting peer (an incremental sync),
        when subscription processing stores peer data. The peer answers by
        its current permissions, so a pattern it no longer grants fetches
        nothing. A failure is logged: the callback is already stored."""
        if not patterns:
            return
        subscription_config = getattr(myself.config, "_subscription_config", None)
        if not (
            subscription_config
            and subscription_config.enabled
            and subscription_config.auto_storage
        ):
            logger.debug(
                f"Skipping auto-sync for {peer_id} "
                f"(subscription processing not enabled or auto_storage disabled)"
            )
            return
        logger.info(f"Incremental sync for peer {peer_id}: {patterns}")
        try:
            self._incremental_sync_granted_properties(
                actor_interface=actor_interface,
                peer_id=peer_id,
                granted_patterns=patterns,
            )
            logger.info(
                f"Incremental sync completed for {peer_id}: "
                f"{len(patterns)} pattern(s) synced"
            )
        except Exception as sync_error:  # folds DbError: sync after the permissions were stored; a retried callback sees no new grant
            logger.error(
                f"Error during incremental sync for {peer_id}: {sync_error}",
                exc_info=True,
            )

    def _incremental_sync_granted_properties(
        self,
        actor_interface: "ActorInterface",
        peer_id: str,
        granted_patterns: list[str],
    ) -> None:
        """Fetch and store only the newly granted properties from a peer.

        Instead of doing a full sync_peer() (which refetches baseline, capabilities,
        and permissions), this method only fetches the specific properties that were
        just granted access to.

        Args:
            actor_interface: The actor interface for storage access
            peer_id: The peer who granted access
            granted_patterns: List of property patterns that were newly granted
        """
        from actingweb.aw_proxy import AwProxy
        from actingweb.remote_storage import RemotePeerStore

        if not granted_patterns:
            return

        # Get proxy to peer
        proxy = AwProxy(
            peer_target={
                "id": actor_interface._core_actor.id,
                "peerid": peer_id,
                "passphrase": None,
            },
            config=actor_interface._core_actor.config,
        )

        if not proxy.trust:
            logger.warning(f"Cannot fetch granted properties: no trust with {peer_id}")
            return

        remote_store = RemotePeerStore(actor_interface, peer_id, validate_peer_id=False)

        for pattern in granted_patterns:
            if _has_wildcard(pattern):
                # Wildcard pattern: fetch property list and filter
                self._fetch_wildcard_properties(
                    proxy, remote_store, peer_id, pattern, glob_match
                )
            else:
                # Exact property name: fetch directly
                self._fetch_single_property(proxy, remote_store, peer_id, pattern)

    def _fetch_single_property(
        self,
        proxy: "AwProxy",
        remote_store: "RemotePeerStore",
        peer_id: str,
        property_name: str,
    ) -> None:
        """Fetch a single property from a peer and store it.

        Handles both simple properties (stored as key-value) and list properties
        (stored via set_list with items array).
        """
        from datetime import UTC, datetime

        from actingweb.interface.subscription_manager import _subtarget_value

        try:
            response = proxy.get_resource(path=f"properties/{property_name}")

            if response is None or (isinstance(response, dict) and "error" in response):
                error_msg = (
                    response.get("error")
                    if isinstance(response, dict)
                    else "no response"
                )
                logger.warning(
                    f"Failed to fetch property {property_name} from {peer_id}: {error_msg}"
                )
                return
            # The baseline's decision (4.0): only the publisher's own 2xx
            # answer is the value; a redirect to another host (a login page
            # behind a proxy) is not, JSON or not.
            code = int(proxy.last_response_code or 0)
            if not 200 <= code <= 299 or proxy.last_response_redirected:
                logger.warning(
                    f"Fetch of property {property_name} from {peer_id} failed "
                    f"({code}{', redirected' if proxy.last_response_redirected else ''}); "
                    "nothing stored"
                )
                return
            if response == {}:
                # A body the proxy could not parse, an empty one, or {}:
                # text the publisher answered is the value, empty is no
                # value, anything else is not the publisher's answer.
                value = _subtarget_value(response, proxy, property_name)
                if value is None:
                    logger.warning(
                        f"Fetch of property {property_name} from {peer_id}: a "
                        "body that is not JSON and not the publisher's own "
                        "answer; nothing stored"
                    )
                    return
                if value == {property_name: ""}:
                    # Strict: a fault is not "no list". It raises before
                    # anything is deleted, so the replica keeps both and the
                    # sync logs the error, instead of leaving the list and
                    # reporting the value removed.
                    if property_name in remote_store.list_all_lists(strict=True):
                        remote_store.delete_list(property_name)
                    remote_store.delete_value(property_name)
                    logger.debug(
                        f"Property '{property_name}' from {peer_id} is empty; "
                        "replica value removed"
                    )
                    return
                response = value

            # Response could be:
            # 1. A list of items (for list properties): [{"data": ...}, ...]
            # 2. A dict with list markers: {"_list": True, "items": [...]}
            # 3. A simple dict value: {"value": "..."}
            if isinstance(response, list):
                # List property returned as array of items
                metadata = {
                    "source_actor": peer_id,
                    "source_property": property_name,
                    "synced_at": datetime.now(UTC).isoformat(),
                    "item_count": len(response),
                }
                remote_store.set_list(property_name, response, metadata=metadata)
                logger.debug(
                    f"Stored list property '{property_name}' from {peer_id}: "
                    f"{len(response)} items"
                )
            elif isinstance(response, dict) and response.get("_list") is True:
                # List property with flag-based format
                raw_items = response.get("items", [])
                items: list[dict[str, Any]] = (
                    raw_items if isinstance(raw_items, list) else []
                )
                metadata = {
                    "source_actor": peer_id,
                    "source_property": property_name,
                    "synced_at": datetime.now(UTC).isoformat(),
                    "item_count": len(items),
                }
                remote_store.set_list(property_name, items, metadata=metadata)
                logger.debug(
                    f"Stored list property '{property_name}' from {peer_id}: "
                    f"{len(items)} items"
                )
            elif isinstance(response, dict):
                # Simple property - store value
                remote_store.set_value(property_name, response)
                logger.debug(f"Stored property '{property_name}' from {peer_id}")
            elif isinstance(response, str | int | float | bool):
                # A value that is not an object: wrapped, as the receiver
                # stores one (4.0: dropped before, so a deleted string or
                # number was not restored).
                remote_store.set_value(property_name, {"value": response})
            else:
                logger.warning(
                    f"Unexpected response type for property {property_name} "
                    f"from {peer_id}: {type(response).__name__}"
                )
        except DbError:
            raise
        except Exception as e:
            logger.error(
                f"Error fetching property {property_name} from {peer_id}: {e}",
                exc_info=True,
            )

    def _fetch_wildcard_properties(
        self,
        proxy: "AwProxy",
        remote_store: "RemotePeerStore",
        peer_id: str,
        pattern: str,
        fnmatch_func: Callable[[str, str], bool],
    ) -> None:
        """Fetch properties matching a wildcard pattern from a peer."""
        try:
            # Fetch property list from peer
            response = proxy.get_resource(path="properties")

            if response is None or "error" in (response or {}):
                error_msg = (
                    response.get("error")
                    if isinstance(response, dict)
                    else "no response"
                )
                logger.warning(
                    f"Failed to fetch property list from {peer_id}: {error_msg}"
                )
                return

            if not isinstance(response, dict):
                return

            # Filter properties matching the pattern
            matching_props = [
                prop_name
                for prop_name in response.keys()
                if fnmatch_func(prop_name, pattern)
            ]

            logger.debug(
                f"Found {len(matching_props)} properties matching pattern '{pattern}' "
                f"on peer {peer_id}"
            )

            # Fetch each matching property
            for prop_name in matching_props:
                self._fetch_single_property(proxy, remote_store, peer_id, prop_name)

        except DbError:
            raise
        except Exception as e:
            logger.error(
                f"Error fetching wildcard properties '{pattern}' from {peer_id}: {e}",
                exc_info=True,
            )

    def _clean_replica(
        self,
        myself: Any,
        actor_interface: "ActorInterface",
        peer_id: str,
        old_grant: Any,
        new_grant: Any,
        permission_changes: dict[str, Any],
    ) -> list[str]:
        """With ``auto_delete_on_revocation`` on, delete from the peer's
        replica what ``new_grant`` no longer lets this actor read (see
        ``actingweb.replica_revocation``), and record it in
        ``permission_changes``: ``deleted_names`` (the names touched) and
        ``not_evaluated`` (why a grant could not be evaluated, else None).
        ``has_revocations`` stays the grant comparison, and is also true when
        the evaluation deletes a name (an exclusion added, ``read``
        dropped). A fault raises ``DbError`` (the callback answers 503 and is
        resent)."""
        from actingweb.remote_storage import RemotePeerStore
        from actingweb.replica_revocation import (
            NotEvaluated,
            apply_revoked,
            plan_cleanup,
        )

        permission_changes.setdefault("deleted_names", [])
        permission_changes.setdefault("not_evaluated", None)
        store = RemotePeerStore(actor_interface, peer_id, validate_peer_id=False)
        plan = plan_cleanup(myself.config, myself.id or "", store, old_grant, new_grant)
        if plan is None:
            return []
        if isinstance(plan, NotEvaluated):
            logger.warning(f"Revoked data of peer {peer_id} not deleted: {plan.why}")
            permission_changes["not_evaluated"] = plan.why
            return []
        deleted = apply_revoked(store, plan)
        permission_changes["deleted_names"] = deleted
        permission_changes["has_revocations"] = bool(
            permission_changes.get("has_revocations") or deleted
        )
        return deleted
