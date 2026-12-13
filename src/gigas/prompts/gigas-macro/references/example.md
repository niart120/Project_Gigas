# 既知の表示を確認して押す

現在のマクロ解像度で、続行可能なことを示す特徴的な領域をテンプレートにする。下の例は同じ座標の切り出しで照合する。しきい値は手元の既知画面で確かめる。似た選択画面があるときは別の判定も加える。

```python
import cv2


def run(game, *, x, y, template, threshold=0.98):
    ref = cv2.imread(template)
    if ref is None or ref.std(axis=(0, 1)).max() < 1:
        return "invalid template"
    h, w = ref.shape[:2]
    image = game.observe().bgr
    region = image[y : y + h, x : x + w]
    if region.shape != ref.shape:
        return "check resolution"
    score = float(cv2.matchTemplate(region, ref, cv2.TM_CCOEFF_NORMED)[0, 0])
    if not score >= threshold:
        return "unexpected screen"
    game.press("A", 80)
    game.wait(150)
    return "pressed once"
```

繰り返す場合は、押した後に画面が切り替わったことを確認する。同じ映像が続いたときは再送せず、待ち時間に上限を設けて戻る。
