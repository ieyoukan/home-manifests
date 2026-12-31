"""Read one public HTTPS document, then render its text offline in Chromium."""

import http.client
import ipaddress
import json
import socket
import ssl
import sys
from pathlib import Path
from tempfile import gettempdir
from urllib.parse import urljoin, urlsplit

MAX_HTML = 4 * 1024 * 1024
MAX_TEXT = 20_000
SNAPSHOT = "https://snapshot.invalid/"


class PublicHTTPS(http.client.HTTPConnection):
    default_port = 443

    def connect(self):
        answers = socket.getaddrinfo(self.host, 443, socket.AF_INET, socket.SOCK_STREAM)
        ips = [ipaddress.IPv4Address(answer[4][0]) for answer in answers]
        if not ips or any(not ip.is_global or ip.is_multicast or ip.is_reserved for ip in ips):
            raise ValueError("only public IPv4 destinations are allowed")
        context = ssl.create_default_context()
        for ip in dict.fromkeys(ips):
            try:
                raw = socket.create_connection((str(ip), 443), self.timeout)
            except OSError as error:
                last_error = error
                continue
            try:
                # Connect to the exact IP checked above; verify TLS against the original name.
                self.sock = context.wrap_socket(raw, server_hostname=self.host)
            except Exception:
                raw.close()
                raise
            return
        raise last_error


def fetch(url, redirects=4):
    for _ in range(redirects + 1):
        if not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url):
            raise ValueError("use an ASCII, percent-encoded public HTTPS URL")
        target = urlsplit(url)
        if (target.scheme != "https" or not target.hostname or target.port not in (None, 443)
                or target.username is not None or target.password is not None):
            raise ValueError("only public HTTPS URLs on port 443 without credentials are allowed")

        conn = PublicHTTPS(target.hostname, timeout=8)
        try:
            path = target.path or "/"
            if target.query:
                path += "?" + target.query
            # No cookie jar, credentials, redirect automation, decompression, or download files.
            conn.request("GET", path, headers={"Accept": "text/html", "Accept-Encoding": "identity"})
            response = conn.getresponse()
            headers = response.headers
            if response.status in (301, 302, 303, 307, 308) and headers.get("Location"):
                url = urljoin(url, headers["Location"])
                continue
            if (headers.get_content_type() != "text/html"
                    or headers.get_content_disposition() == "attachment"
                    or headers.get("Content-Encoding", "identity").lower() != "identity"):
                raise ValueError(f"HTTP {response.status}: not an inline, uncompressed HTML document")
            html = response.read(MAX_HTML + 1)
            if len(html) > MAX_HTML:
                raise ValueError("HTML exceeds 4 MiB")
            return response.status, target._replace(fragment="").geturl(), html.decode(
                headers.get_content_charset() or "utf-8", errors="replace"
            )
        finally:
            conn.close()
    raise ValueError("too many redirects")


def render(html):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as pw:
        browser = pw.chromium.launch(timeout=15_000, downloads_path=Path(gettempdir()) / "downloads", args=[
            "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>",
            "--host-resolver-rules=MAP * ~NOTFOUND", "--disable-quic",
        ])
        try:
            context = browser.new_context(java_script_enabled=False, service_workers="block", accept_downloads=False)
            page = context.new_page()

            served = False

            def route_request(route):
                nonlocal served
                request = route.request
                if not served and request.url == SNAPSHOT and request.is_navigation_request() and request.frame == page.main_frame:
                    served = True
                    route.fulfill(content_type="text/html; charset=utf-8", body=html, headers={
                        "content-security-policy": "default-src 'none'; style-src 'unsafe-inline'; form-action 'none'; base-uri 'none'; sandbox",
                    })
                else:
                    route.abort()

            context.route("**/*", route_request)
            page.on("download", lambda download: download.cancel())
            page.goto(SNAPSHOT, wait_until="domcontentloaded", timeout=10_000)
            text = page.locator("body").inner_text(timeout=5_000).strip()
            return page.title(), text[:MAX_TEXT], len(text) > MAX_TEXT
        finally:
            browser.close()


def main():
    try:
        status, url, html = fetch(sys.stdin.readline(8193).rstrip("\n"))
        title, text, truncated = render(html)
        print(json.dumps({"status": status, "url": url, "title": title, "text": text, "truncated": truncated}, ensure_ascii=False))
        return int(not 200 <= status < 300)
    except (OSError, ValueError, LookupError, http.client.HTTPException) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
