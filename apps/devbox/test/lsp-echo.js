// テスト用の言語サーバー。initialize に、動いたユーザー・フォルダー・受け取った processId を返す。入力が閉じたら止まる。
let buf = Buffer.alloc(0);
process.stdin.on("data", (d) => {
  buf = Buffer.concat([buf, d]);
  for (;;) {
    const i = buf.indexOf("\r\n\r\n");
    if (i < 0) return;
    const n = Number(/content-length:\s*(\d+)/i.exec(buf.subarray(0, i).toString())[1]);
    if (buf.length < i + 4 + n) return;
    const msg = JSON.parse(buf.subarray(i + 4, i + 4 + n).toString());
    buf = buf.subarray(i + 4 + n);
    const body = JSON.stringify({
      jsonrpc: "2.0",
      id: msg.id,
      result: { uid: process.getuid(), cwd: process.cwd(), processId: msg.params.processId },
    });
    process.stdout.write(`Content-Length: ${Buffer.byteLength(body)}\r\n\r\n${body}`);
  }
});
process.stdin.on("end", () => process.exit(0));
