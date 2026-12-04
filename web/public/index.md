# Okom by Koso — outreach that builds itself

> Closed beta. Write one sentence: who to reach, and what you want. Okom finds them, reads
> up on each one, writes every email from what it found, and works the replies toward a
> meeting. You approve the list before anything sends.

Your own mailbox. No templates. Every step inspectable.

## What it does

A campaign in Okom is not a sequence of template steps — it is a versioned graph of typed
agents that you or the campaign architect can read, drag and reconnect. Adding a
capability is a new node in the registry, not a new prompt to babysit. Every step records
what it read, what it decided and what it cost in credits, so a run that looks wrong is
easy to trace.

## The swarm — seven agents, one for every job

1. **architect** (replaces the campaign planner) — reads your brief and brand profile,
   picks the agents, wires them into a versioned graph, and asks when the brief is
   ambiguous.
2. **researcher** (replaces the SDR's first hour on every account) — reads the site, the
   funding news and the founder's posts for each lead, and leaves a field blank rather
   than guess.
3. **contact finder** (replaces the data vendor) — finds the right person and a verified
   address for each company, or reports none. Never a pattern-guessed inbox.
4. **qualifier** (replaces the list review) — scores every lead against the brief, drops
   the suppression list and duplicates. Nothing sends until you approve.
5. **writer** (replaces the copywriter and the template) — drafts each step for one person,
   at send time, from that person's research and your brand voice. No merge tags.
6. **scheduler** (replaces outbound ops) — sends from your mailbox inside its daily cap,
   warm-up ramp and sending window. A nine-day follow-up is a timestamp on a queue.
7. **negotiator** (replaces the person chasing replies) — reads each reply with the lead's
   whole history, answers the objection and proposes times. Anything legal, angry or about
   money goes to a person instead.

You write the brief, you approve the list, and every agent's decision is yours to
overrule. Nothing goes out that you have not seen.

## How it works

1. **Brief** — who, where, what they did recently, who to skip, whose mailbox.
2. **Design** — a graph of typed agents you can read, drag and reconnect.
3. **Run** — a durable queue walks the graph and pauses at review until you approve.
4. **Send** — from your Gmail or SMTP account, inside its daily cap, warm-up ramp and
   sending window. Replies land in one inbox with the lead's whole history beside them.

## Run it from an agent you already use

Okom is also an MCP server at `https://okom.ai/mcp`. Add one address to Claude, Codex or
any client that speaks the Model Context Protocol, sign in once, and it can brief the
architect, read the leads, triage replies and, only if you allow it, send:

- **Claude.ai / Claude Desktop** — Settings › Connectors › Add custom connector, paste the
  address, sign in to Okom once.
- **Claude Code** — `claude mcp add --transport http okom https://okom.ai/mcp`
- **Codex** — `codex mcp add okom --url https://okom.ai/mcp`, then `codex mcp login okom`

Sending sits behind its own scope (`okom:send`), granted or withheld when you connect.
Every call is logged: which agent, which tool, what it cost. See
[`/auth.md`](/auth.md) for how an agent authenticates, and
[`/.well-known/api-catalog`](/.well-known/api-catalog) for the full discovery surface.

## Beta

We let in a few teams at a time while the send path hardens. Every new workspace starts
with 1,000 credits, free while in beta (no card, no plan), and a per-campaign budget stops
a run at the line. Request access at [okom.ai](https://okom.ai/#access).
