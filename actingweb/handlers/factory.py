import json
import logging
from typing import Any

from actingweb import actor
from actingweb.db.creator_rules import is_refused_from_callers, normalise_creator
from actingweb.db.exceptions import CreatorTaken
from actingweb.handlers import base_handler

logger = logging.getLogger(__name__)


class RootFactoryHandler(base_handler.BaseHandler):
    def _base_path(self) -> str:
        """Return the URL path prefix the app is mounted under, e.g. "/base" or "".

        Derived from ``config.root`` (which may be ``https://host/base/``) so the
        built-in factory templates keep working behind a path prefix.
        """
        try:
            from urllib.parse import urlparse

            if self.config and getattr(self.config, "root", None):
                return urlparse(self.config.root).path.rstrip("/")
        except (ValueError, AttributeError):
            pass
        return ""

    def _wants_json(self) -> bool:
        """Check if client prefers JSON response."""
        # Check Accept header (case-insensitively: FastAPI lowercases names)
        if "application/json" in self.request.get_header("Accept"):
            return True

        # Check format query parameter
        if self.request.get("format") == "json":
            return True

        return False

    def _get_json_config(self):
        """
        Return JSON configuration for SPAs doing user login.

        GET /?format=json or with Accept: application/json

        Returns JSON with:
        - oauth_enabled: Whether OAuth is configured
        - oauth_providers: List of available OAuth providers with URLs
        - spa_mode_supported: Always true
        - endpoints: OAuth endpoint URLs

        Note: Trust types are NOT included here because this endpoint is for
        user login/actor creation, not for MCP client authorization.
        For MCP authorization trust types, use /oauth/authorize which handles
        MCP client authorization flows.
        """
        from .oauth2_spa import SPA_PROMPT_VALUES

        base_url = f"{self.config.proto}{self.config.fqdn}"

        # Build OAuth provider list
        oauth_urls = {}
        oauth_providers = []
        oauth_enabled = False

        try:
            from actingweb.oauth2 import (
                create_oauth2_authenticator,
                get_provider_display_name,
            )

            providers_cfg = getattr(self.config, "oauth_providers", {})
            provider_names: list[str] = []
            if providers_cfg:
                provider_names = list(providers_cfg.keys())
            elif self.config.oauth and self.config.oauth.get("client_id"):
                provider_names = [getattr(self.config, "oauth2_provider", "google")]

            for prov_name in provider_names:
                auth = create_oauth2_authenticator(self.config, prov_name)
                if auth.is_enabled():
                    auth_url = auth.create_authorization_url()
                    oauth_urls[prov_name] = auth_url
                    oauth_providers.append(
                        {
                            "name": prov_name,
                            "display_name": get_provider_display_name(prov_name),
                            "authorization_url": auth_url,
                            "authorization_endpoint": auth.provider.auth_uri,
                        }
                    )
                    oauth_enabled = True

        except Exception as e:  # folds DbError: OAuth URL build, no DB
            logger.warning(f"Failed to generate OAuth URLs for JSON config: {e}")

        # Build response
        response_data = {
            "oauth_enabled": oauth_enabled,
            "oauth_providers": oauth_providers,
            "spa_mode_supported": True,
            "pkce_supported": True,
            "token_delivery_modes": ["json", "cookie", "hybrid"],
            "prompt_values": list(SPA_PROMPT_VALUES),
            "refresh_token_rotation": True,
            "endpoints": {
                # Unified OAuth endpoints (JSON API)
                "config": f"{base_url}/oauth/config",
                "callback": f"{base_url}/oauth/callback",
                "revoke": f"{base_url}/oauth/revoke",
                "session": f"{base_url}/oauth/session",
                "logout": f"{base_url}/oauth/logout",
                # SPA-specific (different purpose than MCP OAuth2)
                "spa_authorize": f"{base_url}/oauth/spa/authorize",
                "spa_token": f"{base_url}/oauth/spa/token",
                # MCP OAuth2 server endpoints
                "mcp_authorize": f"{base_url}/oauth/authorize",
                "mcp_token": f"{base_url}/oauth/token",
                # Email form endpoint
                "email_form": f"{base_url}/oauth/email",
            },
            "discovery": {
                "authorization_server": f"{base_url}/.well-known/oauth-authorization-server",
                "protected_resource": f"{base_url}/.well-known/oauth-protected-resource",
            },
            "web_ui_enabled": bool(self.config.ui),
        }

        # Write JSON response
        self.response.write(json.dumps(response_data))
        self.response.headers["Content-Type"] = "application/json"
        self.response.set_status(200)

        # CORS for SPA access. The body is public configuration, so any
        # origin may read it and no credentials are allowed: a reflected
        # origin without credentials is the same as ``*``.
        self.response.headers["Access-Control-Allow-Origin"] = "*"
        self.response.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
        self.response.headers["Access-Control-Allow-Headers"] = (
            "Authorization, Content-Type, Accept"
        )

        return response_data

    def get(self):
        # No ``_method=POST`` override here: a GET (a link prefetcher, an
        # <img> on another site) must never create an actor.

        # Check if JSON response is requested (for SPAs)
        if self._wants_json():
            return self._get_json_config()

        if self.config.ui:
            self.response.template_values = sign_in_page_values(
                self.config, self._base_path()
            )
        else:
            self.response.set_status(404)

    def _refuse(self, status: int, message: str, *, as_json: bool) -> None:
        """Answer a refused creation: the house JSON error body, or the error
        variable the form fallback page renders."""
        self.response.set_status(status, message)
        if as_json:
            self.response.write(
                json.dumps({"error": True, "status_code": status, "message": message})
            )
            self.response.headers["Content-Type"] = "application/json"
        else:
            self.response.template_values = {
                "error": message,
                "base_path": self._base_path(),
            }

    def post(self):
        if not self.config.open_factory:
            # The body is not parsed yet: a JSON body (Content-Type) or a
            # client asking for JSON back (Accept) gets the JSON error.
            content_type = self.request.get_header("Content-Type")
            self._refuse(
                403,
                "Actor creation is disabled on this server; sign in through "
                "OAuth instead (the application opens the factory with "
                "with_open_factory(True))",
                as_json="application/json" in content_type or self._wants_json(),
            )
            return
        try:
            body = self.request.body
            if isinstance(body, bytes):
                body = body.decode("utf-8", "ignore")
            elif body is None:
                body = "{}"
            params = json.loads(body)
            is_json = True
            if "creator" in params:
                creator = params["creator"]
            else:
                creator = ""
            if "trustee_root" in params:
                trustee_root = params["trustee_root"]
            else:
                trustee_root = ""
            if "passphrase" in params:
                passphrase = params["passphrase"]
            else:
                passphrase = ""
        except ValueError:
            is_json = False
            creator = self.request.get("creator")
            trustee_root = self.request.get("trustee_root")
            passphrase = self.request.get("passphrase")

        # Normalise creator when using email login flow
        if isinstance(creator, str):
            # The form value is stripped; the helper itself does not strip.
            creator = normalise_creator(creator.strip())

        if isinstance(creator, str) and is_refused_from_callers(creator):
            # "#…" and "#dup-" belong to the uniqueness bookkeeping.
            self._refuse(
                400,
                "Creator is reserved",
                as_json=is_json or self._wants_json(),
            )
            return

        if not is_json and creator:
            existing_actor = actor.Actor(config=self.config)  # closed: internal
            if existing_actor.get_from_creator(creator):  # closed: checked
                # Sign in to reach it: the redirect names no actor id, so the
                # form does not tell a caller which id an address has.
                login_url = f"{self.config.root.rstrip('/')}/login"
                if self.response:
                    self.response.set_redirect(login_url)
                    self.response.headers["Location"] = login_url
                    self.response.set_status(302, "Found")
                return

        # Create actor using enhanced method with hooks and trustee_root
        myself = actor.Actor(config=self.config)  # closed: internal
        try:
            created = myself.create(
                url=self.request.url or "",
                creator=creator,
                passphrase=passphrase,
                trustee_root=trustee_root,
                hooks=self.hooks,
                auth_method="factory",
            )
        except CreatorTaken:  # folds DbError: answered as the 403 refusal
            # Another actor holds the creator (with_unique_creator, or the
            # PostgreSQL unique index with the flag rolled back). A matching
            # passphrase no longer returns that actor.
            self._refuse(
                403,
                "Creator already exists",
                as_json=is_json or self._wants_json(),
            )
            logger.warning(
                "Creator already exists, cannot create new Actor("
                + str(self.request.url)
                + " "
                + str(creator)
                + ")"
            )
            return
        if not created:
            # Generic creation failure
            self.response.set_status(400, "Not created")
            self.response.template_values = {"base_path": self._base_path()}
            logger.warning(
                "Was not able to create new Actor("
                + str(self.request.url)
                + " "
                + str(creator)
                + ")"
            )
            return
        self.response.headers["Location"] = str(self.config.root + (myself.id or ""))
        if self.config.www_auth == "oauth" and not is_json:
            self.response.set_redirect(self.config.root + (myself.id or "") + "/www")
            return
        pair = {
            "id": myself.id,
            "creator": myself.creator,
            "passphrase": str(myself.passphrase),
        }
        if trustee_root and isinstance(trustee_root, str) and len(trustee_root) > 0:
            pair["trustee_root"] = trustee_root
        if self.config.ui and not is_json:
            self.response.template_values = {**pair, "base_path": self._base_path()}
            return
        out = json.dumps(pair)
        self.response.write(out)
        self.response.headers["Content-Type"] = "application/json"
        self.response.set_status(201, "Created")


def sign_in_page_values(config: Any, base_path: str | None = None) -> dict[str, Any]:
    """The default root page's template values: the provider buttons, and
    whether the email form is shown.

    With a sign-in provider, the email form signs in (a form ``POST /`` is
    redirected to the provider with the address as a hint) and never
    reaches the factory, so it is shown whether or not the factory is open.
    Without one, the form posts to the factory and is shown only when the
    factory is open (a closed factory answers 403)."""
    from actingweb.oauth2 import (
        create_oauth2_authenticator,
        get_provider_display_name,
    )

    oauth_urls: dict[str, str] = {}
    oauth_providers: list[dict[str, str]] = []
    providers_cfg = getattr(config, "oauth_providers", {})
    provider_names: list[str] = []
    if providers_cfg:
        provider_names = list(providers_cfg.keys())
    elif config.oauth and config.oauth.get("client_id"):
        provider_names = [getattr(config, "oauth2_provider", "google")]

    for prov_name in provider_names:
        try:
            auth = create_oauth2_authenticator(config, prov_name)
            if not auth.is_enabled():
                continue
            auth_url = auth.create_authorization_url()
        except Exception as e:  # folds DbError: OAuth URL build, no DB
            # One provider that fails is left out; the others still show.
            logger.warning(f"Failed to generate the {prov_name} OAuth URL: {e}")
            continue
        oauth_urls[prov_name] = auth_url
        oauth_providers.append(
            {
                "name": prov_name,
                "display_name": get_provider_display_name(prov_name),
                "url": auth_url,
            }
        )
    # The email form signs in through the authenticator a form POST uses
    # (the default one), so it is offered only when that one works.
    try:
        form_signs_in = bool(
            provider_names and create_oauth2_authenticator(config).is_enabled()
        )
    except Exception as e:  # folds DbError: no DB, a bad default provider
        logger.warning(f"Failed to check the default OAuth provider: {e}")
        form_signs_in = False
    if base_path is None:
        try:
            from urllib.parse import urlparse

            base_path = urlparse(getattr(config, "root", "") or "").path.rstrip("/")
        except (ValueError, AttributeError):
            base_path = ""
    factory_open = bool(config.open_factory)
    return {
        "oauth_urls": oauth_urls,  # Dict: {'google': url, 'github': url}
        "oauth_providers": oauth_providers,  # name, display_name, url
        "oauth_enabled": bool(oauth_urls),
        "base_path": base_path,
        "factory_open": factory_open,
        "email_form": factory_open or form_signs_in,
    }
