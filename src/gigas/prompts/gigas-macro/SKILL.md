---
name: gigas-macro
description: GIGASで画面に応じた分岐、繰り返し、精密な入力が必要なときに、プロジェクト内のPythonマクロを作成・修正し、run_macroで実行する。
---

# GIGASのPythonマクロ

## 操作方法を選ぶ

ゲームMCPの `observe` で現在の画面を確認し、依頼の範囲で次の操作を決める。

- 入力の順番と時間が決まっている場合は `act_and_observe` を使う。途中画像も必要なら `capture_interval_ms` を指定する。
- 固定の操作列を実行しながら進捗を確認したい場合は `dispatch` を使う。
- 操作中の画面を見て入力を切り替える場合や、短い周期で判定を繰り返す場合は `run_macro` を使う。

## 作成・修正する

既存のマクロがあれば、関数と引数を確認して再利用する。新しく書く場合は、操作を続ける条件と、判断をエージェントに戻す条件を決める。未知の選択肢や依頼の範囲を超える操作の前で止め、理由を返す。

- [Python SDK](references/api.md) で `game` のメソッド、入力の組み合わせ、画像の形式を確認できる。
- [実行環境とMCP](references/runtime.md) でファイルの配置、使えるライブラリ、実行・中止・結果の読み方を確認できる。

サンプルを使う場合は、必要なファイルをプロジェクトにコピーして編集する。配置先とファイル名は任意。

- [画面の寸法と中央の色を調べる](examples/inspect_frame.py) は入力せずに観測だけを行う。
- [表示が一致したら一度だけ押す](examples/press_if_match.py) はテンプレート画像と照合する。座標と画像は対象のゲームとマクロ解像度に合わせて用意する。

## 実行する

プロジェクト内にファイルを保存し、ゲームMCPから呼び出す。例えば `examples/inspect_frame.py` を `macros/inspect_frame.py` にコピーした場合は次のように指定する。

```python
run_macro(path="macros/inspect_frame.py", wait_s=2)
```

`run_macro` は非同期で動く。実行中はゲーム入力を専有し、Goalの継続中も開始したターンの終了時に停止する。

- `running` なら、返されたIDを使って `poll(dispatch_id, wait_s=5)` で結果を待つ。中止する場合は `cancel(dispatch_id)` を使う。
- 開始応答を受け取れなかった場合は `poll()` で実行中のIDを調べる。`idle` でも前の実行の成否は分からない。操作を再送する前に画面を確認する。
- 終了したら `reason`、`value`、`neutral` と返却画像を確認する。入力解除が未確認のときや機器の異常時は再送しない。
