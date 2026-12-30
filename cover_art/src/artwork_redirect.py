"""The redirect rule for cover_art's one real fetch: follow a hop only to https.

urllib's stock opener follows a 3xx onto plain `http:` or `ftp:`. cover_art's first hop
is always a fixed https endpoint, but every later hop is the server's choice, and the
reply read off a downgraded one would be parsed as the store's own, choosing or nulling
a cover. This copies the https half of the rule the shared `bounded_fetch` library
holds for the feed adapters. It leaves out five of that library's refusals, so it
follows a hop bounded_fetch would refuse when the URL carries userinfo, a port that
cannot be read, any raw whitespace or Unicode `C*` character, a host or text that
cannot be sent as written (a `%` in the host, a host that does not encode as IDNA, a
non-ASCII host, path or query), or a non-public literal IP host that bounded_fetch's
default `redirect_validator` (`is_public_redirect_target`) blocks. The first two guard
headers this fetch never sends (`cover_art.md` says why). The others are deliberate
known differences, left out on purpose rather than hops this copy guards; the four
URL-shape differences are pinned case by case by the parity test.
It does refuse a backslash anywhere in the netloc, as that library does, since a
browser reads one as `/`.
cover_art depends on nothing outside its own folder (`cover_art.md`, "Why this is its
own folder"), so it keeps this small copy rather than a sys.path bootstrap.
tests/test_artwork_redirect.py proves it through the real opener, and
tests/test_fetch_parity.py holds it to bounded_fetch's handler on every case it lists
and asserts each of the four URL-shape differences, so a change on either side fails a test.
"""

from __future__ import annotations

import http.client
import urllib.error
import urllib.parse
import urllib.request
from typing import IO

#: The refusal names the rule, never the target, which may carry the query it was sent.
_REFUSAL = "refusing a redirect to anything but an https URL with a host"

#: Fallback per-hop socket timeout when `http_error_302` is invoked directly on a
#: `Request` that has no `timeout` attribute set by `OpenerDirector.open`.
_DEFAULT_TIMEOUT_SECONDS = 10.0


def _extract_location(headers: http.client.HTTPMessage) -> str | None:
    """Return the first `Location` or `URI` redirect header, or None."""
    if "location" in headers:
        return headers["location"]
    if "uri" in headers:
        return headers["uri"]
    return None


def _resolve_redirect_target(base_url: str, raw_location: str) -> str | None:
    """Resolve `raw_location` against `base_url`; None if invalid or not https."""
    try:
        joined = urllib.parse.urljoin(base_url, raw_location)
    except ValueError:
        return None
    return joined if _is_https_with_host(joined) else None


class HttpsOnlyRedirect(urllib.request.HTTPRedirectHandler):
    """Follow a redirect only to an https URL with a host; refuse it otherwise.

    Overrides `http_error_302` (and aliases 301/303/307/308) to validate `Location` up
    front and close `fp` without urllib's unbounded, deadline-free `fp.read()`.
    """

    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
    ) -> IO[bytes] | None:
        """Validate Location up front, enforce loop limits, and close `fp` without reading."""
        raw_location = _extract_location(headers)
        if raw_location is None:
            return None
        newurl = _resolve_redirect_target(req.full_url, raw_location)
        if newurl is None:
            fp.close()
            raise ValueError(_REFUSAL)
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
        timeout = getattr(req, "timeout", _DEFAULT_TIMEOUT_SECONDS)
        return self.parent.open(hop, timeout=timeout)  # type: ignore[no-any-return]

    # The base class aliases point at its own http_error_302; re-alias every redirect status.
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
        """The next hop; `ValueError`, closing the unread response, unless https."""
        if not _is_https_with_host(newurl):
            fp.close()
            raise ValueError(_REFUSAL)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _is_https_with_host(url: str) -> bool:
    """Whether `url` is https and names a host; False for one `urlsplit` cannot parse.

    A backslash anywhere in the netloc is refused too, as bounded_fetch refuses it:
    `urlsplit` reads it as a host character while a browser reads it as `/`, so the
    host this check saw need not be the one the hop goes to.
    """
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    return (
        parts.scheme.lower() == "https"
        and bool(parts.hostname)
        and "\\" not in parts.netloc
    )
