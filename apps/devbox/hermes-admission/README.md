# Hermes 非同期受付（運用メモ）

この入口は `hermes-api.youkan.uk/v1/async-jobs` のみを既存ホストに追加する。`/` の既存 Hermes API バックエンド、Cloudflare Access の有無、ゲートウェイの設定は変更しない。非同期入口は同じ `Authorization: Bearer` をすべての操作に要求する。デフォルトの bind は loopback。ここでは同一 Pod の ClusterIP 経由で Cloudflare コネクタからだけ届くようにし、workspace の `8643` に明示的に bind する。runner と workspace は Pod のネットワークを共有するが、runner には鍵の入ったホームをマウントしない。async と sync のキー保有者には既存の Hermes と同じ信頼水準が必要。

受付プロセスは supervisord 管理の `youkan` として `/etc/devbox/hermes-admission` の読み取り専用コードで稼働する。環境は `env -i`、既存 `~/.hermes/.env` の `API_SERVER_KEY` をプロセス内で読み取る（ファイルはサービスユーザー所有、他者の権限なし。シンボリックリンク不可）。子プロセスを起動せず、Bearer を固定の `127.0.0.1:8642` の Hermes 自身にだけ渡す。現在の supervisord 設定に専用プログラムを足すだけで、ゲートウェイの命令や Workspace の readiness/liveness は変えない。とはいえ Deployment テンプレート変更の適用は `Recreate` による devbox 全体の再作成を伴う。安全な作業時間を決めてからレビュー・反映すること。マージ・手動同期はこの PR の検証に含めない。

状態は PVC の `/home/youkan/.local/state/hermes-admission/jobs.sqlite3` に保存される。単一レプリカ、単一 worker、最大 32 件の未完了ジョブ。監視は約 5 秒ごと、worker 取得から最大 1 時間。期限は観測だけを止め、Hermes の実行を停止しない。受付前クラッシュは同じキーの再送で続行でき、受付後は同じ ID が返る。取得前の待機行は再開し、上流 `run_id` があれば GET のみ再開、無ければ `uncertain` にする。上流送信の成否が曖昧なら自動再投入しない。状態や結果の取得不能、外部副作用の有無は自動判定できない。Poll の heartbeat は worker の活動確認であり、処理完了の時刻予測ではない。

保存データ（キー・入力・結果）は削除や TTL なし。PVC をバックアップする場合は機微データとして扱い、SQLite の整合性のある手順を使う。DB 消失・巻き戻し・入れ替えは重複防止を破壊するため、同じキーの再送前に人が照合する。障害時もライブ DB や `owner.lock` を消さない。共有 Bearer のため、キー保有者間のジョブ分離はない。鍵のローテーションは既存ゲートウェイとこのプロセスの読み直しを計画し、稼働中ジョブの観測が影響を受ける前提で行う。受付はキャンセル、承認、複数台、真の exactly-once 実行を実装しない。

反映後の確認: 既存の認証付き `/v1/models` と同期呼び出しが従来どおりであること、新ルートは無認証 `401` であることを確認する。その後、認証付きで `POST /v1/async-jobs` → 状態 GET → 結果 GET を行い、同じキーの再送が同じ `id` を返すことを確認する。外部公開の E2E はレビュー後でなければ実施しない。
