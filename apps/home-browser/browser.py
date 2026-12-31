"""One ephemeral Playwright session, reached over a pod-local Unix socket."""

import asyncio
import json
import os
from pathlib import Path
import re
import signal
import socket
import sys
from tempfile import gettempdir
from urllib.parse import urlsplit

from playwright.async_api import Error, async_playwright

SOCKET = os.environ.get("HOME_BROWSER_SOCKET", "/tmp/home-browser.sock")
MAX_REQUEST = 64 * 1024
ACTION_TIMEOUT = 15_000


def string(request, key, limit, *, allow_empty=False):
    value = request.get(key)
    if not isinstance(value, str) or len(value) > limit or (not value and not allow_empty):
        raise ValueError(f"invalid {key}")
    return value


async def operate(context, request):
    op = string(request, "op", 24)
    pages = context.pages
    if op == "tabs":
        return {"tabs": [{"tab": n, "url": page.url} for n, page in enumerate(pages)]}
    # shortcut: tabs are indexed from the current list; re-list after a popup or a close.
    if not pages:
        pages = [await context.new_page()]
    tab = request.get("tab", 0)
    if type(tab) is not int or not 0 <= tab < len(pages):
        raise ValueError("tab must identify an open tab; use tabs to list them")
    page = pages[tab]
    if op == "open":
        url = string(request, "url", 8192)
        if any(ord(c) <= 32 or ord(c) == 127 or c == "\\" for c in url):
            raise ValueError("use a valid HTTP(S) URL without whitespace")
        target = urlsplit(url)
        if target.scheme not in ("http", "https") or not target.hostname or target.username is not None:
            raise ValueError("only HTTP(S) URLs without embedded credentials are supported")
        response = await page.goto(url, wait_until="domcontentloaded", timeout=25_000)
        return {"url": page.url, "status": response.status if response else None}
    if op == "snapshot":
        text = await page.locator("body").inner_text()
        aria = await page.aria_snapshot(mode="ai")
        return {"url": page.url, "title": await page.title(), "text": text[:24_000], "aria": aria[:32_000],
                "truncated": len(text) > 24_000 or len(aria) > 32_000}
    if op in ("click", "fill"):
        ref = string(request, "ref", 32)
        if not re.fullmatch(r"(?:f\d+)?e\d+", ref):
            raise ValueError("use a ref from the latest snapshot, e.g. e3")
        target = page.get_by_ref(ref)
        if op == "click":
            await target.click()
        else:
            await target.fill(string(request, "text", 16_000, allow_empty=True))
    elif op == "wait":
        await page.get_by_text(string(request, "text", 500)).first.wait_for(state="visible")
    elif op == "scroll":
        pixels = request.get("pixels")
        if type(pixels) is not int or not -2000 <= pixels <= 2000:
            raise ValueError("pixels must be an integer from -2000 to 2000")
        viewport = page.viewport_size
        await page.mouse.move(viewport["width"] // 2, viewport["height"] // 2)
        await page.mouse.wheel(0, pixels)
    elif op == "screenshot":
        return await page.screenshot(type="jpeg", quality=80)
    else:
        raise ValueError(f"unknown operation: {op}")
    return {"ok": True, "url": page.url}


async def serve():
    os.umask(0o077)
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(downloads_path=Path(gettempdir()) / "downloads")
        context = await browser.new_context(accept_downloads=False, viewport={"width": 1440, "height": 1000})
        context.set_default_timeout(ACTION_TIMEOUT)
        await context.new_page()
        lock = asyncio.Lock()
        finished = asyncio.Event()
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, finished.set)
        browser.on("disconnected", lambda _: finished.set())

        async def handle(reader, writer):
            try:
                try:
                    line = await asyncio.wait_for(reader.readline(), timeout=5)
                    if len(line) > MAX_REQUEST:
                        raise ValueError("request exceeds 64 KiB")
                    request = json.loads(line)
                    if not isinstance(request, dict):
                        raise ValueError("request must be a JSON object")
                    async with lock:
                        result = await operate(context, request)
                    if isinstance(result, bytes):
                        writer.write(b"image/jpeg\n" + result)
                    else:
                        writer.write(b"application/json\n" + json.dumps(result, ensure_ascii=True).encode() + b"\n")
                except (ValueError, Error) as error:
                    writer.write(b"error\n" + str(error).encode(errors="replace")[:2000] + b"\n")
                await asyncio.wait_for(writer.drain(), timeout=5)
            except (OSError, TimeoutError):
                pass  # A disconnected or stalled client must not kill the session.
            finally:
                writer.close()

        listener = await asyncio.start_unix_server(handle, SOCKET, limit=MAX_REQUEST)
        try:
            async with listener:
                await finished.wait()
        finally:
            Path(SOCKET).unlink(missing_ok=True)
            await browser.close()


def request():
    line = sys.stdin.buffer.readline(MAX_REQUEST + 1)
    if not line or len(line) > MAX_REQUEST:
        raise ValueError("provide one JSON request (max 64 KiB) on stdin")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(60)
        conn.connect(SOCKET)
        conn.sendall(line if line.endswith(b"\n") else line + b"\n")
        conn.shutdown(socket.SHUT_WR)
        with conn.makefile("rb") as reply:
            header = reply.readline(64)
            if header in (b"application/json\n", b"image/jpeg\n"):
                sys.stdout.buffer.write(reply.read())
                return 0
            if header == b"error\n":
                sys.stderr.buffer.write(reply.read())
                return 1
            raise OSError("browser session closed before replying")


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["serve"]:
            asyncio.run(serve())
        elif sys.argv[1:] == ["request"]:
            sys.exit(request())
        else:
            sys.exit("usage: browser.py serve | request")
    except (OSError, ValueError) as error:
        sys.exit(str(error))
