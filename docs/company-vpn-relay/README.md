# Android → 既存 Tailscale → 自宅 VM → 会社 L2TP/IPsec

[構成図（HTML、オフライン閲覧可）](architecture.html)。このディレクトリは手動導入用で、Argo CD や k3s からは適用しない。**既存の k3s ノードや Misskey ホストに下記を適用しない。**

Web UI を使う通常の導入は [Homeapp の専用 VM 導入手順](homeapp/README.md) から開始する。以下は設定画面を使わない場合の手動手順であり、Web UI と並行して同じ設定を編集しない。

スマホは既存 tailnet で専用 VM の Tailscale IP に接続するだけ。VM 自身が HTTPS の CONNECT を中継するため、**subnet route、exit node、IP フォワーディング、自宅ルーターのポート転送はいずれも不要**。VM は他ノードの subnet route も受け入れない。

Tailscale の IP ルートでは同じ IP を共有するホストを区別できないため、Firefox Android の FoxyProxy（パターンモード）と、スマホの Tailscale IPv4 から VM の Tailscale IPv4 宛てだけを許可する Squid を使う。対象の HTTPS と同じホストへの WSS は CONNECT で中継し、TLS はブラウザーとサイトの間で終端する。Chrome・ネイティブアプリ・拡張が無効なタブは従来の経路のまま。URL は `https://` で開く。他ドメインへのリダイレクトと別ホストのリソースも従来の経路になる。

## 事前に揃える値

- 会社がこの中継を許可していること、会社 VPN の接続先 IPv4、IKE ピア ID（接続先 IPv4 と同じこともある）、アカウント名、パスワード、共有シークレット。IKEv1 メインモード、ESP トランスポート、PPP の CHAP/MS-CHAPv2 を想定。IKE/ESP 提案が合わない場合は、会社推奨の設定を担当者に確認し、勝手に弱い提案やアグレッシブモードへ下げない。
- 対象 HTTPS のホスト名と、**会社 VPN 内から到達する IPv4**。公開 DNS の値と同じとは限らない。会社に確認するか、別の認可済み会社 VPN クライアントで確認する。IPv6 専用や、接続先 IPv4 が頻繁に変わるサイトにはこの静的設定のままでは対応しない。
- 自宅の専用 VM を既存 tailnet に参加させる権限、スマホと VM それぞれの Tailscale IPv4、スマホから VM の TCP 3128 に到達できる tailnet ポリシー。既存のポリシーで許可されていなければこの組み合わせだけを許可する。全端末向けの許可は追加しない。VM 上でも指定したスマホの IP だけに制限する。

## 専用 Ubuntu Server 24.04 VM を準備

Proxmox 等で LAN に出られる新規ゲストを作り、固定 LAN IP または DHCP 予約を設定する。以下はゲストのコンソールでのみ実行する。ファイアウォールはゲストへの新規 SSH を許可しない。ホストのネットワーク・ルート・ファイアウォールは変更しない。会社向け IPsec はルーターの通常の発信 NAT を通す。

このディレクトリに移動し、ゲストの管理者シェルで実行する。[公式の Ubuntu 24.04 用 apt 手順](https://tailscale.com/kb/1031/install-linux)で Tailscale を専用 VM に用意する。すでに専用 VM が同じ tailnet に参加済みで、他の用途に使っていなければその VM を使える。ホストや他のノードの Tailscale 設定は変更しない。

```sh
sudo -i
cd /path/to/docs/company-vpn-relay
apt update
apt install strongswan-starter xl2tpd ppp nftables squid
systemctl stop squid xl2tpd strongswan-starter
systemctl enable --now tailscaled
# 新規の専用 VM のみ。表示された認証 URL は手元で開き、共有しない。
tailscale up --accept-routes=false --accept-dns=false --netfilter-mode=off
tailscale ip -4
umask 077
install -m 0644 relay.nft.example /etc/nftables.conf
install -m 0644 squid.conf.example /etc/squid/squid.conf
install -m 0644 squid.hosts.example /etc/squid/company-relay.hosts
install -m 0755 ppp-ip-up /etc/ppp/ip-up.d/90-company-relay
install -Dm0644 squid-override.conf /etc/systemd/system/squid.service.d/company-relay.conf
install -Dm0644 xl2tpd-override.conf /etc/systemd/system/xl2tpd.service.d/company-relay.conf
```

専用 VM が参加済みなら、サブネット・exit node を提供していないことを確認し、`tailscale set --accept-routes=false --accept-dns=false --netfilter-mode=off` で同じ方針に揃える。`--netfilter-mode=off` はこの VM でのみ使い、Tailscale 自動ルールの代わりに下記の専用 nftables を使う。VM の設定で採用するアクセス制御はローカル nftables に加えて既存 tailnet ポリシーにも従う。

`/etc/nftables.conf` と `/etc/squid/squid.conf` の `RELAY_TAIL_V4` を VM の Tailscale IPv4 に、`PHONE_TAIL_V4` をスマホの Tailscale IPv4 に置き換える。再登録で IP が変わった場合もここを更新する。`/etc/nftables.conf` の `192.0.2.80` を対象サイトの会社側 IPv4 に、`/etc/squid/squid.conf` の `web.example.invalid` を対象ホスト名に置き換える。`/etc/squid/company-relay.hosts` は「同じ会社側 IPv4、空白、同じホスト名」の一行だけにする。PPP 接続時にこの IPv4 だけを `pppcorp` に向ける。VM のデフォルトルートは変更しない。切断時に会社トンネル外への Squid の発信は nftables が拒否する。カーネルの IP フォワーディングは既定の無効のままにする。

```sh
nft -c -f /etc/nftables.conf
squid -k parse
systemctl daemon-reload
systemctl enable --now nftables squid
```

ここまでなら会社の認証情報は不要。ポート転送や公開プロキシは作らない。Tailscale の直接接続用 UDP 41641 は VM 内のファイアウォールで許可するが、ルーターでの転送は不要。

## 会社 VPN を設定・接続

同じゲスト内、同じディレクトリから初回のみ次を実行。再実行すると設定を上書きするので、あとからの変更は直接編集する。

```sh
install -m 0600 ipsec.conf.example /etc/ipsec.conf
install -m 0600 ipsec.secrets.example /etc/ipsec.secrets
install -m 0600 xl2tpd.conf.example /etc/xl2tpd/xl2tpd.conf
install -m 0600 ppp.options.example /etc/ppp/peers/company-relay
install -m 0600 chap-secrets.example /etc/ppp/chap-secrets
```

ゲストのローカル端末で、root 専用エディター（バックアップ、スワップ、履歴、セッション記録を無効化）を使う。秘密をコマンド引数・シェル変数・チャット・Git・ログへ書かない。5 ファイルはすべて `root:root`、`0600` のままにする。

| ファイル | 入れる値 |
| --- | --- |
| `/etc/ipsec.conf` | `right=` に会社 VPN の IPv4。`rightid=` に会社指定の IKE ピア ID（IPv4、または FQDN ID なら `@` 付き） |
| `/etc/ipsec.secrets` | コメントの例に従い、共有シークレットを `: PSK "…"` の 1 行だけ追加。専用 VM に他の IPsec 接続は置かず、接続先とピア ID は `ipsec.conf` で固定 |
| `/etc/xl2tpd/xl2tpd.conf` | `lns =` に `right=` と同じ IPv4 |
| `/etc/ppp/peers/company-relay` | `name "アカウント名"` を追加 |
| `/etc/ppp/chap-secrets` | コメントの例に従い、同じアカウント名とパスワードを 1 行だけ追加。`company-relay` は固定 |

会社提供の値に引用符・バックスラッシュ等がある場合は、各デーモンの書式でエスケープし、実際の認証情報を共有しない。PPP/XFRM のデバッグやパケットダンプは初期検証に不要。

```sh
systemctl start strongswan-starter xl2tpd
ipsec up company-relay
# IPsec の確立が成功した場合にのみ実行
printf 'c company-relay\n' > /run/xl2tpd/l2tp-control
ip -4 addr show dev pppcorp
ip -4 route get COMPANY_SIDE_WEB_IPV4
```

最後の出力が `dev pppcorp` になれば経路が入っている。ゲスト再起動後はこの接続手順を再実行する。会社 VPN だけを切るには `printf 'd company-relay\n' > /run/xl2tpd/l2tp-control`、次に `ipsec down company-relay`。全体を取り消すには専用 VM を停止し、不要なら VM の端末登録だけを tailnet から削除する。

## Android

1. Android で既存の Tailscale を有効にする。この構成用の exit node は選ばない。新しい WireGuard プロファイルや QR は不要。
2. Firefox Android に [FoxyProxy Standard](https://addons.mozilla.org/en-US/firefox/addon/foxyproxy-standard/) を導入し、HTTP プロキシのホストに VM の Tailscale IPv4、ポートに `3128` を指定する。Include の Regex を `^(https|wss)://web[.]example[.]invalid(:443)?/` とし、例のホスト部分を対象ホスト名に置き換える（ドットは `[.]`）。`Use Enabled Proxies By Patterns and Priority` を有効にし、全 URL をプロキシするモードは選ばない。
3. 携帯回線で Firefox から対象 HTTPS URL を開く。会社 VPN がまだ無い場合でも、VM の `tailscale ping PHONE_TAIL_V4` や、画面を開いた際に `nft list chain inet company_relay input` の指定スマホ TCP 3128 カウンターが増えるかで、自宅区間を確認できる。会社 VPN をつないだ後は対象と別サイトを開き、会社 VPN を停止したときに別サイトだけが開けることを確認する。会社側証明書を Firefox が検証できない場合、例外で無視せず会社に正規の CA 設定を確認する。

## 認証情報なしでの検証

GitHub Actions の smoke test は既存 tailnet・会社認証情報・実サイトを使わない。隔離 Linux 名前空間内の一時 Headscale はテスト専用で、本番には不要。同じ名前空間構成に実際の `tailscaled` を 2 台立て、subnet route・exit node なしのノード間疎通を確認する。仮の会社側と WAN 側で同じ IP に HTTPS サーバーを立て、会社側だけを通ること、別ホスト・IP 直指定・LAN からのプロキシアクセスが拒否されること、会社向けルートを失っても WAN に出ないことを調べる。実会社 L2TP/IPsec・実サイト・既存 tailnet のポリシー・Android 実機は別途確認する。
