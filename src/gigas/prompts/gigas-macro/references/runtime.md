# 実行環境とMCP

ゲームMCPから `run_macro` で起動し、マクロの中では [Python SDK](api.md) を同期的に呼び出す。通常のシェル実行では `game` は渡されない。

## ファイルと関数

プロジェクト内に `.py` ファイルを作る。作業ディレクトリはプロジェクトのルート。実行ファイルと同じディレクトリとプロジェクトのルートから自作モジュールをインポートできる。

例えば `macros/menu.py` に次の2関数を置ける。

```python
def run(game):
    game.press("B", duration_ms=80)


def select(game, *, count):
    for _ in range(count):
        game.press("DOWN", duration_ms=80)
        game.wait(120)
    return {"steps": count}
```

関数名を省略すると `run(game)` を呼ぶ。次のMCP呼び出しでは `select(game, count=2)` を1回呼ぶ。

```python
run_macro(path="macros/menu.py", entrypoint="select", args={"count": 2}, wait_s=2)
```

同梱の[テンプレート照合によるボタン入力](../examples/press_if_match.py)を `macros/` にコピーした場合の呼び出し例。マクロ解像度で左上が `(120, 80)` の領域を切り出し、プロジェクト内の `templates/prompt.png` に保存しておく。照合範囲の幅と高さはこの画像から決まる。

```python
run_macro(
    path="macros/press_if_match.py",
    args={"template": "templates/prompt.png", "x": 120, "y": 80, "button": "A"},
    wait_s=2,
)
```

## Python環境

GIGASと同じPythonを使う。実行要求を受けてからファイルを読み込むので、修正後は保存してもう一度呼び出す。実行ごとに子プロセスが交代する。グローバル変数は引き継がれない。

- NumPyとOpenCV（`cv2`）は起動時に読み込み済み。使用するモジュールはマクロ内でインポートする。
- `run_macro` のツール説明にOCRが導入済みとある場合は `from rapidocr import RapidOCR` を使える。`engine = RapidOCR()` で初期化し、同じ実行中は `engine(game.observe().bgr)` で再利用する。
- 次回に残すデータや画像はプロジェクト内に保存する。`records/` の原記録や、外部ファイルへのリンクには書き込まない。
- 依存パッケージの追加、外部通信、別プロセスの起動、機器の直接操作はできない。映像と入力には `game` を使う。

## 実行を開始する

```python
run_macro(path, entrypoint="run", args=None, timeout_s=300, wait_s=0, debug=False)
```

| 引数 | 指定方法 |
|---|---|
| `path` | 必須。プロジェクトからの相対パス。絶対パス、`..`、代替データストリームは使えない |
| `entrypoint` | ファイル内の関数名。既定は `run` |
| `args` | `game` に続けてキーワード引数として渡すJSONオブジェクト。省略時は追加引数なし |
| `timeout_s` | 受付からの実行期限。正の有限秒数。既定は300秒 |
| `wait_s` | 今回の応答を待つ秒数。0〜30秒。既定は0秒。実行期限は変わらない |
| `debug` | `True` のときだけ、個別の入力状態と送信結果を記録する |

戻り値はJSONで表現できる値にする。NumPyの数値は `int()` や `float()`、配列は `.tolist()` で変換できる。引数や戻り値を含む制御メッセージは符号化後1件につき1 MiBまで。

## 実行を確認・中止する

開始時に `dispatch_id` が発行される。待ち時間内に実行が終われば、開始応答で確定結果を受け取れる。実行中はマクロ、固定操作列、手動操作の間で入力を専有する。MCPの `observe` は引き続き使える。

| 呼び出し | 応答 |
|---|---|
| `poll(dispatch_id, wait_s=5)` | 最大5秒待ち、進捗または確定結果を返す。`wait_s` は開始時と同じく0〜30秒、既定0秒 |
| `poll()` | 実行中ならIDと操作の種類、実行中の操作がなければ `idle`。出力は消費しない |
| `cancel(dispatch_id)` | 指定した操作を中止して解除結果を返す。すでに終了していれば保持中の確定結果を返す |

実行中のIDのほか、同じ接続で最後に終了した非同期操作1件のIDを照会できる。固定操作列とマクロでこの枠を共有する。参照できないIDには `UNKNOWN_DISPATCH` が返る。

実行期限、GUIの中断、ターン終了、通信断、機器への送信失敗でもGIGASが実行を止め、必要な入力解除を試みる。映像が途切れた場合は `game.observe()` が例外を返し、マクロ側で処理できる。

## 結果を読む

| 項目 | 内容 |
|---|---|
| `status` | `running` は実行中。`completed`、`interrupted`、`failed` はそれぞれ完了、中止、失敗 |
| `reason`、`value` | 終了理由と関数の戻り値。上の `select` の例では正常終了時の `value` は `{"steps": 2}` |
| `inputs`、`observations` | 解除を含む入力送信の試行数と、マクロ内部の観測要求数 |
| `elapsed_ms`、`observation_failures` | 経過ミリ秒と内部観測の失敗数 |
| `neutral` | `not_needed` は解除不要、`sent` は解除を送信済み、`unconfirmed` は解除未確認 |

IDを指定した照会や開始・中止の応答には、取得できた最新画像が付く。ゲーム内の結果は画像で確認する。`game.observe()` は実行開始時のマクロ解像度、MCPの返却画像はMCP解像度を使う。

## 出力と記録

`print()` で進捗を出せる。開始、ID指定の照会、中止の応答では `stdout.text` と `stderr.text` に未返却分が入る。各ストリームは直近16 KiBまで保持し、先頭が省略されたときは `truncated` が `true` になる。未処理例外は `traceback` の末尾最大16,384文字を確認する。

`records/<thread-id>/events.jsonl` では、同じ `dispatch_id` の `macro.started` と `macro.finished` を照合する。デバッグ時の `macro.input` には押下と解除の両方が残る。`game.observe()` の画像は自動保存されない。
