# home-manifests

このリポジトリは自宅クラスタ向けの Kubernetes マニフェスト群です。
Argo CD を使った GitOps 管理のための最小スケルトンを `argocd-apps/` に含めています。

## イメージ更新

- 自作イメージは `apps/argocd/image-updater.yaml` に明示的に登録し、Argo CD Image Updater で自動更新する。agent-orchestrator と devbox は main から公開された `sha-<commit>` だけを追う。
- 第三者イメージ（DB、サイドカー、Image Updater 自体を含む）は自動更新の対象外。マニフェストまたは Helm の値に具体的なタグを固定し、チャートの既定値で固定される場合はチャートの版を固定する。更新はコミット／PR で行う。
- write-back は `argocd`。公開 GHCR の読み取りと既存のクラスタ内権限で足り、Git への書き込み資格情報は追加しない。Git にあるタグは初期値で、稼働中のタグは Argo CD の Application で確認する。
- `bootstrap/apps.yaml` は親 Application 自身の定義なので、変更しても app-of-apps からは同期されない。導入時は管理者が既存の親 Application の設定を保ったまま、追加した `ignoreDifferences` の2項目を反映してから子アプリを同期する。

## 秘密を入れない

このリポジトリは公開している。push したものは、ブランチも含めてすぐに誰でも読める。

- 秘密は SealedSecret にする（`create-sealed-secret.sh`）。もとの `.env` は `.gitignore` で外しているが、リポジトリの外に置くほうが安全。
- clone したら一度だけ hook を有効にする（gitleaks が要る。Mac は `brew install gitleaks`、devbox はイメージに入っている）。

  ```sh
  git config core.hooksPath .githooks
  ```

  commit のたびに `scripts/check-secrets.py --staged` が次を確かめ、見つけたら commit を止める。
  - gitleaks（`.gitleaks.toml`）: トークン、秘密鍵、パスワードらしい値
  - ファイル名: `.env`、秘密鍵、kubeconfig、Terraform の state など（`git add -f` で足したものも止める）
  - 暗号化していない Kubernetes の Secret（`kind: Secret` の `data` か `stringData` に値がある）
- GitHub の secret scanning と push protection を有効にしている。よく知られた形式のトークンは、push の時点で GitHub が拒否する。
- CI（`.github/workflows/secrets.yaml`）が全履歴を同じ検査にかける。push した時点で公開されているので、ここで見つかったら秘密を作り直す（失効させる）。
- 秘密ではないのに見つかるものは、確かめてから `.gitleaks.toml` の allowlist に足す。`--no-verify` で hook を飛ばさない。
