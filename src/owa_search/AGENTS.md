# AGENTS.md

`owa_search` is the cross-source search CLI and the owner of the Substrate
Search v3 engine (`search.py`). Read-only. Other tools may import
`owa_search.search`; this package imports no tool package.

Everything below was probed live on 2026-12-15 on three tenants. The API is
undocumented, so re-probe before changing the request.

- **Endpoint and token.** `POST substrate.office.com/searchservice/api/v3/query`
  with audience `substrate` and scope
  `66a88757-258c-4c72-893c-3e8bed4d6899/.default` (the search resource's app
  id; the plain `substrate` audience lacks `SubstrateSearch-Internal`). The
  One Outlook Web client mints it.
- **Two headers carry the behaviour.** Without `x-scenario` every request
  400s. `x-client-flights` holds server feature flags:
  `EnableCopilotSearch` + `nwEnableCopilotSearch` make Event work (it 500s
  without them) and let Email page past its first ~8 hits;
  `EnableWprInterleavingRequest` merges all types into one ranked list.
  Flags can change server-side without notice. If results degrade, capture a
  fresh request from the office.com search page and compare.
- **Ranking needs the full options block.** With `MultiEntityMerge` alone the
  response has no `WholePageRankings`. In merged mode `Results` holds only
  the hits that made the page; order comes from the card's `EntityIds`.
- **Paging.** `From` + `Size` on both `RequestOptions` and the merge entry,
  with page one's `Cvid` + `LogicalId` reused. Pages overlap by an id or two,
  so `run` dedupes on `Id`. `PAGE_SIZE` 25 is the largest merged page probed.
- **Partial failure is silent.** A failing type yields HTTP 200 plus a
  top-level `Error`, or its group is simply absent (seen for File on one
  tenant, where File alone returned 69 hits). `parse_page` turns both into
  warnings; the CLI prints them as `warn:` on stderr and still exits 0,
  matching the suite's `note:` / `warn:` pattern. Never drop the warnings.
- **Types.** Groups can mix types (`['Chat', 'Email']`), so key on each
  hit's `EntityType`. `Total` drifts between identical calls; only
  `MoreResultsAvailable` is used.
- **Fields.** `Fields: []` returns the default set. Chat's default set has
  no sender, so Chat names its fields. Email's only snippet is the computed
  caption (`RequestOptions.ComputedFields`). Snippets carry `<c0>` highlight
  tags and links; `_clean` strips them. Connector dates arrive JSON-quoted.
- **`sort='time'`** (engine only, not a CLI flag) sorts each type newest
  first and turns merging off. `Time` is the field name; `DateTimeSent` 400s.
- **People** answers name queries only and is opt-in (`--source people`).
- `query` is the only command and the word is optional. `cli._with_command`
  puts it in front of a bare search before the shared entry point runs, so
  the `--agent` / `--err-json` envelopes say `query` and never carry the
  search text as the command name.
- Fixtures are invented (Contoso, Kari/Ola Nordmann, `example.com`). Never
  paste real hits into tests or docs.

Nearest tests: `src/tests/search/`.

```bash
.venv/bin/ruff check src/owa_search src/tests/search
.venv/bin/python -m pytest -q src/tests/search
```
