# owa-swodp

`owa-swodp` is the agent-facing data layer for SWODP ServiceNow timesheets. It
does not fetch calendar events or perform matching; use `owa-cal` for calendar
data and pass a reviewed row plan to the write command.

Unlike the Microsoft 365 tools, this command takes no token from `owa-piggy`.
It opens Microsoft Edge against a sidecar profile, waits for the existing SSO
session, captures ServiceNow cookies and `window.g_ck` through local CDP,
closes Edge, then makes plain stdlib HTTP calls. Captured credentials remain in
memory and are never written to config or emitted.

Prod runs in the owa-piggy sidecar of the profile that declares the `swodp`
service, read from `owa-piggy profiles --json` (`edge_dir`). That sidecar is
already signed in to Entra for the same account, so there is one sign-in to
keep alive, not two:

```bash
# once, in the profile's config (~/.config/owa-piggy/profiles/<profile>/config)
OWA_SERVICES="owa,swodp"
```

Each run holds the broker's `<edge_dir>/.owa-lock` so it never races a
reseed. Without a `swodp` profile (or with `OWA_SWODP_CONFIG_DIR` set), prod
uses `~/.config/owa-swodp/edge-profile/`. UAT always uses
`~/.config/owa-swodp/edge-profile-uat/`.

## Session

```bash
owa-swodp setup --instance prod
owa-swodp setup --instance uat
owa-swodp status --json
owa-swodp reseed --instance prod
```

`owa-swodp status` and `owa-swodp reseed` return exit 11 with a setup hint when
the browser session can no longer silently authenticate.

## Reads

```bash
owa-swodp sync --week-start 2026-08-17
owa-swodp sync --week-start 2026-08-17 --cards-only
owa-swodp cards --week-start 2026-08-17 --range-weeks 3
owa-swodp history
owa-swodp allocations --since 2026-05-01
owa-swodp categories
owa-swodp task TABC123
```

`time_card` access is required and failures are fatal. A 403 from
`resource_allocation` is account-specific and degrades to a warning during
`sync`; time-card data still returns. Row-limit truncation is also explicit.

## Writes

Writes accept a JSON array from a file or stdin. Each row has exactly one of
`taskNumber` or `category`, exactly seven numeric Monday-through-Sunday day
values, a non-empty `description`, and optional `remove` and `split` fields.

`description` is required because SWODP treats the time card's Description as
mandatory. A card saved with a blank one is rejected by the timesheet portal
("The mandatory field \"Description\" is not filled in") and blocks submission
of the whole timesheet, so the plan is refused before any request is sent.
`remove` rows do not need one.

A card in a terminal state (`Processed`, `Approved`) cannot be changed, deleted
or recalled, and a plain row targeting one is skipped. The *week* is not locked:
SWODP accepts an additional card on the same task or category in that same week,
and that new card can be submitted normally. Set `"new": true` on a row to
create one instead of matching the existing card. It is opt-in because
auto-creating would double the hours whenever the same plan is written twice.
`new` cannot be combined with `remove` or `split`.

```json
[{"taskNumber":"TABC123","days":[7.5,7.5,0,0,0,0,0],"description":"Implementation and review"}]
```

Exercise remote write behavior against UAT first where a UAT instance exists.
No UAT instance is currently available for every account, so a production-only
verification is permitted with explicit operator authorization and these
controls: snapshot the week, write one reviewed row, verify immediately, and
restore the starting state before moving on.

```bash
owa-swodp write --instance uat --week-start 2026-08-24 --file rows.json --confirm
printf '%s' '[{"category":"admin","days":[1,0,0,0,0,0,0],"description":"Admin"}]' \
  | owa-swodp write --instance uat --week-start 2026-08-24 --file - --confirm
```

## Serve (SWODPal without the browser extension)

`owa-swodp serve` is a personal localhost daemon that answers the SWODPal app's
bridge protocol, so the built app runs without the extension and without an
open SWODP tab. It binds `127.0.0.1` only.

```bash
npm run build --prefix ~/code/swodp-enrichment/outlook-matching/app
owa-swodp serve --app-dir ~/code/swodp-enrichment/outlook-matching/app/dist
# open http://127.0.0.1:8765/
```

Options: `--port` (default 8765; the app picks this transport on that port, or
with `?backend=local`), `--instance` (default `prod`; the app's per-request
instance wins), `--app-dir` (or `OWA_SWODP_APP_DIR`; without it only `/bridge`
is served).

`GET` serves the built app's static files. `POST /bridge` takes `{type, ...}`:

| type | does |
|---|---|
| `ping` | `{ok, version}`; the version is the bridge version the app expects |
| `swodp-tab` | `{state: "ready"}` (there is no tab) |
| `swodp-open-tab`, `graph-signout` | no-op |
| `swodp-sync` | `sync` with the cached session; `mode: "cards"` is `--cards-only` |
| `swodp-write` | `write` for a row plan; no progress frames |
| `graph-calendar` | owa-piggy Outlook token of the profile declaring `swodp`, `/me/calendarview` for +-4 weeks, paged, reshaped to the Graph form the app reads; the token stays in the daemon |

The Graph audience of owa-piggy's borrowed OWA client has no Calendars scope
(403), so the calendar is read from Outlook REST, which has.

Errors are `{error, code}`; an expired SWODP session is recaptured once before
`code: "noSession"` is returned. `sync` here also returns `user`, `taskStates`
and `projectTasks`, and reads `resource_allocation` in the app's raw
`display_value=all` shape over two years, as the extension does.

The daemon is reachable from every web page on the machine, so it refuses a
`Host` that is not `127.0.0.1:<port>` or `localhost:<port>` (DNS rebinding), an
`Origin` that is not its own, and any POST that is not `application/json`. It
sends no CORS headers, forbids framing (`X-Frame-Options: DENY`,
`frame-ancestors 'none'`), and never returns or logs tokens or cookies. On a
port other than 8765 the startup line prints the URL with `?backend=local`,
which the app needs to pick the daemon.

Weeks across a month boundary are written as one row per month segment:
`scope` lists the weekdays (0 = Monday) the row owns, and its hours must stay
inside them. A segment row only touches cards whose hours all fall inside its
scope, a card one row took is not reused by another, and split rows group per
task and scope. A card spanning the boundary belongs to no segment, only to a
whole-week row. New project cards link the resource plan whose allocation
covers the week on a plan that is not completed, closed, cancelled or
rejected; without one the card is created without `resource_plan`.

## Single-card commands

A time sheet is a set of time cards. `submit`, `recall`, and `delete` act on
exactly one card, addressed by its `sys_id` (from `cards`). All 3 require
confirmation.

```bash
owa-swodp submit --sys-id fa6f509b2bfec3102ba6fe9cf291bf0f --confirm
owa-swodp recall --sys-id fa6f509b2bfec3102ba6fe9cf291bf0f \
  --reason "Correction needed" --confirm
owa-swodp delete fa6f509b2bfec3102ba6fe9cf291bf0f --confirm
```

`submit` and `delete` accept `Pending` cards. `recall` accepts `Submitted`
cards and requires a nonblank reason. A state mismatch exits 15; a missing card
exits 13. `delete` is the same Table API call `write` makes for a `remove` row,
addressed by id instead of by category or task.

State transitions go through the Service Portal processor at
`timecardprocessor.do?sysparm_processor=TimeCardPortalService&sysparm_name=updateTimeCardState`,
which answers with a bare `{"status": ..., "data": {...}}` object. Submit sends
`timecard_id` plus `new_state=Submitted`. Recall sends `timecard_id`,
`new_state=Recalled`, and `reason`. Each command reads the card back afterwards;
a card that didn't reach its target state is flagged and exits 15.

Recalled cards are editable again in the SWODP portal. Recall can also revert
actual effort and associated expense lines for project-related cards, matching
the warning in the portal. The wire contract was confirmed from authenticated
portal assets on 2026-08-25. The CLI path has offline coverage; live
Submit-then-Recall verification waits for the next legitimate operator-owned
Pending card.

Read the week with the bare binary when the output gates a decision. Wrapping a
read in an output-filtering proxy can drop rows and rewrite field values, which
turns a pre-write snapshot into fiction.

Batch writes and deletes change only `Pending` cards. New descriptions use
three steps because SWODP drops `comments` on insert: POST
without it, PATCH `comments`, then GET and verify. The batch is not retry-safe
as a whole, requires `--confirm` outside a TTY, and is capped at 200 rows.

Split rows resolve all replacement tasks before any writes. For each split
identity, the CLI creates and verifies every replacement before deleting any
original card, then rechecks that all originals are still Pending. A failed
step stops the batch and returns original-card snapshots and replacement IDs
for reconciliation. Created cards can remain after a later failure; inspect
those IDs and the current week before retrying. The operation is not atomic.
A full 200-card existing-week snapshot is refused because it may be truncated.

## Machine contract

Default output is JSON. `--pretty` indents it, `--agent` adds the suite envelope,
and `--err-json` emits structured stderr. `schema` is offline. Expected failures
use the suite exit taxonomy: notably 11 for an expired sidecar, 12 for required
table denial, 13 for an unknown task number, and 15 for locked/skipped write
preconditions.

The 11 path is covered offline for both an auth-status response and an HTML
sign-in redirect. The signal a live expired SWODP session actually returns is
unverified; treat it as a documented residual risk rather than a known
behavior.
