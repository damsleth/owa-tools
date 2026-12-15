"""owa-teams search: Substrate Search auth, paging, normalizer, CLI. No network."""
import json
import types

import pytest

from owa_core.http import Response
from owa_teams import api as api_mod
from owa_teams import auth as auth_mod
from owa_teams import cli
from owa_teams import teams as teams_mod
from owa_teams.format import format_search_pretty

CHAT = '19:11111111-1111-1111-1111-111111111111_22222222-2222-2222-2222-222222222222@unq.gbl.spaces'


def _hit(n, thread=CHAT):
    return {'Source': {
        'InternetMessageId': str(1700000000000 + n),
        'ClientThreadId': thread,
        'Extensions': {'SkypeSpaces_ConversationPost_Extension_ThreadType': 'chat'},
        'From': {'EmailAddress': {'Name': 'Nordmann, Kari', 'Address': 'kari@example.com'}},
        'DateTimeSent': '2026-01-02T03:04:05.678Z',
        'Subject': '',
        'Preview': 'Hei Ola,\r\n\r\n  the SPFx build\r\nis green',
    }}


def _page(hits, more):
    return {'EntitySets': [{'ResultSets': [{'Results': hits, 'MoreResultsAvailable': more}]}]}


def test_search_setup_mints_search_scope(monkeypatch):
    seen = {}

    def fake_get(config, *, tool_name, audience, scope=None, debug=False):
        seen.update(audience=audience, scope=scope)
        return types.SimpleNamespace(access_token='stok')

    monkeypatch.setattr(auth_mod._core, 'get_token_for_config', fake_get)
    assert auth_mod.search_setup({}) == ('stok', auth_mod.SEARCH_URL)
    assert seen == {'audience': 'substrate', 'scope': auth_mod.SEARCH_SCOPE}


def test_build_search_body_wraps_query_and_carries_session():
    body = teams_mod.build_search_body('a OR b', offset=25, cvid='c', logical_id='l')
    req = body['EntityRequests'][0]
    assert req['query']['queryString'] == 'NOT (isClientSoftDeleted:TRUE) AND (a OR b)'
    assert (req['from'], req['size']) == (25, 25)
    assert (body['cvid'], body['logicalId'], body['scenario']['Name']) == ('c', 'l', 'powerbar')


def test_normalize_search_hit():
    row = teams_mod.normalize_search_hit(_hit(1))
    assert row == {
        'id': '1700000000001',
        'conversationId': CHAT,
        'threadType': 'chat',
        'from': {'name': 'Nordmann, Kari', 'email': 'kari@example.com'},
        'timestamp': '2026-01-02T03:04:05.678Z',
        'subject': '',
        'preview': 'Hei Ola, the SPFx build is green',
    }
    assert teams_mod.normalize_search_hit({})['conversationId'] == ''


def test_search_page_tolerates_empty_payload():
    assert teams_mod.search_page({}) == ([], False)
    assert teams_mod.search_page(_page([], False)) == ([], False)


def _serve(monkeypatch, pages):
    bodies = []

    def fake_request(method, url, *, body, **k):
        assert method == 'POST'
        bodies.append(body)
        return Response(status=200, headers={}, json=pages[len(bodies) - 1], bytes=b'')

    monkeypatch.setattr(api_mod.http, 'request', fake_request)
    return bodies


def test_search_messages_pages_with_one_session(monkeypatch):
    bodies = _serve(monkeypatch, [
        _page([_hit(i) for i in range(25)], True),
        _page([_hit(i) for i in range(25, 30)], False),
    ])
    hits, truncated = api_mod.search_messages('https://s/q', 'x', 'tok', top=100)
    assert (len(hits), truncated) == (30, False)
    assert [b['EntityRequests'][0]['from'] for b in bodies] == [0, 25]
    assert len({(b['cvid'], b['logicalId']) for b in bodies}) == 1


def test_search_messages_stops_at_top(monkeypatch):
    bodies = _serve(monkeypatch, [_page([_hit(i) for i in range(25)], True)])
    hits, truncated = api_mod.search_messages('https://s/q', 'x', 'tok', top=10)
    assert (len(hits), truncated, len(bodies)) == (10, True, 1)


def test_search_messages_stops_on_empty_page(monkeypatch):
    bodies = _serve(monkeypatch, [_page([_hit(1)], True), _page([], True)])
    hits, truncated = api_mod.search_messages('https://s/q', 'x', 'tok', top=100)
    assert (len(hits), truncated, len(bodies)) == (1, True, 2)


def test_cli_search_joins_bare_words_anywhere(monkeypatch, capsys):
    monkeypatch.setattr(cli.config_mod, 'load_config', lambda: {})
    monkeypatch.setattr(cli.auth_mod, 'search_setup', lambda config, debug=False: ('tok', 'https://s/q'))
    seen = {}
    monkeypatch.setattr(cli.api_mod, 'search_messages',
                        lambda url, query, tok, *, top, debug=False: seen.update(q=query) or ([], False))
    assert cli._main(['search', '--top', '5', 'release', 'deploy']) == 0
    assert seen['q'] == 'release deploy'
    assert capsys.readouterr().err == ''


def test_cli_search_routes_positional_and_alias(monkeypatch, capsys):
    monkeypatch.setattr(cli.config_mod, 'load_config', lambda: {})
    monkeypatch.setattr(cli.auth_mod, 'search_setup', lambda config, debug=False: ('tok', 'https://s/q'))
    seen = {}

    def fake_search(url, query, tok, *, top, debug=False):
        seen.update(query=query, top=top)
        return [_hit(1)], True

    monkeypatch.setattr(cli.api_mod, 'search_messages', fake_search)
    assert cli._main(['query', 'SPFx', '--top', '1']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)[0]['conversationId'] == CHAT
    assert 'truncated at 1' in out.err
    assert seen == {'query': 'SPFx', 'top': 1}
    assert cli._main(['search', '--q', 'SPFx', '--pretty']) == 0
    assert 'Nordmann, Kari' in capsys.readouterr().out


@pytest.mark.parametrize('argv, match', [
    (['search'], 'requires a query'),
    (['search', 'x', '--top', '0'], 'positive'),
    (['search', 'x', '--bogus'], 'Unknown flag'),
    (['search', 'x', '--q', 'y'], 'not both'),
])
def test_cli_search_usage_errors(monkeypatch, argv, match):
    monkeypatch.setattr(cli.config_mod, 'load_config', lambda: {})
    with pytest.raises(cli.UsageError, match=match):
        cli._main(argv)


def test_format_search_pretty():
    assert format_search_pretty([]) == 'No matches.'
    text = format_search_pretty([teams_mod.normalize_search_hit(_hit(1))])
    assert '2026-01-02 03:04' in text and CHAT in text
