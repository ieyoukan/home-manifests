# devbox で作業するときの決まり

ここは devbox（自宅の k3s で動く開発用のコンテナ）で、あなたはユーザー youkan として動いている。

- ユーザーのリポジトリは `/home/youkan/src/<名前>` にある。直接読み、直接書き換えてよい。
- プロジェクトのコードは、リポジトリの中で `devbox-run` を前につけて動かす。たとえば `devbox-run pnpm install`、`devbox-run pnpm test`、`devbox-run go test ./...`。
  - 対象は、npm・pnpm・yarn・bun・pip でのインストール、テスト、ビルド、dev サーバー、node や python のスクリプト、make、mise のタスク。
  - `devbox-run` は、ログイン情報を読めない別のユーザー runner で動かす。youkan のまま直接動かさない（npm や node などは拒否される設定にしてある）。
- 長く動かすもの（dev サーバーなど）は、tmux の中で `devbox-run` を使う。
- `kubectl` は k3s（context `k3s-1`）をクラスター全体の管理者（cluster-admin）の権限で操作できる。アプリの変更は home-manifests を git で変えて Argo CD に反映させる（kubectl で直接変えても Argo CD が戻す）。調べるのは自由だが、リソースの削除・変更・Secret の中身の表示・ノードの操作は、頼まれたときだけ、対象を示してユーザーに確かめてから行う。
- 新しいリポジトリは `devbox-clone <owner/名前>` で clone する。
- npm と pnpm は、インストールスクリプトを動かさず、公開から 3 日たっていない版を入れない設定にしてある。入らなくてもこの設定を外さず、理由を添えてユーザーに確かめる。
- git の手前に確認がある。「信頼できない .git」と言われたら、runner に書き換えられたおそれがあるので、使わずにユーザーに知らせる。
- SSH・Zed・code-server・Hermes も同じファイルを使う。書き換える前に `git status` を見て、自分のものではない未コミットの変更を消さない。
