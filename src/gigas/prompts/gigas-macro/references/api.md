# Python SDK

マクロは同期関数として書く。GIGASが第1引数に `Game` オブジェクトを渡す。SDKのインポートやクラスの継承は不要。

```python
def run(game, *, button="A"):
    game.press(button, duration_ms=80)
    return {"pressed": button}
```

実行方法、引数と結果の受け渡し、ファイルの配置は[実行環境とMCP](runtime.md)を参照。

| API | 用途 |
|---|---|
| [Game.press](#gamepress) | 指定時間だけ入力する |
| [Game.wait](#gamewait) | 入力を変えずに待つ |
| [Game.hold](#gamehold) | `with` の範囲で入力を保持する |
| [Held.set](#heldset) | 保持している入力を置き換える |
| [Game.observe](#gameobserve) | 最新の映像を取得する |

## 入力引数と合成規則

`press`、`hold`、`set` はボタン名と十字キーの方向を位置引数に1つずつ受け取る。複数指定すると同時押しになる。スティックとタッチはキーワード引数で指定する。

`Button` は次の文字列を列挙した `Literal` 型。接続機器に対応する名前を使う。

| 対応機器 | ボタン名 |
|---|---|
| 全機器 | `A`、`B`、`X`、`Y`、`L`、`R`、`ZL`、`ZR`、`HOME` |
| 全機器の十字キー | `UP`、`RIGHT`、`DOWN`、`LEFT` |
| CH552、PokeCon | `PLUS`、`MINUS`、`LS`、`RS`、`CAPTURE` |
| 3DS S2/T3 | `START`、`SELECT` |

スティックとタッチの型 `Pair` は `tuple[int, int] | None`。`None` はその入力を指定しないことを表す。

| 引数 | 指定方法 |
|---|---|
| `*buttons` | 同じ呼び出しでの重複は不可。スティックやタッチだけを操作する場合は省略する |
| `left_stick`、`right_stick` | 整数の組 `(x, y)`。各軸は −100〜100。右と下が正で、中央は `(0, 0)` |
| `touch` | 3DSのタッチ座標 `(x, y)`。Xは0〜319、Yは0〜239の整数。観測画像の解像度にかかわらず機器の座標を使う |

ボタン名をリストにまとめた場合は、`*` で展開して渡す。

```python
buttons = ["B", "RIGHT"]
game.press(*buttons, duration_ms=200)
```

複数の保持範囲に指定したボタンは和集合になる。同じボタンを複数の範囲で保持すると、最後の保持を解除するまで押し続ける。上下や左右の反対方向の同時押し、同じスティックやタッチの複数範囲での同時指定はできない。

## Game.press

指定時間だけ入力を追加し、時間が経過したら外側の保持状態に戻す。解除後の待機はない。次の操作まで間隔を空けるには、続けて `game.wait()` を呼ぶ。

```python
game.press(
    *buttons: Button,
    duration_ms: int = 100,
    left_stick: Pair = None,
    right_stick: Pair = None,
    touch: Pair = None,
) -> None
```

**引数**

`duration_ms` はキーワード専用。正の整数で指定し、省略すると 100 ミリ秒になる。

**戻り値**

`None`

**例外**

`ValueError` — 時間が不正、押下対象がない、入力の形式・値が不正、保持状態と競合する、または機器が対応していない場合。

**使用例**

```python
game.press("A")
game.press("B", "RIGHT", duration_ms=200)
game.press("A", duration_ms=300, left_stick=(100, 0))
game.press(left_stick=(100, 0), duration_ms=500)
game.press(touch=(160, 120))
```

## Game.wait

現在の入力状態を維持して待つ。

```python
game.wait(duration_ms: int) -> None
```

**引数**

`duration_ms` は正の整数ミリ秒。

**戻り値**

`None`

**例外**

`ValueError` — 時間が正の整数でない場合。

**使用例**

```python
game.press("A", duration_ms=80)
game.wait(100)
game.press("A", duration_ms=80)
```

## Game.hold

`with` に入ると指定した入力を保持し、通常終了時も例外で抜けるときも、この範囲の入力を解除する。

```python
game.hold(
    *buttons: Button,
    left_stick: Pair = None,
    right_stick: Pair = None,
    touch: Pair = None,
) -> ContextManager[Held]
```

**引数**

[入力引数](#入力引数と合成規則)を指定する。すべて省略すると、空の保持範囲を作る。

**戻り値**

コンテキストマネージャー。`with ... as held` でこの範囲を操作する `Held` を受け取る。

**例外**

`ValueError` — 入力の形式・値が不正、他の保持範囲と競合する、または機器が対応していない場合。

**使用例**

```python
with game.hold("B"):
    game.press("RIGHT", duration_ms=200)  # B と RIGHT
    game.wait(100)  # B のみ
```

## Held.set

この保持範囲の入力をすべて置き換える。他の範囲は維持し、切り替えの途中に全解除を挟まない。

```python
held.set(
    *buttons: Button,
    left_stick: Pair = None,
    right_stick: Pair = None,
    touch: Pair = None,
) -> None
```

**引数**

[入力引数](#入力引数と合成規則)で置き換え後の状態を指定する。引数なしの `held.set()` はこの範囲の入力だけを解除する。

**戻り値**

`None`

**例外**

`ValueError` — 入力が不正、競合、または機器が未対応の場合。変更前の状態を保つ。

`RuntimeError` — `with` の範囲を抜けた後に呼んだ場合。

**使用例**

```python
with game.hold("B", "RIGHT") as held:
    game.wait(200)
    held.set("B", "UP")
    game.wait(300)
    held.set()
    game.wait(100)
```

## Game.observe

最新のフレームをコピーして取得する。新しいフレームの到着は待たないため、前回と同じ映像が返る場合がある。

```python
game.observe() -> Frame
```

**引数**

なし。

**戻り値**

`Frame`。`frame.bgr` は読み取り専用のNumPy配列で、型は `uint8`、形状は `(高さ, 幅, 3)`、チャンネル順は青・緑・赤。次の観測後も取得済みの配列やそのビューを使える。画像に描き込む場合は `frame.bgr.copy()` で複製する。

**例外**

`RuntimeError` — 有効な映像を取得できない場合。保持範囲内で例外を捕捉した場合は入力の保持が続く。

**使用例**

```python
image = game.observe().bgr
height, width = image.shape[:2]
center_bgr = image[height // 2, width // 2].tolist()
```
