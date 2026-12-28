# Agent Orchestrator

FastAPI で受け付け、LangGraph の `intake → dispatch → poll → verify → report` で devbox の Hermes runs API を実行します。Hermes が `failed` を返した場合は失敗要約を入力に添えて最大2回再試行します。キャンセル・中断・明示的な承認拒否、および Hermes への受付が確認できない場合は自動再送しません。`session` を指定すると Hermes 側のセッションを継続します。

## デプロイ前に必要な Secret

1. リポジトリの外に権限 `0600` の env ファイルを作り、`HERMES_API_KEY` に devbox Hermes の `API_SERVER_KEY` と同じ値、`ORCHESTRATOR_TOKEN` にオーケストレーター専用の長いランダム値を入れます。平文ファイルはコミットしません。
2. リポジトリのルートから暗号化します。

   ```sh
   ./create-sealed-secret.sh --name agent-orchestrator-secrets --namespace agent-orchestrator \
     --output-dir apps/agent-orchestrator /path/outside/repo/agent-orchestrator.env
   ```

3. 生成された `agent-orchestrator-secrets.enc.yaml` だけを `apps/agent-orchestrator/kustomization.yaml` の `resources` に追加してコミットします。生成物はこの変更に含まれていません。Pod は `agent-orchestrator` namespace の Secret `agent-orchestrator-secrets` と両キーが存在するまで起動しません（`CreateContainerConfigError`）。

初回は main のイメージ公開ジョブが成功してから Pod が起動します。GHCR パッケージが非公開なら、既存の運用に合わせて公開するか、読み取り権限のある `imagePullSecrets` を設定してください。`latest` を更新しても既存 Pod は自動更新されません。新イメージを取り込むには Pod を再作成してください。

## API

公開 URL は `https://orchestrator.youkan.uk/runs` です。Cloudflare Ingress で `/runs` とその配下のみを公開し、Cloudflare Access は使わず、アプリの Bearer トークン認証を必須にします。`/metrics` と `/healthz` は公開せず、クラスタ内でのみ使います。

`kubectl -n agent-orchestrator port-forward svc/agent-orchestrator 8080:8080` で手元から確認できます。`/runs` 以下はすべて `Authorization: Bearer …` が必要で、トークン未設定なら `503` です。

| メソッドとパス | 用途 |
| --- | --- |
| `POST /runs` | `202` で `run_id` / `status` を返す。`task` は必須、`purpose`、`session`、`model`、`provider`、`model_options` は任意。 |
| `POST /runs/events` | Muse などが実行状態や heartbeat を報告する。`200` で台帳エントリまたは `{"ok":true}` を返す。 |
| `GET /runs`, `GET /runs/{id}` | 目的、agent、現在ノード、開始・更新時刻（Unix 秒）、承認待ち、結果要約、Hermes のモデル選択を返す。 |
| `POST /runs/{id}/approval` | 承認待ちの `approval` を確認し、`{"choice":"once"}` などを送る。`once` / `session` / `always` / `deny` のうち Hermes が許した選択肢のみ。`approval.request_id` があれば、承認対象の取り違えを防ぐため同じ `request_id` を一緒に送る。 |
| `GET /metrics`, `GET /healthz` | 認証なし。クラスタ内の Prometheus と Kubernetes プローブ用。 |

承認待ちで通常のポーリングを中断し、承認 API の応答後に再開します。Hermes 側の期限切れや別経路の決着を拾うため、待機中は約1分ごとに状態を再確認します。台帳には目的・結果・承認文面が出るため、トークンの共有は必要な利用者に限ってください。

### Hermes のモデルを指定する

`POST /runs` の JSON に `model` と `provider` を指定します。タスク文にモデル名を書いても選択には使われません。

```json
{"task":"変更差分をレビューする","purpose":"PR レビュー","model":"gpt-6.2-sol","provider":"openai-codex"}
```

指定されたフィールドは再試行も含めて Hermes の `POST /v1/runs` に渡します。`model_options` は Hermes が解釈する任意の JSON オブジェクトです。省略または `null` のフィールドは送信しません。モデルを指定しない既存の呼び出しは従来どおりです。

1目的＝1セッション＝1モデル系統を守ります。新しい目的やモデル系統に切り替えるときは `session` を省略して新規セッションを開始し、同じセッション中で `/model` を切り替えません。Hermes の優先順位は、セッションの `/model` 上書き、`model_routes` のエイリアス、リクエストの `model` / `provider`、グローバル既定値の順です。

認証付きの `GET /runs` または `GET /runs/{id}` では、`model` / `provider` が指定値、`effective_model` / `effective_provider` が最終試行で Hermes が返した実行値です。実行値が返らない場合は `null` で、指定値を実行値とは見なしません。`model_options` は台帳に出しません。

モデル候補の確認は Hermes API server に対する認証付き `GET /api/model/options?refresh=1&include_unconfigured=false` を使い、同じ provider 行の `slug` とモデル ID を組にします。`GET /v1/models` は互換用の Hermes 名だけを返すため、候補一覧には使いません。

### 外部エージェントのイベント

既存の Bearer トークンで `POST /runs/events` に JSON を送ります。認証なしは `401`、必須項目の欠落や不正な値は `422` です。

```json
{"agent":"muse","external_id":"task-42","purpose":"タスク名","status":"running","node":"review","summary":"任意の要約"}
```

- `agent`（英小文字・数字・ハイフンのみ、1〜64文字。`hermes` は予約済み）と `status`（`running` / `completed` / `failed` / `approval_waiting` / `heartbeat`）は必須です。`agent` にはタスクごとに変わらない名前を使います。
- `external_id`（256文字まで）を付けると、同じ `agent` と `external_id` で同じ `run_id` を更新します。省略すると毎回新規登録します。`purpose`（500文字まで）、`node`（256文字まで）、`summary`（1000文字まで）は任意で、省略または `null` なら更新しません。`summary` は台帳の `result_summary` に表示されます。
- 台帳に残っている間は最初の `completed` / `failed` が確定結果になり、再送や遅れて届いたイベントで上書き・再集計されません。所要時間は最初の台帳イベントから測ります。
- `approval_waiting` は表示・集計のみで、承認 API の対象外です。任意の `node` は台帳のみに表示し、メトリクスでは実行中を `node="external"`、承認待ちを `node="approval_waiting"` として集計します。
- `{"agent":"muse","status":"heartbeat"}` は台帳を変更せず、該当エージェントの heartbeat メトリクスだけを更新します。

## 監視

ServiceMonitor が30秒間隔で取得します。既存 Grafana の `Agents` フォルダーに `Agent Orchestrator` を追加します。ダッシュボードのリンクから台帳の確認手順を参照できます。個々の run のモデルは認証付きの台帳で確認し、任意のモデル名を Prometheus のラベルにはしません。

| メトリクス | ラベル・内容 |
| --- | --- |
| `agent_runs_total` | `agent,status`。再試行ではなく最終結果を数える。 |
| `agent_active_runs` | `agent,node`。承認待ちは `approval_waiting` に移る。 |
| `agent_run_duration_seconds` | `agent`。再試行・承認待ち込みのヒストグラム。 |
| `agent_node_duration_seconds` | `node`。poll と承認待ちの時間は別集計。 |
| `agent_approval_waiting` | 承認待ち件数。 |
| `agent_approval_oldest_waiting_timestamp_seconds` | 最古の承認待ち開始時刻（待ちなしは0）。10分超のアラート用。 |
| `agent_last_heartbeat_timestamp_seconds` | `agent`。Hermes はポーリング開始時と状態取得成功時、外部エージェントは `heartbeat` イベントで更新。承認待ち以外に実行中 run があり30分以上更新がなければアラート。 |

失敗率アラートは直近15分で5件以上の最終結果があり、`failed` の比率が25%を超える状態が5分続くと発火します。heartbeat はエージェント単位の観測指標で、同時実行中の個別 run の停滞までは判定しません。

## ローカル検証と制約

```sh
cd apps/agent-orchestrator/image
python -m pip install -r requirements.txt
python -B -m unittest discover -s tests -v
python -B -m tests.test_app  # 実 HTTP で起動し、モック Hermes を使う
```

台帳の永続化・再起動からの復旧、Hermes の手動停止や承認以外の pending control の操作は対象外です。単一 Pod・単一ワーカーで最大1000件をメモリに保持し、上限で最も古い終了済み run を破棄します。Pod の再起動で台帳・承認待ちの追跡は失われますが、Hermes 側に送信済みの run は停止しません。
