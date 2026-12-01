# Iterations: rc5's stored heads pinned, and four small fixes, for 4.0.0rc6

**Plan:** thoughts/plans/2026-11-30-span-format-cross-version-guarantee.md

## 2026-11-30, after verification thoughts/verifications/2026-11-30-span-format-cross-version-guarantee.md

Owner: fix the two Medium issues and "all the easy low ones" (3 to 7, 9,
10); Issue 8 is accepted (entry 9).

1. **[Verification fix] Redirect URIs a browser reads otherwise are refused** — registration refuses whitespace or a control character, a backslash, an `http`/`https` URI without `://` after the scheme or without a host, and one `urlparse` cannot read, with the fixed text `redirect_uris must be well-formed URIs` (`actingweb/oauth2_server/client_registry.py` `_unsafe_redirect_uri`; docs, changelog). Why: Issues 1 and 4 (`https:\\a@b/cb` reached b with an empty host on the consent page; the parser's error quoted the URI). AC: AC-39 added. Spec: updated (OCR-9).
2. **[Verification fix] A stored redirect URI registration would refuse authorises nothing** — `validate_redirect_uri` refuses such a URI before matching, in a list as in a string; stored fragments stay (`client_registry.py`). Why: Issues 1 and 5 (lists from before the userinfo check still matched). AC: AC-40 added; AC-12's userinfo case now holds through this rule. Spec: updated (OCR-10).
3. **[Verification fix] Custom backends must take `strict` on `conditional_update_attr`** — the contract says so in `docs/migration/v4.0.rst` (item 9 and the backend list), `docs/reference/database-backends.rst` and `actingweb/db/protocols.py`; a CHANGED entry with a **Breaking:** lead. Why: Issue 2 (the pending queue is the first caller to pass it). AC: AC-41 added (manual). Spec: updated (SFT-20).
4. **[Bug fix] A copied or pickled `DbContention` keeps its text** — `__reduce__` rebuilds from the op and actor (`actingweb/db/exceptions.py`). Why: Issue 6 (the message doubled). AC: none; `tests/test_callback_pending_drain.py::test_a_copied_contention_keeps_its_text` (red first). Spec: none.
5. **[Verification fix] The sign-in code's fault names the challenge, not an actor** — `email sign-in code consume, challenge AbCdEfGh...` (`actingweb/email_sign_in.py`). Why: Issue 7. AC: AC-26's test extended (red first). Spec: updated (SFT-19).
6. **[Verification fix] A test that the contention pause sleeps** — `tests/test_callback_pending_drain.py::test_the_pause_sleeps` patches only `time.sleep` (a pin: green on the code). Why: Issue 10. AC: AC-29's row gains it. Spec: SUB-3's Untested line removed.
7. **[Verification fix] The hooks reference says a timeout inside a Flask async hook does not bound the request** (`docs/reference/hooks-reference.rst`). Why: Issue 3 (`asyncio.run` waits for the default executor: no limit on 3.11, 300 s from 3.12). AC: none (docs). Spec: updated (Not supported in `mcp-server.md`).
8. **[Verification fix] The redirect URI entry leads with **Breaking:**** (`CHANGELOG.rst`). Why: Issue 9 (the changelog rule for an API change). AC: none. Spec: none.
9. **[Decision changed] A pending row another bucket holds stays reported as contention** — accepted, no code. Why: Issue 8; pending rows are named `pending:<peer>:<sub>` in the callback bucket and no bucket pair is known to collide on such a name; telling the two apart costs a strict re-read on every lost create. AC: none. Spec: none.

## 2026-11-30, after verification thoughts/verifications/2026-11-30-span-format-cross-version-guarantee-2.md

All seven issues taken (the owner's "all the easy low ones" standing for the Lows).

10. **[Verification fix] The redirect URI rule checks the host a browser uses** — refused as well: a URI without a scheme, the other special schemes (`ws`, `wss`, `ftp`, `file`) without `://` or a host, a host that is not ASCII labels, a dotted-quad IPv4 or a bracketed IPv6 without a zone, a bad port (`actingweb/oauth2_server/client_registry.py` `_unsafe_redirect_uri`, `_plain_host`; docs, changelog). Why: second run's Issues 1, 2 and 6 (`///a@evil/cb`, homographs, `evil%2etest`). AC: AC-39 and AC-40 widened, AC-42 added (legitimate shapes still register). Spec: updated (OCR-9, OCR-10).
11. **[Bug fix] `validate_redirect_uri` answers False for a non-string** (`client_registry.py`). Why: Issue 3 (`TypeError` through `complete_client_authorization`). AC: none; `tests/test_client_registration_redirect_uris.py::test_a_non_string_redirect_uri_is_not_valid` (red first). Spec: none.
12. **[Verification fix] A stored redirect URI refused at validation is logged** — WARNING `Redirect URI of client <id> refused: <fixed reason> ...`, never the URI; only when the URI is registered (`client_registry.py`). Why: Issue 5. AC: AC-43 added. Spec: updated (OCR-10).
13. **[Bug fix] Every `DbError` survives copy and pickle** — `DbError.__reduce__` rebuilds without `__init__` (text, attributes, notes kept); `DbContention`'s own `__reduce__` removed (`actingweb/db/exceptions.py`). Why: Issue 4. AC: none; `tests/test_callback_pending_drain.py::test_every_store_fault_survives_a_copy` (red first). Spec: none.
14. **[Verification fix] The contention entry no longer says "as before"** (`CHANGELOG.rst`). Why: Issue 7. AC: none. Spec: none.

## 2026-12-01, after verification thoughts/verifications/2026-12-01-span-format-cross-version-guarantee.md

Issues 1 to 4 taken; 5 and 6 accepted (entry 18).

15. **[Verification fix] The confirmation page names the scheme of an application's own URI** — for a scheme other than `http`/`https`, `_shown_host` returns "the application that opens <scheme>: links", never the host after the scheme; an opaque URI no longer shows an empty host (`actingweb/oauth2_server/oauth2_server.py`; changelog, migration guide, `docs/guides/web-ui.rst`). Why: Issues 1 and 2 (`web+claude://claude.ai/cb` read as claude.ai). AC: AC-44 added. Spec: updated (OCR-9).
16. **[Verification fix] `ws`, `wss`, `ftp` and `file` redirect URIs are refused** — `redirect_uris must not use the ws, wss, ftp or file scheme`, at registration and for stored rows at validation (`actingweb/oauth2_server/client_registry.py`; docs, changelog). Why: Issue 3 (`file://localhost/cb`: the parsers disagree; no browser takes a code there). AC: AC-45 added. Spec: updated (OCR-9).
17. **[Bug fix] The confirmation page keeps port 0** — `port is not None` (`oauth2_server.py`). Why: Issue 4. AC: none; `tests/test_oauth2_token_endpoint_errors.py::test_the_confirmation_keeps_port_zero` (red first). Spec: none.
18. **[Decision changed] Stored fragments and clients that cache their id: accepted** — no code. Why: Issues 5 and 6; a fragment does not change where the code goes (iteration 2's decision), and the WARNING names a client whose stored URI is refused. AC: none. Spec: none.
