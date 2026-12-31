import os
import socket
import unittest
from email.message import Message
from unittest.mock import patch

import read_page


class Response:
    def __init__(self, status, headers, body=b""):
        self.status = status
        self.headers = Message()
        for name, value in headers.items():
            self.headers[name] = value
        self.body = body

    def read(self, limit):
        return self.body[:limit]


class FetchTest(unittest.TestCase):
    def test_invalid_destinations_are_rejected_before_dns(self):
        with patch.object(socket, "getaddrinfo") as dns:
            for url in (
                "file:///etc/passwd", "http://example.com/", "https://example.com:8443/",
                "https://user@example.com/", "https://example.com/\n",
            ):
                with self.subTest(url=url), self.assertRaises(ValueError):
                    read_page.fetch(url)
            dns.assert_not_called()

    def test_nonpublic_address_cannot_be_connected(self):
        for ip in ("127.0.0.1", "192.168.0.20", "10.43.0.1", "169.254.169.254", "100.64.0.1", "224.0.0.1"):
            with self.subTest(ip=ip), patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, "", (ip, 443))]):
                with patch.object(socket, "create_connection") as connect, self.assertRaises(ValueError):
                    read_page.PublicHTTPS("private.example").connect()
                connect.assert_not_called()

    def test_connect_uses_checked_ip_but_tls_verifies_hostname(self):
        with patch.object(socket, "getaddrinfo", return_value=[(0, 0, 0, "", ("93.184.216.34", 443))]):
            with patch.object(socket, "create_connection") as connect, patch.object(read_page.ssl, "create_default_context") as tls:
                read_page.PublicHTTPS("example.com", timeout=8).connect()
                connect.assert_called_once_with(("93.184.216.34", 443), 8)
                tls.return_value.wrap_socket.assert_called_once_with(connect.return_value, server_hostname="example.com")

    def test_redirect_is_revalidated(self):
        with patch.object(read_page, "PublicHTTPS") as conn:
            conn.return_value.getresponse.return_value = Response(302, {"Location": "http://example.com/"})
            with self.assertRaises(ValueError):
                read_page.fetch("https://example.com/")
            self.assertEqual(conn.call_count, 1)

    def test_redirect_never_replays_cookie(self):
        with patch.object(read_page, "PublicHTTPS") as conn:
            conn.return_value.getresponse.side_effect = [
                Response(302, {"Location": "/next", "Set-Cookie": "sample=1"}),
                Response(200, {"Content-Type": "text/html"}, b"<p>ok</p>"),
            ]
            self.assertEqual(read_page.fetch("https://example.com/"), (200, "https://example.com/next", "<p>ok</p>"))
            self.assertEqual(conn.return_value.request.call_count, 2)
            for request in conn.return_value.request.call_args_list:
                self.assertEqual(request.args[0], "GET")
                self.assertFalse({"cookie", "authorization"} & {h.lower() for h in request.kwargs["headers"]})

    def test_non_html_and_oversized_responses_are_not_rendered(self):
        for headers, body in (
            ({"Content-Type": "application/octet-stream"}, b"binary"),
            ({"Content-Type": "text/html", "Content-Disposition": "attachment"}, b"<p>download</p>"),
            ({"Content-Type": "text/html"}, b"12345"),
        ):
            with self.subTest(headers=headers), patch.object(read_page, "PublicHTTPS") as conn:
                conn.return_value.getresponse.return_value = Response(200, headers, body)
                with patch.object(read_page, "MAX_HTML", 4), self.assertRaises(ValueError):
                    read_page.fetch("https://example.com/")

    def test_preserves_status_and_decodes_japanese(self):
        response = Response(503, {"Content-Type": "text/html; charset=Shift_JIS"}, "<p>読取不可</p>".encode("shift_jis"))
        with patch.object(read_page, "PublicHTTPS") as conn:
            conn.return_value.getresponse.return_value = response
            self.assertEqual(read_page.fetch("https://example.com/"), (503, "https://example.com/", "<p>読取不可</p>"))


@unittest.skipUnless(os.environ.get("CHECK_CHROMIUM") == "1", "requires the pinned Playwright image")
class ChromiumTest(unittest.TestCase):
    def test_returns_rendered_text_without_running_scripts(self):
        title, text, truncated = read_page.render('''
            <title>Public fixture</title>
            <p>Visible text</p><p style="display:none">Not visible</p>
            <script>document.body.append('Unexpected script output')</script>
            <iframe src="https://snapshot.invalid/"></iframe>
        ''')
        self.assertEqual((title, text, truncated), ("Public fixture", "Visible text", False))


if __name__ == "__main__":
    unittest.main()
