#!/usr/bin/env python3
"""公開リポジトリ（ieyoukan/home-manifests）に秘密を入れないための検査。

  scripts/check-secrets.py --staged   commit する変更を見る（.githooks/pre-commit）
  scripts/check-secrets.py --all      追跡しているファイルと全履歴を見る（CI）

1. gitleaks（.gitleaks.toml）: トークン、秘密鍵、パスワードらしい値。
2. ファイル名: .env、秘密鍵、kubeconfig、Terraform の state など（git add -f で足したものも止める）。
3. 暗号化していない Kubernetes の Secret（kind: Secret の data か stringData に値がある）。

秘密は SealedSecret にする（create-sealed-secret.sh）。見つけたら 1 で終わる。値は画面に出さない。
Python の標準ライブラリだけを使う（Mac の python3 でも動く）。
"""
import os
import re
import shutil
import subprocess
import sys

FORBIDDEN_NAME = re.compile(
    r"""(?ix)^(
        \.env(\..+)? | .+\.env | \.envrc | \.netrc | \.pgpass | credentials\.json
      | .*kubeconfig.* | id_(rsa|dsa|ecdsa|ed25519)
      | .+\.(pem|key|p12|pfx|jks|keystore|tfstate|tfstate\.backup)
    )$"""
)
ALLOWED_NAME = re.compile(r"(?i)\.(example|sample|template)$")
KIND_SECRET = re.compile(r"""^kind:\s*["']?Secret["']?\s*(#.*)?$""")
DATA_KEY = re.compile(r"^(data|stringData):\s*(.*?)\s*$")
BLOCK_INDICATOR = re.compile(r":\s*[|>][-+]?\s*$")
MAX_BYTES = 2 * 1024 * 1024


def git(*args: str) -> bytes:
    return subprocess.run(["git", *args], check=True, capture_output=True).stdout


def plain_secret_keys(text: str) -> list[str]:
    """暗号化していない Secret の data / stringData にあるキーの名前（値は返さない）。

    値が Helm のテンプレート（{{ ... }}）だけのものは除く。迷うものは見つけた側に倒す。
    """
    found = []
    for doc in re.split(r"(?m)^---\s*$", text):
        lines = doc.splitlines()
        if not any(KIND_SECRET.match(line) for line in lines):
            continue
        i = 0
        while i < len(lines):
            m = DATA_KEY.match(lines[i])
            i += 1
            if not m:
                continue
            section, inline = m.group(1), m.group(2)
            if inline and inline not in ("{}", "null", "~") and not inline.startswith("#") and "{{" not in inline:
                found.append(section)
            while i < len(lines) and (not lines[i].strip() or lines[i][:1] in (" ", "\t")):
                line = lines[i].strip()
                i += 1
                if not line or line.startswith("#") or line.endswith(":") or BLOCK_INDICATOR.search(line):
                    continue
                if "{{" not in line:
                    found.append(f"{section}.{line.split(':', 1)[0].strip()}")
    return sorted(set(found))


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "--staged"
    if mode not in ("--staged", "--all"):
        print(f"usage: {sys.argv[0]} [--staged|--all]", file=sys.stderr)
        return 2
    os.chdir(git("rev-parse", "--show-toplevel").decode().strip())
    problems = 0

    if not shutil.which("gitleaks"):
        print("check-secrets: gitleaks がない。Mac は brew install gitleaks（devbox はイメージに入っている）。", file=sys.stderr)
        return 1
    cmd = ["gitleaks", "git", "--redact", "--no-banner", "--log-level", "warn", "--config", ".gitleaks.toml"]
    if mode == "--staged":
        cmd += ["--pre-commit", "--staged"]
    if subprocess.run([*cmd, "."]).returncode != 0:
        print("check-secrets: gitleaks が秘密らしい値を見つけた（上の File と Line）。", file=sys.stderr)
        problems += 1

    if mode == "--staged":
        names = git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split(b"\0")
    else:
        names = git("ls-files", "-z").split(b"\0")
    for raw in filter(None, names):
        path = raw.decode("utf-8", "surrogateescape")
        base = os.path.basename(path)
        if FORBIDDEN_NAME.match(base) and not ALLOWED_NAME.search(base):
            print(f"check-secrets: {path}: 秘密を入れるファイル名なので commit しない（SealedSecret にする）。", file=sys.stderr)
            problems += 1
            continue
        if not base.endswith((".yaml", ".yml")):
            continue
        try:
            data = git("show", f":{path}") if mode == "--staged" else open(path, "rb").read()
        except (OSError, subprocess.CalledProcessError):
            continue
        if len(data) > MAX_BYTES:
            continue
        keys = plain_secret_keys(data.decode("utf-8", "replace"))
        if keys:
            print(f"check-secrets: {path}: 暗号化していない Secret（{', '.join(keys)}）。SealedSecret にする。", file=sys.stderr)
            problems += 1

    if problems:
        print("check-secrets: 公開リポジトリなので、push した時点で誰でも読める。直してから commit する。", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
