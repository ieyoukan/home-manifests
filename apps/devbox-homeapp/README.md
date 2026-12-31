# devbox 側の Homeapp VPN

管理画面は https://homeapp.youkan.uk/vpn/。既存の `devbox` Namespace と worker に独立した `devbox-homeapp` Deployment と PVC を置く。既存の devbox/Hermes Deployment・PVC、Misskey、ノードの権限やネットワーク、他の Tunnel は変更しない。Proxmox で VM は追加しない。L2TP/PPP・XFRM をホスト権限なしで使うため、VPN の Linux カーネルだけを companion Pod 内の非特権 QEMU で動かす。ホスト NIC、KVM、socket、ServiceAccount token を渡さない。外側の cloudflared と画面は Pod の loopback 経由でつなぎ、Kubernetes Service・Ingress・NodePort を作らない。会社 VPN のピアはパブリック IPv4 と NAT-T 対応が必要（Pod から宅内やクラスタへのアクセスは禁止）。

## スマホで最初に行うこと

1. 上記 URL を開き Cloudflare Access にログインする。画面に「Tailscaleに参加（GitHub）」が出たら、スマホですでに使っている GitHub アカウントを選んで既存の tailnet に devbox 側ノードを登録する。参加 URL はチャット等へ転送しない。「Needs approval」の場合だけ Tailscale の Machines で承認する。auth key、subnet route、exit node は不要。画面にまだリンクがなければ数十秒待って更新する。
2. 会社 VPN の接続先（ドメインまたは IPv4）、必要なら IKE ピア ID、認証情報、対象サイト（`mm.hugkun.com` などのドメインまたは IPv4）、スマホの Tailscale IPv4 を入力し保存する。VPN 接続先のドメインは接続前に解決する。対象サイトのドメインは PPP で通知された会社 DNS だけで引き、A レコードを得られなければ公開 DNS に迂回せず中継を停止する。対象サイトが IPv4 なら DNS は不要だが、HTTPS の証明書がその IP に有効であること。DNS の変更は「保存済みの設定で再接続」で反映する。会社の認証情報は `0600` で専用 PVC 内に保存され、画面やログに値を出さない。会社 VPN の認証情報をチャットで共有しない。
3. Android Firefox で FoxyProxy のパターンモードを開き、画面のプロキシ IP・ポート 3128 と対象ホスト用 Regex を登録する。会社サイトだけを中継し、他の通信は通常経路。既存ポリシーで TCP 3128 が許可されない場合は、スマホのユーザー/端末からこのノードだけに許可する。

## 運用

会社からテキストで接続手順を受け取った場合は、Homeapp の「VPNの案内文から入力」に貼り付け、「入力欄に反映」を押す。サーバーアドレス・アカウント名・パスワード・共有シークレットの行だけをブラウザーで読み取る。案内文は送信せず、伏せ字は取り込まない。対象サイト、スマホの Tailscale IPv4、必要に応じて IKE ピア ID を確認し、最後に「保存して接続」を押す。全通信を送る設定や確認用の IP は取り込まない。実際の認証情報をチャットに貼らない。

- Argo CD の `devbox-homeapp` がこのディレクトリを反映する。Mamela の管理範囲は Proxmox/ノードの基盤。アプリを Mamela と Argo CD の両方では管理しない。
- 配信は専用 GitHub Actions が公開する `homeapp-sha-*` のイメージ。検証済み SHA と digest を `workload.yaml` に固定して Argo CD から更新する。既存 devbox 用の `latest` や `sha-*` は変更せず、`deployment/devbox` は再起動しない。状態は `devbox-homeapp-state` に残す。
- 確認は新規 Pod の両コンテナ Ready、`homeapp-vpn` Tunnel の接続、外から未認証で `/vpn/` が Access に転送されること、アクセス権を持つユーザーの画面表示を別々に見る。公開パスの元アプリも Access JWT を独自に検証する。
- 停止はこの Argo CD Application に限定し、PVC は削除しない。再開に備え、認証情報を含む PVC を一般バックアップやログへコピーしない。資格情報のない検証では L2TP の実接続までは確認しない。
