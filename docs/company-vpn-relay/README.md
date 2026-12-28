# Android → 自宅 WireGuard → 会社 L2TP/IPsec

[構成図（HTML、オフライン閲覧可）](architecture.html)。このディレクトリは手動導入用で、Argo CD や k3s からは適用しない。**既存の k3s ノードや Misskey ホストに下記を適用しない。**

Android の WireGuard はドメイン名ではなく IP で振り分ける。対象が共有 IP・社内 DNS でも他サイトを巻き込まないよう、Firefox Android の FoxyProxy（パターンモード）と WG 内だけで待ち受ける Squid を使う。対象の HTTPS と同じホストへの WSS は CONNECT で中継し、TLS はブラウザーとサイトの間で終端する。アプリ全体への透過 VPN ではなく、Chrome・ネイティブアプリ・Firefox の拡張が無効なタブは従来の経路のまま。URL は `https://` で開く。他ドメインにリダイレクトされた場合や別ホストのリソースは従来の経路になる。

## 事前に揃える値

- 会社がこの中継を許可していること、会社 VPN の接続先 IPv4、IKE ピア ID（接続先 IPv4 と同じこともある）、アカウント名、パスワード、共有シークレット。IKEv1 メインモード、ESP トランスポート、PPP の CHAP/MS-CHAPv2 を想定。IKE/ESP 提案が合わない場合は、会社推奨の設定を担当者に確認し、勝手に弱い提案やアグレッシブモードへ下げない。
- 対象 HTTPS のホスト名と、**会社 VPN 内から到達する IPv4**。公開 DNS の値と同じとは限らない。会社に確認するか、別の認可済み会社 VPN クライアントで確認する。IPv6 専用や、接続先 IPv4 が頻繁に変わるサイトにはこの静的設定のままでは対応しない。
- 自宅のグローバル IPv4 または IPv4 のみを返す DDNS、およびルーターから新規 VM へ UDP 51820 を転送できること。CGNAT などで外から到達できない場合、この案だけでは使えない。`10.147.53.1/32`・`.2/32` が利用先と重複しないことも確認する。ルーターでその他のポート（500/4500/1701/3128）を転送しない。

## 専用 Ubuntu Server 24.04 VM を準備

Proxmox 等で LAN に出られる新規ゲストを作り、固定 LAN IP または DHCP 予約を設定する。以下はゲストのコンソールでのみ実行する。ファイアウォールはゲストへの新規 SSH を許可しない。ホストのネットワーク・ルート・ファイアウォールは変更しない。会社向け IPsec はルーターの通常の発信 NAT を通す。

このディレクトリに移動し、ゲストの管理者シェルで実行する。WAN のポート転送は設定・起動の確認後まで行わない。

```sh
sudo -i
cd /path/to/docs/company-vpn-relay
apt update
apt install wireguard-tools strongswan-starter xl2tpd ppp nftables squid qrencode
systemctl stop squid xl2tpd strongswan-starter
umask 077
./make-wireguard /root/company-wg HOME_IPV4_OR_DDNS
install -m 0600 /root/company-wg/wgcorp.conf /etc/wireguard/wgcorp.conf
install -m 0644 relay.nft.example /etc/nftables.conf
install -m 0644 squid.conf.example /etc/squid/squid.conf
install -m 0644 squid.hosts.example /etc/squid/company-relay.hosts
install -m 0755 ppp-ip-up /etc/ppp/ip-up.d/90-company-relay
install -Dm0644 squid-override.conf /etc/systemd/system/squid.service.d/company-relay.conf
install -Dm0644 xl2tpd-override.conf /etc/systemd/system/xl2tpd.service.d/company-relay.conf
```

`/etc/nftables.conf` の `192.0.2.80` を対象サイトの会社側 IPv4 に置き換える。`/etc/squid/squid.conf` の `web.example.invalid` を対象ホスト名に置き換える。`/etc/squid/company-relay.hosts` は「同じ IPv4、空白、同じホスト名」の一行だけにする。PPP 接続時にこの IPv4 だけを `pppcorp` に向ける。VM のデフォルトルートは変更しない。切断時に会社トンネル外への Squid の発信は nftables が拒否する。カーネルの IP フォワーディングは不要で、既定の無効のままにする。

```sh
nft -c -f /etc/nftables.conf
squid -k parse
systemctl daemon-reload
systemctl enable --now nftables wg-quick@wgcorp squid
```

ここまでなら会社の認証情報は不要。ゲストの起動状態を確認後、ルーターで UDP 51820 のみゲストへ転送する。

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

最後の出力が `dev pppcorp` になれば経路が入っている。ゲスト再起動後はこの接続手順を再実行する。会社 VPN だけを切るには `printf 'd company-relay\n' > /run/xl2tpd/l2tp-control`、次に `ipsec down company-relay`。全体を取り消すにはルーターの UDP 51820 転送を外し、専用 VM を停止する。

## Android

1. 画面収録されていないゲストのコンソールで `qrencode -t ansiutf8 < /root/company-wg/phone.conf`。QR は秘密鍵そのものなので、チャットに貼らず、保存・撮影・ログ転送もしない。Android の WireGuard で「QR コードから作成」を選び、読み取って接続する。読み取り後は表示を消去し、不要ならゲストの `phone.conf` を削除する（紛失時はゲスト側 peer を取り消し、新しい鍵を発行する）。
2. Firefox Android に [FoxyProxy Standard](https://addons.mozilla.org/en-US/firefox/addon/foxyproxy-standard/) を導入し、HTTP プロキシ `10.147.53.1`、ポート `3128` を追加。Include の Regex を `^(https|wss)://web[.]example[.]invalid(:443)?/` とし、例のホスト部分を対象ホスト名に置き換える（ドットは `[.]`）。`Use Enabled Proxies By Patterns and Priority` を有効にし、全 URL をプロキシするモードは選ばない。
3. 携帯回線で Firefox から対象 HTTPS URL を開き、別ドメインも通常通り開けることを確認する。WG だけの検証では対象を開いた後、ゲストの `wg show wgcorp latest-handshakes` でハンドシェイクを確認できる。会社トンネル停止時は対象が読み込めず、別ドメインは開けることを確認する。会社側証明書を Firefox が検証できない場合、例外で無視せず会社に正規の CA 設定を確認する。

## 認証情報なしでの検証

GitHub Actions の smoke test は認証情報も実サイト接続も使わず、隔離 Linux 名前空間で WireGuard と Squid を実行する。仮の会社側と WAN 側で同じ IP に HTTPS のテストサーバーを立てて会社側だけを通ること、別ホスト・IP 直指定が拒否されること、会社向けルートを失っても WAN に出ないことを調べる。専用 Ubuntu 24.04 検証 VM 上で `wireguard-tools nftables squid qrencode` を入れ、既定の Squid を止めて `sudo bash test.sh` でも再現できる。会社 L2TP/IPsec、実サイト、Android 実機、既存宅内ルーターはこのテストの範囲外。
