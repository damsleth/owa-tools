"""Token acquisition for owa-teams - a three-door tool.

owa-teams reads three surfaces, each behind its own owa-piggy token (the third,
Substrate Search for `search`, is described at SEARCH_SCOPE below):

  1. **Graph** (`graph` audience, `https://graph.microsoft.com/v1.0`) for
     enumeration: `/me/joinedTeams`, `/teams/{id}/channels`, `/me/chats`. These
     work on the plain graph token the One Outlook Web client already carries.

  2. **chatsvc / ic3** (`ic3` audience, `https://ic3.teams.office.com`) for
     message *bodies*. Channel + chat message bodies are NOT readable on Graph
     under owa-piggy's FOCI client: `/teams/.../messages` requires
     `ChannelMessage.Read.All`, which AADSTS65002 blocks. The Teams web client
     reads them from the chat service at
     `https://teams.microsoft.com/api/chatsvc/{region}/v1/...` instead, and
     owa-piggy mints an `ic3`-audience bearer that the chat service accepts.
     Verified live 2026-06-02 (acme profile, emea): an `ic3` bearer returns
     200 on the channel-messages endpoint across every channel tested. No
     skypetoken / authsvc exchange is needed for reads.

The chat service is regional: the path carries a short region segment
(`emea`/`amer`/`apac`/`ind`/...). v1 pins it via `config.teams_region`
(default `emea`); proper resolution (the authsvc `regionGtms.chatService`
round-trip) is a later enhancement - see AGENTS.md.
"""

from owa_core import auth as _core

TOOL_NAME = 'owa-teams'

GRAPH_AUDIENCE = 'graph'
GRAPH_BASE = 'https://graph.microsoft.com/v1.0'

CHATSVC_AUDIENCE = 'ic3'
CHATSVC_HOST = 'https://teams.microsoft.com'
DEFAULT_REGION = 'emea'

# Third door: Substrate Search (what the Teams search box calls). The plain
# `substrate` audience lacks SubstrateSearch-Internal; the One Outlook Web
# client can mint the search resource itself by app id (verified 2026-12-15),
# so no Teams client binding is needed.
SEARCH_AUDIENCE = 'substrate'
SEARCH_SCOPE = '66a88757-258c-4c72-893c-3e8bed4d6899/.default'
SEARCH_URL = 'https://substrate.office.com/searchservice/api/v2/query'


def resolve_region(config):
    region = (config.get('teams_region') or DEFAULT_REGION).strip().lower()
    return region or DEFAULT_REGION


def graph_setup(config, debug=False):
    """Return (access_token, base) for the Graph enumeration surface."""
    token = _core.get_token_for_config(
        config, tool_name=TOOL_NAME, audience=GRAPH_AUDIENCE, debug=debug,
    )
    return token.access_token, GRAPH_BASE


def chatsvc_setup(config, debug=False, region=None):
    """Return (access_token, base) for the regional chat service.

    `base` is `https://teams.microsoft.com/api/chatsvc/{region}/v1`; endpoints
    hang off `/users/ME/conversations/...`. A non-empty `region` overrides the
    configured/default region for this call only (it is normalized the same way
    as `config.teams_region`); otherwise `resolve_region(config)` applies.
    """
    token = _core.get_token_for_config(
        config, tool_name=TOOL_NAME, audience=CHATSVC_AUDIENCE, debug=debug,
    )
    region = (region or '').strip().lower() or resolve_region(config)
    base = f'{CHATSVC_HOST}/api/chatsvc/{region}/v1'
    return token.access_token, base


def search_setup(config, debug=False):
    """Return (access_token, url) for the Substrate Search query endpoint."""
    token = _core.get_token_for_config(
        config, tool_name=TOOL_NAME, audience=SEARCH_AUDIENCE, scope=SEARCH_SCOPE, debug=debug,
    )
    return token.access_token, SEARCH_URL
