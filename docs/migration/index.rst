=================
Migration Guides
=================

**Audience**: Users upgrading from previous versions of ActingWeb.

This section provides guides for migrating between ActingWeb versions and avoiding common pitfalls.

.. warning::

   Every guide in this section shows the API **as it was** during that
   migration, not necessarily the current API. Code blocks here must not be
   copied into new code without checking against :doc:`../guides/index` or
   :doc:`../reference/hooks-reference`.

Contents
========

.. toctree::
   :maxdepth: 2

   v4.2
   v4.1
   v4.0
   v3.15
   v3.14
   v3.13
   v3.11
   v3.10
   v3.7
   v3.1
   common-pitfalls

Version Migrations
==================

**v4.2 Migration**
   Guide for upgrading from 4.1 to ActingWeb 4.2, a minor release that lets
   an application finish a removal after it has answered: version history
   up to a cut-off (``mint_cutoff()``, ``remove_all(up_to=)``) and, opt-in,
   an account deletion. An application that uses neither upgrades with no
   step; every version take reads one more row. The guide gives the safe
   order of deploys and what a rollback to 4.1 leaves.

**v4.1 Migration**
   Guide for upgrading from 4.0 to ActingWeb 4.1, a minor release that adds
   version history (explicit snapshots of properties, attributes and list
   elements, ``with_versioning()``), conditional property writes and a
   paged read of a list (``page()``). On DynamoDB an application with the
   built-in backend upgrades with no step; on PostgreSQL ``alembic upgrade
   head`` builds one new index, which every 4.1 deployment needs. A custom
   database backend implements two new read methods. The guide says when
   to turn versioning on in a rolling deploy and what a 4.0.x process
   leaves behind.

**v4.0 Migration**
   Guide for upgrading from 3.15.1 to ActingWeb 4.0, a major release. It
   closes a squat on the actor factory, makes a database fault an error
   instead of a guess, makes creator uniqueness (on by default) a guarantee
   the database enforces, binds every peer to its own paths and grants, and
   conforms to specification 1.5. An application refuses to start until the
   operator commands it needs have run; the guide's "Start here" lists them
   in order, says how to roll back and what happens with peers still on
   3.15.1, and groups the changes by who they affect.

**v3.15 Migration**
   Guide for upgrading to ActingWeb 3.15, a security release for the MCP
   OAuth2 server and the trust API. The trust list stops returning peer
   secrets, MCP refresh tokens become single-use, public MCP clients (such
   as Codex) work, and PKCE is enforced on the built-in sign-in pages.
   Connectors added before 3.15 that refresh without their issued secret
   (Codex) need to be removed and added again once. The refresh-token
   grace period becomes a setting (default unchanged), and the SPA guide
   gains how native clients avoid being signed out when a refresh response
   is lost to sleep.

**v3.14 Migration**
   Guide for upgrading to ActingWeb 3.14. Property lists are faster and
   cheaper to work with, especially for code that looks up items by
   position in a loop — the guide shows the new, faster way (``find()``,
   ``remove_where()``, ``update_where()``). Three small breaking changes,
   a fix for a permission gap that let read-only peers write to property
   lists, and a new command-line tool for finding leftover data from
   deleted actors (``actingweb-verify-orphans``).

**v3.13 Migration**
   Guide for upgrading to ActingWeb 3.13. It covers four largely independent
   pieces of work — the DynamoDB scalability change and its **required**
   reverse-lookup backfill, an MCP trust-cache authorization fix, the MCP
   ``structuredContent`` behaviour change, and the property-list storage
   format — and opens with a "Start here" section that says which of them
   apply depending on whether you are coming from 3.12.x or from one of the
   3.13 release candidates. **If you use list properties, do the sweep in
   step 1 before upgrading** — list reads now fail loudly on pre-existing data
   damage that earlier releases silently skipped past, so sweeping and
   repairing comes first.

**v3.11 Migration**
   Guide for upgrading to ActingWeb 3.11, covering the one new PostgreSQL
   migration (chain_id index), DynamoDB TTL for token cleanup, SPA/mobile
   refresh-token rotation hardening, the SPA OAuth redirect_uri allowlist, the
   removal of the optional MCP SDK objects, and the new Apple/GitHub/Google-native
   sign-in providers.

**v3.10 Migration**
   Guide for upgrading to ActingWeb 3.10, covering automatic subscription processing with CallbackProcessor, RemotePeerStore, FanOutManager (removed in 4.0), and peer capabilities.

**v3.7 Migration**
   Guide for upgrading to ActingWeb 3.7, covering developer API extensions for SubscriptionManager and TrustManager with cleaner APIs and automatic lifecycle hooks.

**v3.1 Migration**
   Guide for upgrading to ActingWeb 3.1, including changes to the developer API, unified access control, and handler architecture.

Common Issues
=============

**Common Pitfalls**
   Frequently encountered issues and their solutions when working with ActingWeb.

Migration Checklist
===================

When upgrading ActingWeb:

1. Read the relevant migration guide
2. Review breaking changes
3. Update your configuration
4. Test in development environment
5. Run your test suite
6. Deploy with monitoring

See Also
========

- :doc:`../quickstart/configuration` - Configuration reference
- :doc:`../guides/troubleshooting` - Troubleshooting guide
- `CHANGELOG <https://github.com/actingweb/actingweb/blob/master/CHANGELOG.rst>`_ - Full changelog
