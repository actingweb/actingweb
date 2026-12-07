# `create` returns the creator as passed; Basic auth accepts only the stored spelling

**Filed:** 2026-12-07, by the triage of a consumer's run of 4.1.0rc1
(`thoughts/research/2026-12-07-emm-4-1-0rc1-throttled-dynamodb-run.md`,
finding 4; the consumer was the Emm AI repository, `actingweb_mcp` at
`c715003d`, whose test harness hit it).

A creator with an `@` is stored lowercased (`normalise_creator`,
`actingweb/db/creator_rules.py`). `Actor.create` sets `self.creator` to the
value the caller passed, so `ActorInterface.create(creator="Ann@Example.com")`
returns an actor whose `.creator` is `Ann@Example.com` until it is loaded
again, when it is `ann@example.com`. Basic auth compares the username
exactly (`username != self.actor.creator`, `actingweb/auth.py`): the
spelling `create` returned answers 403, the lowercase one works.

Confirmed by reading; not reproduced in a test here. A creator without an
`@` is stored as passed and is not affected. Predates 4.1.

Two fixes, not exclusive:

- `create` sets `self.creator` to the stored value, so what it returns is
  what a later load returns. Changes a value an application can read back:
  check what the factory's response body and the `actor_created` hook
  carry.
- Basic auth normalises the username the way storage does before
  comparing. Accepts more than today; a security review item, small.

Start with a failing test on both backends. A patch.
