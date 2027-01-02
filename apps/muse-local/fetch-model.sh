#!/bin/sh
# モデルを一度だけ取得する。検証が済むまで本来の名前にしないので、途中で切れても壊れたファイルは使われない。
set -eu
model=/models/Qwen3.5-4B-Q4_K_M.gguf
[ -f "$model" ] && exit 0
curl -fsSL --retry 3 -o "$model.part" \
  https://huggingface.co/unsloth/Qwen3.5-4B-GGUF/resolve/e87f176479d0855a907a41277aca2f8ee7a09523/Qwen3.5-4B-Q4_K_M.gguf
echo "00fe7986ff5f6b463e62455821146049db6f9313603938a70800d1fb69ef11a4  $model.part" | sha256sum -c -
mv "$model.part" "$model"
