"""A hardened HTTPS GET and HEAD, bounded in what they may open, send, and read back.

The HEAD, and a GET that reads no body, report a redirect instead of following it.

One rule for which URLs may be requested at all (`https_url_or_none`), one place a
request is built (`build_request`, which refuses everything that rule refuses and any
header that would break the request's framing), and one bounded body read
(`read_body`, capped in size and in time). `fetch_url` chains the three around an
opener from `build_opener`, whose redirect handler follows only https and keeps the
caller's headers in their origin; it is the ONE network seam, which every unit test
leaves alone: the pieces either side of it are tested on their own. `head_url` and
`get_no_follow_url` are the other two seams: a HEAD, or a GET whose body is never read,
through an opener from `build_no_follow_opener`, whose redirect handler follows nothing,
with `answer_head` turning what comes back into a `HeadAnswer`.

A pure library: no CLI, no `__main__`, standard library only. Each caller decides its
own headers (a User-Agent a vendor requires, a bearer token) and its own timeout; this
module decides only what is safe to send and how much may come back.
"""

from __future__ import annotations

import contextlib
import http.client
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import IO, NoReturn, Protocol

#: Per-call socket timeout (connect + each read) so a bound can interrupt in-flight I/O.
#: Default for callers, not a rule: `fetch_url` takes its timeout from the caller.
DEFAULT_TIMEOUT_SECONDS = 15.0

#: Max response body size (~20x a ~187 KB RSS shelf) to cut off unbounded servers.
BODY_LIMIT_BYTES = 4 * 1024 * 1024

#: Total body deadline checked between chunks to stop byte-at-a-time drip feeds
#: (4 socket timeouts: still allows <70 KB/s links while bounding slow drips).
BODY_DEADLINE_SECONDS = 60.0

#: Max bytes per `read1` call so size and deadline checks run at least this often.
_READ_CHUNK_BYTES = 64 * 1024

#: Unicode general categories starting with this letter are the control, format,
#: surrogate, private-use and unassigned characters. None belongs unescaped in a URL,
#: and no genuine vendor URL carries one, so `https_url_or_none` refuses the whole
#: class rather than naming the few that are known to do damage. When this was
#: written, media_feeds' cover-art code held the same constant for the same reason.
_UNSAFE_CATEGORY_PREFIX = "C"

#: Why a header is refused, and all the refusal says: never the name, never the value,
#: because a value may be a credential.
_HEADER_REFUSAL = "refusing a request header that is not printable ASCII"

#: Why a redirect is refused, and all the refusal says: never the target URL.
_REDIRECT_REFUSAL = "refusing a redirect to anything but an https URL with a host"

#: The methods `build_request` builds. GET reads a body; HEAD asks only for the status
#: and headers, which is all a caller needs to learn where an address redirects.
_METHODS = frozenset({"GET", "HEAD"})

#: The redirection statuses, 300 to 399: `answer_head` returns these instead of raising.
_REDIRECTS = range(300, 400)


# fuzz-target
def https_url_or_none(url: str) -> str | None:
    r"""`url` when it is an https URL with a host, else None.

    The one rule for a URL a record may carry or a request may be built from. A
    caller applies it wherever it decides a URL (so a rejected one becomes "no URL"
    in its own terms), and `build_request` applies it again at the sink, so none can
    reach the opener by any route.

    Admitted: an https URL with a non-empty ASCII host (that encodes cleanly as
    IDNA), valid optional port, ASCII path and query, no userinfo, no backslash or
    ``%`` in its netloc, and no whitespace or Unicode `C*` character (control,
    format, surrogate, private use, unassigned). Refused: every other scheme, a
    scheme-relative `//host/x`, an empty host, a `user:password@` prefix, `\` or `%`
    anywhere in the netloc, an invalid port, non-ASCII host/path/query, an invalid
    IDNA host, and a string `urlsplit` itself refuses.

    The character scan runs on the RAW string before parsing because `urlsplit`
    silently strips tab, CR, and LF.
    """
    if _has_unsafe_chars(url):
        return None
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    if not (
        parts.scheme == "https"
        and parts.hostname
        and parts.username is None
        and parts.password is None
        # `\` causes browser/urlsplit host divergence; `%` is unquoted by urllib.
        and "\\" not in parts.netloc
        and "%" not in parts.netloc
        and parts.netloc.isascii()
        and parts.path.isascii()
        and parts.query.isascii()
    ):
        return None
    try:
        _ = parts.port
        parts.hostname.encode("idna")
    except (ValueError, UnicodeError):
        return None
    return url


def _has_unsafe_chars(text: str) -> bool:
    """True when *text* contains whitespace or any Unicode ``C*`` character."""
    return any(
        char.isspace() or unicodedata.category(char).startswith(_UNSAFE_CATEGORY_PREFIX)
        for char in text
    )


def _is_printable_ascii(text: str) -> bool:
    """True when every character of `text` is printable ASCII (space through tilde).

    Excludes CR, LF, NUL, and controls (preventing header injection/truncation) and
    non-ASCII characters that `http.client` would fail to latin-1 encode while echoing
    the value in `UnicodeEncodeError`.
    """
    return text.isascii() and text.isprintable()


def build_request(
    url: str, headers: Mapping[str, str], *, method: str = "GET"
) -> urllib.request.Request:
    """A GET or HEAD request for `url`, carrying exactly the caller's `headers`.

    Raises `ValueError` for any method other than GET/HEAD, any URL rejected by
    `https_url_or_none`, or any header name/value that is not printable ASCII.
    Refusal messages never echo the URL, header name, or header value. Headers are
    attached as unredirected headers so `build_opener` re-attaches them only within
    the same origin.
    """
    if method not in _METHODS:
        raise ValueError("refusing a request method other than GET or HEAD")
    if https_url_or_none(url) is None:
        raise ValueError("refusing to request anything but an https URL with a host")
    if not all(
        _is_printable_ascii(name) and _is_printable_ascii(value)
        for name, value in headers.items()
    ):
        raise ValueError(_HEADER_REFUSAL)
    request = urllib.request.Request(url, method=method)
    for name, value in headers.items():
        request.add_unredirected_header(name, value)
    return request


def _origin(url: str) -> tuple[str, str, int | None]:
    """`url`'s scheme, lowercased host, and explicit port: what a redirect must keep."""
    try:
        parts = urllib.parse.urlsplit(url)
        port = parts.port
    except ValueError:
        raise ValueError(_REDIRECT_REFUSAL) from None
    return parts.scheme.lower(), (parts.hostname or "").lower(), port


def _extract_location(headers: http.client.HTTPMessage) -> str | None:
    """Return the first ``Location`` or ``URI`` redirect header, or ``None``."""
    if "location" in headers:
        return headers["location"]
    if "uri" in headers:
        return headers["uri"]
    return None


def _resolve_redirect_target(base_url: str, raw_location: str) -> str | None:
    """Resolve *raw_location* against *base_url* and validate as an https URL."""
    if _has_unsafe_chars(raw_location):
        return None
    try:
        joined = urllib.parse.urljoin(base_url, raw_location)
    except ValueError:
        return None
    return https_url_or_none(joined)


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to https, carrying the caller's headers only in-origin.

    Overrides ``http_error_302`` (and aliases 301/303/307/308) to validate
    ``Location`` before urllib parses it and to close ``fp`` without an unbounded
    ``fp.read()``.
    """

    def __init__(
        self,
        headers: Mapping[str, str],
        *,
        redirect_validator: Callable[[str], bool] | None = None,
    ) -> None:
        """Hold the caller's headers, to re-attach on a same-origin hop."""
        super().__init__()
        self._headers = dict(headers)
        self._redirect_validator = redirect_validator

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
    ) -> IO[bytes] | None:
        """Validate Location up front, enforce loop limits, and close *fp* boundedly."""
        raw_location = _extract_location(headers)
        if raw_location is None:
            return None
        newurl = _resolve_redirect_target(req.full_url, raw_location)
        if newurl is None:
            _refuse_redirect(fp)
        hop = self.redirect_request(req, fp, code, msg, headers, newurl)
        if hop is None:
            return None
        visited: dict[str, int] = getattr(req, "redirect_dict", {})
        if (
            visited.get(newurl, 0) >= self.max_repeats
            or len(visited) >= self.max_redirections
        ):
            raise urllib.error.HTTPError(
                req.full_url, code, self.inf_msg + msg, headers, fp
            )
        visited[newurl] = visited.get(newurl, 0) + 1
        hop.redirect_dict = visited  # type: ignore[attr-defined]
        fp.close()
        timeout = getattr(req, "timeout", DEFAULT_TIMEOUT_SECONDS)
        return self.parent.open(hop, timeout=timeout)  # type: ignore[no-any-return]

    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """The next hop for `newurl`; `ValueError` when it is not a valid https URL."""
        if https_url_or_none(newurl) is None:
            _refuse_redirect(fp)
        if self._redirect_validator is not None and not self._redirect_validator(
            newurl
        ):
            _refuse_redirect(fp, "redirect target disallowed")
        target = _origin(newurl)
        hop = super().redirect_request(req, fp, code, msg, headers, newurl)
        if hop is not None and target == _origin(req.full_url):
            for name, value in self._headers.items():
                hop.add_unredirected_header(name, value)
        return hop


def _refuse_redirect(fp: IO[bytes], reason: str = _REDIRECT_REFUSAL) -> NoReturn:
    """Close the redirect's own response, which is never read, and refuse the hop."""
    fp.close()
    # from None: the suppressed context may be urlsplit's error, quoting the port.
    raise ValueError(reason) from None


def _https_opener(
    redirect_handler: urllib.request.HTTPRedirectHandler,
) -> urllib.request.OpenerDirector:
    """An OpenerDirector keeping ProxyHandler/HTTPSHandler and dropping File/FTP/Data."""
    opener = urllib.request.OpenerDirector()
    for handler in (
        urllib.request.ProxyHandler(),
        urllib.request.UnknownHandler(),
        urllib.request.HTTPDefaultErrorHandler(),
        redirect_handler,
        urllib.request.HTTPSHandler(),
        urllib.request.HTTPErrorProcessor(),
    ):
        opener.add_handler(handler)
    return opener


def build_opener(
    headers: Mapping[str, str],
    *,
    redirect_validator: Callable[[str], bool] | None = None,
) -> urllib.request.OpenerDirector:
    """An HTTPS opener with the https-only redirect handler and no File/FTP/Data."""
    return _https_opener(
        _HttpsOnlyRedirectHandler(headers, redirect_validator=redirect_validator)
    )


class ChunkReader(Protocol):
    """What `read_body` needs of a response: `read1`, as an HTTP response provides it.

    `io.BytesIO` provides the same method, which is what lets the reader be tested
    against an in-memory body.
    """

    def read1(self, size: int, /) -> bytes:
        """Up to `size` bytes from at most one underlying read; empty at the end."""


def read_body(
    response: ChunkReader,
    *,
    limit: int = BODY_LIMIT_BYTES,
    deadline: float = BODY_DEADLINE_SECONDS,
    clock: Callable[[], float] = time.monotonic,
) -> bytes:
    """The whole body of `response`, bounded in size and in time.

    Uses `read1` rather than `read(n)` so the deadline is checked between underlying
    reads instead of blocking on a drip-feed server. Raises `ValueError` past `limit`
    and `TimeoutError` past `deadline` (`OSError`, matching socket timeouts). `clock`
    is injectable for deterministic deadline tests.
    """
    started = clock()
    chunks: list[bytes] = []
    received = 0
    while chunk := response.read1(_READ_CHUNK_BYTES):
        received += len(chunk)
        if received > limit:
            raise ValueError(f"response body exceeds {limit} bytes")
        chunks.append(chunk)
        if clock() - started > deadline:
            raise TimeoutError(f"response body still arriving after {deadline} seconds")
    return b"".join(chunks)


def fetch_url(
    url: str,
    timeout: float,
    headers: Mapping[str, str],
    *,
    redirect_validator: Callable[[str], bool] | None = None,
) -> bytes:
    """Fetch `url` with `headers`, each socket operation bounded by `timeout`.

    `read_body` bounds the body in size and time. HTTP errors raise
    `urllib.error.HTTPError` unchanged; refused URLs, headers, and redirects raise
    `ValueError` without quoting the target URL or header value. When
    `redirect_validator` is provided, each resolved HTTPS redirect target must
    return `True` before the redirected connection is opened.
    """
    # Not covered: real network seam; build_request and read_body are unit-tested.
    request = build_request(url, headers)  # pragma: no cover
    opener = build_opener(
        headers, redirect_validator=redirect_validator
    )  # pragma: no cover
    with opener.open(request, timeout=timeout) as response:  # pragma: no cover
        return read_body(response)  # pragma: no cover


@dataclass(frozen=True)
class HeadAnswer:
    """What a HEAD request was answered with: its status, and a redirect's target.

    `location` is a redirect's `Location` header exactly as the server sent it (often
    a path relative to the request), or None for a 2xx or for a redirect that named no
    target. Resolving it, and deciding whether to trust it, is the caller's.
    """

    status: int
    location: str | None


class HeadResponse(Protocol):
    """What `answer_head` needs of a 2xx response: its status, and a way to close it."""

    @property
    def status(self) -> int:
        """The HTTP status code."""

    def close(self) -> None:
        """Release the connection."""


#: `answer_head`'s seam: open the request and return the response, or raise.
HeadOpen = Callable[[], HeadResponse]


class _NoFollowRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Follow no redirect: return None so the default handler raises the 3xx `HTTPError`.

    Overrides the 30x status methods (not just `redirect_request`) because stock
    `http_error_302` parses `Location` before calling `redirect_request`, which could
    raise an error quoting the header. `redirect_request` declines too if called directly.
    """

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
    ) -> None:
        """None, always: the 3xx goes on to the default handler, unparsed."""
        return None

    # The base class's aliases point at ITS OWN http_error_302, so each status is
    # re-aliased here; overriding 302 alone would leave the others parsing the header.
    http_error_301 = http_error_303 = http_error_307 = http_error_308 = http_error_302

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        """None, always: decline the hop, so urllib raises the 3xx instead."""
        return None


def build_no_follow_opener() -> urllib.request.OpenerDirector:
    """An HTTPS opener with no File/FTP/Data handlers and a no-follow redirect handler.

    No cookie handler is installed, so nothing a server sets is kept or sent back.
    """
    return _https_opener(_NoFollowRedirectHandler())


def answer_head(open_response: HeadOpen) -> HeadAnswer:
    """Translate `open_response()` into a `HeadAnswer`.

    2xx yields `(status, None)`; 3xx (raised as `HTTPError` by the no-follow opener)
    yields `(status, Location)` without following; 4xx/5xx `HTTPError` and other errors
    re-raise unchanged. Closes every response/error before returning or raising. Kept
    apart from `head_url`'s network seam so it is unit-tested with fakes.
    """
    try:
        response = open_response()
    except urllib.error.HTTPError as error:
        error.close()
        if error.code not in _REDIRECTS:
            raise
        headers = error.headers
        location = headers.get("Location") if headers is not None else None
        return HeadAnswer(error.code, location)
    with contextlib.closing(response):
        return HeadAnswer(response.status, None)


def head_url(url: str, timeout: float, headers: Mapping[str, str]) -> HeadAnswer:
    """HEAD `url` with `headers`, following no redirect, each socket wait `timeout`.

    A 2xx or 3xx is returned as a `HeadAnswer` (`answer_head` says how), a 4xx or
    5xx raises `urllib.error.HTTPError`, and a refused URL or header raises
    `build_request`'s `ValueError` before any connection is opened. No body is read.
    """
    # Not covered: real network seam; build_request, opener, and answer_head are unit-tested.
    request = build_request(url, headers, method="HEAD")  # pragma: no cover
    opener = build_no_follow_opener()  # pragma: no cover
    return answer_head(
        lambda: opener.open(request, timeout=timeout)  # pragma: no cover
    )  # pragma: no cover


def get_no_follow_url(
    url: str, timeout: float, headers: Mapping[str, str]
) -> HeadAnswer:
    """GET `url` as `head_url` HEADs it: no redirect followed, and no body read.

    For a site whose front end refuses HEAD but still answers a GET with the same
    redirect. The answer, the errors and the refusals are `head_url`'s, and the
    response is closed once its status and headers are in, so a 2xx's body is
    never read: only what the server sent before the close crosses the wire.
    """
    # Not covered: the real network seam, for `head_url`'s reason above.
    request = build_request(url, headers, method="GET")  # pragma: no cover
    opener = build_no_follow_opener()  # pragma: no cover
    return answer_head(
        lambda: opener.open(request, timeout=timeout)  # pragma: no cover
    )  # pragma: no cover
