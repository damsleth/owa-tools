"""Shared HTTP helpers for Microsoft 365 APIs."""
import http.client
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

from .errors import (
    AuthExpiredError,
    ConflictError,
    InternalError,
    NetworkError,
    NotFoundError,
    RateLimitedError,
    ScopeInsufficientError,
)
from .secrets import redact, safe_url

RETRY_AFTER_CAP_SECONDS = 60


@dataclass(frozen=True)
class Response:
    status: int
    headers: dict
    json: object | None
    bytes: bytes
    next_link: str | None = None
    request_id: str | None = None


def _headers_dict(headers):
    if headers is None:
        return {}
    if hasattr(headers, 'items'):
        return {str(key): str(value) for key, value in headers.items()}
    return {}


def _parse_retry_after(value, default=2):
    if not value:
        return default
    try:
        return max(0, int(str(value).strip()))
    except (TypeError, ValueError):
        return default


def _retry_after(headers):
    """Retry-After seconds from a header map (any case), or None."""
    for key, value in headers.items():
        if key.lower() == 'retry-after':
            return _parse_retry_after(value, default=None)
    return None


def _request_id(headers):
    for key in ('request-id', 'client-request-id', 'x-ms-ags-diagnostic'):
        if key in headers:
            return headers[key]
        title = key.title()
        if title in headers:
            return headers[title]
    return None


def _read_error_body(error):
    try:
        return error.read().decode('utf-8', errors='replace')
    except Exception:
        return ''


def _raise_for_http_error(error, *, debug=False):
    status = error.code
    headers = _headers_dict(getattr(error, 'headers', None))
    body = redact(_read_error_body(error))
    if status == 401:
        raise AuthExpiredError('auth expired (401)', remediation='Run owa-piggy setup')
    if status == 403:
        # Google APIs send per-minute quota exhaustion as 403 rateLimitExceeded,
        # which is a wait-and-retry, not a missing scope.
        if 'ateLimitExceeded' in body or 'RATE_LIMIT_EXCEEDED' in body:
            raise RateLimitedError('rate limited (403)', retry_after=_retry_after(headers))
        raise ScopeInsufficientError('access denied (403)')
    if status == 404:
        raise NotFoundError('not found (404)')
    if status in (409, 412):
        raise ConflictError(f'conflict ({status})')
    if status == 429:
        raise RateLimitedError('rate limited (429)', retry_after=_retry_after(headers))
    if status >= 500:
        raise NetworkError(f'service unavailable ({status})')
    message = f'HTTP {status}'
    if debug and body:
        message = f'{message}: {body}'
    if headers:
        request_id = _request_id(headers)
        if request_id:
            message = f'{message} request_id={request_id}'
    raise InternalError(message)


def _decode_response(raw, *, raw_mode):
    if raw_mode:
        return None
    if not raw:
        return {}
    try:
        return json.loads(raw.decode('utf-8', errors='replace'))
    except json.JSONDecodeError as exc:
        raise InternalError('HTTP response was not valid JSON', cause=exc)


def _send(method, url, *, data, headers, timeout, retry, retry_statuses, debug, sleep, urlopen):
    """Open one request, riding Retry-After on `retry_statuses` up to `retry`
    times. Returns ``(status, headers, body_bytes)`` or raises OwaError."""
    while True:
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urlopen(req, timeout=timeout) as resp:
                raw_bytes = resp.read()
                return (
                    getattr(resp, 'status', getattr(resp, 'code', 200)),
                    _headers_dict(getattr(resp, 'headers', None)),
                    raw_bytes,
                )
        except urllib.error.HTTPError as error:
            if error.code not in retry_statuses or retry <= 0:
                _raise_for_http_error(error, debug=debug)
            wait = _parse_retry_after((getattr(error, 'headers', None) or {}).get('Retry-After'))
            if wait > RETRY_AFTER_CAP_SECONDS:
                raise RateLimitedError(
                    f'rate limited ({error.code}); server asked for {wait}s '
                    f'(>cap {RETRY_AFTER_CAP_SECONDS}s). Try again later.',
                    retry_after=wait,
                )
            if debug:
                print(f'DEBUG: {error.code} - retrying in {wait}s', file=sys.stderr)
            sleep(wait)
            retry -= 1
        except urllib.error.URLError as exc:
            raise NetworkError(f'network error: {redact(exc.reason)}', cause=exc)
        except (OSError, http.client.HTTPException) as exc:
            raise NetworkError('network transport failed or response interrupted', cause=exc)


def request(
    method,
    url,
    *,
    token,
    body=None,
    headers=None,
    timeout=30,
    retry=0,
    raw=False,
    debug=False,
    sleep=time.sleep,
    urlopen=urllib.request.urlopen,
):
    """Issue one HTTP request and return a Response or raise OwaError."""
    all_headers = {'Authorization': f'Bearer {token}'}
    if headers:
        all_headers.update(headers)
    data = None
    if body is not None:
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        else:
            data = json.dumps(body).encode('utf-8')
            all_headers.setdefault('Content-Type', 'application/json')
    if debug:
        print(f'DEBUG: {method} {safe_url(url)}', file=sys.stderr)
        if body is not None and not isinstance(body, (bytes, bytearray)):
            print(f'DEBUG: body: {redact(json.dumps(body))[:500]}', file=sys.stderr)

    status, resp_headers, raw_bytes = _send(
        method, url, data=data, headers=all_headers, timeout=timeout, retry=retry,
        retry_statuses=(429, 503), debug=debug, sleep=sleep, urlopen=urlopen,
    )
    payload = _decode_response(raw_bytes, raw_mode=raw)
    next_link = payload.get('@odata.nextLink') if isinstance(payload, dict) else None
    return Response(
        status=status,
        headers=resp_headers,
        json=payload,
        bytes=raw_bytes,
        next_link=next_link,
        request_id=_request_id(resp_headers),
    )


def request_unauthenticated(
    method,
    url,
    *,
    body=None,
    headers=None,
    timeout=30,
    retry=0,
    retry_statuses=(429, 503),
    debug=False,
    sleep=time.sleep,
    urlopen=urllib.request.urlopen,
):
    """Issue one HTTP request WITHOUT an Authorization header.

    Used for pre-signed URLs (e.g. Graph upload-session `uploadUrl`s)
    where attaching a bearer token would break the request. Returns a
    Response and applies the same Retry-After handling as `request`, but
    never decodes JSON automatically - the caller reads `Response.bytes`
    (and may parse). Raises OwaError subclasses, mapping transport errors
    to NetworkError and HTTP error statuses to the shared typed errors.
    Successful statuses (including 202 Accepted) are returned as-is so
    callers can drive multi-step protocols.

    `retry_statuses` is the set of HTTP codes retried (with Retry-After
    backoff) while `retry > 0`. It defaults to `(429, 503)`; upload
    sessions widen it to the full transient 5xx set, which Graph's
    resumable-upload guidance says to ride through.
    """
    all_headers = dict(headers or {})
    data = bytes(body) if isinstance(body, (bytes, bytearray)) else body
    if debug:
        print(f'DEBUG: {method} {safe_url(url)} (unauthenticated)', file=sys.stderr)
    status, resp_headers, raw_bytes = _send(
        method, url, data=data, headers=all_headers, timeout=timeout, retry=retry,
        retry_statuses=retry_statuses, debug=debug, sleep=sleep, urlopen=urlopen,
    )
    return Response(
        status=status,
        headers=resp_headers,
        json=None,
        bytes=raw_bytes,
        request_id=_request_id(resp_headers),
    )


def paginate(
    first_url,
    *,
    token,
    headers=None,
    retry=0,
    max_pages=None,
    on_truncate=None,
    debug=False,
    urlopen=urllib.request.urlopen,
    sleep=time.sleep,
):
    """Yield items from Graph-style `value` pages (`@odata.nextLink`, or
    SharePoint's bare `odata.nextLink`)."""
    pages = 0
    url = first_url
    while url:
        response = request(
            'GET',
            url,
            token=token,
            headers=headers,
            retry=retry,
            debug=debug,
            urlopen=urlopen,
            sleep=sleep,
        )
        payload = response.json
        if isinstance(payload, dict) and isinstance(payload.get('value'), list):
            for item in payload['value']:
                yield item
            # SharePoint REST (odata=nometadata) uses the bare key.
            url = response.next_link or payload.get('odata.nextLink')
        else:
            yield payload
            return
        pages += 1
        if max_pages is not None and pages >= max_pages:
            if url and on_truncate is not None:
                on_truncate(pages, url)
            return


def paginate_by_token(
    url,
    *,
    token,
    list_key,
    params=None,
    max_pages=None,
    retry=0,
    debug=False,
    urlopen=urllib.request.urlopen,
    sleep=time.sleep,
):
    """Collect `list_key` items across Google-style pages (`nextPageToken`
    in the body, echoed back as the `pageToken` query param).

    Returns ``(items, next_page_token)``; the token is None when the last
    page was reached, else the continuation `max_pages` stopped at.
    """
    from urllib.parse import urlencode

    items = []
    page_params = dict(params or {})
    pages = 0
    while True:
        query = urlencode(page_params)
        payload = request(
            'GET', f'{url}?{query}' if query else url, token=token, retry=retry,
            debug=debug, urlopen=urlopen, sleep=sleep,
        ).json or {}
        items.extend(payload.get(list_key) or [])
        next_token = payload.get('nextPageToken')
        pages += 1
        if not next_token or (max_pages is not None and pages >= max_pages):
            return items, next_token
        page_params['pageToken'] = next_token
