"""owa-search: body builder, paging, normalizer, CLI. No network, no real tokens."""
import json
import types

import pytest

from owa_core.errors import UsageError
from owa_core.http import Response
from owa_search import cli
from owa_search import search as search_mod


def _hit(n, entity='File', **resource):
    return {'EntityType': entity, 'Id': f'id-{n}', 'Title': f'Title {n}',
            'Url': f'https://contoso.sharepoint.com/doc{n}', 'ContentSource': 'SharePoint',
            'SemanticType': 'Word', 'Resource': resource}


def _page(hits, more=False, ranking=None, types=('File',), error=None):
    payload = {'ResultSetGroups': [{'Types': list(types), 'ResultSets': [
        {'Types': list(types), 'Results': hits, 'MoreResultsAvailable': more}]}]}
    if ranking is not None:
        payload['WholePageRelevanceResponse'] = {'WholePageRankings': [
            {'ResultsCards': [{'EntityIds': ranking}]}]}
    if error:
        payload['Error'] = error
    return payload


def _serve(monkeypatch, pages):
    bodies = []

    def fake_request(method, url, *, body, headers, **k):
        assert (method, url) == ('POST', search_mod.URL)
        assert headers['x-scenario'] == 'aihub.search'
        assert 'EnableWprInterleavingRequest' in headers['x-client-flights']
        bodies.append(body)
        return Response(status=200, headers={}, json=pages[len(bodies) - 1], bytes=b'')

    monkeypatch.setattr(search_mod.http, 'request', fake_request)
    return bodies


def test_get_token_mints_search_scope(monkeypatch):
    seen = {}

    def fake_get(config, *, tool_name, audience, scope=None, debug=False):
        seen.update(tool_name=tool_name, audience=audience, scope=scope)
        return types.SimpleNamespace(access_token='stok')

    monkeypatch.setattr(search_mod._core, 'get_token_for_config', fake_get)
    assert search_mod.get_token({}) == 'stok'
    assert seen == {'tool_name': 'owa-search', 'audience': 'substrate', 'scope': search_mod.SCOPE}


def test_parse_sources():
    assert search_mod.parse_sources('Teams, mail,teams') == ['teams', 'mail']
    for bad in ('bogus', 'teams,bogus', ' , '):
        with pytest.raises(UsageError):
            search_mod.parse_sources(bad)


def test_build_body_merged():
    body = search_mod.build_body('a OR b', ['files', 'teams'], offset=25, size=25, cvid='c', logical_id='l')
    assert [e['EntityType'] for e in body['EntityRequests']] == ['File', 'Chat']
    assert body['EntityRequests'][1]['ContentSources'] == ['Teams']
    options = body['RequestOptions']
    assert (options['Query']['QueryString'], options['From'], options['Size']) == ('a OR b', 25, 25)
    merge = body['WholePageRankingOptions']['MultiEntityMerge'][0]
    assert merge == {'EntityTypes': ['File', 'Chat'], 'MergeInline': True, 'From': 25, 'Size': 25}
    assert body['WholePageRankingOptions']['EnableEnrichedRanking'] is True
    assert (body['Cvid'], body['LogicalId']) == ('c', 'l')


def test_build_body_time_sort_is_unmerged():
    body = search_mod.build_body('x', ['teams'], offset=0, size=5, cvid='c', logical_id='l', sort='time')
    assert body['EntityRequests'][0]['Sort'] == {'Field': 'Time', 'SortDirection': 'Desc'}
    assert 'WholePageRankingOptions' not in body
    # the shared SOURCES table must not have been mutated
    assert search_mod.SOURCES['teams'][1]['Sort']['Field'] == 'Score'


def test_parse_page_orders_by_ranking_and_tolerates_empty():
    hits, more, warnings = search_mod.parse_page(
        _page([_hit(1), _hit(2), _hit(3)], more=True, ranking=['id-3', 'id-1', 'gone']), ['files'])
    assert [h['Id'] for h in hits] == ['id-3', 'id-1']
    assert (more, warnings) == (True, [])
    assert search_mod.parse_page(None, []) == ([], False, [])


def test_parse_page_warns_on_error_and_missing_type():
    error = {'Code': 'Outer', 'InnerError': [{'Code': 'InstantSearchFailed', 'Message': 'try again'}]}
    _, _, warnings = search_mod.parse_page(_page([_hit(1)], error=error), ['files', 'mail'])
    assert warnings == [
        'search partly failed: InstantSearchFailed: try again',
        'no answer for mail; results may be incomplete',
    ]
    assert search_mod._innermost_error({}) == 'unknown error'


def test_run_pages_with_one_session_and_dedupes(monkeypatch):
    bodies = _serve(monkeypatch, [
        _page([_hit(1), _hit(2)], more=True),
        _page([_hit(2), _hit(3)], more=True),
        _page([_hit(4), _hit(5)], more=True),
    ])
    hits, truncated, warnings = search_mod.run('tok', 'q', ['files'], top=4)
    assert [h['Id'] for h in hits] == ['id-1', 'id-2', 'id-3', 'id-4']
    assert truncated is True and warnings == []
    assert [b['RequestOptions']['From'] for b in bodies] == [0, 4, 8]
    assert len({(b['Cvid'], b['LogicalId']) for b in bodies}) == 1


def test_run_stops_when_exhausted_or_stuck(monkeypatch):
    _serve(monkeypatch, [_page([_hit(1)], more=False)])
    assert search_mod.run('tok', 'q', ['files'], top=10)[:2] == ([_hit(1)], False)
    # a page of nothing new ends the loop even if the service claims more
    _serve(monkeypatch, [_page([_hit(1)], more=True), _page([_hit(1)], more=True)])
    hits, truncated, _ = search_mod.run('tok', 'q', ['files'], top=10)
    assert (len(hits), truncated) == (1, False)


def test_run_reports_each_warning_once(monkeypatch):
    _serve(monkeypatch, [_page([_hit(1)], more=True), _page([_hit(2)], more=False)])
    _, _, warnings = search_mod.run('tok', 'q', ['files', 'mail'], top=5)
    assert warnings == ['no answer for mail; results may be incomplete']


def test_normalize_file_hit_strips_markup():
    hit = _hit(1, DisplayAuthor='Kari Nordmann', LastModifiedTime='2026-01-02T03:04:05Z',
               HitHighlightedSummary='fallback')
    hit['Computations'] = {'HitHighlightedSummary': {'Value': 'the <c0>SPFx</c0>\r\n build &amp; deploy <ddd/>'}}
    assert search_mod.normalize_hit(hit) == {
        'type': 'files', 'id': 'id-1', 'title': 'Title 1', 'url': 'https://contoso.sharepoint.com/doc1',
        'source': 'SharePoint', 'kind': 'Word', 'date': '2026-01-02T03:04:05Z',
        'from': {'name': 'Kari Nordmann', 'email': ''}, 'snippet': 'the SPFx build & deploy',
    }


@pytest.mark.parametrize('entity, resource, expected', [
    ('Email', {'From': {'EmailAddress': {'Name': 'Ola', 'Address': 'ola@example.com'}},
               'DateTimeReceived': '2026-02-01T00:00:00Z', 'Preview': 'hei'},
     ('mail', '2026-02-01T00:00:00Z', {'name': 'Ola', 'email': 'ola@example.com'}, 'hei')),
    ('Chat', {'Sender': {'EmailAddress': {'Name': 'Kari', 'Address': 'kari@example.com'}},
              'DateTimeSent': '2026-02-02T00:00:00Z', 'Preview': 'ok'},
     ('teams', '2026-02-02T00:00:00Z', {'name': 'Kari', 'email': 'kari@example.com'}, 'ok')),
    ('Event', {'OrganizerName': 'Ola', 'OrganizerAddress': 'ola@example.com',
               'Start': '2026-03-01T09:00:00Z', 'BodyPreview': 'agenda'},
     ('calendar', '2026-03-01T09:00:00Z', {'name': 'Ola', 'email': 'ola@example.com'}, 'agenda')),
    ('People', {'DisplayName': 'Kari Nordmann', 'UserPrincipalName': 'kari@example.com', 'JobTitle': 'Engineer'},
     ('people', '', {'name': 'Kari Nordmann', 'email': 'kari@example.com'}, 'Engineer')),
    ('External', {'LastModifiedTime': '"2026-04-01T00:00:00Z"', 'Summary': 'wiki page'},
     ('external', '2026-04-01T00:00:00Z', {'name': '', 'email': ''}, 'wiki page')),
])
def test_normalize_per_type(entity, resource, expected):
    row = search_mod.normalize_hit({'EntityType': entity, 'Resource': resource})
    assert (row['type'], row['date'], row['from'], row['snippet']) == expected


def test_normalize_tolerates_empty_and_unknown_type():
    assert search_mod.normalize_hit({})['type'] == ''
    row = search_mod.normalize_hit({'EntityType': 'Bookmark', 'Resource': {'DisplayName': 'x'}})
    assert (row['type'], row['title']) == ('bookmark', 'x')


def test_format_pretty():
    assert search_mod.format_pretty([]) == 'No matches.'
    rows = [search_mod.normalize_hit(_hit(1, DisplayAuthor='Kari', LastModifiedTime='2026-01-02T03:04:05Z',
                                          Summary='about things')),
            search_mod.normalize_hit({'EntityType': 'People', 'Resource': {'DisplayName': 'Ola'}})]
    lines = search_mod.format_pretty(rows).splitlines()
    assert lines[0] == 'files     2026-01-02  Title 1  (Kari)'
    assert lines[1].strip() == 'about things'
    assert lines[2].strip() == 'https://contoso.sharepoint.com/doc1'
    assert lines[3].rstrip() == 'people                Ola  (Ola)'


# --- CLI ---------------------------------------------------------------------

def _fake_run(monkeypatch, result=None):
    calls = []
    monkeypatch.setattr(cli.search_mod, 'get_token', lambda config, debug=False: 'tok')

    def run(token, query, sources, *, top, debug=False):
        calls.append({'query': query, 'sources': sources, 'top': top})
        return result or ([_hit(1)], False, [])

    monkeypatch.setattr(cli.search_mod, 'run', run)
    return calls


def test_cli_bare_query_emits_json_and_quiet_stderr(monkeypatch, capsys):
    calls = _fake_run(monkeypatch)
    assert cli.main(['quarterly', 'report']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)[0]['id'] == 'id-1'
    assert out.err == ''
    assert calls == [{'query': 'quarterly report', 'sources': list(search_mod.DEFAULT_SOURCES), 'top': 10}]


def test_cli_query_word_flags_and_pretty(monkeypatch, capsys):
    calls = _fake_run(monkeypatch)
    assert cli.main(['query', 'x', '--source', 'teams,mail', '--top', '3', '--pretty', '--profile', 'work']) == 0
    assert calls == [{'query': 'x', 'sources': ['teams', 'mail'], 'top': 3}]
    assert capsys.readouterr().out.startswith('files ')


def test_cli_warnings_and_truncation_go_to_stderr(monkeypatch, capsys):
    _fake_run(monkeypatch, ([_hit(1)], True, ['no answer for mail; results may be incomplete']))
    assert cli.main(['x', '--top', '1']) == 0
    out = capsys.readouterr()
    assert json.loads(out.out)
    assert out.err.splitlines() == [
        'warn: no answer for mail; results may be incomplete',
        'note: output truncated at 1 results; use --top <n> for more',
    ]


@pytest.mark.parametrize('argv', [
    ['--source', 'teams'],          # no query
    ['x', '--top', '0'],
    ['x', '--top', 'many'],
    ['x', '--source', 'bogus'],
    ['x', '--frobnicate'],
    ['x', '--top'],
    ['x', '--profile'],
])
def test_cli_usage_errors_exit_2_before_auth(monkeypatch, capsys, argv):
    def boom(*a, **k):
        raise AssertionError('auth reached before argument validation')

    monkeypatch.setattr(cli.search_mod, 'get_token', boom)
    assert cli.main(argv) == 2
    assert capsys.readouterr().out == ''


def test_cli_help_version_schema(capsys):
    assert cli.main([]) == 0
    assert 'owa-search <query>' in capsys.readouterr().out
    assert cli.main(['--help']) == 0
    capsys.readouterr()
    assert cli.main(['--version']) == 0
    assert capsys.readouterr().out.startswith('owa-search ')
    assert cli.main(['schema']) == 0
    assert json.loads(capsys.readouterr().out)['commands'][0]['name'] == 'query'
    assert cli.main(['query', '--help']) == 0
    assert 'owa-search query' in capsys.readouterr().out
    assert cli.main(['--debug']) == 0   # only global flags -> help


def test_cli_auth_failure_maps_to_exit_code(monkeypatch, capsys):
    from owa_core.errors import AuthExpiredError

    def expired(config, debug=False):
        raise AuthExpiredError('reseed needed')

    monkeypatch.setattr(cli.search_mod, 'get_token', expired)
    assert cli.main(['x']) == 11
    assert capsys.readouterr().out == ''
