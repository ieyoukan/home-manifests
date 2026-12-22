# Android Lab の Cloudflare Access

公開先は `android.youkan.uk`。GitHub でログインし、組織 `camereon-dev` に所属している全メンバーを対象とする。チームや国の制限は設けない。PR のラベルは APK の配信に使う。

## 同期の範囲

Argo CD の `android-lab-access` アプリを通常同期すると、専用の名前空間で PostSync Job が動く。同期は Git の変更時または手動の全体同期時。Cloudflare 側を常時監視する処理はない。

- `policy.json` の `country` が `null` なら国の制限を外す。日本限定に戻す場合は `"JP"` に変更する。
- アプリの ID、ドメイン、AUD、ポリシーの割り当てと使用数、GitHub のログイン方法と組織は照合用。初期作成や組織の変更は行わない。共有ポリシー、追加の認証条件、組織の不一致などを検出したら同期を止める。差分がある場合だけ更新し、アプリに適用されたルールを再取得する。
- 端末の Deployment には管理用のトークンを渡さない。Access の設定を同期しても端末は再起動しない。Job や Argo CD アプリを削除しても Cloudflare 側の認証は残る。
- GitHub の OAuth アプリ制限がある場合は組織管理者が利用を承認する。参加前にログインして拒否された場合は [Cloudflare の GitHub 連携手順](https://developers.cloudflare.com/cloudflare-one/integrations/identity-providers/github/) を参照。

## トークンの更新

対象アカウントの `Access: Apps and Policies Write` 権限を必要とする。トークンの値はローカルのファイルに保存し、ファイルの権限を 600 にする。平文の Secret をファイルに書き出さず、リポジトリのルートで次を実行する。

```sh
kubectl create secret generic cloudflare-access -n android-lab-access \
  --from-file=token="$HOME/.config/android-lab/cloudflare-token" \
  --from-literal=account="$CLOUDFLARE_ACCOUNT_ID" --dry-run=client -o json |
  kubeseal --controller-namespace kube-system --controller-name sealed-secrets \
    --scope strict -o yaml > apps/android-lab-access/cloudflare-access.enc.yaml
```

`CLOUDFLARE_ACCOUNT_ID` には対象のアカウント ID を設定する。暗号化後のファイルだけをコミットし、Argo CD の同期成功を確認してから旧トークンを失効させる。

テストは `python3 -m unittest discover -s apps/android-lab-access/tests` で実行する。Cloudflare への接続は不要。
