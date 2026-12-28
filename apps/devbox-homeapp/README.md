# devbox 側の Homeapp VPN

管理画面は https://homeapp.youkan.uk/vpn/。既存の `devbox` Namespace と worker に独立した `devbox-homeapp` Deployment と PVC を置く。既存の devbox/Hermes Deployment・PVC、Misskey、ノードの権限やネットワーク、他の Tunnel は変更しない。Proxmox で VM は追加しない。L2TP/PPP・XFRM をホスト権限なしで使うため、VPN の Linux カーネルだけを companion Pod 内の非特権 QEMU で動かす。ホスト NIC、KVM、socket、ServiceAccount token を渡さない。外側の cloudflared と画面は Pod の loopback 経由でつなぎ、Kubernetes Service・Ingress・NodePort を作らない。会社 VPN のピアはパブリック IPv4 と NAT-T 対応が必要（Pod から宅内やクラスタへのアクセスは禁止）。

## スマホで最初に行うこと

1. 上記 URL を開き Cloudflare Access にログインする。画面に「Tailscaleに参加（GitHub）」が出たら、スマホですでに使っている GitHub アカウントを選んで既存の tailnet に devbox 側ノードを登録する。参加 URL はチャット等へ転送しない。「Needs approval」の場合だけ Tailscale の Machines で承認する。auth key、subnet route、exit node は不要。画面にまだリンクがなければ数十秒待って更新する。
2. 会社 VPN の IPv4・必要なら IKE ピア ID・アカウント名・パスワード・共有シークレット、対象ドメイン（`mm.hugkun.com`）、スマホの Tailscale IPv4 を入力し保存する。対象サイトの IPv4 は不要。接続時に PPP で通知された会社 DNS に VPN 内から問い合わせ、使用可能な IPv4 を選ぶ。DNS が未通知、または A レコードが取得できない場合、公開 DNS にフォールバックせず中継を停止する。宛先の変更は「保存済みの設定で再接続」で反映する。会社の認証情報は `0600` で専用 PVC 内に保存され、画面やログに値を出さない。会社 VPN の認証情報をチャットで共有しない。
3. Android Firefox で FoxyProxy のパターンモードを開き、画面のプロキシ IP・ポート 3128 と対象ホスト用 Regex を登録する。会社サイトだけを中継し、他の通信は通常経路。既存ポリシーで TCP 3128 が許可されない場合は、スマホのユーザー/端末からこのノードだけに許可する。

## 運用

- Argo CD の `devbox-homeapp` がこのディレクトリを反映する。Mamela の管理範囲は Proxmox/ノードの基盤。アプリを Mamela と Argo CD の両方では管理しない。
- 配信は専用 GitHub Actions が公開する `homeapp-sha-*` のイメージ。検証済み SHA と digest を `workload.yaml` に固定して Argo CD から更新する。既存 devbox 用の `latest` や `sha-*` は変更せず、`deployment/devbox` は再起動しない。状態は `devbox-homeapp-state` に残す。
- 確認は新規 Pod の両コンテナ Ready、`homeapp-vpn` Tunnel の接続、外から未認証で `/vpn/` が Access に転送されること、アクセス権を持つユーザーの画面表示を別々に見る。公開パスの元アプリも Access JWT を独自に検証する。
- 停止はこの Argo CD Application に限定し、PVC は削除しない。再開に備え、認証情報を含む PVC を一般バックアップやログへコピーしない。資格情報のない検証では L2TP の実接続までは確認しない。
