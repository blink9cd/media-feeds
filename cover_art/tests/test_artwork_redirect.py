"""A redirect off https is never followed, so a downgraded reply is never parsed.

The search's first hop is a fixed https endpoint, but every later hop is the server's
choice. urllib's stock opener follows a redirect onto plain `http:` or `ftp:`, and the
reply read there would be parsed as the store's own, choosing or nulling a cover. The
transport is faked one layer below the redirect machinery: urllib's own https and http
handlers are replaced with scripted ones, so the real opener, its redirect handler and
`_real_fetch` all run, and nothing reaches a socket.
"""

from __future__ import annotations

import datetime as dt
import http.client
import io
import json
import sys
import unittest
import urllib.error
import urllib.parse
import urllib.request
import urllib.response
from pathlib import Path
from unittest import mock

_TOOL_ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [
    str(_TOOL_ROOT / "src"),
    str(_TOOL_ROOT),
    str(Path(__file__).resolve().parent),
]

import cover_art  # noqa: E402 - import follows the sys.path bootstrap above
from artwork_redirect import (  # noqa: E402 - the same bootstrap
    _DEFAULT_TIMEOUT_SECONDS,
    HttpsOnlyRedirect,
)
from _offline_guard import setUpModule, tearDownModule  # noqa: E402, F401 - the bootstrap above; unittest calls the hooks by name

_REF = cover_art.AlbumRef(
    artist="An Artist", album="A Record", added=dt.date(2026, 8, 30)
)

#: A reply that verifies as `_REF`'s album: what a downgraded hop would hand back.
_FOUND = {
    "resultCount": 1,
    "results": [
        {
            "artistName": "An Artist",
            "collectionName": "A Record",
            "collectionId": 1,
            "releaseDate": "1994-01-01T00:00:00Z",
            "trackCount": 10,
            "artworkUrl100": "https://example.com/a/100x100bb.jpg",
        }
    ],
}


def _response(url: str, code: int, header: tuple[str, str], body: bytes) -> object:
    """A response urllib's own handlers accept, as a protocol handler returns it."""
    headers = http.client.HTTPMessage()
    headers[header[0]] = header[1]
    response = urllib.response.addinfourl(io.BytesIO(body), headers, url, code)
    # The stub omits `msg`, which urllib's error processor reads off every response.
    response.msg = "Found" if code == 302 else "OK"  # type: ignore[attr-defined]
    return response


class _Wire:
    """Every https request answers 302 to the same path on plain http, which answers."""

    def __init__(self) -> None:
        """Start with no requests seen on either scheme."""
        self.https: list[str] = []
        self.http: list[str] = []

    def https_open(self, req: urllib.request.Request) -> object:
        """Record the request and redirect it to plain http on loopback."""
        self.https.append(req.full_url)
        parts = urllib.parse.urlsplit(req.full_url)
        target = f"http://127.0.0.1{parts.path}?{parts.query}"
        return _response(req.full_url, 302, ("Location", target), b"")

    def http_open(self, req: urllib.request.Request) -> object:
        """Record the request and answer with the album found."""
        self.http.append(req.full_url)
        body = json.dumps(_FOUND).encode("utf-8")
        return _response(req.full_url, 200, ("Content-Type", "text/json"), body)


class DowngradedRedirectTest(unittest.TestCase):
    """The real seam, with urllib's protocol handlers scripted."""

    def setUp(self) -> None:
        """Install the scripted handlers, and no proxy from the environment."""
        self.wire = _Wire()
        # A bound method stored on the class is not re-bound, so urllib's call
        # `handler.https_open(req)` reaches the wire with the request alone.
        for handler, name, method in (
            (urllib.request.HTTPSHandler, "https_open", self.wire.https_open),
            (urllib.request.HTTPHandler, "http_open", self.wire.http_open),
        ):
            self.enterContext(mock.patch.object(handler, name, method))
        self.enterContext(mock.patch.object(urllib.request, "getproxies", dict))

    def test_a_search_redirected_onto_http_finds_no_cover(self) -> None:
        match = cover_art.artwork_url(_REF)
        self.assertEqual(self.wire.http, [], "a hop onto http was followed")
        self.assertTrue(self.wire.https, "the search never reached the transport")
        self.assertIsNone(match.url)

    def test_an_https_hop_is_followed(self) -> None:
        request = urllib.request.Request("https://itunes.apple.com/search")
        hop = HttpsOnlyRedirect().redirect_request(
            request,
            io.BytesIO(),
            302,
            "Found",
            http.client.HTTPMessage(),
            "https://itunes.apple.com/search?x=1",
        )
        self.assertEqual(
            hop.full_url if hop else None, "https://itunes.apple.com/search?x=1"
        )

    def test_every_other_hop_is_refused_without_naming_it(self) -> None:
        request = urllib.request.Request("https://itunes.apple.com/search")
        for target in (
            "http://itunes.apple.com/secret",
            "ftp://itunes.apple.com/secret",
            "https:///secret",
            "https://[::1/secret",
        ):
            fp = io.BytesIO()
            with self.subTest(target=target), self.assertRaises(ValueError) as caught:
                HttpsOnlyRedirect().redirect_request(
                    request, fp, 302, "Found", http.client.HTTPMessage(), target
                )
            self.assertNotIn("secret", str(caught.exception))
            self.assertTrue(fp.closed)

    def test_redirect_codes_never_call_unbounded_fp_read_on_refusal(self) -> None:
        class _NoUnboundedRead(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise AssertionError("must not call unbounded fp.read()")

        opener = urllib.request.build_opener(HttpsOnlyRedirect())
        for code in (301, 302, 303, 307, 308):
            for location in (
                "http://itunes.apple.com/secret",
                "ftp://itunes.apple.com/secret",
                "file:///etc/hosts",
                "https://[::1/secret",
            ):
                with self.subTest(code=code, location=location):
                    request = urllib.request.Request("https://itunes.apple.com/search")
                    headers = http.client.HTTPMessage()
                    headers["Location"] = location
                    body = _NoUnboundedRead(b"redirect body")
                    with self.assertRaises(ValueError) as caught:
                        opener.error("http", request, body, code, "Found", headers)
                    self.assertTrue(body.closed)
                    self.assertNotIn("secret", str(caught.exception))
                    self.assertNotIn("etc/hosts", str(caught.exception))

    def test_redirect_closes_body_without_reading_before_following_https_hop(
        self,
    ) -> None:
        class _NoUnboundedRead(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise AssertionError("must not call unbounded fp.read()")

        opened: list[tuple[urllib.request.Request, float | None]] = []

        class _FakeParent:
            def open(
                self, req: urllib.request.Request, timeout: float | None = None
            ) -> io.BytesIO:
                opened.append((req, timeout))
                return io.BytesIO(b"ok")

        for code in (301, 302, 303, 307, 308):
            with self.subTest(code=code):
                handler = HttpsOnlyRedirect()
                handler.parent = _FakeParent()  # type: ignore[assignment]
                request = urllib.request.Request("https://itunes.apple.com/search")
                headers = http.client.HTTPMessage()
                headers["Location"] = "/next"
                body = _NoUnboundedRead(b"x" * 1024)
                method = getattr(handler, f"http_error_{code}")
                response = method(request, body, code, "Found", headers)
                self.assertIsNotNone(response)
                self.assertTrue(body.closed)
                self.assertEqual(
                    opened[-1][0].full_url, "https://itunes.apple.com/next"
                )
                self.assertEqual(opened[-1][1], _DEFAULT_TIMEOUT_SECONDS)

        handler = HttpsOnlyRedirect()
        handler.parent = _FakeParent()  # type: ignore[assignment]
        explicit_request = urllib.request.Request("https://itunes.apple.com/search")
        explicit_request.timeout = 2.5  # type: ignore[attr-defined]
        explicit_headers = http.client.HTTPMessage()
        explicit_headers["Location"] = "/next"
        explicit_body = _NoUnboundedRead(b"x" * 16)
        response = handler.http_error_302(
            explicit_request, explicit_body, 302, "Found", explicit_headers
        )
        self.assertIsNotNone(response)
        self.assertTrue(explicit_body.closed)
        self.assertEqual(opened[-1][0].full_url, "https://itunes.apple.com/next")
        self.assertEqual(opened[-1][1], 2.5)

    def test_http_error_302_handles_missing_location_uri_declined_and_loops(
        self,
    ) -> None:
        opened: list[urllib.request.Request] = []

        class _FakeParent:
            def open(
                self, req: urllib.request.Request, timeout: float | None = None
            ) -> io.BytesIO:
                opened.append(req)
                return io.BytesIO(b"ok")

        handler = HttpsOnlyRedirect()
        handler.parent = _FakeParent()  # type: ignore[assignment]
        request = urllib.request.Request("https://itunes.apple.com/search")
        self.assertIsNone(
            handler.http_error_302(
                request, io.BytesIO(), 302, "Found", http.client.HTTPMessage()
            )
        )
        uri_headers = http.client.HTTPMessage()
        uri_headers["URI"] = "/via-uri"
        self.assertIsNotNone(
            handler.http_error_302(request, io.BytesIO(), 302, "Found", uri_headers)
        )
        self.assertEqual(opened[-1].full_url, "https://itunes.apple.com/via-uri")

        loop_req = urllib.request.Request("https://itunes.apple.com/search")
        loop_req.redirect_dict = {  # type: ignore[attr-defined]
            "https://itunes.apple.com/via-uri": handler.max_repeats
        }
        with self.assertRaises(urllib.error.HTTPError) as caught:
            handler.http_error_302(
                loop_req, io.BytesIO(b"loop"), 302, "Found", uri_headers
            )
        caught.exception.close()

        original = handler.redirect_request
        try:
            handler.redirect_request = lambda *_a, **_kw: None  # type: ignore[method-assign]
            self.assertIsNone(
                handler.http_error_302(request, io.BytesIO(), 302, "Found", uri_headers)
            )
        finally:
            handler.redirect_request = original  # type: ignore[method-assign]

    def test_opener_strips_file_ftp_and_data_handlers(self) -> None:
        opener = cover_art._build_opener()
        installed: list[object] = opener.handlers  # type: ignore[attr-defined]
        for forbidden in (
            urllib.request.FileHandler,
            urllib.request.FTPHandler,
            urllib.request.DataHandler,
        ):
            self.assertFalse(
                any(isinstance(h, forbidden) for h in installed),
                f"unexpected {forbidden.__name__}",
            )
        self.assertTrue(
            any(isinstance(h, urllib.request.HTTPSHandler) for h in installed)
        )
        self.assertTrue(
            any(isinstance(h, urllib.request.HTTPHandler) for h in installed)
        )


if __name__ == "__main__":
    unittest.main()
