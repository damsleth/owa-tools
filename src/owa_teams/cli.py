"""Argument parsing and dispatch for the `owa-teams` command.

owa-teams is pipe-friendly: JSON on stdout, logs on stderr. --pretty switches
stdout to a human-readable view. It reads Microsoft Teams across three doors
(see auth.py): Graph for enumeration (teams / channels / chats), the regional
chat service for message bodies (channel + chat messages), which the plain
Graph token cannot read under owa-piggy's FOCI client, and Substrate Search
for `search`.

Read-only v1. Posting messages, listing team members, and Teams meeting
metadata (which belongs with owa-cal) are deferred - see AGENTS.md.

Subcommands are parsed manually (no argparse subparsers) to match the rest of
the suite; each cmd_* fn owns its own flag loop and acquires the audience it
needs.
"""
import json
import os
import sys

from owa_core import modes as mode_mod
from owa_core import schema as schema_mod
from owa_core import tty as tty_mod
from owa_core.errors import OwaError, UsageError, _require_value, emit_error, emit_message
from owa_search import search as search_mod

from . import __version__
from . import api as api_mod
from . import auth as auth_mod
from . import config as config_mod
from . import teams as teams_mod
from .format import (
    format_channels_pretty,
    format_chats_pretty,
    format_members_pretty,
    format_messages_pretty,
    format_search_pretty,
    format_teams_pretty,
)


def _error(msg):
    emit_message(msg)


def _info(msg):
    print(msg, file=sys.stderr)


def _debug_enabled(config):
    return bool(config.get('debug')) or os.environ.get('TEAMS_DEBUG') == '1'


def _require_int(flag, args):
    value, args = _require_value(flag, args)
    try:
        return int(value), args
    except ValueError:
        raise UsageError(f'{flag} requires an integer, got: {value}')


def _page_size(config, default=50):
    try:
        return max(1, min(int(config.get('page_size') or default), 50))
    except (TypeError, ValueError):
        return default


def print_help():
    print("""owa-teams - Microsoft Teams CLI for Microsoft 365

Usage: owa-teams <command> [options]

Global options:
  --debug, --verbose  Print HTTP requests and response bodies on errors
                      (also: TEAMS_DEBUG=1)
  --profile <alias>   owa-piggy profile alias for this invocation.

Commands:
  teams               List my joined teams (alias: ls)
  channels            List a team's channels (--team <id>)
  chats               List my 1:1 / group / meeting chats
  messages            Read channel or chat messages (--channel <id> | --chat <id>)
  search              Search Teams messages (alias: query)
  members             List chat or channel members (--chat <id> | --channel <id>)
  send                Send or reply to a chat/channel message (mutating)
  config              View or update configuration
  refresh             Force a token refresh and verify Graph access
  help                Show this help

Channels:
  channels --team <team-id>      Team id (flag or bare positional)
  --top <n> | --all              Cap output (default 50) or fetch every page

Chats:
  --top <n> | --all              Cap output (default 50) or fetch every page

Search:
  search <query> | --q <query>   KQL query text, newest hits first. Each row's
                                 conversationId feeds messages --chat, or
                                 --channel when threadType is topic.
  --top <n>                      Max hits (default 25)

Members:
  members --chat <id>            Chat members (via Graph; works)
  members --channel <id> --team <id>
                                 Channel members (Graph; scope-walled under the
                                 FOCI client - returns exit 12)

Send:
  send --chat <id> --text <msg>          Post to a chat
  send --channel <id> --text <msg>       Post to a channel (new thread)
  --reply-to <root-id>                   Reply under a channel thread root
  --subject <text>                       Subject for a new channel thread
  --html                                 Treat --text as raw HTML (no escaping)
  --mention <mri[=Name]>                 Add an @-mention (repeatable)
  --attachment <url|name=url>            Attach a link card (repeatable)
  --region <region>                      Chatsvc region for this call only
  --confirm                              Skip the interactive confirmation prompt

Messages:
  messages --channel <id>        Channel conversation id (19:...@thread.tacv2);
                                 posts + replies, threaded by rootMessageId.
  messages --chat <id>           Chat conversation id (19:...@unq.gbl.spaces);
                                 flat message list.
  --team <id>                    Team id, echoed into channel-message metadata.
  --region <region>              Chatsvc region for this call only (emea/amer/...);
                                 overrides config.teams_region.
  --since <iso>                  Only messages at/after this ISO-8601 time; stops
                                 paging older once the cutoff is crossed.
  --limit <n>                    Max pages to fetch (default 4, ~50 msgs/page).
  --system-events                Include system events and empty bodies.

Auth:
  Enumeration (teams/channels/chats) uses the Graph token. Message bodies use
  an ic3-audience token against the regional chat service. The region defaults
  to 'emea'; pin another with: owa-teams config --region <emea|amer|apac|...>
  or override a single read with: owa-teams messages ... --region <region>
  search uses a Substrate Search token (minted by owa-piggy, no extra setup).

Examples:
  owa-teams teams --pretty
  owa-teams channels --team 11111111-1111-1111-1111-111111111111 --pretty
  owa-teams chats --type meeting
  owa-teams messages --channel "19:abc@thread.tacv2" --pretty
  owa-teams messages --chat "19:def@unq.gbl.spaces" --limit 2
  owa-teams members --chat "19:def@unq.gbl.spaces" --pretty
  owa-teams search "SPFx" --pretty
  owa-teams send --chat "19:def@unq.gbl.spaces" --text "hello" --confirm
  owa-teams send --channel "19:abc@thread.tacv2" --reply-to 1665994613428 --text "agreed" --confirm""")
    print()
    print(schema_mod.MULTI_PROFILE_HELP)
    print()
    print(schema_mod.MACHINE_SURFACE_HELP)


# ---------------------------------------------------------------------------
# Subcommands
# ---------------------------------------------------------------------------

def cmd_teams(args, config):
    pretty = False
    while args:
        flag, args = args[0], args[1:]
        if flag == '--pretty':
            pretty = True
        else:
            raise UsageError(f'Unknown flag: {flag}')
    debug = _debug_enabled(config)
    access_token, base = auth_mod.graph_setup(config, debug=debug)
    data = api_mod.graph_get(base, teams_mod.joined_teams_endpoint(), access_token, debug=debug)
    rows = teams_mod.normalize_teams(data)
    print(format_teams_pretty(rows) if pretty else json.dumps(rows))
    return 0


def _pop_top_all(flag, args, top, fetch_all):
    """Shared --top/--all handling for the enumeration commands."""
    if flag == '--top':
        value, args = _require_int(flag, args)
        if value < 1:
            raise UsageError('--top requires a positive integer')
        return value, False, args
    if flag == '--all':
        return None, True, args
    raise UsageError(f'Unknown flag: {flag}')


def cmd_channels(args, config):
    team, args = schema_mod.pop_positional_id(args)
    pretty = fetch_all = False
    top = 50
    while args:
        flag, args = args[0], args[1:]
        if flag == '--team':
            team, args = _require_value(flag, args)
        elif flag == '--pretty':
            pretty = True
        elif flag in ('--top', '--all'):
            top, fetch_all, args = _pop_top_all(flag, args, top, fetch_all)
        else:
            raise UsageError(f'Unknown flag: {flag}')
    if not team:
        raise UsageError('channels requires --team <team-id> (or a bare positional id)')
    debug = _debug_enabled(config)
    access_token, base = auth_mod.graph_setup(config, debug=debug)
    data, truncated = api_mod.graph_collect(
        base, teams_mod.channels_endpoint(team), access_token,
        top=None if fetch_all else top, debug=debug,
    )
    rows = teams_mod.normalize_channels(data)
    if truncated:
        _info(f'note: output truncated at {top} channels; use --top <n> or --all for more')
    print(format_channels_pretty(rows) if pretty else json.dumps(rows))
    return 0


def cmd_chats(args, config):
    chat_type = ''
    pretty = fetch_all = False
    top = 50
    while args:
        flag, args = args[0], args[1:]
        if flag == '--type':
            chat_type, args = _require_value(flag, args)
        elif flag == '--pretty':
            pretty = True
        elif flag in ('--top', '--all'):
            top, fetch_all, args = _pop_top_all(flag, args, top, fetch_all)
        else:
            raise UsageError(f'Unknown flag: {flag}')
    debug = _debug_enabled(config)
    access_token, base = auth_mod.graph_setup(config, debug=debug)
    page = min(top, 50) if not fetch_all else 50
    data, truncated = api_mod.graph_collect(
        base, teams_mod.chats_endpoint(top=page), access_token,
        top=None if fetch_all else top, debug=debug,
    )
    rows = teams_mod.normalize_chats(data, chat_type=chat_type)
    if truncated:
        _info(f'note: output truncated at {top} chats; use --top <n> or --all for more')
    print(format_chats_pretty(rows) if pretty else json.dumps(rows))
    return 0


def cmd_messages(args, config):
    channel = chat = team = since = region = ''
    limit = 4
    pretty = include_system = False
    while args:
        flag, args = args[0], args[1:]
        if flag == '--channel':
            channel, args = _require_value(flag, args)
        elif flag == '--chat':
            chat, args = _require_value(flag, args)
        elif flag == '--team':
            team, args = _require_value(flag, args)
        elif flag == '--region':
            region, args = _require_value(flag, args)
        elif flag == '--since':
            since, args = _require_value(flag, args)
        elif flag == '--limit':
            limit, args = _require_int(flag, args)
            limit = max(1, min(limit, 50))
        elif flag == '--system-events':
            include_system = True
        elif flag == '--pretty':
            pretty = True
        else:
            raise UsageError(f'Unknown flag: {flag}')
    if bool(channel) == bool(chat):
        raise UsageError('messages requires exactly one of --channel <id> or --chat <id>')

    since_dt = None
    if since:
        since_dt = teams_mod.parse_iso(since)
        if since_dt is None:
            raise UsageError(f'--since requires an ISO-8601 timestamp, got: {since}')

    debug = _debug_enabled(config)
    access_token, base = auth_mod.chatsvc_setup(config, debug=debug, region=region)
    conversation_id = channel or chat
    raw = api_mod.chatsvc_messages(
        base, conversation_id, access_token,
        page_size=_page_size(config), max_pages=limit, since_dt=since_dt, debug=debug,
    )
    if channel:
        rows = teams_mod.normalize_channel_messages(
            raw, team_id=team, channel_id=channel, include_system=include_system,
        )
    else:
        rows = teams_mod.normalize_chat_messages(
            raw, chat_id=chat, include_system=include_system,
        )
    # Warn when we hit the page cap so the user knows output may be incomplete.
    if len(raw) >= _page_size(config) * limit:
        _info(f'note: output may be truncated (page cap {limit}); use --limit to fetch more')
    print(format_messages_pretty(rows) if pretty else json.dumps(rows))
    return 0


def cmd_search(args, config):
    query = ''
    words = []
    top = 25
    pretty = False
    while args:
        flag, args = args[0], args[1:]
        if not flag.startswith('-'):
            words.append(flag)  # bare words anywhere: `search release deploy --top 5`
        elif flag == '--q':
            query, args = _require_value(flag, args)
        elif flag == '--top':
            top, args = _require_int(flag, args)
            if top < 1:
                raise UsageError('--top requires a positive integer')
        elif flag == '--pretty':
            pretty = True
        else:
            raise UsageError(f'Unknown flag: {flag}')
    if query and words:
        raise UsageError('search takes a positional query or --q <text>, not both')
    query = (query or ' '.join(words)).strip()
    if not query:
        raise UsageError('search requires a query (positional or --q <text>)')
    debug = _debug_enabled(config)
    access_token = search_mod.get_token(config, tool_name=auth_mod.TOOL_NAME, debug=debug)
    hits, truncated, warnings = search_mod.run(
        access_token, teams_mod.search_query(query), ['teams'], top=top, sort='time', debug=debug,
    )
    rows = [teams_mod.normalize_search_hit(hit) for hit in hits]
    for warning in warnings:
        _info(f'warn: {warning}')
    if truncated:
        _info(f'note: output truncated at {len(rows)} hits; use --top <n> for more')
    print(format_search_pretty(rows) if pretty else json.dumps(rows))
    return 0


def cmd_members(args, config):
    chat = channel = team = ''
    pretty = False
    while args:
        flag, args = args[0], args[1:]
        if flag == '--chat':
            chat, args = _require_value(flag, args)
        elif flag == '--channel':
            channel, args = _require_value(flag, args)
        elif flag == '--team':
            team, args = _require_value(flag, args)
        elif flag == '--pretty':
            pretty = True
        else:
            raise UsageError(f'Unknown flag: {flag}')
    if bool(chat) == bool(channel):
        raise UsageError('members requires exactly one of --chat <id> or --channel <id>')
    if channel and not team:
        raise UsageError('members --channel also requires --team <team-id>')

    debug = _debug_enabled(config)
    access_token, base = auth_mod.graph_setup(config, debug=debug)
    if chat:
        endpoint = teams_mod.chat_members_endpoint(chat)
    else:
        # Channel/team members need ChannelMember.Read.All, which the FOCI client
        # lacks; this surfaces as ScopeInsufficientError (exit 12). See AGENTS.md.
        endpoint = teams_mod.channel_members_endpoint(team, channel)
    data = api_mod.graph_paginate(base, endpoint, access_token, debug=debug)
    rows = teams_mod.normalize_members(data)
    print(format_members_pretty(rows) if pretty else json.dumps(rows))
    return 0


def _parse_mention(value):
    """`--mention <mri[=Display Name]>` -> (mri, display)."""
    mri, sep, display = value.partition('=')
    mri = mri.strip()
    if not mri:
        raise UsageError('--mention requires an MRI (e.g. 8:orgid:<oid>[=Name])')
    return mri, (display.strip() if sep else '')


def _parse_attachment(value):
    """`--attachment <url>` or `--attachment <name=url>` -> (name, url)."""
    name, sep, url = value.partition('=')
    if not sep:
        url, name = name, ''
    name, url = name.strip(), url.strip()
    if not url:
        raise UsageError('--attachment requires a url (or name=url)')
    return (name or url), url


def cmd_send(args, config):
    channel = chat = reply_to = subject = content = region = ''
    html = confirmed = False
    mentions = []
    attachments = []
    while args:
        flag, args = args[0], args[1:]
        if flag == '--channel':
            channel, args = _require_value(flag, args)
        elif flag == '--chat':
            chat, args = _require_value(flag, args)
        elif flag == '--reply-to':
            reply_to, args = _require_value(flag, args)
        elif flag == '--subject':
            subject, args = _require_value(flag, args)
        elif flag == '--text':
            content, args = _require_value(flag, args)
        elif flag == '--html':
            html = True
        elif flag == '--mention':
            value, args = _require_value(flag, args)
            mentions.append(_parse_mention(value))
        elif flag == '--attachment':
            value, args = _require_value(flag, args)
            attachments.append(_parse_attachment(value))
        elif flag == '--region':
            region, args = _require_value(flag, args)
        elif flag == '--confirm':
            confirmed = True
        else:
            raise UsageError(f'Unknown flag: {flag}')
    if bool(channel) == bool(chat):
        raise UsageError('send requires exactly one of --channel <id> or --chat <id>')
    if not content:
        raise UsageError('send requires a message body (--text <msg>)')

    conversation_id = channel or chat
    target = f'channel {channel}' if channel else f'chat {chat}'
    tty_mod.require_confirm_or_tty(confirm=confirmed, action='send message')

    mention_objs = [
        teams_mod.build_mention(i, mri, display)
        for i, (mri, display) in enumerate(mentions)
    ]
    attachment_objs = [
        teams_mod.build_file_attachment(i, name, url)
        for i, (name, url) in enumerate(attachments)
    ]
    body = teams_mod.build_message_body(
        content, html=html, mentions=mention_objs, attachments=attachment_objs,
        root_message_id=reply_to, subject=subject,
    )

    debug = _debug_enabled(config)
    access_token, base = auth_mod.chatsvc_setup(config, debug=debug, region=region)
    _info(f'sending to {target}...')
    payload = api_mod.chatsvc_post(base, conversation_id, body, access_token, debug=debug)
    print(json.dumps(teams_mod.normalize_send_result(conversation_id, body, payload)))
    return 0


def cmd_config(args, config):
    region = page_size = ''
    while args:
        flag, args = args[0], args[1:]
        if flag == '--region':
            region, args = _require_value(flag, args)
        elif flag == '--page-size':
            page_size, args = _require_value(flag, args)
        else:
            raise UsageError(f'Unknown flag: {flag}')

    changed = False
    if region:
        config_mod.config_set('teams_region', region.strip().lower())
        _info(f'teams_region saved: {region.strip().lower()}')
        changed = True
    if page_size:
        config_mod.config_set('page_size', page_size)
        _info(f'page_size saved: {page_size}')
        changed = True
    if changed:
        return 0

    _info(f'Config file: {config_mod.CONFIG_PATH}')
    _info(f"  teams_region={config.get('teams_region') or '(not set - default emea)'}")
    _info(f"  page_size={config.get('page_size') or '(not set - default 50)'}")
    return 0


def cmd_refresh(args, config):
    if args:
        raise UsageError(f'Unknown flag: {args[0]}')
    _info('Refreshing token...')
    debug = _debug_enabled(config)
    try:
        access_token, base = auth_mod.graph_setup(config, debug=debug)
    except OwaError as error:
        return emit_error(error)
    me = api_mod.graph_get(base, 'me?$select=displayName,userPrincipalName', access_token, debug=debug)
    if not isinstance(me, dict):
        _error('Auth verification failed.')
        return 1
    if me.get('userPrincipalName'):
        _info(f"Connected to Graph as {me.get('displayName')} ({me['userPrincipalName']})")
    return 0


# ---------------------------------------------------------------------------
# Dispatch
# ---------------------------------------------------------------------------

AUTHED_COMMANDS = {'teams', 'channels', 'chats', 'messages', 'search', 'members', 'send'}

_TEAMS_FLAGS = [
    schema_mod.flag('--pretty', summary='Human-readable table (default: JSON)'),
]

_TOP_ALL_FLAGS = [
    schema_mod.flag('--top', value='<n>', summary='Cap output at n items (default 50)'),
    schema_mod.flag('--all', summary='Fetch every page (overrides --top)'),
]

_CHANNELS_FLAGS = [
    schema_mod.flag('--team', value='<team-id>', summary='Team id (flag or positional)'),
    *_TOP_ALL_FLAGS,
    schema_mod.flag('--pretty', summary='Human-readable table (default: JSON)'),
]

_CHATS_FLAGS = [
    schema_mod.flag('--type', value='<oneOnOne|group|meeting>', summary='Filter by chat type'),
    *_TOP_ALL_FLAGS,
    schema_mod.flag('--pretty', summary='Human-readable table (default: JSON)'),
]

_SEARCH_FLAGS = [
    schema_mod.flag('--q', value='<text>', summary='Query text (or a bare positional)'),
    schema_mod.flag('--top', value='<n>', summary='Max hits (default 25)'),
    schema_mod.flag('--pretty', summary='Human-readable view (default: JSON)'),
]

_MEMBERS_FLAGS = [
    schema_mod.flag('--chat', value='<conv-id>', summary='Chat id (members via Graph)'),
    schema_mod.flag('--channel', value='<conv-id>', summary='Channel id (needs --team; scope-walled)'),
    schema_mod.flag('--team', value='<team-id>', summary='Team id (required with --channel)'),
    schema_mod.flag('--pretty', summary='Human-readable table (default: JSON)'),
]

_SEND_FLAGS = [
    schema_mod.flag('--channel', value='<conv-id>', summary='Channel conversation id to post to'),
    schema_mod.flag('--chat', value='<conv-id>', summary='Chat conversation id to post to'),
    schema_mod.flag('--text', value='<msg>', summary='Message body'),
    schema_mod.flag('--html', summary='Treat --text as a raw HTML body (no escaping)'),
    schema_mod.flag('--reply-to', value='<root-id>', summary='Reply under a channel thread root (rootMessageId)'),
    schema_mod.flag('--subject', value='<text>', summary='Subject for a new channel thread'),
    schema_mod.flag('--mention', value='<mri[=Name]>', summary='Add an @-mention (repeatable)', repeatable=True),
    schema_mod.flag('--attachment', value='<url|name=url>', summary='Attach a link card (repeatable)', repeatable=True),
    schema_mod.flag('--region', value='<region>', summary='Chatsvc region for this call only (overrides config)'),
    schema_mod.flag('--confirm', summary='Skip the interactive confirmation prompt'),
]

_MESSAGES_FLAGS = [
    schema_mod.flag('--channel', value='<conv-id>', summary='Channel conversation id (threaded)'),
    schema_mod.flag('--chat', value='<conv-id>', summary='Chat conversation id (flat)'),
    schema_mod.flag('--team', value='<team-id>', summary='Team id, echoed into channel metadata'),
    schema_mod.flag('--region', value='<region>', summary='Chatsvc region for this call only (overrides config)'),
    schema_mod.flag('--since', value='<iso>', summary='Only messages at/after this ISO-8601 time (stops paging older)'),
    schema_mod.flag('--limit', value='<n>', summary='Max pages to fetch (default 4)'),
    schema_mod.flag('--system-events', summary='Include system events and empty bodies (e.g. AddMember)'),
    schema_mod.flag('--pretty', summary='Human-readable view (default: JSON)'),
]

_CONFIG_FLAGS = [
    schema_mod.flag('--region', value='<region>', summary='Pin the chatsvc region (emea/amer/...)'),
    schema_mod.flag('--page-size', value='<n>', summary='Pin the chatsvc page size (max 50)'),
]

COMMAND_SCHEMA = [
    schema_mod.command('teams', 'List my joined teams', auth='graph', flags=_TEAMS_FLAGS, aliases=['ls']),
    schema_mod.command('channels', "List a team's channels", auth='graph', flags=_CHANNELS_FLAGS),
    schema_mod.command('chats', 'List my chats', auth='graph', flags=_CHATS_FLAGS),
    schema_mod.command('messages', 'Read channel or chat messages', auth='ic3', flags=_MESSAGES_FLAGS),
    schema_mod.command('search', 'Search Teams messages', auth='substrate',
                       flags=_SEARCH_FLAGS, aliases=['query']),
    schema_mod.command('members', 'List chat or channel members', auth='graph', flags=_MEMBERS_FLAGS),
    schema_mod.command('send', 'Send or reply to a chat/channel message', auth='ic3',
                       mutates=True, confirmation=True, idempotent=False, flags=_SEND_FLAGS),
    schema_mod.command('refresh', 'Force a token refresh', auth='graph'),
    schema_mod.command('config', 'View or update configuration', mutates=True, flags=_CONFIG_FLAGS),
]

_HANDLERS = {
    'teams': cmd_teams,
    'channels': cmd_channels,
    'chats': cmd_chats,
    'messages': cmd_messages,
    'search': cmd_search,
    'members': cmd_members,
    'send': cmd_send,
}


def _main(argv):
    handled = schema_mod.maybe_emit_schema(argv, tool='owa-teams', commands=COMMAND_SCHEMA)
    if handled is not None:
        return handled

    if not argv:
        print_help()
        return 0
    if argv[0] in ('help', '--help', '-h'):
        print_help()
        return 0
    if argv[0] in ('--version', '-v'):
        print(f'owa-teams {__version__}')
        return 0

    argv, debug_flag, profile_override = mode_mod.strip_global_flags(argv)

    if not argv:
        print_help()
        return 0

    cmd, rest = argv[0], argv[1:]
    cmd = schema_mod.resolve_alias(cmd, COMMAND_SCHEMA)

    help_rc = schema_mod.maybe_emit_subcommand_help(
        cmd, rest, tool='owa-teams', commands=COMMAND_SCHEMA,
    )
    if help_rc is not None:
        return help_rc

    config = config_mod.load_config()
    if debug_flag:
        config['debug'] = True
        _info('DEBUG: verbose logging enabled')
    if profile_override:
        config['owa_piggy_profile'] = profile_override

    if cmd == 'config':
        return cmd_config(rest, config)
    if cmd == 'refresh':
        return cmd_refresh(rest, config)

    if cmd not in AUTHED_COMMANDS:
        raise UsageError(f"Unknown command: {cmd}. Run 'owa-teams help' for usage.")

    schema_mod.precheck_required_args(cmd, rest, commands=COMMAND_SCHEMA)
    return _HANDLERS[cmd](rest, config)


def main(argv=None):
    return mode_mod.run_with_output_modes(
        'owa-teams', sys.argv[1:] if argv is None else argv, _main,
        commands=COMMAND_SCHEMA,
    )
