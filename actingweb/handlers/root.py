import json
import logging

from actingweb.constants import TRUSTEE_CREATOR
from actingweb.handlers import base_handler

from ..db.exceptions import DbError

logger = logging.getLogger(__name__)


class RootHandler(base_handler.BaseHandler):
    def _wants_html(self) -> bool:
        """Check if client prefers HTML response (browser)."""
        # Check Accept header - browsers typically send text/html
        # Use get_header() for case-insensitive lookup (FastAPI normalizes to lowercase)
        accept = self.request.get_header("Accept") or ""
        if "text/html" in accept:
            return True

        return False

    def get(self, actor_id):
        # A GET with a _method override changes state: refuse one a
        # page on another site started (see BaseHandler).
        if self._refuse_cross_site_override():
            return
        if self.request.get("_method") == "DELETE":
            self.delete(actor_id)
            return
        # Authenticate and authorize separately like DELETE method
        auth_result = self.authenticate_actor(actor_id, "")
        if not auth_result.success:
            # For browser requests, redirect to /login instead of returning auth error
            # This provides better UX than throwing users directly into OAuth flow
            if self._wants_html():
                # Build full URL for redirect - config.root includes protocol, host, and any base path
                full_login_url = f"{self.config.root.rstrip('/')}/login"
                self.response.set_redirect(full_login_url)
                self.response.headers["Location"] = full_login_url
                self.response.set_status(302, "Found")
            return  # Response already set (either our redirect or auth error)
        if not auth_result.authorize("GET", "/"):
            return  # Response already set
        myself = auth_result.actor

        # Content negotiation: redirect for browsers, JSON for API clients
        if self._wants_html():
            # Browser request - redirect based on config
            actor_id_str = myself.id or ""
            if self.config.ui:
                # Web UI enabled - redirect to /www
                redirect_path = self.config.actor_path(actor_id_str, "/www")
            else:
                # Web UI disabled - redirect to /app (for SPAs)
                redirect_path = self.config.actor_path(actor_id_str, "/app")

            if self.response:
                # Full URL for the redirect: the origin of config.root plus the
                # path, which already carries any base path (actor_path).
                from urllib.parse import urlsplit

                root_parts = urlsplit(self.config.root)
                full_redirect_url = (
                    f"{root_parts.scheme}://{root_parts.netloc}{redirect_path}"
                )
                self.response.set_redirect(full_redirect_url)
                self.response.headers["Location"] = full_redirect_url
                self.response.set_status(302, "Found")
            return

        # API client - return JSON
        pair = {
            "id": myself.id,
            "creator": myself.creator,
        }
        # The passphrase to the creator and the trustee only (4.0,
        # specification 1.5): a peer, an admin one included, could keep
        # trustee access with it after its trust was deleted.
        acl = getattr(auth_result.auth_obj, "acl", None)
        acl = acl if isinstance(acl, dict) else {}
        if not acl.get("peerid") and acl.get("relationship") in (
            "creator",
            TRUSTEE_CREATOR,
        ):
            pair["passphrase"] = myself.passphrase
        trustee_root = myself.store.trustee_root if myself.store else None
        if trustee_root and len(trustee_root) > 0:
            pair["trustee_root"] = trustee_root
        out = json.dumps(pair)
        if self.response:
            self.response.write(out)
        self.response.headers["Content-Type"] = "application/json"
        self.response.set_status(200)

    def delete(self, actor_id):
        # Alternative: more control with AuthResult
        auth_result = self.authenticate_actor(actor_id, "")
        if not auth_result.success:
            return  # Response already set
        if not auth_result.authorize("DELETE", "/"):
            return  # Response already set
        myself = auth_result.actor
        deleted_actor_id = myself.id

        if not deleted_actor_id:
            # AuthResult.success guarantees a non-None actor but not a
            # non-None id, and no tombstone can name an actor with none. This
            # release is about not having silent no-ops in this area, so say
            # so, and wipe it the old way.
            logger.error(
                "Authorized DELETE for an actor with no id; no deletion "
                "tombstone written. Late writes for it cannot be suppressed."
            )
            if self.hooks:
                actor_interface = self._get_actor_interface(myself)
                if actor_interface:
                    self.hooks.execute_lifecycle_hooks("actor_deleted", actor_interface)
            myself.delete()
            self.response.set_status(204)
            return

        # One finisher for every wipe (actingweb.deletion_finish): it reads
        # the trusts and subscriptions strictly first (a fault answers 503
        # with nothing written), writes the tombstone BEFORE actor_deleted
        # (that hook is where an application cancels an external
        # subscription, and the provider's callback can arrive while the
        # call is still in flight), fires actor_deleted while the actor's
        # data is still readable, revokes its tokens, wipes it with the row
        # last, and fires actor_deleted_complete after. A repeated DELETE
        # after a wipe that stopped part-way resumes it without firing
        # actor_deleted again; one that arrives while another request is
        # still wiping answers 503 with Retry-After (DeletionInProgress). An
        # unreadable tombstone store answers 503 too.
        #
        # With with_deferred_deletion() (4.2), or on a marker an earlier
        # begin wrote, the DELETE begins the deletion instead: the account is
        # closed, its address released and its tokens revoked, and the
        # application's worker wipes it (finish_deletion). Either way the
        # application's actor_delete_requested hooks are asked first, after
        # the strict reads and before anything is written: a refusal answers
        # 403 deletion_refused, any other exception from them a fixed 500.
        from ..db.exceptions import DeletionRefused
        from ..deletion import read_tombstone
        from ..deletion_finish import _resumable_unfinished, begin, finish_deletion
        from ..interface.integrations._errors import (
            deletion_hook_failed_answer,
            deletion_refused_answer,
        )

        deferred = bool(getattr(self.config, "deferred_deletion", False))
        if not deferred:
            _, marker = read_tombstone(deleted_actor_id, self.config)
            deferred = _resumable_unfinished(marker) and bool(
                (marker or {}).get("deferred")
            )
        try:
            if deferred:
                begin(myself, config=self.config, hooks=self.hooks)
            elif (
                finish_deletion(
                    myself,
                    config=self.config,
                    hooks=self.hooks,
                    origin="delete",
                )
                is None
            ):
                raise DbError("actor row delete", deleted_actor_id)
        except DeletionRefused as e:
            self._answer(*deletion_refused_answer(e.reason))
            return
        except DbError:
            raise
        except Exception as e:  # an actor_delete_requested hook's own fault
            try:
                _, after = read_tombstone(deleted_actor_id, self.config)
            except DbError:  # folds DbError: the hook's fault is what is answered
                after = None
            if _resumable_unfinished(after):
                # Not the hook: the deletion had begun (the account may be
                # closed) when this was raised; the framework's 500, not
                # "could not be started".
                raise
            logger.error(
                f"DELETE of actor {deleted_actor_id} not begun: {type(e).__name__}: {e}"
            )
            self._answer(*deletion_hook_failed_answer())
            return

        self.response.set_status(204)
        return

    def _answer(
        self, status: int, headers: dict[str, str], body: dict[str, str]
    ) -> None:
        self.response.set_status(status)
        for key, value in headers.items():
            self.response.headers[key] = value
        self.response.headers["Content-Type"] = "application/json"
        self.response.write(json.dumps(body))
