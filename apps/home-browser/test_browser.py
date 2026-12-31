import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


BROWSER = Path(__file__).with_name("browser.py")


class Fixture(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/fixture.js":
            body = b"""
                (async () => {
                    const state = await (await fetch('/state')).text();
                    document.querySelector('h1').textContent = 'JS with ' + state;
                    document.querySelector('button').onclick = () => {
                        document.querySelector('output').textContent = 'Submitted: ' + document.querySelector('input').value;
                    };
                })();
            """
            content_type = "application/javascript"
        elif self.path == "/state":
            body = self.headers.get("Cookie", "cookie missing").encode()
            content_type = "text/plain"
        else:
            body = b"""<html><title>Browser smoke</title><h1>Loading</h1>
                <a href='/other'>Next page</a><label>Search <input></label>
                <button>Submit</button><output></output><script src='/fixture.js'></script></html>"""
            content_type = "text/html"
        self.send_response(200)
        if self.path == "/":
            self.send_header("Set-Cookie", "fixture=ok; Path=/; SameSite=Lax")
        self.send_header("Content-Type", content_type)
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


class BrowserTest(unittest.TestCase):
    def test_live_javascript_and_actions_across_requests(self):
        with tempfile.TemporaryDirectory() as directory, ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as site:
            worker = threading.Thread(target=site.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(site.shutdown)
            self.assertTrue(BROWSER.is_file(), "persistent browser API has not been implemented")
            env = dict(os.environ, HOME_BROWSER_SOCKET=str(Path(directory) / "test.sock"))
            server = subprocess.Popen([sys.executable, str(BROWSER), "serve"], env=env)
            try:
                for _ in range(200):
                    if Path(env["HOME_BROWSER_SOCKET"]).is_socket() or server.poll() is not None:
                        break
                    time.sleep(0.05)
                self.assertTrue(Path(env["HOME_BROWSER_SOCKET"]).is_socket(), "browser session did not start")

                def send(op, **params):
                    return subprocess.run([sys.executable, str(BROWSER), "request"], env=env,
                                          input=json.dumps(dict(op=op, **params)).encode(),
                                          capture_output=True, timeout=30)

                def request(op, **params):
                    result = send(op, **params)
                    self.assertEqual(result.returncode, 0, result.stderr.decode())
                    return result.stdout if op == "screenshot" else json.loads(result.stdout)

                invalid = send("open", url="file:///etc/passwd")
                self.assertEqual(invalid.returncode, 1)
                self.assertIn(b"only HTTP(S)", invalid.stderr)
                url = f"http://127.0.0.1:{site.server_port}/"
                self.assertEqual(request("open", url=url)["status"], 200)
                request("wait", text="JS with fixture=ok")
                snapshot = request("snapshot")
                self.assertIn("JS with fixture=ok", snapshot["text"])
                nodes = snapshot["aria"]
                self.assertRegex(nodes, r'link "Next page" \[ref=')
                textbox = re.search(r'textbox "Search" \[ref=([^\]]+)\]', nodes).group(1)
                button = re.search(r'button "Submit" \[ref=([^\]]+)\]', nodes).group(1)
                request("fill", ref=textbox, text="Hermes")
                request("click", ref=button)
                request("wait", text="Submitted: Hermes")
                self.assertIn("Submitted: Hermes", request("snapshot")["text"])
                jpeg = request("screenshot")
                self.assertTrue(jpeg.startswith(b"\xff\xd8\xff") and jpeg.endswith(b"\xff\xd9"))
            finally:
                server.terminate()
                server.wait(timeout=10)
