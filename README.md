# home-manifests

このリポジトリは自宅クラスタ向けの Kubernetes マニフェスト群です。
Argo CD を使った GitOps 管理のための最小スケルトンを `argocd-apps/` に含めています。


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
