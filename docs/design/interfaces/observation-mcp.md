# ゲームI/O MCP API

`gigas.mcp.game_io.GameIoMcpServer`は、観測と入力の呼出し先をstateless Streamable HTTPで公開するPython APIです。[観測サービス](../data/recorded-observation.md)と[入力サービス](input-api.md)は組立側が所有します。

## 所有と利用順

既存のasyncioループ上で`GameIoMcpServer(observe, act, operations=…, macros=False)`を作り、`await server.start()`で起動します。

| 引数 | 呼出し先の契約 |
|---|---|
| `observe` | 引数なしの非同期関数。最新の`Observation`を返す |
| `act` | 検証済みの`tuple[InputStep, ...]`を受け取る非同期関数。`(OperationResult, Observation | ObservationError | None)`を返す |

`act`の呼出し先が会話の停止・切断を確認し、入力taskの開始・結果の回収と観測・記録を組み合わせます。接続中の機器で列全体を実行できるかは入力サービスが検査します。MCPサーバーは操作権・会話状態・機器接続を保持しません。通常停止ではサーバーを作り直さず、停止中の受付拒否と停止完了後の新規受付を呼出し先が決めます。

サーバーは`127.0.0.1`のOS割当ポートで待ち受け、インスタンスごとに異なるサーバ名とBearerを発行します。`server.server_name`は設定キー、`server.config`は`url`と`http_headers`を持ちます。設定への組立は呼出側が行い、認証値をプロンプト・原記録・通常ログへ含めません。起動前・終了開始後の`url`と`config`参照は`RuntimeError`です。

`await server.close()`は新規HTTP受付を閉じ、処理中の要求とSDKの終了を待ちます。待機を取り消してもサーバtaskは保持され、再度`close()`で終了を確認できます。閉じたインスタンスは再起動せず、再接続には新しいインスタンスを作ります。起動失敗をアプリ全体のプロセス終了へ変換しません。

終了時は入力の取消しを先に進め、MCP要求を回収してから観測の符号化・記録をdrainし、writerとイベントループを閉じます。サーバーのcloseだけで機器の押下解除や保存成功を確認したとは扱いません。映像取得サービスの寿命も独立しています。

## ツールと応答

| ツール | 契約 |
|---|---|
| `observe()` | 最新の画面キャッシュを観測する。 |
| `act_and_observe(sequence, capture_interval_ms=…)` | 省略時は最終画像1枚を返す。指定時は正の整数ミリ秒ごとに入力と並行して撮影し、途中記録と最終画像をまとめる。 |
| `dispatch(sequence)` | 実行を開始し、完了を待たずに `dispatch_id` を返す。列の形式・実行・排他は同期ツールと共通。 |
| `run_macro(path, …)` | 許可したプロジェクトのみ。[Pythonマクロ](macros.md)を非同期実行する。 |
| `poll(dispatch_id, wait_s=0)` | 最大30秒待つ。実行中は最新画面と進捗、終了後は確定結果を返す。固定列は完了数・全要素数・現在の操作番号（1始まり）、マクロは入力数・内部観測数・出力差分を含む。画像を取得できなくても進捗は返す。 |
| `poll()` | 開始応答が途切れたときの即時照会。実行中なら `kind`（`sequence` または `macro`）とID、マクロなら相対パスも返す。実行中の入力がなければ `idle`。画像も出力も消費しない。 |
| `cancel(dispatch_id)` | 指定した入力を止め、解除結果と最新キャッシュの画像を返す。自然終了と行き違った場合は確定結果を返す。 |

進捗は画像の取得を始める時点の値を返す。マクロの開始・照会用の画像を符号化中に次の照会が届いた場合は、進捗と `observation_error.code=BUSY` を返し、先行する画像は添付しない。

途中撮影は1周期後から予定終了時刻の手前まで行う。予定枚数は最終画像を含めて32枚まで。超過時の `INVALID_INTERVAL` 応答には最短間隔 `min_interval_ms` を含み、入力は送らない。途中記録 `samples` は予定順で、`offset_ms` は開始からの予定時点、`step` は撮影時の操作番号、`observation_id` は撮れなかった場合に null となる。画像ブロックは取得できた途中画像、最終画像の順。撮影の遅れや失敗で入力を遅らせず、列が中断・失敗した場合にも取得済みの画像を保持する。

非同期実行の寿命は開始ターンまで。自然終了・中止後は接続内で直近の非同期実行1件を保持する。次の実行が終了するまでは前回のIDを照会できる。参照対象外なら `UNKNOWN_DISPATCH` を返す。固定列の `dispatch_id` は記録の `operation_id` と共通。マクロの記録には `dispatch_id` を使う。

`observe`は引数なしで最新の有効なFrameの画像を返します。`act_and_observe(sequence)`は有限・非空の入力列全体を検査してから呼出し先へ渡します。入力・解除完了後に最新キャッシュの画像を取得しますが、次の操作開始前に画像が選ばれる保証はありません。入力形式は[入力API](input-api.md)を参照してください。どちらも新しいFrameを待たず、入力が画面へ反映された保証にはしません。

ツール説明には共通の入力形式と既知のボタン名、機器ごとに対応入力が異なることを含めます。MCPは特定機器の能力を保持せず、入力サービスが現在の接続で列全体の能力を検査します。未対応の要素が一つでもあれば送出前に全体を拒否します。機器の接続・切替でMCPを作り直す必要はありません。入力枠は列と解除の終了時に解放し、符号化中に次の列を受け付けられます。観測・符号化・保存の失敗だけで後続入力を止めません。

`tools/list`は、`observe`に`destructiveHint: false`・`openWorldHint: false`、`act_and_observe`に`readOnlyHint: false`・`destructiveHint: true`・`idempotentHint: false`・`openWorldHint: true`を公開します。これらの情報は承認や成功の保証ではありません。

成功時は完成PNGのimage contentと、`observation_id`、`captured_at`、`source_frame`、`image`のJSON text contentを返します。入力時は`operation_id`を添えます。MCPで画像を再符号化せず、保存も同じObservationを使います。画像ファイルが応答時点で保存済みであることは保証しません。

`observation_id`は、PNG符号化後のGIGAS実行PCのローカル時刻を表す`YYYYMMDDTHHMMSS-mmm`形式です。同じ観測サービスで直前のIDと重なると、時刻を取り直します。画像名と重複時の扱いは[記録付き観測API](../data/recorded-observation.md#画像と入力結果)を参照してください。

途中記録のない同期要求の失敗は画像なしの`isError: true`とし、`code`・`message`を返します。入力要求では判明した`phase`、`completed_steps`、`input_sent`、`neutral`、受理した操作の`operation_id`も返します。観測だけが失敗した場合はMCPのcodeとphaseに観測エラーを示し、入力の完了要素数・送出・解除結果を保持します。保存失敗は既に返した応答を変更せず、記録側の診断通知で扱います。

## 待機期限と停止

`act_and_observe`の待機期限は300秒です。期限に達すると、その要求の取消しを開始します。入力中なら当該操作を一度だけ取り消し、開始済みwriteと必要なneutral送出を回収してから期限エラーを返します。**300秒以内の応答や解除を保証する期限ではありません。** ドライバーが戻らない場合、回収待ちが続きます。

観測中の期限切れはその観測応答だけを取り消し、開始済み符号化・保存と別の入力操作を維持します。通常停止も画像完成・保存を待つ理由にはしません。入力列の自動再送は行いません。

期限エラーを配送できる場合は`TOOL_TIMEOUT`と保守的な`phase: unknown`、`input_sent: unknown`、`neutral: unconfirmed`を返します。取消し後にGigas内部で回収した結果と、クライアントが受信できた結果は別です。Codex側のMCP待機も別に計時するため、期限エラー自体が届かない場合があります。結果不明の列を自動再送せず、観測して状態を確認してください。

HTTP切断やMCP取消し通知が入力停止へ届くことは保証しません。ユーザーの共通停止はHTTP応答を待たず入力所有者へ届けます。MCPサーバーの終了だけを入力停止として扱いません。

## 接続上の制約

Bearer欠落・不一致は401です。終了開始後にHTTP受付処理へ到達した要求は503を返します。待受終了後は接続自体が成立せず、接続済みでもHTTP応答前に切断される場合があります。Hostと、存在する場合のOriginは当該loopbackアドレスに限定します。MCPセッションの履歴・再配送用ストアは保持しません。

実機を含む確認範囲は[実接続の記録](../../../spec/archive/verification/codex-2026-11-15.md)を参照してください。
