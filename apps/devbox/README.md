# devbox（AI 開発用 Workspace）

Mac を閉じても開発を続け、スマホからも AI に頼めるようにするための Workspace。Phase 1 の検証用で、1 つの Pod に開発環境をまとめる。

最初は Mamela の VM で作る予定だった。しかし monaka の空きメモリ（約 2.9GB）と local-lvm（76%）が Control Plane の guard（作成後の空き 2048MiB 以上、使用率 80% 以下）にかかるため、k3s の Pod で始めた。VM へ移す条件は「[VM へ移すとき](#vm-へ移すとき)」に書いた。

## 構成

同じイメージ（`ghcr.io/ieyoukan/home-manifests/devbox`、Ubuntu 24.04）のコンテナが、1 つの PVC（`devbox-data`、proxmox-data、30Gi）をホーム `/home/youkan` として共有する（access-proxy には付けない）。

| コンテナ | 役割 | 入口 |
|---|---|---|
| `workspace` | sshd（root、鍵認証だけ）。Zed Remote、SSH、tmux、Claude Code・Codex を動かす | NodePort `30022`（LAN）。外からは anko を経由する |
| `code-server` | ブラウザ IDE（uid 1000、パスワード認証）。`127.0.0.1:8080` だけで待ち受ける | access-proxy から |
| `hermes` | Hermes の Discord gateway（uid 1000）。設定が済むまで待つだけ | Discord |
| `access-proxy` | Cloudflare Access の JWT を検査し、通ったものだけを code-server に渡す（uid 65534、読み取り専用） | `devbox-code:8080`（→ 8081）。公開は `devbox-public` の Ingress（`code.youkan.uk`） |

- イメージに入れるのは Git・Go・Node.js・gh・code-server・tmux などのシステムのツールだけ。版と sha256 は `image/Dockerfile` に書く。
- Claude Code・Codex・Hermes はホームに入れる（`devbox-setup`）。ログイン、自動更新、Hermes の記憶・スキル・セッション（`~/.hermes`）は PVC に残る。
- tmux のソケットは Pod 内の共有ディレクトリ `/run/devbox` にある。SSH で始めた tmux のセッションに、code-server の端末から `tmux attach` で入れる。
- コンテナの中で `sudo apt install` したものは再起動で消える。残したいものは `image/Dockerfile` に足す。
- 置き場所は `k3s-worker-1` に固定している（proxmox-data のボリュームは monaka 上の VM にしか付かない。k3s-server-3 は CPU が埋まっている）。

### 安全のための制限

- ServiceAccount のトークンは渡さない（AI に Kubernetes の権限を渡さない）。
- NetworkPolicy で、外向きの通信は DNS とインターネットだけを許す。家の LAN（192.168.0.0/16）とクラスタの中（10.0.0.0/8）へは出られない。必要になったら `networkpolicy.yaml` で宛先を足す。
- code-server は 3 段で守る。Cloudflare Access のログイン、access-proxy による Access の JWT の検査（チームの鍵の署名、`ACCESS_AUD`、期限、許可したメール）、code-server のパスワード。Access の設定を誤っても（アプリがない、Bypass になっている）、Access を通らないリクエストは access-proxy が 403 で拒否する。`ACCESS_AUD` が空のあいだは、すべてのリクエストを 503 で拒否する。
- `gh auth login` には、必要なリポジトリだけに絞った fine-grained token を使う。本番の管理者権限を持つトークンを置かない。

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
3. 30 秒以内に `hermes` コンテナが gateway を起動する。`kubectl -n devbox logs deploy/devbox -c hermes` で確認する。

`DISCORD_ALLOWED_USERS` を空にしない（空なら全員を拒否する。`GATEWAY_ALLOW_ALL_USERS=true` にしない）。gateway はコンテナが動かすので、SSH の中で `hermes gateway` を起動しない（同じ `~/.hermes` で 2 つ動かすと壊れる）。

### 4. Zed Remote

Zed の「Open Remote Project」（`ctrl-cmd-shift-o`）で `devbox` を選ぶ。Zed は `~/.ssh/config` の `ProxyJump` をそのまま使う。リモートサーバーの本体は devbox が zed.dev から取得する。

Hermes を Zed の外部エージェントとして使う場合は、Zed の設定に次を足す。リモートの PATH で見つからない場合は `command` を `/home/youkan/.local/bin/hermes` にする。

```json
{
  "agent_servers": {
    "hermes-agent": {
      "type": "custom",
      "command": "hermes",
      "args": ["acp"]
    }
  }
}
```

Zed の外部エージェントがリモートのホストで動くか、Mac で動くかは Zed の文書に書かれていない（未検証事項）。Mac 側で動く場合は、devbox の SSH の中で `claude` や `hermes` を tmux で動かす。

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

## パスワードの更新

```sh
openssl rand -base64 24 | tr -d '\n' > ~/.config/devbox/code-server-password
chmod 600 ~/.config/devbox/code-server-password
kubectl create secret generic devbox-code-server -n devbox \
  --from-file=PASSWORD="$HOME/.config/devbox/code-server-password" --dry-run=client -o json |
  kubeseal --context k3s-1 --controller-namespace kube-system --controller-name sealed-secrets \
    --scope strict -o yaml > apps/devbox/devbox-code-server.enc.yaml
```

push して同期したあと、`kubectl --context k3s-1 -n devbox rollout restart deploy/devbox` で反映する。

## イメージの更新

`image/Dockerfile` の版と sha256 を変えて main に push すると、GitHub Actions（`devbox-image.yaml`）が `latest` と `sha-<commit>` を push する。Pod は `imagePullPolicy: Always` なので、`kubectl --context k3s-1 -n devbox rollout restart deploy/devbox` で新しいイメージになる。再起動すると実行中の AI のタスクと tmux のセッションは止まる。

## VM へ移すとき

Mamela（home-infra-mamela）で VM を作るには、次がそろう必要がある。

- monaka のメモリを空ける（作成後も 2048MiB 以上が残ること）。local-lvm の使用率を 80% 未満に保つ。
- Control Plane の `[budget]`（1 台あたり 2 vCPU / 4096MiB / 20GiB）と guard の `max_vms`（12、使い切っている）を見直す。
- 新しいスタック（例: `prod/devbox`）を mamelacd の `dirs` と site.toml の `[[declaration]]` に登録する。apt の取得元は policy の `allowedAptOrigins`（Ubuntu・Debian の公式だけ）に従う。

ホームの中身は PVC にあるので、移すときは `rsync` で VM にコピーする。
