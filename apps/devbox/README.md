# devbox（AI 開発用 Workspace）

Mac を閉じても開発を続け、スマホからも AI に頼めるようにするための Workspace。Phase 1 の検証用で、1 つの Pod に開発環境をまとめる。

最初は Mamela の VM で作る予定だった。しかし monaka の空きメモリ（約 2.9GB）と local-lvm（76%）が Control Plane の guard（作成後の空き 2048MiB 以上、使用率 80% 以下）にかかるため、k3s の Pod で始めた。VM へ移す条件は「[VM へ移すとき](#vm-へ移すとき)」に書いた。

## 構成

作業は `workspace` コンテナで動く。どの入口から入っても、同じ `/`・`/tmp`・ツール・ホームを使う。プロジェクトのコード（npm install、テスト、ビルド、dev サーバー）だけは、ログイン情報を読めない `runner` コンテナで動かす（[プロジェクトのコードは runner で動かす](#プロジェクトのコードは-runner-で動かす)）。イメージは `ghcr.io/ieyoukan/home-manifests/devbox`（Ubuntu 24.04）で、ホーム `/home/youkan` は PVC（`devbox-data`、proxmox-data、30Gi）。

| コンテナ | 動かすもの | 入口 |
|---|---|---|
| `workspace` | supervisord（`image/supervisord.conf`）が次の 3 つを動かす | |
| | sshd（root、鍵認証だけ）。Zed Remote、SSH、tmux、Zed の外部エージェント（Claude Agent、Hermes） | NodePort `30022`。外からは `ssh.youkan.uk:30022` に直接接続（予備: anko） |
| | code-server（youkan、パスワード認証、`127.0.0.1:8080`）。端末と拡張機能もここで動く | access-proxy から |
| | Hermes の gateway（youkan）。Webapp（ブラウザで使う Hermes、`127.0.0.1:9120`）と、設定したときは Discord | access-proxy-hermes から、Discord |
| `runner` | プロジェクトのコードを動かす別のユーザー（uid 1001、root ではない、sudo なし）。PVC のうち `~/src` だけを付ける。sshd（runner で動く、`127.0.0.1:2223`） | workspace の `devbox-run` |
| `access-proxy` | Cloudflare Access の JWT を検査し、通ったものだけを code-server に渡す（uid 65534、読み取り専用、PVC なし） | `devbox-code:8080`（→ 8081）。公開は `devbox-public` の Ingress（`code.youkan.uk`） |
| `access-proxy-hermes` | 同じく Hermes の Webapp に渡す。Access のアプリ（`ACCESS_AUD`）だけが違う | `devbox-hermes:9120`（→ 8082）。公開は `devbox-public` の Ingress（`hermes.youkan.uk`） |

- イメージに入れるのは Git・Go・Node.js・gh・code-server・tmux・mise などのシステムのツールだけ。版と sha256 は `image/Dockerfile` に書く。mise は runner だけが使える。
- Claude Code・Codex・Hermes はホームに入れる（`devbox-setup`）。ログイン、自動更新、Hermes の記憶・スキル・セッション（`~/.hermes`）は PVC に残る。
- SSH・Zed・code-server の端末は同じコンテナなので、SSH で始めた tmux のセッションに code-server の端末から `tmux attach` で入れる。
- リポジトリは `~/src/<名前>` に置く（Mac の `~/Documents/GitHub/<名前>` に対応する）。
- `/` と `/tmp` は再起動で消える。SSH や Zed の端末で `sudo apt install` したものも消える。残したいものはホームに置くか、`image/Dockerfile` に足す。
- ホームの PV は Retain にしている（`pv-retain.yaml`）。PVC や namespace を消しても、Proxmox のディスクは残る。
- 置き場所は `k3s-worker-1` に固定している（proxmox-data のボリュームは monaka 上の VM にしか付かない。k3s-server-3 は CPU が埋まっている）。

### 安全のための制限

- kubectl は k3s を cluster-admin で操作できる（ユーザーが選んだ。[kubectl](#kubectl)）。ServiceAccount `devbox` のトークンは workspace コンテナにだけ付け、runner には付けない。
- NetworkPolicy で、外向きの通信は DNS・k3s の API サーバー・インターネットだけを許す。家の LAN（192.168.0.0/16）とクラスタの中（10.0.0.0/8）へは出られない。必要になったら `networkpolicy.yaml` で宛先を足す。
- code-server は 3 段で守る。Cloudflare Access のログイン、access-proxy による Access の JWT の検査（チームの鍵の署名、`ACCESS_AUD`、期限、許可したメール）、code-server のパスワード。Access の設定を誤っても（アプリがない、Bypass になっている）、Access を通らないリクエストは access-proxy が 403 で拒否する。`ACCESS_AUD` が空のあいだは、すべてのリクエストを 503 で拒否する。
- `gh auth login` には、必要なリポジトリだけに絞った fine-grained token を使う。本番の管理者権限を持つトークンを置かない。
- Hermes の Webapp も 3 段で守る。Cloudflare Access のログイン、access-proxy-hermes による JWT の検査、Hermes のパスワード（`hermes webapp password`）。パスワードを決めるまで、Hermes は Webapp を出さない。
- code-server と Hermes の gateway は no_new_privs で動かす。code-server の端末と、Hermes の Webapp と Discord から頼んだ作業は sudo できない（Web と Discord の入口から root にならない）。sudo できるのは SSH と Zed の端末だけ。
- プロジェクトのコード（npm や pnpm の依存、テスト、ビルド）は runner で動かす。乗っ取られた依存が動いても、youkan のホーム（Claude・Codex・Hermes・GitHub のログイン情報、シェルの設定、ツール）には届かない。詳しくは「[プロジェクトのコードは runner で動かす](#プロジェクトのコードは-runner-で動かす)」。
- code-server のパスワードは Secret をファイルとして付け（root だけが読める）、code-server のプロセスにだけ渡す。code-server は端末や拡張機能の環境に渡さない。同じ youkan で動く AI は code-server のプロセスの環境を読めるが、もとから同じホームを共有しているので、増える権限は小さい。

## 初回セットアップ

### 1. Mac から SSH で入る

スマホ用として devbox に登録済みの鍵ペアを Mac でも使う。新しい鍵の生成や devbox の `authorized_keys` への追加は不要。既存の秘密鍵ファイルは、チャットに貼らず、信頼できるローカル経路で Mac の `~/.ssh/` に直接置く。以下ではファイル名を `devbox_existing_key` とする。実際のファイル名に合わせ、`chmod 600 ~/.ssh/devbox_existing_key` で自分だけが読み書きできるようにする。

Mac の `~/.ssh/config`（またはそこから Include しているファイル）の既存 `Host devbox` を差し替える。重複して追加せず、`Host *` などの共通設定より前に置く。Cloudflare DNS の `ssh.youkan.uk`（A、DNS only）から自宅ルーターの `30022` に直接つなぐので、Cloudflare Access のブラウザ認証は不要。

```sshconfig
Host devbox
  HostName ssh.youkan.uk
  Port 30022
  User youkan
  IdentityFile ~/.ssh/devbox_existing_key
  IdentitiesOnly yes
  ProxyJump none
  ProxyCommand none
  ServerAliveInterval 15
  ServerAliveCountMax 3
```

`ssh devbox` を試し、初回は表示されたホスト鍵の指紋を信頼済みの経路で確認してから承認する。自宅 Wi-Fi で公開アドレスに接続できない場合は、まずスマホのテザリングなど宅外回線で試す。

直結できないときの予備は `ssh devbox-via-anko`。既存の `Host anko`（`cloudflared access ssh` を使う設定）はそのまま残す。この経路では Access の認証が必要になることがある。

```sshconfig
Host devbox-via-anko
  HostName 192.168.0.23
  Port 30022
  User youkan
  IdentityFile ~/.ssh/devbox_existing_key
  IdentitiesOnly yes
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

Mac の端末で `ssh devbox` が通ったら、接続中の Zed リモートウィンドウを閉じる。Zed の「Open Remote Project」（`ctrl-cmd-shift-o`）で `devbox` を選び直すか、`zed ssh://devbox/home/youkan` で開く。

- Zed は `~/.ssh/config` を読む。すでに接続先が `devbox` で、Zed 側で上書きしていなければ設定変更は不要。古い IP や anko を指定していたら `host` を `devbox` に変え、旧経路用の `port`・`username`・`args`（`-J` や `ProxyCommand` など）の上書きは削除する。予備経路を使うには `devbox-via-anko` を選ぶ。
- リモートサーバーの本体（`~/.zed_server/`）は devbox が zed.dev から取得する。

Mac の Zed のユーザー設定（`cmd-,`）で、`ssh_connections` の該当エントリを次のようにする。既存のプロジェクトのパスはそのまま残してよい。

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

Mac の Hermes Desktop（アプリ）は、URL ではなく SSH でつなぐ。Settings → Connections の「Connect via SSH」で、Host に `devbox` を選ぶ（ほかの欄は空のまま）。Mac の `ssh devbox`（直接 SSH）をそのまま使うので、Access も Webapp のパスワードも通らない。アプリは対話なしで ssh するので、つながらないときは先に端末で `ssh devbox` を一度実行する。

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
- `~/src` のリポジトリは Hermes のプロジェクトにも登録する。Webapp と Desktop の横の一覧でプロジェクトを選んで会話を始めると、そのリポジトリで作業し、リポジトリの `AGENTS.md` や `CLAUDE.md` も読む。新しいものは `devbox-clone` で clone すると登録される（ほかの方法で clone したものは `hermes project create <名前> ~/src/<名前>`）。一覧から外すときは `hermes project archive <名前>`。

code-server の端末、Hermes の Webapp と Discord から始めた作業は sudo できない（no_new_privs）。

## プロジェクトのコードは runner で動かす

npm や pnpm の依存は、乗っ取られることがある（インストールスクリプトや、読み込まれたときに動くコードで、ログイン情報を盗む）。devbox では、プロジェクトのコードを youkan とは別のユーザー `runner` で動かし、乗っ取られた依存が動いても youkan のものに届かないようにする。

```sh
cd ~/src/<リポジトリ>
pnpm install                   # 端末で ~/src の中なら、自動で runner に回る（下の「自動で runner に回すもの」）
devbox-run pnpm install        # 明示するとき（スクリプトや AI エージェントはこちら）。リポジトリの mise.toml のツールを mise が用意する
devbox-run pnpm test
devbox-run                     # runner のシェル（端末から）
tmux new -s dev 'devbox-run pnpm dev'   # 長く動かすものは tmux の中で
devbox-clone <owner/名前>      # 新しいリポジトリを ~/src に clone し、runner が使えるようにする
devbox-run --reset             # runner を作り直す（動いているものを止め、runner のホームを空にする）
```

**自動で runner に回すもの**

youkan の端末（SSH・Zed・code-server。対話シェル）で `~/src/<リポジトリ>` の中にいるとき、次のコマンドは自動で `devbox-run` を通る（`/etc/devbox/bashrc`）。

- node・npm・npx・pnpm・pnpx・yarn・corepack・bun・bunx・deno・mise・go・python・python3・pip・pip3・make
- youkan にないコマンド（mise が runner に入れる道具など。打ち間違いも runner に回り、そこで「ない」と言われる）

git・gh・claude・codex・kubectl などは youkan のまま動く。youkan のまま動かすときは `command node` のように打つ。止めるときは `export DEVBOX_AUTO_RUN=0`。環境変数（`FOO=1 pnpm build` の `FOO`）は runner に渡らないので、`devbox-run env FOO=1 pnpm build` と打つ。スクリプトや AI エージェント（非対話のシェル）には効かないので、そちらは `devbox-run` を明示する。

**runner からできること・できないこと**

| | runner |
|---|---|
| `~/src` の作業ツリー | 読み書きできる（ACL。runner が作ったファイルも youkan が書ける） |
| `~/src/*/.git` | 読めるが書けない（フックや設定を書き換えられない） |
| youkan のホーム（`~/.claude`、`~/.codex`、`~/.hermes`、`~/.config/gh`、`~/.ssh`、シェルの設定、`~/.local/bin`） | 見えない（コンテナに付いていない） |
| 家の LAN・クラスタ | 出られない（Pod の NetworkPolicy） |
| インターネット | 出られる（パッケージを取るため） |
| `127.0.0.1` の code-server と Hermes の Webapp | 届く（同じ Pod） |

**仕組み**

- runner コンテナは PVC のうち `home/src` だけを `/home/youkan/src` に付ける。パスは workspace と同じなので、`devbox-run` は今いるフォルダーのままコマンドを動かす。
- `devbox-run` は、runner コンテナの sshd（runner で動く、`127.0.0.1:2223`）に鍵で入る。鍵は Pod の起動のたびに initContainer が作り直し、秘密鍵は youkan のホーム（`~/.ssh/devbox-runner`）に、公開鍵は runner にだけ置く。
- runner のホーム（mise が入れた Node や pnpm、キャッシュ）は PVC の `runner-home` にあり、Pod を作り直すたびに initContainer が空にする。汚染されても次の起動で消える。
- runner では、npm はインストールスクリプトを動かさず（`ignore-scripts`）、公開から 3 日たっていない版を入れない（`min-release-age`）。pnpm も公開から 3 日（`minimumReleaseAge`）たっていない版を入れず、以前より信頼の根拠（provenance など）が弱い版を拒む（`trustPolicy: no-downgrade`）。信頼の根拠を確かめるのは公開から 30 日以内の版だけ（`trustPolicyIgnoreAfter: 43200`）。乗っ取られた版はふつう数日で見つかって消されるので、それより古い版で止まらないようにした（例: 作者が手元から発行した chokidar@4.0.3）。依存のインストールスクリプトは、pnpm 10 以降の既定で、許したものしか動かない。どうしても新しい版が要るときは、理由を確かめてから、そのコマンドだけで設定を外す（例: `devbox-run npm install <pkg> --min-release-age=0`）。
- `~/src` の権限は `devbox-src-fix` が整える（起動のたびに initContainer がすべてに実行し、`devbox-clone` も clone の直後に実行する）。作業ツリーは runner と youkan に ACL で読み書きを許し、`.git` は ACL を外して youkan だけが書けるようにする。`~/src` そのものには既定の ACL をつけないので、`devbox-clone` を使わずに clone したものは、直すまで runner から書けない。
- runner は作業ツリーに書けるので、`.git` をすり替えて youkan の git に `core.fsmonitor` やフックを実行させることができてしまう。イメージの `/usr/local/bin/git` が `/usr/bin/git` の前にあり、youkan が `~/src` で git を使うときは、使われる `.git` が youkan だけのもの（持ち主が youkan、ACL がない、ほかの人が書けない）かを確かめる。だめなら「信頼できない .git」と言って止まる。
- AI には `devbox-run` を使わせる。Hermes（`/etc/hermes/config.yaml`）・Claude Code（`/etc/claude-code/CLAUDE.md`、`managed-settings.json`）・Codex（`/etc/codex/config.toml`）に、決まりを書いた。Hermes と Claude Code では、npm・pnpm・node・make などを youkan のまま動かすと拒否される。いずれも root のファイルで、youkan からは変えられない。

- git の入口は、設定が作業ツリーのファイルを include していれば止まる。`core.hooksPath` が作業ツリーを指していれば（`.githooks`、husky など）、フックを動かさない（フックは作業ツリーのスクリプトを動かすことが多い）。home-manifests の秘密の検査は、devbox では commit のときに動かず、CI と GitHub の push protection で止める。
- Pod の起動時の `devbox-src-fix` は、持ち主が youkan でない `.git`、中に youkan 以外のファイルがある `.git`、ACL のついた `.git` を直さない（runner が作ったものを youkan のものにしない）。ACL のついた `.git` は、中身を確かめてから `devbox-src-fix <リポジトリ>` で直す。
- Claude Code は、リポジトリの `.claude/settings.json` のフックを動かさない（`allowManagedHooksOnly`）。

**エディターの言語サーバーも runner で動かす**

言語サーバーは、プロジェクトの `node_modules`（TypeScript、ESLint とそのプラグイン、Tailwind CSS など）や JavaScript の設定ファイルを読み込んで動かす。エディターが youkan のまま言語サーバーを動かすと、runner が書いたコードを youkan が動かすことになる。

- **Zed**: devbox のサーバー側の設定（`~/.config/zed/settings.json` → `/etc/devbox/zed/settings.json`）で、言語サーバーを動かす node を `devbox-node` にした。
  - `devbox-node` は、Zed が最初に送る `initialize` からプロジェクトのフォルダーを知る。`~/src/<リポジトリ>` なら runner で動かす（`devbox-run --no-mise`）。`~/src` の外なら youkan のまま動かす。`~/src` を含むフォルダー（ホームなど）では動かさない。
  - 対象は Node で動く言語サーバーすべて（vtsls、ESLint、Tailwind CSS、basedpyright、YAML、HTML など）。Zed が入れたものを、そのまま runner で動かす。runner には、Zed の言語サーバーの置き場（`~/.local/share/zed/languages`、`remote_extensions/work`）だけを読み取り専用で付けている。
  - Prettier は devbox では使わない。Zed 自身の Prettier も、プロジェクトの設定ファイルとプラグインを読み込むため。整形は言語サーバー（vtsls、Biome、ESLint）が runner で行う。
  - gopls と ruff は youkan のまま動く（プロジェクトのコードを動かさない）。
- **code-server**: 拡張機能を入れていないので、言語サーバーは組み込みの TypeScript だけ。組み込みの TypeScript（プロジェクトの TypeScript とプラグインを使わない）を使い続ける。タスクを自動で動かさず（`task.allowAutomaticTasks: off`）、信頼していないフォルダーは確かめずに制限モードで開く。この 2 つは、Pod の起動のたびに devbox-init が設定に足す。
  - 信頼はブラウザーに残る。`~/src` のフォルダーを信頼していたら、コマンドパレットの「Workspaces: Manage Workspace Trust」で外す（信頼すると、`.vscode` の設定が使われる）。

**エディターや AI の設定は youkan だけが書ける**

`.zed`・`.vscode`・`.claude`・`.codex`・`.mcp.json` は、エディターや AI が読んで、youkan のままコマンドを動かしうる（言語サーバーのコマンド、タスク、MCP サーバーなど）。

- `devbox-src-fix` は、これらを `.git` と同じく youkan だけが書けるものにする。どこにあっても対象で、サブフォルダーの中も含む。
- `devbox-run` は、終わるたびに runner が作ったこれらを `~/.devbox-quarantine/<日時>/` に移して、知らせる。

**残るおそれ**

runner の中で、devbox を狙って作られたものが動いたときは、次の道で youkan に届きうる。ありふれた盗みの手口（インストールスクリプト、読み込まれたときにホームの鍵を探す）は防げるが、狙い撃ちは減らせるだけ。

- runner が `.zed/settings.json` などを作ってから、`devbox-run` が移すまでのあいだに、Zed が読み込む。Zed はプロジェクトの設定を読む前に信頼を確かめるが、この Mac の Zed は `trust_all_worktrees: true` ですべてを信頼している。runner の中に残ったプロセス（dev サーバーなど）は、`devbox-run` の外でも作れる。
- youkan のツールが、ほかの形で作業ツリーのコードを動かす。youkan のまま動かした `make` やスクリプト、Node 以外でプロジェクトのコードを動かす言語サーバー（rust-analyzer のビルドスクリプトなど。今は youkan に Rust がないので動かない）。
- git の入口が確かめてから本物の git が `.git` を開くまでのあいだに、runner が `.git` をすり替える（競争）。`/usr/bin/git` を直接使うツールは、入口を通らない。
- runner は作業ツリーのファイルを書き換えられる。乗っ取られた依存がソースコードに何かを足すと、`git diff` に出る。commit する前に差分を見る。
- runner は作業ツリーの `.env` などを読める（dev サーバーに要るため）。リポジトリに置く秘密は、乗っ取られた依存に読まれる前提で、開発用のものだけにする。
- runner から `127.0.0.1` の code-server と Hermes の Webapp に届く。それぞれのパスワードで守る。
- youkan には cluster-admin の kubectl がある。runner から youkan に届かれると、クラスター全体（Secret を含む）に届く。
- youkan のまま（`devbox-run` を通さずに）プロジェクトのコードを動かすと、この守りは効かない。Hermes と Claude Code の拒否は主なコマンドだけで、すべては防げない。

## kubectl

devbox の `kubectl` は、k3s を cluster-admin（クラスター全体の管理者）で操作できる（2026-12-26 にユーザーが選んだ）。context の名前は Mac と同じ `k3s-1`。

- 仕組み: ServiceAccount `devbox`（`rbac.yaml`）を cluster-admin に結び、そのトークンを workspace コンテナにだけ付ける（`/var/run/secrets/kubernetes.io/serviceaccount`、1 時間ごとに入れ替わる）。`~/.kube/config` は、ないときだけ devbox-init が `/etc/devbox/kubectl-config.yaml` から作る。NetworkPolicy で k3s の API サーバー（192.168.0.20〜22:6443）にだけ出られる。
- runner にはトークンを付けない。runner も同じネットワークにいるので API サーバーには届くが、トークンがないので何もできない。
- AI エージェント（Claude Code・Codex・Hermes）も同じ権限で使える。指示（`/etc/claude-code/CLAUDE.md` など）で、変更は git → Argo CD で行い、削除・変更・Secret の表示は確かめてからにするよう伝えているが、止める仕組みではない。
- 権限を狭めるときは `rbac.yaml` の `roleRef` を変える（例: 読むだけなら `view`）。やめるときは `rbac.yaml` を外し、Deployment の `kube-api` のボリュームと NetworkPolicy の API サーバーの宛先を消す。

## 汚染されたかもしれないとき

**runner だけ（`devbox-run` で動かしたもの）**

1. `devbox-run --reset` で runner を作り直す（動いているものが止まり、runner のホームが空になる）。
2. 疑わしいリポジトリで `git status` と `git diff` を見て、身に覚えのない変更を戻す。依存は消して入れ直す（`devbox-run rm -rf node_modules`、`devbox-run pnpm install`）。
3. 作業ツリーの `.env` などに置いた開発用の秘密を作り直す。

**youkan まで（youkan のままプロジェクトのコードを動かした、身に覚えのないプロセスやファイルがある）**

ホームを捨てて作り直す。

1. 先にログインを無効にする。Claude（claude.ai の設定で、devbox のセッションを取り消す）、OpenAI（Codex）、GitHub（devbox のトークンを消す）、Hermes のモデルの鍵、Discord の Bot のトークン、Hermes の Webapp と code-server のパスワード。
   kubectl のトークンは、ServiceAccount を作り直すと使えなくなる（`kubectl --context k3s-1 -n devbox delete serviceaccount devbox`。Argo CD が作り直す）。cluster-admin で何をされたかわからないので、クラスターの Secret（Cloudflare のトークンなど）も作り直しを考える。
2. 残したい作業を、汚染されていないことを確かめてから push する（確かめられないものは捨てる）。
3. 新しいホームで Pod を作り直す。PV は Retain なので、古いディスクは調べるために残る。

   ```sh
   kubectl --context k3s-1 -n devbox delete pvc devbox-data --wait=false
   kubectl --context k3s-1 -n devbox delete pod -l app=devbox
   ```

   PVC は Pod が止まってから消える。Argo CD（selfHeal）が新しい PVC を作り、新しい Pod が空のホームで起動する。
4. 新しい PV の名前を `pv-retain.yaml` に書いて push する（古い名前のままだと、新しいディスクが Retain にならない）。
5. 「[初回セットアップ](#初回セットアップ)」をやり直す（`devbox-setup`、ログイン、`devbox-clone`）。
6. 古い PV（`Released`）は、調べ終わったら消す。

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
