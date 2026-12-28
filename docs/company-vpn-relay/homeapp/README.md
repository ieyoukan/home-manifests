# Homeapp：会社 VPN 設定画面の導入

スマホで開く URL は **https://homeapp.youkan.uk/vpn/**。運用先は [devbox 側の GitOps 手順](../../../apps/devbox-homeapp/README.md)。以下の Proxmox 専用 VM 手順は独立導入用の参考情報で、devbox には実行しない。管理画面は Cloudflare Access、アプリ側の Access JWT 検証、同一オリジン POST で保護する。会社サイトへの通信には既存 Tailscale と L2TP/IPsec を使う。ルーターのポート転送、exit node、subnet route は不要。

## 専用 VM 上の 1 回だけの導入

1. Proxmox に、既存ゲスト・ディスク・ブリッジを変更せず新規 Ubuntu Server 24.04 VM を用意する。既存の k3s / Misskey / Proxmox ホスト上 では実行しない。専用 VM のコンソールで [Tailscale の Ubuntu インストール手順](https://tailscale.com/kb/1031/install-linux) に従い、`sudo tailscale up --accept-routes=false --accept-dns=false --netfilter-mode=off` で既存 tailnet に入れる。自動ファイアウォールをオフにするのはこの専用 VM のみで、以下のインストーラーが保守する nftables を使う。
2. リポジトリの `docs/company-vpn-relay/homeapp` に移動し、`sudo apt-get update`、`sudo bash install.sh --dedicated-vm`。インストーラーはこの VM にだけファイルを書き、初期状態では会社VPN/Squid を起動せず、HTTP 管理画面は `127.0.0.1:8097` にのみ待ち受ける。先に進む前に、`curl -sS -o /dev/null -w '%{http_code}\n' -H 'Host: homeapp.youkan.uk' http://127.0.0.1:8097/vpn/` が `503` であることを確認する。
3. Cloudflare Zero Trust → Access → Applications → `Homeapp` の Application Audience (AUD) と許可済みログインメールを、VM 内 `root:root`・`0600` の `/etc/homeapp-vpn/access.conf` の `HOMEAPP_ACCESS_AUD`・`HOMEAPP_OWNER_EMAIL` に設定する。`sudo systemctl restart homeapp-vpn`。上と同じ JWT なしの確認が `403` になることを確認する。メールや環境ファイルの内容をログや Git に出さない。
4. 専用 VM に [cloudflared 公式パッケージ](https://pkg.cloudflare.com/) を入れる。Zero Trust → Networks → Tunnels → `homeapp-vpn` のコネクター用トークン本体だけを、コンソール上の root 専用エディターで `/etc/homeapp-vpn/tunnel.token` に一行で入れる。事前に `sudo install -m 0600 /dev/null /etc/homeapp-vpn/tunnel.token`（新規時のみ）し、中身をシェル引数・ログ・Git に出さない。`sudo systemctl enable --now homeapp-tunnel`。この専用サービスは systemd の `LoadCredential` でトークンを読む。既存の Tunnel は変更しない。

Cloudflare 側は `Homeapp` のホスト全体を既存管理画面と同じオーナー条件で保護し、専用 `homeapp-vpn` Tunnel に `homeapp.youkan.uk` のプロキシ DNS を向ける。ルートは `^/vpn(/|$)` のみ `http://127.0.0.1:8097` へ転送し、**Protect with Access** を必須にしてチーム `p-nasi` と `Homeapp` の AUD を指定する。残りは 404。今後は同じホストの別パスに個別サービスのルートを足せる。新アプリのオーナーを広げるときは全体のポリシーを広げずパス単位で Access とオリジン認証を設計する。別 VPN や公開 Ingress は作らない。

導入後は、未ログイン GET が Access に拒否またはログインへ転送され、許可ユーザーだけが `/vpn/` を表示できることをスマホまたはブラウザーで確認する。本番は JWT のないローカルリクエストにも `403`。接続状態の確認までは、会社情報を入れない。

## スマホから設定

1. 既存 Tailscale をオンにし、Access で上記 URL にログインする。
2. スマホの Tailscale IPv4、会社 VPN の接続先（ドメインまたは IPv4）・必要なら IKE ピア ID、対象サイト（ドメインまたは IPv4）、会社のアカウント名・パスワード・共有シークレットを入れ、「保存して接続」。対象サイトがドメインなら PPP で通知された会社 DNS だけを使い、IPv4 が見つからなければ中継しない。対象サイトが IPv4 なら DNS は不要だが、HTTPS の証明書がその IP に有効であること。認証欄は入力済み表示だけになる。会社条件は [親 README](../README.md) を参照。対象は HTTPS/WSS、IKEv1 メインモード・ESP トランスポート・CHAP/MS-CHAPv2 を想定する。引用符・バックスラッシュ・制御文字や非 ASCII を含む資格情報は自動設定に対応しない。空欄で既存の認証値を維持できる。
3. 状態を更新し、「接続済み（会社向け経路あり）」を確認する。Firefox Android の FoxyProxy で画面に表示した VM の Tailscale IPv4 とポート 3128 をプロキシにし、表示された Include Regex を追加してパターンモードにする。会社サイトの HTTPS URL と別サイトの両方を確認する。ブラウザー以外は対象外。

設定画面は非 root。入力は VM の `/var/lib/homeapp-vpn/settings.json`（`0600`）に保存し、専用 systemd ジョブが形式を再検査して、既知の IPsec/PPP 設定パスへ `0600` で反映する。生のコマンド出力や入力値を画面・アプリログへ転送しない。設定ミスや VPN 切断時は会社サイトを WAN に迂回させない。接続状態は VM の PPP 経路と Squid を示し、実サイトの TLS やログイン状態はスマホから別途確認する。オフにするには、この VM のみで `sudo systemctl disable --now homeapp-tunnel homeapp-vpn company-vpn-apply.path company-vpn-apply.service` と `sudo systemctl stop squid xl2tpd strongswan-starter`。設定ファイルを含むこの VM のスナップショット・バックアップも機密扱いする。
