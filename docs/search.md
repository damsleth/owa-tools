# owa-search

One search across Microsoft 365. `owa-search` asks files, mail, Teams
messages, calendar events and connector content in a single request and
prints one list, best match first: the list the office.com search box shows.
Read-only. Pipe-friendly JSON by default, `--pretty` for humans.

```sh
brew install damsleth/tap/owa-tools
owa-search "quarterly report" --pretty
```

`owa-search` is part of the `owa-tools` suite and shares the `owa-piggy` auth
broker. The umbrella form `owa search "quarterly report"` is identical.

## When to use it, and when not

Use `owa-search` for "where was that thing": you remember a phrase and not
where it lives. It is ranked and shallow.

Use the tool's own search when you need every match, an exact filter, or
ids for a follow-up command:

| You want | Use |
|---|---|
| Every mail matching a filter, or a folder scope | `owa-mail messages --search` |
| Full KQL over SharePoint with managed properties | `owa-sites search` |
| A person's mail address or title | `owa-people find` |
| Events inside a date window | `owa-cal events --search` |
| Teams messages, newest first, with conversation ids | `owa-teams search` |

`owa-search` finds calendar events across all time, which `owa-cal events
--search` cannot.

## Auth and scope

The token is audience `substrate` with scope
`66a88757-258c-4c72-893c-3e8bed4d6899/.default`, the same one `owa-teams
search` uses. The One Outlook Web client mints it; no extra sign-in.

The endpoint (`substrate.office.com/searchservice/api/v3/query`) is
Microsoft-internal and undocumented. It can change without notice.

## Commands

```sh
owa-search "quarterly report"
owa-search query "quarterly report"
owa-search "SPFx build" --source teams,mail --top 25 --pretty
owa-search "kari nordmann" --source people
owa-search "budget received>=2026-01-01" --source mail
owa-search "roadmap" --profile work
```

`owa-search query <text>` and `owa-search <text>` are the same command; the
word `query` is optional. To search for the literal word `query`, `schema`
or `help`, put `query` in front: `owa-search query help`. Text after `--`
is always query text, which is how a query starts with a dash:
`owa-search -- -draft budget`.

| Flag | Meaning |
|---|---|
| `--source <list>` | Comma-separated: `files`, `mail`, `teams`, `calendar`, `external`, `people`. Default: all but `people`. |
| `--top <n>` | Rows to return. Default 10. |
| `--pretty` | Human-readable output. |
| `--profile <alias>` | owa-piggy profile. Repeat it, or use `-A`, to search several tenants. |

The query text is KQL: `"exact phrase"`, `a OR b`, `received>=2026-01-01`.

`people` answers name queries only, so it is not in the default set.
`external` is content indexed through Microsoft 365 Copilot connectors.

## Output

A JSON array in ranked order:

```json
[
  {
    "type": "files",
    "id": "AAAAAExample",
    "title": "Quarterly report",
    "url": "https://contoso.sharepoint.com/sites/finance/report.docx",
    "source": "SharePoint",
    "kind": "Word",
    "date": "2026-01-02T03:04:05Z",
    "from": {"name": "Kari Nordmann", "email": ""},
    "snippet": "the quarterly report covers ..."
  }
]
```

- `type` is the `--source` name the row came from.
- `source` and `kind` are the service's own labels (`SharePoint`,
  `OneDriveBusiness`, `Teams`, `Exchange`, a connector name; `Word`, `Chat`,
  `Email`, `Event`, `Site`).
- `date` is the last-modified time for files, the sent time for mail and
  Teams messages, the start time for events, and empty for people.
- `from` is the sender, the event organizer, the file's author (name only),
  or the person.
- A mail row's `id` works with `owa-mail show --id <id>`.

## Error modes

- Exit `2` for a missing query, an unknown `--source`, or a bad `--top`.
- Exit `11` when the profile needs a reseed (`owa-piggy reseed`).
- Exit `10` for network failures, `14` when rate-limited.
- The service can fail one source and still answer the request. `owa-search`
  prints the rows it got, exits `0`, and writes one line per problem to
  stderr: `warn: no answer for files; results may be incomplete`. Check
  stderr before treating a result as complete.
- `note: output truncated at <n> results` on stderr means more matches exist.

## Retry and idempotency

Searching changes nothing. A failed request is retried twice and is safe to
rerun. Result counts and order can differ slightly between identical runs.

## Security notes

Rows contain document titles, message snippets and names from your tenant.
Treat the output like mail. The access token stays in memory and is never
printed.
