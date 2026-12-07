# AI agent discoverability — follow-ups

Deferred from `thoughts/plans/2026-08-22-ai-agent-discoverability.md`. Each
needs a resource this environment does not have: a live OAuth2 provider and MCP
client, a fresh agent session in a scratch repo, or an account on a third-party
submission form.

`thoughts/plans/2026-11-15-3-16-release-validation.md` did the other two on
2026-11-18 (a real MCP client against the quickstart, and the Agent Skill
in a fresh consumer session with Claude Code and Codex); its research note
has the outcome. What is left waited on Read the Docs serving 4.0.0 as
`stable`, and it does: checked 2026-12-06, the `stable` identifier is the
`v4.0.0` commit (`bc78c9d`) and the page title at
`https://actingweb.readthedocs.io/en/stable/` says 4.0.0.

## 1. Refresh the Context7 index with the settings applied

Context7 is the third-party doc-indexing service AI coding tools query for
library documentation. The owner has an account and the `context7-admin` MCP
server is connected (teamspace "Personal").

Done on 2026-12-07, on the owner's instruction:

- the repository was submitted (`add_library`, library id
  `/actingweb/actingweb`, branch `master`);
- the claim was verified after `context7.json` merged (PR #199); the
  teamspace owns the library;
- the settings were set in the dashboard configuration
  (`update_library_config`): title, description, the Read the Docs link,
  and `thoughts`, `tests`, `.claude`, `.github` and `scripts` excluded,
  with `CHANGELOG.rst`, `CLAUDE.md`, `AGENTS.md`, `CONTRIBUTING.rst` and
  `SECURITY.md`. What is left to index: `docs/`, `examples/`, `skills/`,
  `actingweb/` and `README.rst`.

**Left:** the first parse ended on 2026-12-07 with the settings not
applied (502 pages, 4,226 snippets, benchmark score 94.3). `refresh_library`
then answered 403: "This library exceeds the size limit for automatic
refresh. Please create a GitHub issue to request a manual refresh." So the
index still serves `thoughts/` and `tests/` until Context7 refreshes it by
hand. Ask Context7 for the manual refresh (the owner's step, or on the
owner's word), then read the result with `get_library` (the page and
snippet counts should fall, and nothing from `thoughts/` should be served).
Then delete this file and its index row.

Checking whether the library is listed by fetching
`context7.com/actingweb/actingweb` proves nothing: that host returns 200 for
any made-up path. Use `get_library`.
