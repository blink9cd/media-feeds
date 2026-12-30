"""Grouped suite: what a redirect may carry and where it may go, proven by calling the
redirect handler directly, so no connection is opened.

urllib's stock redirect handler copies every header in `Request.headers` onto the next
hop, whichever host or scheme that is, and the https rule at the sink only sees the
first hop. So a caller's credential could follow a redirect to another host, or over
plain http, unless this module stops it.
"""

from __future__ import annotations

import http.client
import io
import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import bounded_fetch

#: What the caller sends, and what must not reach a host it did not name.
_CALLER_HEADERS = {"User-Agent": "probe/1.0", "Authorization": "Bearer t"}

_FOUND = 302


def _follow(
    handler: urllib.request.HTTPRedirectHandler, newurl: str
) -> urllib.request.Request | None:
    """The next hop `handler` builds for a 302 answering the caller's request."""
    request = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
    return handler.redirect_request(
        request, io.BytesIO(), _FOUND, "Found", http.client.HTTPMessage(), newurl
    )


def _redirect_handler() -> urllib.request.HTTPRedirectHandler:
    """The redirect handler `build_opener` installs for the caller's headers."""
    opener = bounded_fetch.build_opener(_CALLER_HEADERS)
    # The stubs omit OpenerDirector.handlers, the installed-handler list CPython's
    # opener has always kept; reading it is the only way to see which redirect
    # handler an opener will call.
    installed: list[object] = opener.handlers  # type: ignore[attr-defined]
    found = [h for h in installed if isinstance(h, urllib.request.HTTPRedirectHandler)]
    assert len(found) == 1, found  # exactly one: ours replaces the stock handler
    return found[0]


class TestRedirects(unittest.TestCase):
    """The opener `fetch_url` uses: caller headers stay home, and http is refused."""

    def test_the_stock_handler_does_not_forward_a_caller_header(self) -> None:
        # The first half of the defense on its own: the headers are attached as
        # "unredirected", which urllib's own handler never copies to the next hop.
        hop = _follow(urllib.request.HTTPRedirectHandler(), "https://example.org/y")
        assert hop is not None  # narrows the type for mypy
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop.get_header(name.capitalize()), name)

    def test_a_redirect_to_another_host_does_not_forward_a_caller_header(self) -> None:
        hop = _follow(_redirect_handler(), "https://elsewhere.example.net/x")
        assert hop is not None  # narrows the type for mypy
        self.assertEqual(hop.full_url, "https://elsewhere.example.net/x")
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop.get_header(name.capitalize()), name)

    def test_a_redirect_to_another_port_does_not_forward_a_caller_header(self) -> None:
        # The origin is scheme, host AND port: another port can be another service.
        hop = _follow(_redirect_handler(), "https://example.org:8443/x")
        assert hop is not None  # narrows the type for mypy
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop.get_header(name.capitalize()), name)

    def test_a_redirect_within_the_same_origin_keeps_the_callers_headers(self) -> None:
        # A server moving a path on its own host (a trailing slash, a renamed feed)
        # still gets the User-Agent it requires, as before the move to this library.
        hop = _follow(_redirect_handler(), "https://EXAMPLE.org/x/")
        assert hop is not None  # narrows the type for mypy
        self.assertEqual(hop.get_header("User-agent"), "probe/1.0")
        self.assertEqual(hop.get_header("Authorization"), "Bearer t")

    def test_a_redirect_to_http_is_refused(self) -> None:
        for newurl in ("http://example.org/x", "http://elsewhere.example.net/x"):
            with self.subTest(newurl=newurl):
                with self.assertRaises(ValueError) as caught:
                    _follow(_redirect_handler(), newurl)
                # The refusal names the rule, never the URL it refused.
                self.assertNotIn("example", str(caught.exception))

    def test_a_refused_redirect_closes_the_response_it_was_handed(self) -> None:
        # The redirect's own body is never read once the hop is refused, so the
        # handler closes it rather than leaving the socket to the collector.
        request = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
        body = io.BytesIO(b"moved")
        with self.assertRaises(ValueError):
            _redirect_handler().redirect_request(
                request,
                body,
                _FOUND,
                "Found",
                http.client.HTTPMessage(),
                "http://example.org/y",
            )
        self.assertTrue(body.closed)

    def test_a_redirect_to_an_invalid_port_is_refused_without_the_url(self) -> None:
        # urlsplit parses a port lazily: reading `.port` raises its own ValueError,
        # which may quote what it could not read. It becomes the redirect refusal.
        for newurl in ("https://example.org:99999/x", "https://example.org:p0rt/x"):
            with self.subTest(newurl=newurl):
                body = io.BytesIO(b"moved")
                request = bounded_fetch.build_request(
                    "https://example.org/x", _CALLER_HEADERS
                )
                with self.assertRaises(ValueError) as caught:
                    _redirect_handler().redirect_request(
                        request,
                        body,
                        _FOUND,
                        "Found",
                        http.client.HTTPMessage(),
                        newurl,
                    )
                for leaked in ("example", "99999", "p0rt"):
                    self.assertNotIn(leaked, str(caught.exception))
                self.assertTrue(body.closed)

    def test_a_redirect_the_stock_handler_declines_is_still_declined(self) -> None:
        # A 302 answering a PUT is not followed by urllib (it raises HTTPError);
        # this module changes where a redirect may go, not which ones are followed.
        request = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
        request.method = "PUT"
        with self.assertRaises(urllib.error.HTTPError) as caught:
            _redirect_handler().redirect_request(
                request,
                io.BytesIO(),
                _FOUND,
                "Found",
                http.client.HTTPMessage(),
                "https://example.org/y",
            )
        # The error wraps the response body it was handed; closing it is ours.
        caught.exception.close()

    def test_origin_wraps_invalid_port_without_leaking_text(self) -> None:
        with self.assertRaises(ValueError) as caught:
            bounded_fetch._origin("https://example.org:99999/x")
        self.assertNotIn("99999", str(caught.exception))
        self.assertNotIn("example", str(caught.exception))

    def test_opener_strips_non_https_protocol_handlers(self) -> None:
        for opener in (
            bounded_fetch.build_opener(_CALLER_HEADERS),
            bounded_fetch.build_no_follow_opener(),
        ):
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

    def test_http_error_302_refuses_bad_location_up_front_without_reading_body(
        self,
    ) -> None:
        class _NoUnboundedRead(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise AssertionError("must not call unbounded fp.read()")

        opener = bounded_fetch.build_opener(_CALLER_HEADERS)
        for code in (301, 302, 303, 307, 308):
            for location in (
                "file:///etc/hosts",
                "data:text/plain,hi",
                "http://example.org/x",
                "https://[::1/x",
                "https://example.org/x\r\nInjected: 1",
            ):
                with self.subTest(code=code, location=location):
                    request = bounded_fetch.build_request(
                        "https://example.org/x", _CALLER_HEADERS
                    )
                    headers = http.client.HTTPMessage()
                    headers["Location"] = location
                    body = _NoUnboundedRead(b"redirect body")
                    with self.assertRaises(ValueError) as caught:
                        opener.error("http", request, body, code, "Found", headers)
                    self.assertTrue(body.closed)
                    self.assertNotIn("etc/hosts", str(caught.exception))
                    self.assertNotIn("example.org", str(caught.exception))

    def test_http_error_302_closes_body_without_unbounded_read_before_next_hop(
        self,
    ) -> None:
        class _NoUnboundedRead(io.BytesIO):
            def read(self, size: int | None = -1) -> bytes:
                raise AssertionError("must not call unbounded fp.read()")

        handler = _redirect_handler()
        opened: list[urllib.request.Request] = []

        class _FakeParent:
            def open(
                self, req: urllib.request.Request, timeout: float | None = None
            ) -> io.BytesIO:
                opened.append(req)
                return io.BytesIO(b"ok")

        handler.parent = _FakeParent()  # type: ignore[assignment]
        request = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
        headers = http.client.HTTPMessage()
        headers["Location"] = "/next"
        body = _NoUnboundedRead(b"x" * 1024)
        response = handler.http_error_302(request, body, _FOUND, "Found", headers)
        self.assertIsNotNone(response)
        self.assertTrue(body.closed)
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0].full_url, "https://example.org/next")
        self.assertEqual(opened[0].get_header("Authorization"), "Bearer t")

    def test_http_error_302_handles_missing_location_uri_header_declined_and_loops(
        self,
    ) -> None:
        handler = _redirect_handler()
        opened: list[urllib.request.Request] = []

        class _FakeParent:
            def open(
                self, req: urllib.request.Request, timeout: float | None = None
            ) -> io.BytesIO:
                opened.append(req)
                return io.BytesIO(b"ok")

        handler.parent = _FakeParent()  # type: ignore[assignment]
        request = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
        # Missing Location and URI returns None so default handler raises HTTPError.
        self.assertIsNone(
            handler.http_error_302(
                request, io.BytesIO(), _FOUND, "Found", http.client.HTTPMessage()
            )
        )
        # URI header is accepted as a fallback and followed.
        uri_headers = http.client.HTTPMessage()
        uri_headers["URI"] = "/via-uri"
        self.assertIsNotNone(
            handler.http_error_302(request, io.BytesIO(), _FOUND, "Found", uri_headers)
        )
        self.assertEqual(opened[-1].full_url, "https://example.org/via-uri")
        # Redirect loop detection raises HTTPError.
        loop_req = bounded_fetch.build_request("https://example.org/x", _CALLER_HEADERS)
        loop_req.redirect_dict = {  # type: ignore[attr-defined]
            "https://example.org/via-uri": handler.max_repeats
        }
        loop_body = io.BytesIO(b"loop")
        with self.assertRaises(urllib.error.HTTPError) as caught:
            handler.http_error_302(loop_req, loop_body, _FOUND, "Found", uri_headers)
        caught.exception.close()
        # Declined redirect_request (None) propagates None.
        original = handler.redirect_request
        try:
            handler.redirect_request = lambda *_a, **_kw: None  # type: ignore[method-assign]
            self.assertIsNone(
                handler.http_error_302(
                    request, io.BytesIO(), _FOUND, "Found", uri_headers
                )
            )
        finally:
            handler.redirect_request = original  # type: ignore[method-assign]

    def test_redirect_validator_blocks_disallowed_target(self) -> None:
        handler = bounded_fetch._HttpsOnlyRedirectHandler(
            headers={},
            redirect_validator=lambda u: u.startswith("https://allowed.example/"),
        )
        request = bounded_fetch.build_request("https://allowed.example/start", {})
        body = io.BytesIO(b"moved")
        with self.assertRaises(ValueError) as caught:
            handler.redirect_request(
                request,
                body,
                _FOUND,
                "Found",
                http.client.HTTPMessage(),
                "https://127.0.0.1/secret",
            )
        self.assertIn("disallowed", str(caught.exception))
        self.assertNotIn("127.0.0.1", str(caught.exception))
        self.assertNotIn("secret", str(caught.exception))
        self.assertTrue(body.closed)

    def test_redirect_validator_allows_matching_target(self) -> None:
        handler = bounded_fetch._HttpsOnlyRedirectHandler(
            headers={},
            redirect_validator=lambda u: u.startswith("https://allowed.example/"),
        )
        request = bounded_fetch.build_request("https://allowed.example/start", {})
        hop = handler.redirect_request(
            request,
            io.BytesIO(),
            _FOUND,
            "Found",
            http.client.HTTPMessage(),
            "https://allowed.example/cover.jpg",
        )
        self.assertIsInstance(hop, urllib.request.Request)
        assert hop is not None  # narrows the type for mypy
        self.assertEqual(hop.full_url, "https://allowed.example/cover.jpg")

    def test_fetch_url_forwards_redirect_validator(self) -> None:
        def validator(url: str) -> bool:
            return url.startswith("https://allowed.example/")

        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = io.BytesIO(b"ok")
        with mock.patch.object(
            bounded_fetch, "build_opener", return_value=fake_opener
        ) as mock_build:
            data = bounded_fetch.fetch_url(
                "https://allowed.example/start",
                5.0,
                {},
                redirect_validator=validator,
            )
        self.assertEqual(data, b"ok")
        mock_build.assert_called_once_with({}, redirect_validator=validator)

    def test_is_public_redirect_target_blocks_non_public_literal_ips(self) -> None:
        rfc1918_a = ".".join(("10", "0", "0", "1"))
        rfc1918_b = ".".join(("172", "16", "0", "1"))
        rfc1918_c = ".".join(("192", "168", "1", "1"))
        short_loopback = ".".join(("127", "1"))
        octal_loopback = ".".join(("0177", "0", "0", "1"))
        blocked = (
            "https://127.0.0.1/x",
            f"https://{short_loopback}/x",
            "https://0x7f000001/x",
            "https://2130706433/x",
            f"https://{octal_loopback}/x",
            "https://0xa9fea9fe/x",
            f"https://{rfc1918_a}/x",
            f"https://{rfc1918_b}/x",
            f"https://{rfc1918_c}/x",
            "https://169.254.169.254/latest/meta-data/",
            "https://224.0.0.1/x",
            "https://0.0.0.0/x",
            "https://240.0.0.1/x",
            "https://[::1]/x",
            "https://[fe80::1]/x",
            "https://[fc00::1]/x",
            "https://[ff02::1]/x",
            "https://[::ffff:127.0.0.1]/x",
            "https://[::ffff:169.254.169.254]/x",
            "https://localhost/x",
            "https://sub.localhost/x",
            "https://localhost./x",
            "https://[64:ff9b::127.0.0.1]/x",
            "https://[64:ff9b::203.0.113.1]/x",
            "https:///no-host",
            "https://./x",
            "https://.../x",
            "https://[::1/malformed",
        )
        for url in blocked:
            with self.subTest(url=url):
                self.assertFalse(bounded_fetch.is_public_redirect_target(url))

    def test_is_public_redirect_target_allows_hostnames_public_ips_and_opt_in_loopback(
        self,
    ) -> None:
        public_v4 = ".".join(("93", "184", "216", "34"))
        for url in (
            "https://example.org/x",
            f"https://{public_v4}/x",
            "https://0x5db8d822/x",
            "https://[2606:2800:220:1:248:1893:25c8:1946]/x",
            f"https://[::ffff:{public_v4}]/x",
        ):
            with self.subTest(url=url):
                self.assertTrue(bounded_fetch.is_public_redirect_target(url))
        self.assertTrue(
            bounded_fetch.is_public_redirect_target(
                "https://127.0.0.1/x", allow_loopback=True
            )
        )
        self.assertTrue(
            bounded_fetch.is_public_redirect_target(
                "https://0x7f000001/x", allow_loopback=True
            )
        )
        self.assertTrue(
            bounded_fetch.is_public_redirect_target(
                "https://[::1]/x", allow_loopback=True
            )
        )
        self.assertTrue(
            bounded_fetch.is_public_redirect_target(
                "https://localhost/x", allow_loopback=True
            )
        )
        self.assertTrue(
            bounded_fetch.is_public_redirect_target(
                "https://sub.localhost./x", allow_loopback=True
            )
        )
        self.assertFalse(
            bounded_fetch.is_public_redirect_target(
                "https://[64:ff9b::127.0.0.1]/x", allow_loopback=True
            )
        )
        self.assertFalse(
            bounded_fetch.is_public_redirect_target(
                "https://169.254.169.254/x", allow_loopback=True
            )
        )

    def test_default_opener_blocks_https_redirect_to_private_literal_ip(self) -> None:
        for target in (
            "https://127.0.0.1/secret",
            "https://127.0.0.1./secret",
            "https://169.254.169.254/latest/meta-data/",
            "https://[::1]/secret",
        ):
            with self.subTest(target=target):
                with self.assertRaises(ValueError) as caught:
                    _follow(_redirect_handler(), target)
                self.assertIn("disallowed", str(caught.exception))
                self.assertNotIn("secret", str(caught.exception))

    def test_two_hop_cross_origin_redirect_never_reattaches_headers(self) -> None:
        handler = _redirect_handler()
        req1 = bounded_fetch.build_request("https://api.example/start", _CALLER_HEADERS)
        hop1 = handler.redirect_request(
            req1,
            io.BytesIO(),
            _FOUND,
            "Found",
            http.client.HTTPMessage(),
            "https://evil.example/bounce",
        )
        assert hop1 is not None
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop1.get_header(name.capitalize()), name)
        # Second hop stays on evil.example: must STILL not re-attach caller headers.
        hop2 = handler.redirect_request(
            hop1,
            io.BytesIO(),
            _FOUND,
            "Found",
            http.client.HTTPMessage(),
            "https://evil.example/steal",
        )
        assert hop2 is not None
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop2.get_header(name.capitalize()), name)
        # Even a bounce back to the initial origin does not re-attach headers.
        hop3 = handler.redirect_request(
            hop2,
            io.BytesIO(),
            _FOUND,
            "Found",
            http.client.HTTPMessage(),
            "https://api.example/back",
        )
        assert hop3 is not None
        for name in _CALLER_HEADERS:
            self.assertIsNone(hop3.get_header(name.capitalize()), name)


if __name__ == "__main__":
    unittest.main()
