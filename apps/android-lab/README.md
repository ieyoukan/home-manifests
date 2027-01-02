# Android Lab

Docker-Android の Android 14 を常駐させる。チームは `https://android.youkan.uk` で端末を予約してブラウザから操作する。GitHub Actions で APK をビルドし、端末の初期化・インストール・起動はクラスタ側で実行する。

配置先は KVM を持つ `k3s-worker-1`。Android の仮想 CPU は 2 コア。描画とブラウザへの画面転送を含むコンテナには CPU 上限 4 コア・メモリ上限 8 GiB、ジョブと APK 用に PVC 20 GiB を割り当てる。AVD はコンテナ内に作るため、ノードのイメージ・AVD 用にもディスク空き容量が必要。

端末の画面は 540×1140、240 dpi（360×760 dp）。元の Galaxy S10 と同じ論理サイズでアプリを表示し、描画する画素数を減らす。ブラウザへ転送する仮想デスクトップは 960×900。

## 初回の公開

1. `k3s-worker-1` のルートディスクは 128 GiB に拡張済み。`/dev/kvm` と CPU の `vmx` を使う。
2. このリポジトリの `Android Lab image` ワークフローでイメージをビルドし、GHCR の `home-manifests/android-lab` をクラスタが取得できるようにする。非公開パッケージには読み取り用の image pull secret を設定する。
3. Cloudflare Access の `android.youkan.uk` に専用の Allow ポリシーを設定する。Include は GitHub ログイン、Require は GitHub organization `camereon-dev` とし、Team は空欄にする。国による制限と設定の照合は [専用の Argo CD アプリ](../android-lab-access/README.md) で管理する。
4. アプリを作り直した場合は `apps/android-lab-public/kustomization.yaml` のチーム URL と AUD、`apps/android-lab-access/policy.json` のアプリ ID、AUD、ポリシー ID を確認して更新する。Android Lab は署名付き JWT からメールアドレスを取得し、チームと対象アプリを照合する。
5. `argocd-apps/android-lab.yaml` を同期する。既存の Sealed Secrets が `android-lab-secrets` を作る。アプリ更新は Argo CD Image Updater が `sha-<commit>` を追う。

`apps/android-lab` はクラスタ内の構成。公開用の `apps/android-lab-public` は Cloudflare Tunnel の Ingress を追加する。NetworkPolicy は Tunnel の namespace からポート 8080 への接続を許可する。ADB・VNC のポートは Service に含めない。

公開構成では WebRTC の暗号化された映像と操作に UDP 30960 を使う。ルーターは `30960/UDP` を `k3s-worker-1` の `192.168.0.23:30960` に転送する。`WEBRTC_PUBLIC_HOST=auto` は起動時に外向きの IPv4 アドレスを取得する。固定 IP または DNS only の DDNS ホスト名も指定できる。ブラウザの接続開始は Cloudflare Access と予約者の照合を経由し、予約終了と端末の初期化で接続を閉じる。

`android-lab.env` に CI 用の `DEPLOY_TOKEN` がある。このファイルは Git の無視対象。対応する SealedSecret は `android-lab-secrets.enc.yaml`。

## 公開環境の GPU 描画

`k3s-worker-1` の GTX 1060 を 3D Scanner、Muse local と共有する。`argocd-apps/nvidia-device-plugin.yaml` の timeSlicing で割り当てを 3 枠にする。VRAM の容量は 3 つの Pod で共用する（`apps/muse-local/README.md`）。Android Lab は 1 枠を使い、Xorg の仮想画面で Android の OpenGL ES を描画する。WebRTC の VP8 エンコードは CPU で行う。

- ワーカーには実行中の NVIDIA ドライバーと同じバージョンの `libnvidia-gl-580` と `xserver-xorg-video-nvidia-580` が必要。導入後は `sudo systemctl restart nvidia-cdi-refresh.service` で CDI 定義を再生成し、コンテナを作り直す。`nvidia_drv.so` と `libglxserver_nvidia.so` は NVIDIA ランタイムが渡す。
- `image/xorg.conf` はこのワーカーの PCI バス `0000:00:10.0` を十進数の `PCI:0:16:0` で指定する。GPU を移動した場合は `nvidia-smi --query-gpu=pci.bus_id --format=csv` で確認する。Xorg の TCP 待ち受けと物理入力デバイスの自動追加は無効。
- `kubectl -n android-lab exec deploy/android-lab -c android -- adb shell dumpsys SurfaceFlinger | grep GLES:` で GeForce が表示されるか確認する。動作確認には表示画面とタッチ操作も含める。
- GPU を外す場合は公開用 kustomization から `runtimeClassName`、GPU の limit、`LAB_NVIDIA_XORG`、`EMULATOR_GPU`、`NVIDIA_DRIVER_CAPABILITIES` の上書きをまとめて取り除く。ベースの Xvfb と SwiftShader に戻る。

## チームで使う

- [Android Lab](https://android.youkan.uk) を開き、`camereon-dev` に所属する GitHub アカウントでログインする。特定のチームへの参加や個別のキーは不要。
- 操作画面で「15分予約」を押すと WebRTC で端末が表示される。UDP が通らない回線では「VNC に切り替え」を使う。利用を続けるときは予約ボタンで延長する。
- Camereon の初回起動でカメラの許可が表示されたら、画面で許可すると合成画像のプレビューを試せる。
- 予約中の CI ジョブはキューで待つ。終了・期限切れでは既存 VNC 接続を閉じてから CI ジョブを処理する。CI ジョブが残っている間は新しい予約を待たせる。
- 「端末を初期化して再インストール」で端末を再起動し、Android のユーザーデータと SD カードを初期化して現在の APK を入れ直す。アプリデータ、共有ストレージ、権限設定も初期状態になる。バックエンドの DB はテスト用アカウント・環境を使う。
- 「画像を選ぶ」で PNG/JPEG を最大6枚選び、サムネイルを押すと、開いているアプリの背面カメラがその画像に切り替わる。画像は 8 MiB・16 メガピクセル以下。
- WebRTC 接続中に「Webカメラを使う」を押し、ブラウザでカメラを許可すると、端末の背面カメラに映像を送る。停止、ブラウザ切断、予約の終了で画像入力へ戻る。マイクは要求しない。映像フレームはサーバーの共有メモリに一時保持する。

初期カメラ画像は `image/camera.png`。QR コードの内容は `https://android.youkan.uk/camera-test`。公開構成では `k3s-worker-1` の V4L2 Loopback デバイス `/dev/video42` を Pod の `/dev/video0` にマウントし、Android Emulator の `webcam0` として使う。`linux-modules-extra` は稼働カーネルと同じバージョンを用意し、`/etc/modprobe.d/android-lab-camera.conf` に `options v4l2loopback devices=1 video_nr=42 card_label=Android-Lab exclusive_caps=1`、`/etc/modules-load.d/android-lab-camera.conf` に `v4l2loopback` を設定する。ベース構成では従来の Emulator `imagefile` を使い、切り替え時に再起動する。

デプロイ状況には実行結果とコミット SHA を表示する。完了ジョブは直近 10 件を保持する。処理中に Pod が再起動したジョブは失敗として記録し、待機中のジョブを保持する。最後に正常起動した APK は再起動時に再インストールする。

## アプリの GitHub Actions から使う

Camereon は PR に `android-lab` ラベルを付け、確認用 APK コメントの PR 専用リンクを開く。公開構成の `CAMEREON_PREVIEWS=1` で、Lab が約2分ごとに main 向けの直近100件の公開 PR を確認する。フォークを除外し、GitHub Actions が同じコミット向けに公開した `pr-番号` の APK と SHA-256 を照合して、合成画像とともに空き端末に配信する。ラベルが付いている間は新しいコミットも対象。ラベルを外すと次回以降の自動配信を止める。別の PR が起動中ならリンク先で「この PR を再配信」を押す。GitHub の API 制限などで同期に失敗した場合は5分後に再試行する。

Camereon の PR 配信には以下の Secrets は不要。他のアプリから直接 APK を送る場合は、CI 専用の Service Auth ポリシーが別途必要になる。現行の Access 同期処理はポリシーの追加を検知すると停止するため、先に照合条件を見直す。配信元の信頼できる環境に次の Secrets を設定する。

| Secret | 値 |
| --- | --- |
| `ANDROID_LAB_DEPLOY_TOKEN` | `android-lab.env` の `DEPLOY_TOKEN` |
| `CF_ACCESS_CLIENT_ID` | Access サービストークンの Client ID |
| `CF_ACCESS_CLIENT_SECRET` | Access サービストークンの Client Secret |

APK のビルドジョブで `actions/upload-artifact` に単体 APK を保存し、その後に再利用ワークフローを呼ぶ。

```yaml
jobs:
  build:
    # 既存のビルドジョブ。app-debug.apk を android-apk に保存する。
    # カメラ画像も渡す場合は同じ artifact に sample.png を含める。
    # ...
  android-lab:
    needs: build
    if: github.event_name == 'push' && github.ref == 'refs/heads/main'
    permissions:
      contents: read
      actions: read
    uses: ieyoukan/home-manifests/.github/workflows/android-lab-deploy.yaml@main
    with:
      artifact-name: android-apk
      apk-path: app-debug.apk
      # camera-path: sample.png
    secrets:
      ANDROID_LAB_DEPLOY_TOKEN: ${{ secrets.ANDROID_LAB_DEPLOY_TOKEN }}
      CF_ACCESS_CLIENT_ID: ${{ secrets.CF_ACCESS_CLIENT_ID }}
      CF_ACCESS_CLIENT_SECRET: ${{ secrets.CF_ACCESS_CLIENT_SECRET }}
```

ワークフローの実行サマリーにジョブ URL を出す。APK は 8 MiB ごとに転送し、受信側で SHA-256 を確認する。同じリクエストを再送してもジョブを重複登録しない。単体 APK は 512 MiB まで。ランチャー Activity がある APK を受け付ける。`camera-path` を省略した CI ジョブではカメラ画像を初期 QR に戻す。

手元からは同じクライアントを使える。

```sh
export ANDROID_LAB_DEPLOY_TOKEN=...
export CF_ACCESS_CLIENT_ID=...
export CF_ACCESS_CLIENT_SECRET=...
python3 apps/android-lab/ci/deploy.py path/to/app.apk \
  --commit "$(git rev-parse HEAD)" --repository owner/repo \
  --request-key manual-test-1 --camera path/to/sample.png
```

`--wait 600` を指定するとジョブ完了まで最大 600 秒待ち、失敗を終了コードに反映する。既定では登録後に終了する。

## 検証

```sh
python3 -m pip install Pillow==13.0.0 'PyJWT[crypto]==2.10.1'
python3 -m unittest discover -s apps/android-lab/tests -v
kubectl kustomize apps/android-lab
kubectl kustomize apps/android-lab-public
docker build --platform linux/amd64 -t android-lab:verify apps/android-lab/image
```

Docker-Android のバージョンとダイジェストは Dockerfile で固定する。描画には SwiftShader を使い、ゲスト Vulkan は無効にする。上流の端末起動処理にある `/etc/passwd` の先頭行削除を取り除き、端末の反復初期化でユーザー情報が欠けるのを防ぐ。`USER_BEHAVIOR_ANALYTICS=false` で利用状況の送信を無効にする。
