# AGENTS.md

`owa_teams` reads Microsoft Teams across **three doors**, because no single
token covers enumeration, message bodies and search under owa-piggy's FOCI
client.

- **Enumeration uses the `graph` token.** `teams` (`/me/joinedTeams`, no
  `$select`/`$top` - Graph 400s those under delegated auth), `channels`
  (`/teams/{id}/channels`), and `chats` (`/me/chats`) all work on the plain
  Graph token. `auth.graph_setup` returns `(token, https://graph.microsoft.com/v1.0)`.
- **Message bodies use the `ic3` token against the chat service.** Graph's
  `/teams/.../messages` requires `ChannelMessage.Read.All`, which AADSTS65002
  blocks for this client (probed live: 403). The Teams web client reads bodies
  from `https://teams.microsoft.com/api/chatsvc/{region}/v1/users/ME/conversations/{id}/messages`
  with an `ic3`-audience bearer. Verified live 2026-06-02 (acme/emea): 200 on
  every channel tested, no skypetoken/authsvc exchange needed. `auth.chatsvc_setup`
  returns `(token, https://teams.microsoft.com/api/chatsvc/{region}/v1)`.
- **Channel threading is keyed on top-level `rootMessageId`, NOT
  `properties.parentmessageid`** (which is null in practice). The chatsvc
  channel stream is flat - roots and replies interleaved, ordered by
  `sequenceId`. A message is a root when `rootMessageId` is absent/`"0"`/equal
  to its own `id`; only roots carry `properties.subject`. `teams.normalize_channel_messages`
  reconstructs every thread in one pass (`threadId = "{channel_id}:{root_id}"`,
  replies inherit the root's subject). Chats are genuinely flat (one chat = one
  thread) - `teams.normalize_chat_messages`. Do not "simplify" channels back
  onto `parentmessageid` or the Graph `/replies` endpoint - both are dead here.
- **Region** is part of the chatsvc path (`emea`/`amer`/`apac`/...). v1 pins it
  via `config.teams_region` (default `emea`). Proper resolution - the authsvc
  `regionGtms.chatService` round-trip on a spaces/teams token - is a later
  enhancement; until then, non-EU profiles must `owa-teams config --region`.
- The chatsvc stream pages via `_metadata.backwardLink` (absolute URL, older
  direction), NOT Graph's `@odata.nextLink`, so `api.chatsvc_messages` follows
  it itself rather than reusing `owa_core.http.paginate`. Graph collections do
  use the shared paginator (`api.graph_paginate`).
- **Search uses a third door: Substrate Search.** `search` POSTs to
  `substrate.office.com/searchservice/api/v2/query` with a
  `66a88757-258c-4c72-893c-3e8bed4d6899/.default` token. That is the search
  resource's app id. The One Outlook Web client mints it, so no Teams client
  binding is needed. The plain `substrate` audience lacks
  `SubstrateSearch-Internal`. Probed live on 2026-12-15 on every profile:
  the request 400s without `cvid` and `scenario`; `size` is capped at 25; and
  pages after the first 400 unless they reuse page one's `cvid` + `logicalId`.
  `InternetMessageId` is the chatsvc message id: it shows up in the
  `messages --chat` stream. The `;messageid=` suffix of `ClientConversationId`
  is **not** reliably the thread root (it is sometimes the hit's own id), so
  it is not emitted. Only `Message` entities are requested. **Channel posts do
  not come back**, not even with the web client's `x-client-flights` header.
  Search seems to cover only the user's mailbox (chats and meeting chats);
  channel posts live in the group mailbox. Unsolved.
- **Sending (`send`) is live.** A chatsvc POST to the same
  `/users/ME/conversations/{id}/messages` path (no query) accepts the `ic3`
  bearer directly - verified 2026-06-30, 201 + `{OriginalArrivalTime}`; the
  bearer carries `Endpoint.ReadWrite.All`. It is mutating + confirm-gated
  (`tty.require_confirm_or_tty`) and idempotent via a generated `clientmessageid`.
  Channel replies set `properties.rootMessageId`; @-mentions are an `<at id>`
  tag in `content` plus a `properties.mentions` JSON string; link cards go in
  `properties.files`. Body builders + the result normalizer live in `teams.py`.
- **`members` is split by the FOCI wall.** `members --chat` reads
  `/chats/{id}/members` on the Graph token (200). `members --channel`/team
  members need `ChannelMember.Read.All`/`TeamMember.Read.All`, which the client
  cannot get (403 -> ScopeInsufficientError, exit 12); the endpoint is built but
  walled. teaminal sidesteps it via message MRI + `imdisplayname`.
- `channels`/`chats` page Graph collections via `api.graph_collect` (`--top <n>`
  caps + stops nextLink early, `--all` walks every page); it returns
  `(rows, truncated)` and the truncation note goes to stderr.
- Teams meeting metadata (an onlineMeeting surface that belongs with owa-cal)
  remains deferred.
- Command spec: `COMMAND_SCHEMA` in `cli.py`. Docs live in `docs/teams.md`.

Nearest tests: `src/tests/teams/`.

Verify:

```bash
.venv/bin/ruff check src/owa_teams src/tests/teams
.venv/bin/python -m pytest -q src/tests/teams
```
