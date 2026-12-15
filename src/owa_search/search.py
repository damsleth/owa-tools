"""Substrate Search v3: the engine behind the office.com search box.

One request asks several entity types at once and gets back one interleaved,
ranked list. Everything here was probed live on 2026-12-15 (see AGENTS.md);
the API is undocumented.

Other tools may import this module (`run`, `get_token`) for their own
Substrate searches. It imports no tool package.
"""
import html
import re
import uuid

from owa_core import auth as _core
from owa_core import http
from owa_core.errors import UsageError
from owa_core.secrets import redact

TOOL_NAME = 'owa-search'
AUDIENCE = 'substrate'
# The plain `substrate` audience lacks SubstrateSearch-Internal; the search
# resource's own app id carries it.
SCOPE = '66a88757-258c-4c72-893c-3e8bed4d6899/.default'
URL = 'https://substrate.office.com/searchservice/api/v3/query'

# Without `x-scenario` every request 400s. The flights are server feature
# flags: EnableCopilotSearch makes Event work (it 500s otherwise) and lets
# Email page; EnableWprInterleavingRequest merges the types into one ranking.
HEADERS = {
    'Accept': 'application/json',
    'x-scenario': 'aihub.search',
    'x-client-flights': 'EnableCopilotSearch,nwEnableCopilotSearch,EnableWprInterleavingRequest',
}
PAGE_SIZE = 25  # ponytail: largest merged page probed; raise if a bigger one is verified
DEFAULT_RETRY = 2  # a search is a read; replaying it is safe

_THREAD_TYPE = 'Extension_SkypeSpaces_ConversationPost_Extension_ThreadType_String'
_SCORE = {'Field': 'Score', 'SortDirection': 'Desc'}

# --source name -> (EntityType, extra request keys). `Fields: []` returns the
# service's default field set; Chat's default set has no sender, so it is named.
SOURCES = {
    'files': ('File', {}),
    'mail': ('Email', {'Sort': _SCORE}),
    'teams': ('Chat', {'ContentSources': ['Teams'], 'Sort': _SCORE, 'Fields': [
        'From', 'Sender', 'Subject', 'Preview', 'DateTimeSent', 'DateTimeReceived',
        'ClientThreadId', 'ClientConversationId', 'InternetMessageId', 'Extensions', _THREAD_TYPE,
    ]}),
    'calendar': ('Event', {'Sort': _SCORE, 'RequestIntent': 'Recall'}),
    'external': ('External', {'Connections': ['Connectors']}),
    'people': ('People', {}),
}
# People answers name queries only and owa-people already covers those, so it
# is opt-in.
DEFAULT_SOURCES = ('files', 'mail', 'teams', 'calendar', 'external')
_SOURCE_OF = {entity: name for name, (entity, _) in SOURCES.items()}


def parse_sources(value):
    """`'teams,mail'` -> `['teams', 'mail']`, rejecting unknown names."""
    names = [part.strip().lower() for part in value.split(',') if part.strip()]
    unknown = [name for name in names if name not in SOURCES]
    if unknown or not names:
        raise UsageError(f'--source takes a comma-separated list of: {", ".join(SOURCES)}')
    return list(dict.fromkeys(names))


def get_token(config, *, tool_name=TOOL_NAME, debug=False):
    return _core.get_token_for_config(
        config, tool_name=tool_name, audience=AUDIENCE, scope=SCOPE, debug=debug,
    ).access_token


def build_body(query, sources, *, offset, size, cvid, logical_id, sort='relevance'):
    """One page request. `sort='time'` is newest first, per type, unmerged."""
    entities = []
    for name in sources:
        entity_type, extra = SOURCES[name]
        request = {'EntityType': entity_type, 'IdFormat': 'EwsId', 'Fields': [], **extra}
        if sort == 'time':
            request['Sort'] = {'Field': 'Time', 'SortDirection': 'Desc'}
        entities.append(request)
    body = {
        'EntityRequests': entities,
        'RequestOptions': {
            'Query': {'QueryString': query},
            'From': offset,
            'Size': size,
            # The only snippet Email gets; harmless for the rest.
            'ComputedFields': [{
                'ComputationType': 'ContentExtraction', 'ExtractionType': 'Caption',
                'MaxExtractLength': 200, 'OutputFieldName': 'HitHighlightedSummary',
            }],
        },
        # Later pages 400 unless they reuse page one's pair.
        'Cvid': cvid,
        'LogicalId': logical_id,
    }
    if sort != 'time':
        body['RequestOptions']['Sort'] = {'Field': 'Relevance', 'SortDirection': 'Desc'}
        body['ResponseMetadata'] = ['WholePageRankings']
        # With MultiEntityMerge alone the response carries no ranking at all.
        body['WholePageRankingOptions'] = {
            'SupportedRankingVersion': 'V3',
            'MultiEntityMerge': [{
                'EntityTypes': [SOURCES[name][0] for name in sources],
                'MergeInline': True, 'From': offset, 'Size': size,
            }],
            'EnableEnrichedRanking': True,
            'EnableLayoutHints': True,
            'SupportedSerpRegions': ['ContextRegion'],
            'EntityResultTypeRankingOptions': [{'ResultType': 'Answer', 'MaxEntitySetCount': 6}],
        }
    return body


def _innermost_error(error):
    """The deepest `Code: Message` of the service's nested error."""
    last = ''
    while isinstance(error, dict):
        text = ': '.join(str(part) for part in (error.get('Code'), error.get('Message')) if part)
        last = text or last
        inner = error.get('InnerError')
        error = inner[0] if isinstance(inner, list) and inner else inner
    return last or 'unknown error'


def parse_page(payload, sources):
    """`(hits, more, warnings)` from one response, hits in ranked order.

    A failing type does not fail the call: the service answers 200 with a
    top-level `Error`, or drops the type's group without saying anything.
    Both come back as warnings so the caller never prints a silently short list.
    """
    payload = payload or {}
    hits, more, answered = [], False, set()
    for group in payload.get('ResultSetGroups') or []:
        for result_set in group.get('ResultSets') or []:
            answered.update(result_set.get('Types') or group.get('Types') or [])
            more = more or bool(result_set.get('MoreResultsAvailable'))
            hits.extend(result_set.get('Results') or [])
    ranking = [
        entity_id
        for page in (payload.get('WholePageRelevanceResponse') or {}).get('WholePageRankings') or []
        for card in page.get('ResultsCards') or []
        for entity_id in card.get('EntityIds') or []
    ]
    if ranking:
        by_id = {hit.get('Id'): hit for hit in hits}
        ranked = [by_id[entity_id] for entity_id in dict.fromkeys(ranking) if entity_id in by_id]
        # Keep anything the ranking left out rather than dropping it.
        hits = ranked + [hit for hit in hits if hit.get('Id') not in set(ranking)]
    warnings = []
    if payload.get('Error'):
        warnings.append(f'search partly failed: {redact(_innermost_error(payload["Error"]))}')
    missing = [name for name in sources if SOURCES[name][0] not in answered]
    if missing:
        warnings.append(f'no answer for {", ".join(missing)}; results may be incomplete')
    return hits, more, warnings


def run(access_token, query, sources, *, top, sort='relevance', debug=False, retry=DEFAULT_RETRY):
    """Page until `top` hits. Returns `(raw_hits, truncated, warnings)`."""
    cvid, logical_id = str(uuid.uuid4()), str(uuid.uuid4())
    size = min(PAGE_SIZE, top)
    hits, seen, warnings, offset = [], set(), [], 0
    while True:
        body = build_body(query, sources, offset=offset, size=size,
                          cvid=cvid, logical_id=logical_id, sort=sort)
        payload = http.request('POST', URL, token=access_token, body=body,
                               headers=HEADERS, retry=retry, debug=debug).json
        page, more, page_warnings = parse_page(payload, sources)
        warnings.extend(w for w in page_warnings if w not in warnings)
        # Consecutive pages overlap by an id or two.
        added = 0
        for hit in page:
            hit_id = hit.get('Id')
            if hit_id and hit_id in seen:
                continue
            seen.add(hit_id)
            hits.append(hit)
            added += 1
        offset += len(page)  # a short page must not skip the rows behind it
        if len(hits) >= top:
            return hits[:top], more or len(hits) > top, warnings
        if not more or not added:
            # `more` with nothing new means the service stalled: still truncated.
            return hits, more, warnings


_HIGHLIGHT = re.compile(r'</?c\d+>')            # wraps the matched words
_TAG = re.compile(r'</?[A-Za-z][^<>]*>')        # tag-shaped only: `a < b > c` survives


def _clean(text):
    """Snippets carry highlight tags (`<c0>`), links and entities."""
    text = _TAG.sub(' ', _HIGHLIGHT.sub('', str(text or '')))
    return ' '.join(html.unescape(text).split())


def _person(resource):
    address = ((resource.get('From') or {}).get('EmailAddress')
               or (resource.get('Sender') or {}).get('EmailAddress') or {})
    return {'name': address.get('Name') or '', 'email': address.get('Address') or ''}


def normalize_hit(hit):
    """One raw hit of any type -> the flat row `owa-search` prints."""
    resource = hit.get('Resource') or {}
    entity_type = hit.get('EntityType') or ''
    source = _SOURCE_OF.get(entity_type, entity_type.lower())
    if source in ('mail', 'teams'):
        sender = _person(resource)
        date = resource.get('DateTimeSent') or resource.get('DateTimeReceived')
    elif source == 'calendar':
        sender = {'name': resource.get('OrganizerName') or '', 'email': resource.get('OrganizerAddress') or ''}
        date = resource.get('Start')
    elif source == 'people':
        sender = {'name': resource.get('DisplayName') or '', 'email': resource.get('UserPrincipalName') or ''}
        date = ''
    else:
        sender = {'name': resource.get('DisplayAuthor') or resource.get('ModifiedBy') or '', 'email': ''}
        date = resource.get('LastModifiedTime') or resource.get('Created')
    computed = ((hit.get('Computations') or {}).get('HitHighlightedSummary') or {}).get('Value')
    snippet = (computed or resource.get('HitHighlightedSummary') or resource.get('Preview')
               or resource.get('Summary') or resource.get('BodyPreview') or resource.get('JobTitle'))
    return {
        'type': source,
        'id': hit.get('Id') or '',
        'title': _clean(hit.get('Title') or resource.get('Subject') or resource.get('DisplayName')),
        'url': hit.get('Url') or '',
        'source': hit.get('ContentSource') or '',
        'kind': hit.get('SemanticType') or '',
        'date': str(date or '').strip('"'),  # connector dates arrive JSON-quoted
        'from': sender,
        'snippet': _clean(snippet),
    }


def format_pretty(rows):
    if not rows:
        return 'No matches.'
    out = []
    for row in rows:
        when = row['date'][:10]
        who = row['from']['name'] or row['from']['email']
        out.append(f"{row['type']:8}  {when:10}  {row['title'][:80]}" + (f'  ({who})' if who else ''))
        if row['snippet']:
            out.append(f"{'':22}{row['snippet'][:110]}")
        if row['url']:
            out.append(f"{'':22}{row['url']}")
    return '\n'.join(out)
