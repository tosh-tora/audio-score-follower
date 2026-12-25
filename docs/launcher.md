# 入力モードとランチャー

マイク / ファイル / ループバックの入力経路、起動ランチャー GUI、無音測定、NC 検出。
CLI フラグと config スキーマは README.md が正本。

## 入力モードとランチャー

CLI フラグと config スキーマの詳細は **README.md が正本**。ここには設計上の制約だけ置く。

- **`--loopback` と `--input-wav` は相互排他**（どちらも実 OLTW 入力源だから）。`--play-audio` は `--input-wav` が前提。どちらも `main.py` が起動時に検証してエラーにする
- ループバックは `sd.InputStream(..., extra_settings=sd.WasapiSettings(loopback=True))`。**Windows WASAPI 専用**
- **無音判定閾値 `silence_threshold_db` は config に保存しない**（マイク・会場依存のセッション値）。ランチャーで測った値を constructor 引数でメモリ渡しし、`save_launcher_settings` は旧キーを `pop` で除去する。CLI モードは `DEFAULT_SILENCE_THRESHOLD_DB` にフォールバックして実行時に ↑/↓ で調整。`ConfigLoader.get_silence_threshold_db()` は**廃止**（config から読む経路自体を消した）
- **CLI モード（config 引数あり）は `settings.launcher` を無視する**（後方互換のための意図的な仕様。README にも明記済み）
- `launch_options.py` は Tk / sounddevice を import しない純ロジック層。CLI とランチャーの検証を共有する（`tests/test_launch_options.py` でヘッドレステスト可能）
- config の保存は raw JSON の read→update→write（`ConfigLoader` 経由にしない — movements 検証で保存がブロックされるため）。`ensure_ascii=False` / `indent=2` / tempfile + `os.replace` でアトミック
- **楽章ごとのスライド URL・音源は config の `movements[]` が正本**（`slide_url` / `input_wav`）。ランチャーの楽章表は `read_movement_rows` で読み、「開始」で `save_launcher_settings(movement_rows=...)` が各楽章に書き戻す。アプリはランチャーから URL・音源を受け取らず config から読む（ランチャーは `LaunchOptions.slide_url` / `input_wav` を None で渡す。どちらも CLI 専用）。ファイル入力の検証は保存前なので、`validate(opts, movement_rows=...)` に編集中の表を渡す
- 旧形式の `settings.launcher.slide_url` / `input_wav` は読み込み時に表へ移し、保存時に消える。**音源は 1 楽章の config のときだけ移す**: 複数楽章の config に残った旧 `input_wav` はどれか 1 楽章の録音で、全楽章に入れると違う曲で追随してしまう
- スライド欄は Google スライドの URL か `.pptx` のパス（同じセル内の「参照…」で選ぶ）。`.pptx` の有無は「開始」時に検証し（`_missing_movement_decks`）、URL の形式はアプリ起動時に検証する
- 動画再生の楽章（`video`）の行は、スライド欄が動画パス（同じセル内に「参照…」。列を増やすと 1280x800 を超える）、音源欄が動画と一緒に流す任意の録音（`MovementRow.video` / `input_wav`）。動画の有無はどの入力モードでも検証する（`_missing_movement_videos`）
- 楽章表は 5 楽章まで 1280x800 に収める（`tests/test_gui_layout.py`）。行は小さいフォント・細いボタンで詰めてあり、6 楽章以上は高さ固定の Canvas でスクロールする。読めない config を選んだら表を空にする（前の config の楽章が別の config に保存されるのを防ぐ。エラー行と満杯の表が同時に出ないことが高さ予算の前提でもある）
- デバイスは index + 名前スナップショットの両方を保存し、次回起動時に名前一致で index を再マッチする（Windows はデバイス番号が変動するため）
- 「再検出」ボタンも同じ名前一致で選択を引き継ぐ。PortAudio は初期化時のデバイス一覧をキャッシュするので、再検出は `reinitialize_portaudio()`（terminate → initialize）してから列挙し直す。terminate は開いているストリームを無効にするため、無音測定中なら先に中断する

> **触ってはいけない**: **`LaunchOptions.input_wav` を直接 app に渡さない。** CLI では `--input-wav` を付けたまま入力ソースが変わり得るため、`input_source=mic` でも `input_wav` が非 None になり得る。必ず `opts.effective_input_wav`（wav モード以外は None）を使う。渡すと wav モードで起動し「マイクを選んだのに監視無効・ボタンなしで自動追随」になる（実際に発生したバグ）

### 無音測定ボタン

閾値式 `median + (median − p10) + margin_db`（既定 2dB）。**式は据え置き**、調整は `margin_db`（`settings.launcher.silence_margin_db`、範囲 −20〜+20）で行う。閾値そのものは永続化せず毎セッション測り直す前提。

式の設計根拠・スプレッド床を撤廃した理由は → [calibration.md](calibration.md#7-無音判定閾値の式)、代替案が不採用になった経緯は → [experiments.md](experiments.md#無音判定--silence-gate)

**入力ソースの選択にかかわらず常に押せる**（測定は常にマイクデバイスから）。ソース連動の disable は混乱を生んだ実績があるため**再導入しないこと**。

### マイクの NC（ノイズ抑制）フィルター検出

特徴量は**未加工のマイク信号**を前提とする。OS/ドライバの NC が掛かると chroma と attack envelope の両方が歪み、追随品質が黙って劣化する。

- **検出**: WinRT `AudioEffectsManager` を pywinrt 経由で呼び、適用効果を照会。MediaCategory は `Other` / `Media` / `Communications` の 3 つ全てを問い合わせ、いずれかで検出されれば警告（安全側）
- **無効化はプログラムからは実質不可**（4 経路調査済み・実装しない → [experiments.md](experiments.md#マイク-nc-の無効化)）。**検出して警告し `ms-settings:sound` を開くボタンで手動オフを促す**方針で確定
- **統合箇所**: ランチャーの「NCチェック」ボタンと `main._check_mic_effects()`（マイクモード起動時に一度だけ、`AppState.mic_effects_warning` → GUI 警告バナー）
- **検出の限界（解消不能）**: ①マイク/ヘッドセット**内蔵**のハードウェア DSP はどの Windows API からも見えない ②サードパーティ仮想マイク（NVIDIA Broadcast、Krisp 等）はデバイス名ヒューリスティックでしか警告できない。この 2 点は**警告のみ**にとどめ、ブロッキングエラーにしない（偽陽性で起動不能になり得るため、誤検知より見逃しの方が安全）
- pywinrt 未インストール・非 Windows・デバイス不一致では `probe_available=False` で**警告なしに degrade**する
- CLI 単体診断: `python -m audio_score_follower.core.mic_effects_probe [device]`
