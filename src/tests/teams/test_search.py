"""owa-teams search: normalizer and CLI over the owa_search engine. No network."""
import json

import pytest

from owa_teams import cli
from owa_teams import teams as teams_mod
from owa_teams.format import format_search_pretty

CHAT = '19:11111111-1111-1111-1111-111111111111_22222222-2222-2222-2222-222222222222@unq.gbl.spaces'


def _hit(n, thread=CHAT):
    return {'Resource': {
        'InternetMessageId': str(1700000000000 + n),
        'ClientThreadId': thread,
        'Extensions': {'SkypeSpaces_ConversationPost_Extension_ThreadType': 'chat'},
        'From': {'EmailAddress': {'Name': 'Nordmann, Kari', 'Address': 'kari@example.com'}},
        'DateTimeSent': '2026-01-02T03:04:05.678Z',
        'Subject': '',
        'Preview': 'Hei Ola,\r\n\r\n  the SPFx build\r\nis green',
    }}


def test_search_query_hides_soft_deleted():
    assert teams_mod.search_query('a OR b') == 'NOT (isClientSoftDeleted:TRUE) AND (a OR b)'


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


def _fake_engine(monkeypatch, result=None):
    monkeypatch.setattr(cli.config_mod, 'load_config', lambda: {})
    seen = {}

    def get_token(config, *, tool_name, debug=False):
        seen['tool_name'] = tool_name
        return 'tok'

    def run(token, query, sources, *, top, sort, debug=False):
        seen.update(query=query, sources=sources, top=top, sort=sort)
        return result or ([], False, [])

    monkeypatch.setattr(cli.search_mod, 'get_token', get_token)
    monkeypatch.setattr(cli.search_mod, 'run', run)
    return seen


def test_cli_search_joins_bare_words_anywhere(monkeypatch, capsys):
    seen = _fake_engine(monkeypatch)
    assert cli._main(['search', '--top', '5', 'release', 'deploy']) == 0
    assert seen == {'tool_name': 'owa-teams', 'sources': ['teams'], 'top': 5, 'sort': 'time',
                    'query': 'NOT (isClientSoftDeleted:TRUE) AND (release deploy)'}
    assert capsys.readouterr().err == ''


def test_cli_search_routes_positional_and_alias(monkeypatch, capsys):
    seen = _fake_engine(monkeypatch, ([_hit(1)], True, ['no answer for teams; results may be incomplete']))
    assert cli._main(['query', 'SPFx', '--top', '1']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)[0]['conversationId'] == CHAT
    assert 'warn: no answer for teams' in out.err and 'truncated at 1' in out.err
    assert seen['top'] == 1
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
