# devbox（AI 開発用 Workspace）

Mac を閉じても開発を続け、スマホからも AI に頼めるようにするための Workspace。Phase 1 の検証用で、1 つの Pod に開発環境をまとめる。

最初は Mamela の VM で作る予定だった。しかし monaka の空きメモリ（約 2.9GB）と local-lvm（76%）が Control Plane の guard（作成後の空き 2048MiB 以上、使用率 80% 以下）にかかるため、k3s の Pod で始めた。VM へ移す条件は「[VM へ移すとき](#vm-へ移すとき)」に書いた。

## 構成

作業はすべて `workspace` コンテナで動く。どの入口から入っても、同じ `/`・`/tmp`・ツール・ホームを使う。イメージは `ghcr.io/ieyoukan/home-manifests/devbox`（Ubuntu 24.04）で、ホーム `/home/youkan` は PVC（`devbox-data`、proxmox-data、30Gi）。

| コンテナ | 動かすもの | 入口 |
|---|---|---|
| `workspace` | supervisord（`image/supervisord.conf`）が次の 3 つを動かす | |
| | sshd（root、鍵認証だけ）。Zed Remote、SSH、tmux、Zed の外部エージェント（Claude Agent、Hermes） | NodePort `30022`（LAN）。外からは anko を経由する |
| | code-server（youkan、パスワード認証、`127.0.0.1:8080`）。端末と拡張機能もここで動く | access-proxy から |
| | Hermes の gateway（youkan）。Webapp（ブラウザで使う Hermes、`127.0.0.1:9120`）と、設定したときは Discord | access-proxy-hermes から、Discord |
| `access-proxy` | Cloudflare Access の JWT を検査し、通ったものだけを code-server に渡す（uid 65534、読み取り専用、PVC なし） | `devbox-code:8080`（→ 8081）。公開は `devbox-public` の Ingress（`code.youkan.uk`） |
| `access-proxy-hermes` | 同じく Hermes の Webapp に渡す。Access のアプリ（`ACCESS_AUD`）だけが違う | `devbox-hermes:9120`（→ 8082）。公開は `devbox-public` の Ingress（`hermes.youkan.uk`） |

- イメージに入れるのは Git・Go・Node.js・gh・code-server・tmux などのシステムのツールだけ。版と sha256 は `image/Dockerfile` に書く。
- Claude Code・Codex・Hermes はホームに入れる（`devbox-setup`）。ログイン、自動更新、Hermes の記憶・スキル・セッション（`~/.hermes`）は PVC に残る。
- SSH・Zed・code-server の端末は同じコンテナなので、SSH で始めた tmux のセッションに code-server の端末から `tmux attach` で入れる。
- リポジトリは `~/src/<名前>` に置く（Mac の `~/Documents/GitHub/<名前>` に対応する）。
- `/` と `/tmp` は再起動で消える。SSH や Zed の端末で `sudo apt install` したものも消える。残したいものはホームに置くか、`image/Dockerfile` に足す。
- ホームの PV は Retain にしている（`pv-retain.yaml`）。PVC や namespace を消しても、Proxmox のディスクは残る。
- 置き場所は `k3s-worker-1` に固定している（proxmox-data のボリュームは monaka 上の VM にしか付かない。k3s-server-3 は CPU が埋まっている）。

### 安全のための制限

- ServiceAccount のトークンは渡さない（AI に Kubernetes の権限を渡さない）。
- NetworkPolicy で、外向きの通信は DNS とインターネットだけを許す。家の LAN（192.168.0.0/16）とクラスタの中（10.0.0.0/8）へは出られない。必要になったら `networkpolicy.yaml` で宛先を足す。
- code-server は 3 段で守る。Cloudflare Access のログイン、access-proxy による Access の JWT の検査（チームの鍵の署名、`ACCESS_AUD`、期限、許可したメール）、code-server のパスワード。Access の設定を誤っても（アプリがない、Bypass になっている）、Access を通らないリクエストは access-proxy が 403 で拒否する。`ACCESS_AUD` が空のあいだは、すべてのリクエストを 503 で拒否する。
- `gh auth login` には、必要なリポジトリだけに絞った fine-grained token を使う。本番の管理者権限を持つトークンを置かない。
- Hermes の Webapp も 3 段で守る。Cloudflare Access のログイン、access-proxy-hermes による JWT の検査、Hermes のパスワード（`hermes webapp password`）。パスワードを決めるまで、Hermes は Webapp を出さない。
- code-server と Hermes の gateway は no_new_privs で動かす。code-server の端末と、Hermes の Webapp と Discord から頼んだ作業は sudo できない（Web と Discord の入口から root にならない）。sudo できるのは SSH と Zed の端末だけ。
- code-server のパスワードは Secret をファイルとして付け（root だけが読める）、code-server のプロセスにだけ渡す。code-server は端末や拡張機能の環境に渡さない。同じ youkan で動く AI は code-server のプロセスの環境を読めるが、もとから同じホームを共有しているので、増える権限は小さい。

## 初回セットアップ

### 1. Mac から SSH で入る

`~/.ssh/config`（または `~/.ssh/conf-home/` のファイル）に次を足す。

```sshconfig
Host devbox
  HostName 192.168.0.23
  Port 30022
  User youkan
  ProxyJump anko
```

`ssh devbox` で入れたら、AI の CLI を入れる（入っているものは飛ばす）。

```sh
devbox-setup
```

### 2. AI にログインする（devbox の中で、自分で行う）

```sh
claude            # 起動後に /login。表示された URL を Mac かスマホで開く
codex login --device-auth
hermes model      # Hermes の LLM（OpenRouter、Anthropic など）を選び、API キーを入れる
git config --global user.name ieyoukan
git config --global user.email <GitHub の noreply アドレス>
gh auth login     # fine-grained token を推奨
```

### 3. Discord から Hermes に頼めるようにする

1. Discord Developer Portal で Bot を作り、Bot の設定で **Message Content Intent** を有効にする。自分のサーバーに招待する（scope は `bot applications.commands`）。
2. devbox の中で `hermes gateway setup` を実行し、Discord を選んで Bot のトークンと自分のユーザー ID（許可するユーザー）を入れる。`~/.hermes/.env` に `DISCORD_BOT_TOKEN` と `DISCORD_ALLOWED_USERS` が書かれる。
3. `hermes gateway restart` を実行し、gateway に設定を読み直させる（sudo は要らない。supervisord が起動し直す）。`kubectl -n devbox logs deploy/devbox -c workspace` か `~/.hermes/logs/gateway.log` で Discord につながったことを確かめる。

`DISCORD_ALLOWED_USERS` を空にしない（空なら全員を拒否する。`GATEWAY_ALLOW_ALL_USERS=true` にしない）。

gateway は 1 つの `~/.hermes` に 1 つだけ動く。

- Zed の `hermes acp` や SSH の中の `hermes` は、gateway が見つからなければ gateway を自動で起動する（`gateway run --idle-exit`）。それに接続しているものも仕事もなくなって 10 分たつと止まる。
- supervisord は Hermes の導入が済めば gateway を必ず動かす（Discord の設定がなくても、Webapp と cron のために動かす）。`gateway run --replace --external-supervisor` で起動するので、自動で起動した gateway が残っていても止めて引き継ぐ。止まったら supervisord が起動し直す。
- supervisord の gateway が動いているあいだは、Zed や SSH の `hermes` はそれに接続する。
- SSH の中で `hermes gateway run` を手で起動しない。supervisord の外に止まらない gateway が残る。

### 4. Zed Remote

Zed の「Open Remote Project」（`ctrl-cmd-shift-o`）で `devbox` を選ぶか、`zed ssh://devbox/home/youkan` で開く。

- Zed は `~/.ssh/config` の `ProxyJump` をそのまま使う。anko には `cloudflared access ssh` で入るので、家の外からもつながる。
- リモートサーバーの本体（`~/.zed_server/`）は devbox が zed.dev から取得する。

Mac の Zed の設定（`~/.config/zed/settings.json`）に次を足すと、リモートの一覧に devbox が出る。

```jsonc
"ssh_connections": [
  { "host": "devbox", "nickname": "devbox", "projects": [{ "paths": ["/home/youkan"] }] }
],
```

リモートのプロジェクトで使う外部エージェントは、devbox の上で動く。Zed 1.33 で確かめた。Zed の文書にはこのことが書かれていない。

- **レジストリのエージェント（Claude Agent など）**: Zed が devbox の `~/.local/share/zed/external_agents/` に入れて、devbox で起動する。devbox のホームの設定とログインを使うので、ログインは devbox で済ませる（「2. AI にログインする」）。
- **Hermes**: カスタムエージェントとして足す。`command` には devbox の上のパスを絶対パスで書く。Mac には hermes がないので、このエージェントは devbox のプロジェクトでだけ使える。

```jsonc
"agent_servers": {
  "Hermes (devbox)": { "type": "custom", "command": "/home/youkan/.local/bin/hermes", "args": ["acp"] }
}
```

`hermes acp` が使う gateway のことは「3. Discord から Hermes に頼めるようにする」に書いた。

### 5. スマホから code-server を使う

1. Cloudflare Zero Trust（チーム `p-nasi`）の Access で、`code.youkan.uk` の Self-hosted アプリを作る。ポリシーの Action は Allow（Bypass にしない）にし、Include に自分のメールアドレスだけを入れる。
2. アプリの概要にある「Application Audience (AUD) Tag」を `kustomization.yaml` の `ACCESS_AUD` に書く（秘密ではない）。
3. ログインに使うメールアドレスを SealedSecret にする（メールアドレスは公開リポジトリに置かない）。

   ```sh
   printf 'ACCESS_ALLOWED_EMAILS=%s\n' 'me@example.com' > devbox-access-emails.env
   ./create-sealed-secret.sh --name devbox-access-emails --namespace devbox devbox-access-emails.env
   mv devbox-access-emails.enc.yaml apps/devbox/
   rm devbox-access-emails.env
   ```

   `kustomization.yaml` の `resources` に `devbox-access-emails.enc.yaml` を足す。
4. `argocd-apps/devbox.yaml` の `path` を `apps/devbox-public` に変えて push する。cloudflare-tunnel-ingress-controller が DNS とトンネルの経路を作る。
5. `curl -sI https://code.youkan.uk/` が `https://p-nasi.cloudflareaccess.com/cdn-cgi/access/login/code.youkan.uk?...` に 302 することを確かめる。`403 Forbidden` が返る場合は、Access を通らずに access-proxy に届いている（access-proxy が止めているが、Access の設定を直す）。
6. スマホで `https://code.youkan.uk` を開き、Access でログインしたあと code-server のパスワードを入れる。パスワードは Mac の `~/.config/devbox/code-server-password` にある。

access-proxy が拒否した理由はログに出る（トークンの値は出さない）。`kubectl --context k3s-1 -n devbox logs deploy/devbox -c access-proxy`

### 6. スマホから Hermes を使う（hermes.youkan.uk）

ブラウザで Hermes と話す画面（Hermes Desktop と同じもの）。Zed・端末・Discord の Hermes と同じセッションの記録を使う。

1. Access で `hermes.youkan.uk` の Self-hosted アプリを作る（アプリ名 `hermes`、ポリシーは code と同じ `youkan-access`）。
2. アプリの AUD を `kustomization.yaml` の `devbox-access-hermes` の `ACCESS_AUD` に書いて push する。空のあいだは access-proxy-hermes がすべてのリクエストを 503 で拒否する。
3. devbox の端末で、Webapp のユーザー名とパスワードを決める（パスワードのハッシュが `~/.hermes/config.yaml` の `dashboard.basic_auth` に入る）。

   ```sh
   hermes webapp password --username youkan
   ```

4. `hermes gateway restart` を実行する。パスワードがないあいだ、gateway のログには `Webapp unavailable` と出る（`hermes webapp --status` でも分かる）。
5. `curl -sI https://hermes.youkan.uk/` が Access のログインに 302 することを確かめ、スマホで開く。Access でログインしたあと、Hermes のユーザー名とパスワードを入れる。

Webapp の設定（`127.0.0.1:9120`、公開する URL）はイメージの `/etc/hermes/config.yaml`（`image/hermes-managed.yaml`）にあり、ホームの設定では変えられない。画面のファイルは `devbox-setup` が作り（`hermes webapp --build-only`）、以後は `hermes update` が作り直す。すべてのブラウザをサインアウトさせるときは `hermes webapp --sign-out`。

Mac の Hermes Desktop（アプリ）は、URL ではなく SSH でつなぐ。Settings → Connections の「Connect via SSH」で、Host に `devbox` を選ぶ（ほかの欄は空のまま）。Mac の `ssh devbox`（cloudflared 経由）をそのまま使うので、Access も Webapp のパスワードも通らない。アプリは対話なしで ssh するので、つながらないときは先に端末で `ssh devbox` を一度実行する。

## AI の作業を共有する

Zed・SSH・code-server の端末は、同じ workspace コンテナで同じホームを使う。どの入口から始めた作業も、ほかの入口から見られる（スマホでは code-server の端末から）。

**Claude Code のバックグラウンドのセッション**

```sh
cd ~/src/<リポジトリ>
claude --bg -n <名前> "<頼むこと>"   # 始めて、すぐ戻る
claude agents                         # 一覧（ほかの入口で始めたものも出る）
claude attach <id>                    # この端末で開いて続ける
claude logs <id>                      # 最近の出力
claude stop <id>                      # 止める（claude rm <id> で一覧から消す）
```

- 初めて使うフォルダーでは、一度 `claude` を起動して信頼を承認する。信頼していないフォルダーでは `--bg` は始まらない。
- 会話の記録は `~/.claude/projects/` に残る。

**tmux**

`tmux new -s <名前>` の中で `claude`・`codex`・`hermes` を動かす。ほかの入口からは `tmux attach -t <名前>` で入る。

**Hermes**

hermes.youkan.uk・Hermes Desktop・Discord・Zed（「Hermes (devbox)」）・`hermes` から頼む。Hermes は組み込みのスキル（`claude-code`、`codex`）で Claude Code や Codex を workspace で動かす（対話のときは tmux の中で動かす）。先に `hermes model` でモデルと認証を設定する。

- devbox の作業場所（リポジトリは `~/src/<名前>`、そこを直接読み書きしてよいこと、使えるコマンド、push は頼まれたときだけ）は、イメージの `/etc/hermes/config.yaml` の `agent.system_prompt` で、どの入口の会話にも伝える。`/personality` で人格を選んだ会話では、こちらの代わりに人格が使われる。
- `~/src` のリポジトリは Hermes のプロジェクトにも登録する。Webapp と Desktop の横の一覧でプロジェクトを選んで会話を始めると、そのリポジトリで作業し、リポジトリの `AGENTS.md` や `CLAUDE.md` も読む。新しく clone したものは `hermes project create <名前> ~/src/<名前>` で足す（Hermes にも、そうするよう伝えてある）。一覧から外すときは `hermes project archive <名前>`。

code-server の端末、Hermes の Webapp と Discord から始めた作業は sudo できない（no_new_privs）。

## パスワードの更新

```sh
openssl rand -base64 24 | tr -d '\n' > ~/.config/devbox/code-server-password
chmod 600 ~/.config/devbox/code-server-password
kubectl create secret generic devbox-code-server -n devbox \
  --from-file=PASSWORD="$HOME/.config/devbox/code-server-password" --dry-run=client -o json |
  kubeseal --context k3s-1 --controller-namespace kube-system --controller-name sealed-secrets \
    --scope strict -o yaml > apps/devbox/devbox-code-server.enc.yaml
```

push して同期すると、数分で Pod の中のファイル（`/etc/devbox/code-server/PASSWORD`）が新しくなる。`ssh devbox sudo supervisorctl restart code-server` で反映する（Pod を作り直さない）。

## プロセスの操作

workspace の中で supervisord が sshd・code-server・Hermes の gateway を動かしている。止まったものは supervisord が起動し直す。

```sh
sudo supervisorctl status                  # 状態
sudo supervisorctl restart code-server     # code-server だけを起動し直す（SSH と Zed は切れない）
sudo supervisorctl restart hermes-gateway
kubectl --context k3s-1 -n devbox logs deploy/devbox -c workspace   # 3 つのログ（混ざって出る）
```

code-server が答えないあいだは Pod が Ready にならない（SSH は `publishNotReadyAddresses` で通る）。

## イメージの更新

`image/Dockerfile` の版と sha256 を変えて main に push すると、GitHub Actions（`devbox-image.yaml`）が `latest` と `sha-<commit>` を push する。Pod は `imagePullPolicy: Always` なので、`kubectl --context k3s-1 -n devbox rollout restart deploy/devbox` で新しいイメージになる。再起動すると実行中の AI のタスクと tmux のセッションは止まる。

## VM へ移すとき

Mamela（home-infra-mamela）で VM を作るには、次がそろう必要がある。

- monaka のメモリを空ける（作成後も 2048MiB 以上が残ること）。local-lvm の使用率を 80% 未満に保つ。
- Control Plane の `[budget]`（1 台あたり 2 vCPU / 4096MiB / 20GiB）と guard の `max_vms`（12、使い切っている）を見直す。
- 新しいスタック（例: `prod/devbox`）を mamelacd の `dirs` と site.toml の `[[declaration]]` に登録する。apt の取得元は policy の `allowedAptOrigins`（Ubuntu・Debian の公式だけ）に従う。

ホームの中身は PVC にあるので、移すときは `rsync` で VM にコピーする。
