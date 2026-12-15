"""Argument parsing for `owa-search`."""

import json
import os
import sys

from owa_core import modes as mode_mod
from owa_core import schema as schema_mod
from owa_core.errors import UsageError, _require_value

from . import __version__
from . import search as search_mod

DEFAULT_TOP = 10


def _debug_enabled(config):
    return bool(config.get('debug')) or os.environ.get('OWA_SEARCH_DEBUG') == '1'


def print_help():
    print(f"""owa-search - one ranked search across Microsoft 365

Usage: owa-search <query> [options]
       owa-search query <query> [options]

Searches files, mail, Teams messages, calendar events and connector content
in one request and prints one list, best match first. The query is KQL.

Commands:
  query         Search (the default; the word `query` is optional)
  schema        Print machine-readable command schema

Options:
  --source <list>    Comma-separated: {', '.join(search_mod.SOURCES)}
                     (default: everything but people)
  --top <n>          Rows to return (default {DEFAULT_TOP})
  --pretty           Human-readable output
  --profile <alias>  owa-piggy profile

Examples:
  owa-search "quarterly report"
  owa-search "SPFx build" --source teams,mail --top 25 --pretty
  owa-search "kari nordmann" --source people
""")
    print(schema_mod.MULTI_PROFILE_HELP)
    print()
    print(schema_mod.MACHINE_SURFACE_HELP)


def cmd_query(args, config):
    words, sources, top, pretty = [], list(search_mod.DEFAULT_SOURCES), DEFAULT_TOP, False
    while args:
        flag, args = args[0], args[1:]
        if flag == '--':  # everything after is query text: `-- -draft budget`
            words.extend(args)
            break
        if flag == '--source':
            value, args = _require_value(flag, args)
            sources = search_mod.parse_sources(value)
        elif flag == '--top':
            value, args = _require_value(flag, args)
            try:
                top = int(value)
            except ValueError:
                top = 0
            if top < 1:
                raise UsageError('--top requires a positive integer')
        elif flag == '--pretty':
            pretty = True
        elif flag.startswith('-'):
            raise UsageError(f'Unknown flag: {flag}')
        else:
            words.append(flag)
    query = ' '.join(words).strip()
    if not query:
        raise UsageError('a query is required: owa-search <query>')
    debug = _debug_enabled(config)
    token = search_mod.get_token(config, debug=debug)
    hits, truncated, warnings = search_mod.run(token, query, sources, top=top, debug=debug)
    for warning in warnings:
        print(f'warn: {warning}', file=sys.stderr)
    if truncated:
        print(f'note: output truncated at {len(hits)} results; use --top <n> for more', file=sys.stderr)
    rows = [search_mod.normalize_hit(hit) for hit in hits]
    print(search_mod.format_pretty(rows) if pretty else json.dumps(rows, ensure_ascii=False))
    return 0


COMMAND_SCHEMA = [
    schema_mod.command('query', 'Ranked search across Microsoft 365', auth=search_mod.AUDIENCE, flags=[
        schema_mod.flag('<query>', summary='KQL query text', required=True),
        schema_mod.flag('--source', value='<list>',
                        summary=f'Comma-separated: {", ".join(search_mod.SOURCES)} (default: all but people)'),
        schema_mod.flag('--top', value='<n>', summary=f'Rows to return (default {DEFAULT_TOP})'),
        schema_mod.flag('--pretty', summary='Human-readable output'),
    ]),
]


def _main(argv):
    handled = schema_mod.maybe_emit_schema(argv, tool='owa-search', commands=COMMAND_SCHEMA)
    if handled is not None:
        return handled
    if not argv or argv == ['help'] or argv[0] in ('--help', '-h'):
        print_help()
        return 0
    if argv[0] in ('--version', '-v'):
        print(f'owa-search {__version__}')
        return 0

    config = {}
    filtered = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == '--':
            filtered.extend(argv[i:])
            break
        if a in ('--debug', '--verbose'):
            config['debug'] = True
        elif a in ('--profile', '-p'):
            if i + 1 >= len(argv):
                raise UsageError('--profile requires a value')
            config['owa_piggy_profile'] = argv[i + 1]
            i += 1
        else:
            filtered.append(a)
        i += 1
    rest = filtered[1:] if filtered[:1] == ['query'] else filtered
    help_rc = schema_mod.maybe_emit_subcommand_help('query', rest, tool='owa-search', commands=COMMAND_SCHEMA)
    if help_rc is not None:
        return help_rc
    return cmd_query(rest, config)


def _with_command(argv):
    """Put `query` in front of a bare search.

    ponytail: `query` is the only command, so the word is optional. The shared
    entry point names the command after the first bare word, which would put
    the user's search text into the `--agent` and `--err-json` envelopes.
    A search for the literal word "query" or "schema", or for "help" alone,
    needs `query` in front.
    """
    name = mode_mod.command_name(argv)
    bare = [a for a in argv if not a.startswith('-')]
    if not name or name in ('query', 'schema') or bare == ['help']:
        return argv
    return ['query', *argv]


def main(argv=None):
    return mode_mod.run_with_output_modes(
        'owa-search',
        _with_command(sys.argv[1:] if argv is None else argv),
        _main,
        commands=COMMAND_SCHEMA,
    )
