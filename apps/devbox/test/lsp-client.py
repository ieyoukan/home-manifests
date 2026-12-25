# テスト用。devbox-node で lsp-echo.js を言語サーバーとして動かし、initialize の返事を表示する。
# 使い方: python3 lsp-client.py <rootUri>（Zed と同じく、devbox-node が ~/src のプロジェクトを runner で動かすかを見る）
import json
import subprocess
import sys

proc = subprocess.Popen(
    ["devbox-node", "/test/lsp-echo.js", "--stdio"], cwd="/", stdin=subprocess.PIPE, stdout=subprocess.PIPE
)
body = json.dumps(
    {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"processId": 12345, "rootUri": sys.argv[1]}}
).encode()
proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
proc.stdin.flush()
header = b""
while not header.endswith(b"\r\n\r\n"):
    c = proc.stdout.read(1)
    if not c:
        sys.exit("lsp-client: no response (exit %s)" % proc.wait())
    header += c
length = int(header.decode().lower().split("content-length:")[1].split("\r\n")[0])
print(proc.stdout.read(length).decode())
proc.stdin.close()
sys.exit(proc.wait())
