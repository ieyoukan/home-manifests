# Muse local

`@muse@mi.youkan.uk` へのメンションに、Muse を介さず自宅の GTX 1060 の LLM で返信する。1 つの Pod に推論サーバー（`llm`）と返信係（`bot`）が入っている。外に公開するものはない。

## 返信の流れ

`bot.py` が 3 秒おきにメンションを読み、次の順に判断する。

1. `@youkan` がフォローしていないアカウント、Bot、`@muse` 自身には返さない。フォロー一覧が取れないときは誰にも返さない。
2. 「アレクサ」で始まるもの、「つけて」「消して」などの家電の操作には返さない（Muse 本体の担当）。
3. 私的なこと・インフラの話は、LLM に聞かずに決まった文でことわる。LLM の返事に出てきたときも同じ文に差しかえる。
4. 「俳句」「一句」があれば俳句を詠む（「雪で一句よんで」）。ほかはようかんの口調で返す。
5. 返事が変でもそのまま投稿する。猫の絵文字だけは消す。

公開範囲は元のノートより広げない。フォロワー限定と宛先指定のノートには、相手だけに見える形で返す。止まっていた間のメンションは 10 分前までさかのぼって返す。

独り言を足すときは、`bot.py` の `chat()` を別の指示で呼んで `notes/create` に渡す。

## モデル

[Qwen3.5-4B](https://huggingface.co/unsloth/Qwen3.5-4B-GGUF) の Q4_K_M（2.7 GB）を llama.cpp で動かす。日本語をそのまま扱え、6 GB の GPU に全部載せても半分近く残る。Ollama の配布物は使わない画像用の部品（0.7 GB）も含むので、文章だけの GGUF を直接読む llama.cpp にした。考える過程（thinking）は切ってある。

## GPU の取り合い

Android Lab、3D Scanner、これの 3 つで 1 枚を共有する。`argocd-apps/nvidia-device-plugin.yaml` の timeSlicing を 3 枠にしてある（前の 2 つが常に 1 枠ずつ使うので、2 枠のままだと起動できない）。

- **VRAM は分割も制限もされない。** これが約 3〜3.5 GB（見積もり）を持ち続けるので、残りを 2 つで使う。3D Scanner の 3DGS の学習や COLMAP が VRAM 不足で失敗したら、これを止める: `kubectl -n muse-local scale deploy/muse-local --replicas=0`（戻すときは `1`）
- 頻繁にぶつかるなら、`llm` の引数に `--sleep-idle-seconds 300` を足す。使わない間は VRAM を空けるが、次の返信はモデルの読み込みを待つ。
- VRAM が足りない、または GPU が見えないときは、`llm` は起動に失敗して再試行する。CPU では動かさない。
- ノードの CPU・メモリの予約が足りないときは、優先度の低いこれが先に止まる。

devbox は同じ `k3s-worker-1` にいる。**devbox で CPU 推論を試さない**（ノードごと応答しなくなる）。推論の確認は CI がする。

## 動かし始める

1. `@muse` でログインし、権限が「アカウントの情報を見る」「ノートを作成・削除する」だけのアクセストークンを作る。
2. リポジトリの外に `MISSKEY_TOKEN=...` と書いたファイルを置いて、暗号化する。できたファイルを `kustomization.yaml` の `resources` に足す。

   ```bash
   ./create-sealed-secret.sh --name muse-local-secrets --namespace muse-local --output-dir apps/muse-local /path/to/muse.env
   ```

3. Muse 本体のメンション返信を止める（家電の操作は残す）。
4. Argo CD で `muse-local` を同期する。初回はモデルの取得を待つ。
5. `kubectl -n muse-local exec deploy/muse-local -c llm -- nvidia-smi` で VRAM の使用量を、`kubectl -n muse-local logs deploy/muse-local -c llm` の `eval time` で速さを確かめる。

やめるときは `replicas` を 0 にしてから、Muse 本体の返信を戻す。

## 試す

```bash
python3 -B -m unittest discover -s apps/muse-local
LLM_URL=http://<llama-server>:8080 python3 apps/muse-local/bot.py 今日ドリア食べた  # 投稿しない
```
