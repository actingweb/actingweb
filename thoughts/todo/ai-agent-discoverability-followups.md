# AI agent discoverability — follow-ups

Deferred from `thoughts/plans/2026-08-22-ai-agent-discoverability.md`. Each
needs a resource this environment does not have: a live OAuth2 provider and MCP
client, a fresh agent session in a scratch repo, or an account on a third-party
submission form.

`thoughts/plans/2026-11-15-3-16-release-validation.md` did the other two on
2026-11-18 (a real MCP client against the quickstart, and the Agent Skill
in a fresh consumer session with Claude Code and Codex); its research note
has the outcome. What is left waits on Read the Docs serving 4.0.0 as
`stable`. The `v4.0.0` tag is pushed, but on 2026-12-01 `stable` still
built 3.15.1 (`c056126`) and Read the Docs listed no `v4.0.0` version; check
with `curl -s "https://readthedocs.org/api/v3/projects/actingweb/versions/?limit=100"`
(the `stable` identifier is the `v4.0.0` commit, `bc78c9d`) or the page
title at `https://actingweb.readthedocs.io/en/stable/`.

## 1. Submit to Context7

Context7 is the third-party doc-indexing service AI coding tools query for
library documentation. The owner has an account and the `context7-admin` MCP
server is connected (teamspace "Personal", no libraries yet). **Action:** add
and claim `actingweb` once Read the Docs' `stable` serves 4.0.0, so Context7 indexes the 4.0 docs and not 3.15's; the steps are in
`thoughts/plans/2026-11-15-3-16-release-validation.md`, "After the tag". Note that checking whether it
is *already* listed by fetching `context7.com/actingweb/actingweb` proves
nothing: that host returns 200 for any made-up path.
