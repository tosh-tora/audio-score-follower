# audio-score-follower

オーケストラ向けライブ演奏追随アプリ。
スコアから合成した WAV と実演奏録音（プロ録音 / リハ録音）を**オフラインで対応付け**、
本番ではマイク入力を**同じリファレンス録音に Online DTW で追随**させる。
指定の小節に到達すると Google Slides のページを操作して解説等を表示する。

姉妹プロジェクト [live-score-sync](../live-score-sync) の note-based matcher（pymatchmaker）が
オーケストラの密音響で破綻した反省から、本プロジェクトは audio-to-audio で全てを行う。

この README は**運用者向け**（セットアップ・CLI・config・本番手順）。内部設計と開発上の制約は
`docs/` にある:

| | |
|---|---|
| [docs/architecture.md](docs/architecture.md) | 全体像・コード地図 |
| [docs/oltw.md](docs/oltw.md) | 追随ロジック（lock-in / 慣性 / mismatch 検知） |
| [docs/features.md](docs/features.md) | 特徴量 CENS + onset |
| [docs/offline-build.md](docs/offline-build.md) | ビルドと warp path |
| [docs/launcher.md](docs/launcher.md) | 入力モードとランチャー |
| [docs/calibration.md](docs/calibration.md) | 閾値の校正根拠・実測値 |
| [docs/experiments.md](docs/experiments.md) | 試して捨てた案 |

## 特徴

1. **Audio-to-Audio（CENS + onset 融合マッチング）** — 密音響から単音ピッチを抽出せず、
   演奏音を丸ごと **CENS**（クロマのエネルギー分布）として捉えるため、楽器の休み・音量差・
   残響に頑健。さらに **spectral-flux onset** を融合した 2 特徴量距離
   （`chroma_weight × cosine距離 + onset_weight × |onset差|`、既定 0.7/0.3）で、
   chroma が共通になる繰り返しテーマ・平行調の曖昧さを attack パターンの違いで解消する。
   係数は `settings.feature_fusion` で調整可。`reference_onset.npy` のない旧ビルドでは
   自動で CENS 単独にフォールバックする。
2. **二段階マッピング** — オフラインで楽譜 ↔ リファレンス録音を MrMsDTW（synctoolbox）で
   高精度に対応付けて `warping_path.npz` に保存し、本番はマイク ↔ リファレンス録音の
   Online DTW に専念する。リファレンスが「実演奏の音響」なので特徴空間の SN 比が高く、
   本番 PC の計算負荷もレイテンシも小さい。warp 逆引きで reference_time → score_time →
   小節に変換する。
3. **エッジケースへの構造的対策** — 合成テンポの自動推定・先頭雑音／末尾無音の自動トリム・
   ビルド時 warp path 検証（→「4. オフラインビルド」）、lock-in 二段構えと DP 失敗モードへの
   個別対処（→「OLTW 設計メモ」）、ずれの自動検知（→「ライブ操作」）、ホール本番の運用フロー
   （→「本番ホール運用ガイド」）。

## アーキテクチャ

```
オフライン (asf-build):
  MusicXML ─(synth)─▶ score_synth.wav
                            │
                            │ MrMsDTW (synctoolbox)
                            ▼
  reference.wav ◀───────────┘
                            │
                            ▼
                   data/built/<name>/
                     ├─ warping_path.npz    (score_time ↔ reference_time)
                     ├─ reference_cens.npy  (本番 OLTW 用 CENS)
                     └─ reference_onset.npy (本番 OLTW 用オンセット強度)

オンライン (asf-follow):
  マイク or WAV ─▶ CENS + onset ─▶ Online DTW (fused distance) ─▶ reference_time
                                                                        │
                                                                        ▼ warp 逆引き
                                                                  score_time → 小節 → Slides
```

## セットアップ

オフラインビルド・本番追随の両方が **Windows ネイティブ**で動く（WSL2 不要）。

### 1. 前提

- Python 3.10+
- **FluidSynth**（スコア合成 WAV のレンダリングに使用）
  - [GitHub releases](https://github.com/FluidSynth/fluidsynth/releases) から
    `fluidsynth-vX.Y.Z-win10-x64-glib.zip` を取得し、プロジェクトの `vendor/FluidSynth/` に
    展開する（推奨。`vendor/` は gitignore 済み。LocalAppData 配置は Windows Defender に
    削除される実例があるため非推奨）
  - 別の場所に置く場合は環境変数 `FLUIDSYNTH_EXE` か `--fluidsynth-exe` で指定
- **SoundFont**: MuseScore 4 をインストールすると付属する `MS Basic.sf3` が自動検出される。
  別の SF2/SF3 を使う場合は環境変数 `SF_FILE` で指定

### 2. Python 環境

```powershell
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
playwright install chromium
```

**注意**: `pip install -e ".[dev]"` で Playwright 本体は入るが、Chromium 実体は別途
`playwright install chromium` が必須（上記コマンドに含まれている）。この手順を
飛ばすと `--slide-url` 起動時にブラウザが開かず、GUI にオレンジの警告バナーが表示される。

**synctoolbox の注意**: 上記 `pip install` で synctoolbox は古い numpy / pandas / music21 を
要求して解決に失敗することがある。失敗した場合は synctoolbox / libfmp だけを `--no-deps` で
入れ直し、その依存先（ipython・pandas）は普通にインストールする（`--no-deps` に含めると
`libfmp` が実際に import 時点で必要とする `pandas` や `ipython` の依存（`traitlets` 等）まで
省かれてしまい、クリーンな環境で `ModuleNotFoundError` になる）:

```powershell
pip install --no-deps synctoolbox libfmp
pip install ipython pandas
```

実行時の numpy 2.x 互換問題は `reference_builder.py` 側でモンキーパッチ済み。

### 3. ディレクトリ配置

```
data/
├── scores/<piece>.xml          # MusicXML
├── reference_audio/<piece>.mp3 # リファレンス録音 (WAV / MP3)
└── built/<piece>/              # asf-build の出力 (gitignore 対象)
```

**リファレンス録音の選び方（重要）**

本番のホール演奏が DTW で照合される相手はこのリファレンス録音であり、両者の音響的・解釈的な差が小さいほど追従精度が上がる。優先度は以下の通り：

1. **当日ゲネプロ録音（最推奨）** — 同じホール・同じ指揮者・同じテンポ感・同じマイク経路。ゲネプロ終了 → 数十分で `asf-build` → 本番に投入、というフローが理想。
2. **直近リハーサル録音** — 指揮者とテンポは同じだが、ホール残響が違う。
3. **プロ録音 / 過去公演** — 最後の手段。テンポ解釈と残響の両方が違うため `oltw_kwargs` のチューニング (特に `search_width` を広めに) が必要になりやすい。

ジャケット表記の演奏時間ではなく、**実際に追従させる演奏に最も近いテイク**を選ぶこと。

**スコアと録音の繰り返し構造は一致していること（必須）**: 参照録音が繰り返しを省略している
場合は、スコアから繰り返し記号を削除した MXL を別ファイルとして用意し、それをビルドと
`config.json` の `xml_file` の両方に使う。不一致はビルド時検証が検出する。

### 4. オフラインビルド

```powershell
# ファイル名のみ指定（推奨）
# data/scores/<score>、data/reference_audio/<ref>、data/built/<output> に自動解決される
asf-build `
    --score beethoven5.xml `
    --reference karajan_1977.mp3 `
    --output beethoven5_karajan

# フルパスも引き続き使用可（後方互換）
asf-build `
    --score data/scores/beethoven5.xml `
    --reference data/reference_audio/karajan_1977.mp3 `
    --output data/built/beethoven5_karajan
```

**ファイル名ショートハンド**: `--score`・`--reference`・`--output` にディレクトリを含まない
名前を渡すと、以下のデフォルトパスへ自動解決される（ディレクトリを含むパスや絶対パスはそのまま）：

| 引数 | ファイル名のみの場合の解決先 |
|---|---|
| `--score` | `data/scores/<filename>` |
| `--reference` | `data/reference_audio/<filename>` |
| `--output` | `data/built/<name>` |

**全オプション一覧**：

| オプション | 必須 | 既定 | 説明 |
|---|---|---|---|
| `--score` | ○ | — | 楽譜ファイル（MusicXML / MXL）。参照録音と繰り返し構造が一致していること。 |
| `--reference` | ○ | — | リファレンス録音（WAV / FLAC / OGG / MP3 / M4A）。本番でライブ入力が照合される相手。 |
| `--output` | ○ | — | ビルド成果物の出力ディレクトリ。 |
| `--score-wav` | | なし（自動合成） | 事前合成済みのスコア WAV。省略時は `tasks/generate_score_wav.py` が自動で合成する。指定する場合は合成テンポを録音から逆算できないため **`--score-bpm` の明示指定が必須**。 |
| `--score-bpm` | | 自動推定 | 指定すると楽譜のテンポ指示を捨て、この四分音符 BPM の定テンポで合成する（通常は省略。下記「合成テンポの自動推定」）。 |
| `--start-offset` | | 自動検出 | 参照録音の先頭からトリムする秒数。`0` で無効（下記「先頭雑音の自動トリム」）。 |
| `--end-trim` | | 自動検出 | 参照録音の末尾からトリムする秒数。`0` で無効（下記「末尾無音の自動トリム」）。 |
| `--sample-rate` | | `22050` | 特徴抽出のサンプリングレート（Hz）。chroma には十分な帯域の MIR 標準値。ビルド成果物に永続化されランタイムに自動伝播。通常変更不要。 |
| `--hop-length` | | `2048` | 特徴抽出のフレーム間隔（サンプル数、≈93ms/フレーム）。同上の自動伝播。通常変更不要（下記）。 |
| `--cens-win` | | `41` | CENS 平滑窓（フレーム数、≈3.8 秒）。同上の自動伝播。通常変更不要（下記）。 |
| `--plot` | | off | アラインメント結果 `warp_path.png` を出力ディレクトリに保存（matplotlib が必要）。 |
| `-v` / `--verbose` | | off | DEBUG レベルのログを出力。 |

**合成テンポの自動推定**: `--score-bpm` 省略時は、楽譜のテンポ指示（Largo → Allegro 等の
変化）を保ったまま全体を一律の倍率で伸縮し、合成の総尺を参照録音に合わせる。テンポ指示を捨てた
定テンポ合成では、テンポ差の大きい楽章（幻想1 の Largo → Allegro）で冒頭の小節が実際より数倍速く
進んでしまう。倍率なし（楽譜の指示テンポのまま）だと、実演奏との 20〜30% の全体テンポ差で warp
path にスキップが大量発生し、ビルド時検証（slope 上限 4.0×）で失敗する。平均テンポは
`build_meta.json` の `score_bpm`、合成方式は `synth_tempo_mode`（`score_scaled` / `constant`）
に記録される。**この方式より前にビルドした built dir（`synth_tempo_mode` が無いもの）は、
テンポ変化のある楽章で小節換算がずれるため `asf-build` で再ビルドすること。**

**末尾無音の自動トリム**: 参照録音末尾の無音・拍手（ピーク −45dB 以下が 1.5 秒超）を自動検出
してビルド前にカットする。トリムしないと合成テンポ推定の分母が水増しされ、かつスコアの最終小節群が
無音尾部にマップされて**どの入力でも最後の数小節に到達できなくなる**。
「追随は正常なのに最終小節の数小節手前で頭打ちになる」症状はまずこれを疑う。
`--end-trim <秒>` で手動指定、`0` で無効。トリム量は `build_meta.json` の
`reference_end_trim_sec` に記録される。

**先頭雑音の自動トリム**: 指揮者のブレス・チューニングA音など「鳴っているが楽譜にない」先頭
雑音はエネルギーでは検出できないため、**スコア合成の冒頭と録音の冒頭を比較**して曲の開始位置を
検出しトリムする（前提: 再生開始から数秒以内に演奏が始まること）。比較の落差が弱い場合は
トリムしない安全側の設計（冒頭小節を切り込むより雑音を残す方を選ぶ）。検出結果に違和感が
あれば `--start-offset <秒>` で明示上書き（`0` で無効）。トリム量は `build_meta.json` の
`reference_start_offset_sec` に記録される。

**`--cens-win`**: 窓を縮める A/B（41→21→11）では判別能が改善しなかったため**既定の 41 を推奨**。
実験用フラグとして残している（A/B の実測は [docs/experiments.md](docs/experiments.md)）。

**`--hop-length`**: フレームレート = `sample_rate / hop_length`（既定 ≈10.77 Hz）。ランタイムの
マッチング特徴のみに影響し、オフラインの warp path アラインメント（synctoolbox の 50 Hz 固定
パイプライン）には影響しない（Issue #32）。ライブ側と参照側は自動伝播により常に一致する。

**ビルド成果物**: `data/built/<output>/` に以下が生成される：

| ファイル | 内容 |
|---|---|
| `warping_path.npz` | score_time ↔ reference_time の対応表と、合成のテンポマップ（beat ↔ score_time） |
| `reference_cens.npy` | 本番 OLTW 用 CENS 特徴量行列 `(12, N)` |
| `reference_onset.npy` | 本番 OLTW 用オンセット強度列 `(N,)`（CENS+onset 融合に使用） |
| `build_meta.json` | ビルド設定メタデータ（`score_bpm`・`synth_tempo_mode`・`has_onset`・トリム量・特徴量パラメータ・入力の楽譜 `score_path` と参照録音 `reference_path` 等） |

> **注意**: 2026-07 の Issue #32 修正以前にビルドした built dir は warp path がテンポ揺れを
> 捉えない退化したアラインメントで生成されている。小節カウントが数小節ずれるため
> **`asf-build` で再ビルドすること**（フォーマット互換、コマンドは従来どおり）。

### 5. ライブ追随

```powershell
# 通常 (マイク + Google Slides)
python -m audio_score_follower.main config/beethoven5.json `
    --slide-url "https://docs.google.com/presentation/d/<ID>/present" `
    --verbose

# ドライラン (マイクあり、Slides なし。動作確認用)
python -m audio_score_follower.main config/beethoven5.json --verbose

# 診断モード (ファイル入力。ファイル名のみは data/reference_audio/ に自動解決)
python -m audio_score_follower.main config/beethoven5.json `
    --input-wav karajan_1977.mp3 `
    --verbose
```

`--input-wav` モードでは silence gate が自動で無効化され、ファイルを実時間で
CENS+onset → OLTW に流す。アルゴリズムの検証、リファレンス音源との自己整合確認、
別演奏 (alt recording) でのカバレッジ測定に使う。`--play-audio` を足すと同じ音声を
スピーカーからも再生し、耳でもズレを確認できる。

#### リアルタイム可視化ウィンドウ (`--viz`)

`--viz` を付けると追随本体とは別ウィンドウが開き、確信度の成り立ちをフレーム単位で
リアルタイム表示する。全入力モードで使用可。追随ロジックには一切影響しない診断・デモ用
（`--viz` 省略時はこの経路に入らず本番挙動・性能は不変）。

表示は「上＝良い・緑＝良い・高さが揃えば一致」の文法で統一した 4 段構成：

| パネル | 内容 |
|---|---|
| ヘッダ | 現在小節（大）+ 一致度ゲージ（表示確信度 0-100%。本体 GUI と同じ色分け） |
| いまの音 と 楽譜の音 | ライブ入力（シアン）と参照演奏（アンバー）のドレミ 12 成分を並置。高さが揃えば一致。右上にこの瞬間の一致% |
| 一致度の推移 | 一致度の時間履歴の面グラフ。背景に「好調/様子見/迷子ぎみ」の色ゾーン |
| 演奏位置さがし | 近くの小節を聴きくらべた類似度の「山」。頂上＝現在位置の判断。鋭い単峰＝自信あり、平ら・二山＝曖昧 |

#### ヘッドレス計測 (tasks/eval_tracking.py)

GUI を起動せず最速で追従品質を数値化するツール。パラメータ A/B 比較はこれで行う：

```powershell
python tasks/eval_tracking.py `
    --built-dir data/built/幻想交響曲4 `
    --score data/scores/幻想4_リピート削除.mxl `
    --input-wav "data/reference_audio/<録音>.mp3" `
    [--csv out.csv] `
    [--follower oltw|posterior] `
    [--oltw-kwargs '{\"display_slew_factor\": 0}']
```

出力: カバレッジ%、小節ジャンプ >1 / >3 の回数、最長・累計 stall、per-frame 前進量の
stddev、トリガー可能フレーム率（`conf >= 0.30`）。`--csv` で per-frame の詳細
（`live_time, ref_frame, dp_ref_frame, measure, confidence, raw_local_cost`）をダンプできる。
`--oltw-kwargs` は config を編集せずデフォルトに JSON を上書きマージする。
`--follower posterior` は実験用の全域観測ベイズフィルタで駆動する（**本番は oltw 固定**。
既定化を見送った経緯は [docs/experiments.md](docs/experiments.md)）。

### 6. ランチャー GUI（引数なし起動）

config 引数を省略すると、CLI オプション相当の項目を GUI で選んで起動できる：

```powershell
python -m audio_score_follower.main
# または
asf-follow
```

Windows ではリポジトリ直下の `launch_gui.bat` をダブルクリックしても起動できる（異常終了時はウィンドウを閉じずにエラーを表示する）。

| 項目 | 対応する CLI |
|---|---|
| 設定ファイル | 第1引数の config.json（`config/*.json` を列挙、前回使用したものをプリセレクト） |
| 入力ソース: マイク / ループバック / 音源ファイル | （デフォルト）/ `--loopback` / `--input-wav`（音源ファイルのパスは下の楽章表で楽章ごとに指定） |
| マイク・ループバックのデバイス選択 | `settings.mic_device` / `--loopback-device` |
| 再検出ボタン（マイク欄の右） | なし。ランチャー起動後に抜き差ししたマイク・USB I/F を一覧（マイク・ループバック両方）に反映する。選択中のデバイスは名前で引き継ぎ、消えていたら既定デバイスに戻して赤字で知らせる。無音測定中に押すと測定は中断される |
| 同時に再生する | `--play-audio` |
| 楽章表（楽章ごとのスライド URL・音源ファイル） | config の `movements[].slide_url` / `movements[].input_wav`（→ [楽章ごとのデッキ](#楽章ごとのデッキ)）。CLI の `--slide-url` / `--input-wav` は全楽章共通。スライド URL が空欄の楽章はドライラン。音源の列はファイル入力のときだけ使える。6 楽章以上は表がスクロールする |
| 無音判定閾値 | セッション限りの値。**config には保存されない**（マイク・会場依存のため）。毎回「無音測定」で設定し、その値はメモリで本体に渡る |
| トリガ間隔 | `settings.cooldown_seconds` |
| 無音測定マージン (dB) | `settings.launcher.silence_margin_db`（無音測定の式にのみ影響） |
| 無音測定ボタン / NCチェックボタン | （下記） |
| 特徴量・確信度モニタを開く | `--viz` |
| 詳細ログ | `-v` |

各項目の右の ⓘ（または項目名）にマウスを載せると、その設定の説明がポップアップで表示される（ⓘ はクリックでも開閉できる）。

**無音測定ボタン**: ステージが無音（暗騒音のみ）の状態で測定し、無音判定閾値を自動設定する。
閾値は使用するマイクと会場の暗騒音に依存するため **config には保存されない**（セッション限り）。
別の会場・マイクで作った config を使い回しても不適切な閾値が黙って適用されることはない代わりに、
**本番のたびにこのボタンで測定する**運用が前提。CLI 起動（config を引数指定）では測定 UI が無いので
既定値 `-55.0 dBFS` で始まり、実行時に ↑/↓・±ボタンで調整する。

- 「無音測定」→（最低 2 秒以上）→「測定終了」で、その間のマイク dBFS サンプルから
  `中央値 + (中央値 − 10パーセンタイル) + マージン` を閾値に設定
- **マージン**（既定 `2.0` dB）は「無音測定マージン」欄で調整・保存できる（Issue #41）。
  弱音の冒頭で gate が開きにくい会場では小さく（0 や負値も可、−20〜+20 dB）、
  誤開放が気になる会場では大きくする
- 突発音（咳・椅子の軋み）は分布の上側にしか現れないため、下側の分布幅を上側に鏡映する
  この式は偶発音に頑健で、会場の暗騒音の揺らぎ幅にも自動適応する
- 測定は本番の silence gate と同じ RMS 経路（`AudioLevelMonitor`）なのでキャリブレーションの
  ずれがない
- 入力ソースの選択にかかわらず常に押せる。測定は常にマイク欄で選択中のデバイスから行う

**NCチェックボタン**: 選択中のマイクに Windows のノイズ抑制（NC）フィルターが適用されて
いないかを確認する。特徴量（CENS + onset）は未加工のマイク信号を前提としており、NC が
掛かると追随品質が黙って劣化する。

- WinRT（`AudioEffectsManager`）でデバイスに適用中の効果を照会し、ノイズ抑制の検出時は
  警告と「サウンド設定を開く」ボタン（`ms-settings:sound`）を表示
- プログラムからの自動無効化は不可のため、検出後は操作者が Windows のマイクのプロパティ →
  「オーディオ拡張機能」で手動オフにする
- マイクモードでの起動時（CLI 起動含む）にも自動で一度実行され、検出時は運用 GUI 上部に
  警告バナーが出る
- **検出の限界**: マイク内蔵のハードウェア DSP（AirPods、会議用 USB マイク等）や仮想マイク型の
  NC ソフト（NVIDIA Broadcast、Krisp 等 — デバイス名でのみ警告）は Windows の API から見えない。
  pywinrt 未インストール環境・非 Windows では確認不可の旨を表示する

**設定の永続化**:

- 「開始」で選択内容が**選択した config.json に保存**され（ランチャー専用の状態は
  `settings.launcher` ブロック、楽章表は各楽章の `slide_url` / `input_wav`、デバイスや
  `cooldown_seconds` は既存のフラットキー）、次回起動時に復元される。旧ランチャーが
  `settings.launcher` に保存したスライド URL・音源は、最初に開いたとき楽章表に移される
  （音源は 1 楽章の config のときだけ。複数楽章ではどの楽章の録音か分からないため移さない）。**無音判定閾値だけは保存されない**（マイク・会場依存のセッション値で、
  メモリで本体へ渡る。既存 config に残った旧 `silence_threshold_db` は保存時に除去される）
- デバイスは名前スナップショットも記録され、Windows のデバイス番号が変わっても名前一致で
  再マッチされる（見つからなければ既定のデバイスにフォールバック）
- `config/*.json` の列挙先はカレントディレクトリに依存しない（CWD 直下 → リポジトリ直下の
  順にフォールバック。Issue #7）
- **CLI モード（config 引数あり）は `settings.launcher` を無視する**（挙動不変の後方互換。
  `mic_device` 等の既存キーは従来どおり有効で、CLI フラグが優先）

**オフラインビルドを作成…ボタン**: `asf-build` 相当を GUI で実行する画面へ遷移する。

- 上部の「選択中の config」に、ランチャーで選んでいた config の楽章ごとの楽譜・参照録音（前回の
  ビルドに使ったもの）・出力名が並ぶ。「選択した楽章をフォームに読み込む」（行のダブルクリックでも可）
  で、その楽章をビルドし直す内容がフォームに入る。参照録音は `build_meta.json` に記録されたもので、
  記録の無い古いビルドは「不明」と出るので選び直す（ビルドし直すと記録される）
- 出力先 `data/built/<出力名>` が既にあると、「ビルド実行」時に前回の楽譜・参照録音を示して上書きを確認する
- 楽譜・参照録音・出力名を選んで「ビルド実行」→ ビルドをサブプロセスで起動し進捗ログを
  ストリーム表示（CLI を触らずビルドできる）。詳細設定（BPM・トリム・CENS 窓等）は空欄なら
  自動推定に従う
- 「ビルド成功後に対応する config を生成する」（**既定 OFF**。新しい曲を始めるときだけ付ける。
  既存 config の楽章を読み込んだときも外れる — 付けたままだと複数楽章の config を 1 楽章で上書きしかねない）で、ビルドを指す最小構成の
  config.json（`measure:1` のトリガー 1 つが雛形）を `config/` に生成。トリガーは生成後に
  config を編集して設定する。雛形はスライドの楽章なので、動画の楽章にするときはトリガーの
  `action` を消して `video` を書く（→ [聴衆向け画面（動画の楽章）](#聴衆向け画面動画の楽章)）
- 「戻る」でランチャーへ復帰すると生成した config が選択済みで現れ、そのまま追随を起動できる

## config.json スキーマ

`config/` ディレクトリに JSON ファイルを置く。`asf-follow` の第1引数に渡す。

```json
{
  "settings": {
    "cooldown_seconds": 3.0,
    "mic_device": null,
    "feature_fusion": {
      "chroma_weight": 0.7,
      "onset_weight": 0.3
    },
    "oltw_kwargs": {
      "search_width": 240,
      "back_inhibit_frames": 30,
      "init_search_width": 30,
      "step_penalty": 0.06,
      "max_advance_per_frame": 50,
      "stuck_dp_reset_seconds": 12.0,
      "stuck_rematch_seconds": 0.0
    }
  },
  "movements": [
    {
      "id": 1,
      "xml_file": "../data/scores/piece.mxl",
      "built_dir": "../data/built/piece_recording",
      "triggers": [
        {"measure": 1,  "action": "right", "note": "開始"},
        {"measure": 17, "note": "第二主題（action 省略 → right 扱い）", "author": "平（指揮）"}
      ]
    }
  ]
}
```

### settings: 全般

| フィールド | デフォルト | 説明 |
|---|---|---|
| `cooldown_seconds` | `3.0` | トリガ発火後、次のトリガが有効になるまでの最短間隔（秒）。 |
| ~~`silence_threshold_db`~~ | — | **config には保存されない**（マイク・会場依存のため意図的に非連動）。無音判定閾値はランチャーの「無音測定」でセッション限りに設定し、メモリで本体へ渡る。既定値は `-55.0 dBFS`。この dBFS 以下が続くと OLTW を一時停止（フェルマータ・休符対策）。`--input-wav` / `--loopback` モードでは gate 自体が自動無効。ホール本番は観客の咳・空調で暗騒音が **-50 〜 -45 dBFS** 程度まで上がるため、本番のたびにステージ無人時のレベルを「無音測定」で実測すること。 |
| `gate_activation_sec` | `0.7` | silence gate が**開く**（追随再開する）のに必要な連続音時間（秒）。咳・ドア音などの一瞬の物音では gate が開かず、ノイズで OLTW が不可逆に前進するのを防ぐ。音楽の立ち上がりは持続するので、実質的なコストは開始時の短い遅延のみ（DP の前方探索が吸収する）。`0` で即時反転（旧挙動）。 |
| `gate_release_sec` | `0.3` | silence gate が**閉じる**（freeze する）のに必要な連続無音時間（秒）。音符間の短い切れ目で freeze/unfreeze が暴れるのを防ぐ。`0` で即時反転。なお gate が freeze/unfreeze を統治するのは「▶ 演奏開始」押下から最初の持続音または見切りタイムアウトまで（「OLTW 設計メモ」参照）。 |
| `start_search_seconds` | `10.0` | マイクモードの手動スタート（▶ 演奏開始）で、押下が音楽の実開始より**遅れた**場合に備えて広げる初回探索窓（秒）。早押し側は silence gate + pre-lock-in 巻き戻しが自動補正する。 |
| `start_gate_timeout_sec` | `3.0` | **見切りスタート**（Issue #41）: 「▶ 演奏開始」押下からこの秒数以内に gate が開かなければ（= 冒頭が閾値より弱い）、音が聞き取れなくても追随を開始する。操作者の押下を音量計より信頼する設計。`0` で無効（従来どおり持続音を待ち続ける）。トレードオフ: 押下がこの秒数より早すぎると、タイムアウト後は雑音上で DP が走り始めるため、**押下は指揮者の振り出し（直前〜直後）で行う**。 |
| `mic_device` | `null` | マイク入力デバイス名または番号。`null` = OS デフォルト。 |
| `loopback_device` | `null` | `--loopback` モードで取得する出力デバイス番号または名前。`null` = OS デフォルト出力。CLI の `--loopback-device` が優先。 |
| `launcher` | (なし) | ランチャー GUI が保存する起動オプション。**CLI 起動時は無視される**。手で編集する必要はない。 |
| `feature_fusion` | (下記) | CENS + onset 融合係数。通常はデフォルトのまま。 |
| `oltw_kwargs` | (下記) | OLTW のチューニングパラメータ。通常はデフォルトのまま。 |

### settings.feature_fusion: 特徴量融合係数

| フィールド | デフォルト | 説明 |
|---|---|---|
| `chroma_weight` | `0.7` | CENS コサイン距離に掛ける重み。 |
| `onset_weight` | `0.3` | オンセット絶対差分に掛ける重み。`0.0` にすると CENS 単独と同等（オンセット無効化）。両方 `0` はエラー。 |

融合距離 = `chroma_weight × (1 - cosine(ref, live)) + onset_weight × |ref_onset - live_onset|`。
和が 1 になるよう正規化される必要はない。`reference_onset.npy` が存在しない場合は
`onset_weight` は無視され CENS 単独で動作する。

### settings.oltw_kwargs: OLTW チューニング

通常変更不要。デフォルトはオーケストラ的密音響 + 別演奏追従を想定して調整済み。

| フィールド | デフォルト | 説明 |
|---|---|---|
| `search_width` | `240` | 探索 band の **前方** 幅（frame、≈22 秒）。広いほどテンポ差を吸収、狭いほどドリフト耐性。 |
| `back_inhibit_frames` | `30` | 探索 band の **後方** 幅（frame、≈2.8 秒）。前方より狭く非対称にすることで、繰り返しテーマでの後退ロックを防止。 |
| `init_search_width` | `30` | 初フレームのみの探索幅。狭くしないと冒頭で誤位置 (5〜20 秒先) にロックする。 |
| `step_penalty` | `0.06` | DP の現状維持・stay にかかる罰則。低いと stuck plateau から脱出できない、高いと race-ahead。 |
| `max_advance_per_frame` | `50` | 1 ライブフレームで進める ref frame の上限（≈4.6s）。「20 小節先に瞬間ジャンプ」を構造的に防止。 |
| `stuck_dp_reset_seconds` | `12.0` | DP が累積コストで後退ロックされた時の救済発動秒数。`0` で無効。 |
| `stuck_rematch_seconds` | `0.0` | スコア全体探索による遠方ジャンプ機構。**デフォルト無効**（繰り返しテーマで誤テレポートするため）。 |
| `lock_in_frames` | `30` | 「曲開始を捉えた (lock-in)」と判定するための連続高 conf フレーム数（≈3 秒）。lock-in 前の silence gate は位置固定、lock-in 後は慣性進行に切り替わる。 |
| `lock_in_confidence` | `0.45` | lock-in カウンタ／慣性復帰で「高 conf」とみなす confidence 閾値。 |
| `inertia_exit_frames` | `3` | 慣性を抜ける（DP に復帰する）のに必要な連続高 conf フレーム数。 |
| `inertia_history_frames` | `40` | 慣性 rate 推定用の position history 窓（≈3.7 秒）。長いほど滑らか、短いほど tempo 変化に追従。 |
| `max_inertia_seconds` | `10.0` | 慣性進行の最大持続秒数。超えたら位置固定に戻り、復帰は手動 →/L 任せ。長フェルマータが多い曲（Bruckner 等）では 20〜30 に増やす。`0.0` で慣性を無効化（legacy: freeze=位置固定）。 |
| `inertia_resync_max_gap_frames` | `None` | 慣性位置と DP 位置の許容ギャップ（frame）。`None` なら `search_width` を使う。 |
| `display_slew_factor` | `3.0` | **表示スルー**: 通常追従中、表示位置が DP 位置を追いかける速度の上限を `max(display_min_advance, 推定rate × factor)` frame/frame に制限する。stall 後の DP キャッチアップが「瞬間テレポート」ではなく短い早送りとして表示される。seek / reset 等の**意図的ジャンプは即時スナップ**。`0` で無効（表示 = 生 DP 位置）。 |
| `display_min_advance` | `2.0` | 表示スルーの 1 フレームあたり前進量の下限。rate 推定が下限 clamp (0.3) に張り付いていてもキャッチアップを保証する。 |
| `low_conf_advance_frames` | `0` | **低 conf 適応キャップ**（実験的・デフォルト無効）: 低 confidence がこのフレーム数連続したら、`max_advance_per_frame` を `max(low_conf_advance_min, ceil(rate × low_conf_advance_factor))` に絞る。高 conf フレームが来たら即フルキャップに復帰。`0` で無効。 |
| `low_conf_advance_factor` | `4.0` | 適応キャップの rate 乗数。 |
| `low_conf_advance_min` | `4` | 適応キャップの下限（frame）。 |
| `mismatch_cost_threshold` | `0.18` | **ずれ検知**: 融合コスト（5 フレーム平滑）がこれを超えるフレームを「ずれ疑い」としてカウント。幻想4 実測校正。`0` で検知・訂正機能ごと無効。 |
| `mismatch_seconds` | `8.0` | ずれ疑いフラグを立てるのに必要な連続超過秒数。正解入力の一過性の高コストで誤検知しないための持続条件。 |
| `mismatch_clear_margin` | `0.03` | フラグ解除のヒステリシス: コストが `threshold − margin` を ~1 秒連続で下回ったら解除。 |
| `mismatch_probe_interval_seconds` | `1.0` | フラグ中の自動リカバリ探索の周期。 |
| `mismatch_recovery_cost_ceiling` | `0.08` | リカバリジャンプの**絶対ガード**: 候補の局所コストが matched 帯以下でなければ跳ばない。 |
| `mismatch_recovery_max_jump_seconds` | `10.0` | リカバリの前方探索窓。有界（スコア全体は探索しない — 自己類似箇所への誤テレポート防止）。大きなずれは操作者が手動で先に補正する前提。 |

### movements

| フィールド | 必須 | 説明 |
|---|---|---|
| `id` | ○ | 楽章番号（任意の整数。順序の識別用）。聴衆向け画面のパネルにはこの番号を出す（第2楽章を飛ばして id を 1, 3, 4, 5 にすれば、3 曲目は「4 楽章」）。操作 GUI の「N曲目」は並び順。 |
| `video` | | **動画再生の楽章**にする（追随しない）。動画ファイルのパス。config からの相対パス可。書くと `xml_file` / `built_dir` / `triggers` / `slide_url` は不要で、書くとエラー。`input_wav` は書ける（動画と一緒に流す録音）（→ [聴衆向け画面（動画再生の楽章）](#聴衆向け画面動画再生の楽章)）。 |
| `xml_file` | ○ | MusicXML / MXL ファイルのパス。config ファイルからの相対パス可。 |
| `built_dir` | ○ | `asf-build` の出力ディレクトリ。 |
| `input_wav` | | 音源ファイル入力（ランチャーの「音源ファイル」）のときにこの楽章で流す録音。config からの相対パス可。N で次の楽章へ移るとその楽章の録音に切り替わる。CLI の `--input-wav` を指定すると全楽章でそちらを使う。ランチャーの楽章表で編集できる。動画再生の楽章では任意で、「同時に再生する」のとき動画と一緒に鳴らす（空欄なら無音）。 |
| `slide_url` | | この楽章で表示する Google スライドのデッキ（URL の形式は `--slide-url` と同じ）。省略すると `--slide-url` のデッキを使う。楽章ごとにデッキを分けるときに書く（→ [楽章ごとのデッキ](#楽章ごとのデッキ)）。動画の楽章には書けない。 |
| `theme_color` | | この楽章のテーマ色（`"#RRGGBB"`）。聴衆向け画面のパネルの枠と楽章番号の帯に使う（→ [聴衆向け画面](#聴衆向け画面スライド--追随パネル)）。省略すると色なし。 |
| `triggers` | ○ | スライド操作の定義リスト。`measure`（小節番号）が必須。`action`（`"right"` / `"left"`）は任意で、省略時は `"right"` 扱い。`note`（そのスライドの解説文）と `author`（解説を書いた人。例: `"平（指揮）"`）は任意メモで、いずれもスライド操作には影響せず発火ログに出るだけ。`action` の代わりに `video`（シーン動画のパス。config からの相対パス可）を書くと、その小節で動画を再生する（→ [聴衆向け画面（動画の楽章）](#聴衆向け画面動画の楽章)）。1 楽章の中で `video` 付きと無しは混在できない。 |

## ライブ操作

起動すると「Audio Score Follower 操作コンソール」が開く。1200x800 の画面に収まる
サイズで、情報はカード単位にまとめてある：

| カード | 内容 |
|---|---|
| 曲 | `1曲目 / 全3曲` と `次の曲: 2曲目（N キーで移動）`。config の `movements` が「曲」として並ぶ。ランチャーから起動したときは右端に「⏎ 初期画面へ」ボタン（下記） |
| 現在位置 | 現在小節（大）/ 全小節数、拍 |
| 追随の確信度 | 表示確信度（下記） |
| トリガー | `前: N 小節目` / `次: N 小節目`。「前」は現在位置以前で最後のトリガー小節（まだ通過していなければ 1 = 冒頭のスライド）。クールダウン中はその下に表示 |
| マイク | 入力レベル dBFS + 無音判定閾値と −/＋ ボタン |
| 追随モード | 待機 / 追随中 / 慣性 / 慣性停止 + 「▶ 演奏開始」「■ 演奏終了」ボタン |

キー操作：

| キー | 動作 |
|------|------|
| **→** / Space | 次のスライド + OLTW を次の trigger 小節に sync + 「post-seek catchup」で実演奏位置を自動検出 |
| **←** | 前のスライド + OLTW を直前 trigger の手前に sync |
| **N** | 次の曲をロード（config の `movements` の次の要素）。その曲に `slide_url` があれば聴衆画面のデッキも即座に切り替わる |
| **P** | 前の曲に戻ってロード（N の押し間違いの取り消し用）。R と同じく戻った曲のデッキは 1 枚目から（measure 1 のトリガーで再び 2 枚目へ進む）。1 曲目では何もしない |
| **R** | 現在の曲を再ロード (OLTW reset)。表示中のデッキも 1 枚目に戻る（measure 1 のトリガーで再び 2 枚目へ進む） |
| **L** / 「▶ 演奏開始」ボタン | **マイクモードの初回押下 = 演奏開始の指示**。起動・楽章ロード直後の OLTW は完全待機（咳・物音では一切動かない）で、この押下で追随が解禁される。押下後、閾値超えの持続音（`gate_activation_sec`、既定 0.7 秒連続）で追随開始。冒頭が閾値より弱く gate が開かない場合も `start_gate_timeout_sec`（既定 3 秒）で**見切りスタート**する（Issue #41）。押しズレは自動補正: 遅押しなら初回探索（`start_search_seconds`、既定 10 秒）で実位置に着地。**2 回目以降の押下**（および wav / loopback モード）は従来の強制 lock-in（慣性 arm）。ボタンは lock-in 成立後に自動非表示。L キーは常時有効 |
| **E** / 「■ 演奏終了」ボタン | **演奏終了の指示**（Issue #44）。演奏が終わっても follower は追随を続け、拍手・環境音で小節が進みトリガーが出てしまう。押下で OLTW ワーカーを止めてフレーム供給を絶ち、追随を停止 + 自動トリガーを抑止する。当該曲に対して終端的で、再び追随するには **R（再ロード）/ N（次の曲）** を押す。ボタンは演奏進行中のみ表示 |
| 「⏎ 初期画面へ」ボタン | 確認ダイアログの後、操作コンソールとスライド画面を閉じて**ランチャーに戻る**（config・入力ソースの選び直しや無音測定のやり直し用）。**演奏中でない時に限り押せる**: マイクモードの「▶ 演奏開始」前、「■ 演奏終了」/ E の後、曲の読込失敗時。wav / loopback モードは自動開始なので E の後のみ。CLI 起動（config 引数あり）では表示されない |
| **↑ / ↓** | 無音判定閾値をその場で **±0.2 dB** 調整（マイクモードのみ。wav/loopback は gate 自体が無効なので no-op）。ランタイムのみの変更で config.json には保存されない |
| 「− 閾値」/「＋ 閾値」ボタン | マイクレベル表示の横。無音判定閾値をその場で **±1 dB** 調整（↑/↓ のボタン版・粗ステップ。同じくランタイムのみで保存されない。マイク監視が無効なモードでは灰色） |

誤って閉じたとき（Issue #64）：

- **操作コンソールの ×**: 演奏中（「▶ 演奏開始」後〜「■ 演奏終了」/ E 前。wav / loopback はロード後〜E 前）は確認ダイアログが出る（既定は「いいえ」）。閉じると追随もスライド画面も止まり、再起動しないと戻らない。演奏中でなければ確認なしで閉じる
- **スライド画面（聴衆画面）の × / Alt+F4**: 自動で開き直し、外部モニターで全画面に戻したうえで、表示中のデッキ・各デッキの位置（最後に 1 枚目へ戻って以降に送ったキーを再送）・動画モードの最終フレーム・追随パネルを復元する。デッキの再読込に数秒〜十数秒かかる。開き直したことはコンソールの警告バナーに時刻付きで出るので、位置が合っているか確認し、ずれていれば ←/→ で直す

スリープ・画面オフ: アプリ起動中（ランチャー表示中を含む）は Windows のスリープとディスプレイの自動オフを抑止する。終了すると OS の電源設定に戻る。ノート PC の蓋を閉じたときの動作や手動スリープは抑止できないので、電源設定側で確認すること。

### GUI の確信度表示（コストベース）

GUI の「確信度」は**絶対マッチ品質**（融合局所コストの 5 フレーム平滑を 0.05→0.22 で 1→0 に
線形写像）を表示する。OLTW 内部の confidence（band 相対値）は無関係な音でも 0.6-0.8 に
張り付くため、表示には使わない（写像の校正根拠は
[docs/calibration.md](docs/calibration.md#2-表示確信度の-lo-と-hi)）：

| 入力 | 内部 conf | GUI 表示 |
|---|---|---|
| 同録音 | 0.93 | **~98%** |
| 別演奏（正解） | 0.64 | **~74%** |
| 無関係なピアノ BGM | 0.4-0.7 | **~0%** |

既知の限界: 白色ノイズ的な広帯域音は全ピッチクラスを含むため中間値（~50%）を示す。

### ずれの自動検知と有界訂正（mismatch detector）

追随中に**カウントが演奏からずれた疑い**を自動検知する。stuck/rapid reset（前進停止時のみ
発火）と違い、**前進しながらずれている**状態を絶対コストで捉える: 融合コストの 5 フレーム
平滑が `mismatch_cost_threshold`（既定 0.18）を `mismatch_seconds`（既定 8 秒）**連続**で
超えたらフラグを立てる。

フラグ中の動作:

- GUI に赤い「⚠ 追随ずれ疑い — ←/→ で補正可」を表示（操作者への通知が第一目的）
- **自動トリガーを抑止**（ずれた位置でスライドを送らない）
- 1 秒ごとに前方 `mismatch_recovery_max_jump_seconds`（既定 10s）を有界探索し、四重ガード
  （コスト良・際立ち・絶対コスト・2 連続 probe の位置整合）を全て通過したときだけ自動で
  再アンカーする。確信が持てない場合は跳ばずアラート継続（操作者の ←/→ が最終手段）

実測（幻想4）: 正解の別演奏では**誤検知ゼロ**、違う楽章は 79 秒で検知、無関係なピアノ BGM は
48 秒で検知。全シナリオで誤ジャンプゼロ。既知の限界: ①白色ノイズはコスト帯が重なり検知不能
（silence gate が主防御）②ずれ先が自己類似箇所だと検知・自動訂正とも原理的に不能 — この場合も
手動補正は機能する。閾値は幻想4 の実測校正値なので、曲・録音条件が大きく変わったら再校正する
（手順は [docs/calibration.md](docs/calibration.md#1-mismatch-検知の閾値)）。

### 演奏とカウントがずれた時の対処

OLTW が遅延・先行した場合、人間が ← / → で補正できる。これらのキーは **単なるスライド送り
ではなく、OLTW 内部位置の再同期も行う**：

**シナリオ: 実演奏 m=20、OLTW がまだ m=10**

1. **→ を 1 回押す**
   - スライドが「次のトリガ位置」（例: m=17）の slide content へ
   - OLTW 位置が m=17 の ref_t に jump
   - その trigger を「発火済み」マーク（自動発火と二重発火しない）
   - **直後のライブフレームで「post-seek catchup」**: m=17〜m=17+22s の範囲を chroma 直接検索、
     実演奏位置 (m=20 付近) で強い match が出れば再 anchor
   - 結果: 1 押下で OLTW が m=20 まで自動追従
2. **目視で確認**：verbose ログに以下が出る
   ```
   OLTW seek: ref_frame=183 (16.99s) [catchup armed]
   Slide right [manual] measure=17 note=...
   Manual sync: OLTW re-anchored to measure 17
   OLTW post-seek catchup: 183→215 (local cost 0.412→0.023, discrim_ratio 0.91, +2.97s forward)
   ```
3. **catchup でも追いつかない場合（演奏が search_width=22s 超先）**：→ を再度押す。
   各押下で「次の未発火 trigger」に進むので、複数回押せば任意の位置まで catch up 可能。

**シナリオ: OLTW が誤って先行**

- **← を 1 回押す**
- スライドが戻る + OLTW が直近発火 trigger の **0.2 秒手前** に jump
- その trigger の発火マーク解除（音楽が再到達したら再発火される）
- catchup は **無効化される** (← は「演奏は手前」の signal なので、forward scan は本末転倒)

### ログ書式

`verbose` モードでは、すべてのスライド操作に発火源が付く：

```
Slide right [auto]   measure=17 note=テーマA      ← OLTW 追従による自動発火
Slide right [manual] measure=17 note=テーマA      ← 人手で →
Slide left  [manual] measure=17 note=テーマA      ← 人手で ←
```

trigger に `author` があれば末尾に付く（無ければ上の書式のまま）：

```
Slide right [auto]   measure=17 note=テーマA author=平（指揮）
```

`grep '\[manual\]\|\[auto\]\|Manual sync\|post-seek catchup\|stuck-rematch\|DP reset'` で
後からどう発火したかが追える。

## OLTW 設計メモ（運用者向け要約）

内部設計・チューニング根拠・変更時の注意は [docs/oltw.md](docs/oltw.md) 参照。
ここでは運用時の設定調整と画面の見方に必要な範囲だけまとめる。

オーケストラ的密音響 + 別演奏追従で起きる失敗モードと対処（config で調整可能）：

| 失敗モード | 対処 |
|-----------|------|
| 初期フレームが誤位置に高確信でロック | `init_search_width=30` (初フレームのみ探索範囲を絞る) |
| 自己類似テーマで band 内後退方向に引きずられる | `back_inhibit_frames=30`（band を非対称化） |
| Band-DP の vert chain で 1 フレームで 20 小節先にジャンプ | `max_advance_per_frame=50` で argmin の探索範囲をキャップ |
| 累積コストの「後退アトラクタ」で stuck | `stuck_dp_reset_seconds=12` で過去メモリ wipe（位置は据置） |
| 人手 → 押下後に OLTW が live 位置に追いつけない | `seek(allow_catchup=True)` で post-seek の局所 forward 再 match |
| stall 後の DP キャッチアップが表示上「瞬間ジャンプ」に見える | `display_slew_factor=3.0` の表示スルー層で表示前進速度を制限（DP 内部は無制限のまま） |

「スコア全体を見て位置を特定」する設計は繰り返し曲で破綻するため避けている。すべての探索は
**`search_width=240` (≈22 秒) 以内**、または操作者明示の seek 直後のみ。

### silence gate と慣性進行

- **gate の統治期間（マイクモード）**: gate が追随の停止/再開を制御するのは「▶ 演奏開始」
  押下から**最初の持続音（または `start_gate_timeout_sec` の見切りタイムアウト）まで**。
  どちらかで「演奏進行中」と確定し（one-shot）、以後は音量が閾値を割っても追随は
  止まらない。弱奏・休符は DP がそのまま追う（設計経緯は Issue #13 / #41、詳細は
  [docs/oltw.md](docs/oltw.md)）
- **freeze（gate 発火）の意味は lock-in の前後で変わる**：

| フェーズ | freeze の挙動 | 理由 |
|---|---|---|
| lock-in 前 | **位置固定** | 曲を捉えていない段階で慣性走行すると誤位置から外挿してしまう |
| lock-in 後 | **慣性進行**（直近テンポで位置前進） | 演奏中の無音は pp / pizz / 短い休符。固定すると次のフォルテで数小節遅延する |

- **lock-in 判定**: confidence ≥ `lock_in_confidence` (0.45) が `lock_in_frames` (30 フレーム
  ≈3 秒) 連続で自動成立（一度立てたら降りない）。「▶ 演奏開始」/ L キーで強制も可能
- **慣性は live を追い越せない**: frame 駆動 + rate clamp + `max_inertia_seconds` (10s) cap +
  慣性中の全域探索禁止、の 4 つの構造的安全弁を持つ（詳細は [docs/oltw.md](docs/oltw.md)）。cap 到達後は
  位置固定になり、手動 → / L で復帰する

### GUI のモード表示

現在モードが大型ラベルで表示される。「▶ 演奏開始」ボタンは lock-in 前のみ
（成立後は押しても効果がないため自動非表示。曲の再ロードで再表示）、「■ 演奏終了」
ボタンは演奏進行中のみ表示される。

**状態の呼び方と判定は聴衆画面と共通**（`ui/audience_panel.resolve_status` が正本）。
操作コンソールがピットで「追随中」と表示している隣で、客席のパネルが「見失い中」を
出している——という食い違いを作らないため、**語と色は聴衆画面に揃え、操作者にしか
要らない情報（復帰キー・慣性の残り秒数）だけを括弧で足す**：

| 状態（両画面共通） | 操作コンソールの表示 | 色 | 判定 |
|---|---|---|---|
| 待機中 | `⏸ 待機中（▶ 演奏開始 を押してください）` | グレー | 手動スタート待ち |
| 待機中 | `⏹ 待機中（演奏終了 — R で再追随 / N で次の曲）` | グレー | 「■ 演奏終了」/ E で停止（Issue #44） |
| 曲を捕捉中 | `🎧 曲を捕捉中（無音でも 3 秒後に自動開始）` | 琥珀 | スタート押下後、演奏確定前（gate 開放 or 見切りタイムアウト待ち） |
| 曲を捕捉中 | `🎧 曲を捕捉中` | 琥珀 | 演奏確定後、lock-in 前 |
| 追随中 | `🎵 追随中` | 緑 | lock-in 済み・表示確信度 60% 超 |
| 確認中 | `🔎 確認中（確信度が低下しています）` | 橙 | 表示確信度 40〜60%、または 40% 以下が 3 秒未満 |
| 見失い中 | `🌀 見失い中（慣性進行中　残り 6.3s / 10s — 音が戻れば自動復帰）` | 赤 | 慣性モード |
| 見失い中 | `⛔ 見失い中（慣性停止・位置固定）　手動 → / L で復帰してください` | 赤 | 慣性 cap 到達 |
| 見失い中 | `⚠ 見失い中（追随ずれ疑い — ←/→ で補正可）` | 赤 | mismatch detector が発火 |
| 見失い中 | `⚠ 見失い中（確信度が低いまま — ←/→ で補正可）` | 赤 | 表示確信度 40% 以下が 3 秒持続 |
| （操作コンソールのみ） | `🎯 開始を受け付けました` | 青 | スタート押下後 1 秒のフラッシュ |

確信度による格下げ（追随中 → 確認中 → 見失い中）の根拠は
[docs/calibration.md](docs/calibration.md#5-追随状態の表示聴衆パネル--操作コンソール共通)。

## 本番ホール運用ガイド

「リファレンス録音にライブを追従させる」設計は、リファレンス側とライブ側の音響的・解釈的な差が大きくなるほど精度が落ちる。本番ホールでは以下の運用面の差が累積するため、事前に切り詰めておく。

### マイク経路

| 経路 | 推奨度 | 備考 |
|---|---|---|
| **ホール PA ミキサーの LINE OUT（AUX/REC バス） → USB オーディオ I/F → PC** | ◎ | 残響・観客ノイズの影響が最小で SNR が最も高い。本番ではこの経路を第一選択にする。ミキサー側で REC バスにステージマイクのみアサインしてもらう |
| **ステージ近接マイク（コンデンサ） → I/F → PC** | ○ | PA に LINE OUT がもらえない時。指揮台または木管前あたり 1 本で十分 |
| **ノート PC 内蔵マイク or 客席後方マイク** | × | 残響に支配され CENS が大きく劣化する。最終手段 |

`config.json` の `mic_device` で USB I/F のデバイス名を明示指定する。OS デフォルトが内蔵マイクに切り替わる事故を防ぐため、本番前に `python -c "import sounddevice; print(sounddevice.query_devices())"` で名前を確定させておく。

### ホール残響への対処

CENS は per-frame L2 正規化と短時間平滑で音量差・短時間ジッタを吸収するが、**2 秒を超える長残響では前小節のスペクトルが現在小節に混ざる**ため chroma が鈍る。対策：

- マイクは可能な限り音源近接（PA LINE OUT が理想）
- 長残響ホール（教会・大ホール）ではリファレンスもゲネプロ録音に切り替える。プロ録音（近接マイク多用）とは残響特性が違いすぎる
- `oltw_kwargs.search_width` を `240` → `320` 程度に広げて、テンポ追従の余裕を確保

### 当日タイムライン（推奨）

```
ゲネプロ開始前   USB I/F + マイク経路で「ステージ無人時の dBFS」を実測
                 → ランチャーの「無音測定」で無音判定閾値を決定（config 非保存・毎回測定）
ゲネプロ中       PA LINE OUT を WAV で録音（48 kHz / 16-bit 以上）
ゲネプロ終了     asf-build --reference <ゲネプロ.wav> ...
                 （8 分の楽曲で特徴抽出 + MrMsDTW ≈ 3〜6 分）
ビルド検証       python -m audio_score_follower.main config/<piece>.json \
                   --input-wav <ゲネプロ.wav> --verbose
                 → カバレッジ 100%・conf 0.9+ を確認
本番開始 30 分前 同じ I/F・同じデバイス名で実機起動、無音時の dBFS を再確認
本番             OLTW 起動 → オペレータは ← / → を握って待機
```

### 聴衆向け画面（スライド + 追随パネル）

`--slide-url` を指定すると、Chromium の 1 ウィンドウに **左: Google スライド / 右: 追随パネル** を並べた聴衆向け画面が開く（Issue #8）。本番解像度 1280x800 では左 1000x800・右 280x800 になり、文字サイズはウィンドウサイズに追随する。

- **外部モニター（プロジェクター）を接続してから起動する。** 起動時に外部モニターを検出し、そこへウィンドウを移して全画面にする。ノート PC の画面は操作コンソールのまま残る。外部モニターが無ければ全画面にしない（ノート PC 1 枚でのリハーサル用）。起動直後の数秒は全画面切替で暗転し、「Esc で全画面を終了」の案内が一瞬出る
- **スライドは起動時に 1 枚目を表示する。** 1 枚目はタイトル等にしておき、演奏が始まって measure 1 のトリガーが発火すると 2 枚目へ進む
- **楽章ごとにデッキを分けられる**（→ [楽章ごとのデッキ](#楽章ごとのデッキ)）
- **パネルの表示:** 楽章番号（`movements[].id`。待機中も出す）、小節・拍、確信度（1 秒ごとに更新。色は操作 GUI と同じ基準）、追随状態（待機中 / 曲を捕捉中 / 追随中 / 確認中 / 見失い中。追随中は確信度でも格下げする → [docs/calibration.md](docs/calibration.md#5-追随状態の表示聴衆パネル--操作コンソール共通)）、手動のスライド操作（→ / ← / Space）の直後に約 1 秒「人が調整！」（演奏開始・終了の操作では出ない）。状態ラベルの上にはベルリオーズの顔が出て、状態と「人が調整！」に合わせて表情と背景色が変わる。順調なとき（待機中 / 曲を捕捉中 / 追随中）は止まっていて、確認中はゆっくり揺れ、見失い中は震え、人が調整！では跳ねる
- **楽章のテーマ色:** `movements[].theme_color` を書いた楽章では、パネルの縁にその色の枠が付き、楽章番号がその色の帯に載る。文字の読みやすさを優先し、色を使うのはこの 2 箇所だけ（小節・拍・確信度・状態の色と黒背景は変えない）。帯の上の番号は白か黒のうちコントラストの高い方に自動で決まる。黒に近い色は黒背景の上で枠が目立たなくなる（帯の番号は白で読める）。例:

  ```json
  "movements": [
    {"id": 1, "theme_color": "#F3EEE2", ...},
    {"id": 2, "theme_color": "#F2C230", ...},
    {"id": 3, "theme_color": "#8FB35E", ...},
    {"id": 4, "theme_color": "#7E3FA6", ...},
    {"id": 5, "theme_color": "#5A0A14", ...}
  ]
  ```
- **デッキはリンク共有（「リンクを知っている全員が閲覧可」）が必要。** `/present` は iframe に埋め込めないため、指定した URL（`/present` / `/edit` / 公開 URL いずれでも可）から自動で `/embed` に変換して表示する。閲覧権限はデッキ全体に及ぶので、聴衆に見せないスライドにも機密情報を載せないこと
- **スライドは文字と画像のみ（アニメーション非対応前提）。**
- **縦横比:** 16:9 のデッキは 1000x800 の枠で上下に黒帯が出る。枠いっぱいに使うなら Google スライドの「ページ設定」でカスタム 5:4（例: 25 x 20 cm）にする
- 聴衆向け画面のウィンドウはクリックしない（スライド上のクリックはページ送りになる）

### 楽章ごとのデッキ

1 つの config で複数楽章を続けて演奏し、楽章ごとに別の Google スライドを見せるときは、`movements[]` の各楽章に `slide_url` を書く。楽章間が短くても切り替えを待たないよう、**全デッキを起動時に裏で読み込んでおき、N キーで次の楽章に移ると表示するデッキを入れ替えるだけ**にしている（再読み込みしないので一瞬で切り替わる）。

```json
"movements": [
  {"id": 1, "built_dir": "...", "slide_url": "https://docs.google.com/presentation/d/<楽章1のID>/edit", "triggers": [...]},
  {"id": 2, "built_dir": "...", "slide_url": "https://docs.google.com/presentation/d/<楽章2のID>/edit", "triggers": [...]}
]
```

- ランチャーでは楽章表の「スライド URL」列がこの `slide_url` になる（「開始」で config に保存される）
- CLI では `slide_url` の無い楽章は `--slide-url` のデッキを使う
- 各デッキは起動時の 1 枚目で待機する。どの楽章のデッキも、1 枚目はタイトル等にしておく
- R キー・P キー（前の楽章へ）は表示中のデッキだけを 1 枚目に戻す。ほかの楽章のデッキには影響しない
- 同じデッキを複数の楽章で使う（URL が同じ、または同じデッキの `/edit` と `/present`）と、従来どおり 1 つのデッキが前の楽章のページから続く
- デッキはどれもリンク共有が必要（上記）。起動時の読み込みは全デッキ並行で、20 秒以内に読み込めなかったデッキは番号付きで警告ログに出る

### 聴衆向け画面（動画の楽章）

トリガーに `video` を書いた楽章は、Google スライドの代わりに **ローカルのシーン動画を全画面で再生する**（追随パネルは出さない）。絵画を 1 枚ずつ浮かび上がらせて解説する、といった演出を動画側で作り込む用途。

```json
{"id": 3, "xml_file": "fantastique3.mxl", "built_dir": "../data/built/fantastique3",
 "triggers": [
   {"measure": 1,  "video": "scenes/01_millet.mp4", "note": "ミレー"},
   {"measure": 20, "video": "scenes/02_corot.mp4"}
 ]}
```

- **トリガー 1 つ＝シーン動画 1 本。** 発火するとそのトリガーの動画を頭から等倍で再生し、終わったら最終フレームで静止して次のトリガーを待つ。シーン内でコメントを複数出し入れする、絵を動かす等は動画の中に作り込む
- **動画の長さは「最も速い演奏でも次のトリガーまでに終わる長さ」にする。** 演奏が速くて再生中に次のトリガーが来ると、短いクロスフェードで次のシーンへ切り替わり（前のシーンの残りは見せない）、ログに「前のシーンが終わる前に次のシーンへ切り替えました」と出る。リハのログで出たシーンは短くする。末尾は静止して困らない画（黒・作品の静止画など）にしておく
- **音声は出ない**（常にミュート再生）
- **形式:** mp4 (H.264) / WebM。起動時に全シーンを読み込んで確認し、再生できないファイルがあれば操作コンソールにオレンジの警告バナーが出る
- **手動操作:** → は次のシーンを再生。← は直前のシーンを取り消し、その 1 つ前のシーンの最終フレームで静止する（演出が二重に出ないよう、再生し直さない）。消費するトリガーが無い → / ← は何もしない
- **スライドの楽章と混在できる。** N キーで次の楽章へ移ると、その楽章の種類に合わせて聴衆画面が切り替わる。動画の楽章は黒画面から始まる。スライドは裏で開いたまま隠しているだけなので、動画の楽章を挟んでもデッキは元のページから続く。動画の楽章だけの config なら `--slide-url` は不要
- R キー（楽章再ロード）・P キー（前の楽章へ）で黒画面に戻る

### 聴衆向け画面（動画再生の楽章）

楽章に `video` を直接書くと、その楽章は **追随せず 1 本の動画を全画面で流すだけ** になる（楽譜・ビルド・トリガー・音源は不要）。演奏に合わせてシーンを切り替える必要がない楽章で、演奏全体に付ける映像を流す用途。

```json
{"id": 3, "video": "../data/movie/幻想3_全編.mp4"}
```

- **楽章を読み込むと動画の冒頭フレームで静止**する（N / P で移ってきたときも同じ）
- **「▶ 演奏開始」 / L キーで頭から等倍で再生**し、終わったら最終フレームで静止する。マイク・音源ファイル・ループバックのどの入力でも押すまで再生しない
- **「■ 演奏終了」 / E キーはその場で一時停止**（緊急停止）。画面はそのフレームで止まる。**R キーで冒頭フレームに戻り**、もう一度「▶ 演奏開始」で頭から再生できる
- → / ← は何もしない。操作コンソールの小節・拍・確信度・トリガーは `--` になり、モード欄に再生状態（経過 / 全体時間、再生終了、一時停止）が出る
- 音声は出ない（ミュート）。形式・起動時の確認は上の動画の楽章と同じ
- 再生中にスライド画面が閉じられると、開き直した画面は経過時間の位置から再生を続ける（一時停止中ならその位置で静止）
- **ランチャーの楽章表**では「動画 ＜ファイル名＞」の行になり、**スライド URL 欄に動画ファイル**を指定する（欄の横の「参照…」で選べる）。動画は入力モードにかかわらず必須で、無いと開始できない
- **音源欄に録音を指定すると、入力「音源ファイル」＋「同時に再生する」のとき、「▶ 演奏開始」で動画と一緒に鳴る**（リハ・デモ用。マイク / ループバックの本番では鳴らない）。空欄なら動画だけを無音で流す。E で音も止まり、R / N / P でも止まる。録音の読み込み（15 分の mp3 で数秒）が開始押下に間に合わなければ、読み込み後に経過分を飛ばして鳴らす。操作コンソールのモード欄に「＋♪音源」と出る

### 本番中のリカバリ手順

完全にロストした時のために、オペレータは以下を順に試す：

1. **楽章冒頭で lock-in が立たない場合は「▶ 演奏開始」ボタン / L キーを押す** — 強制 lock-in で慣性モードを armed にしておくと、続く silence gate 発火が位置固定ではなく慣性進行になる
2. **→ を 1 回押す** — 次の trigger 小節に OLTW を anchor、post-seek catchup で 22 秒前方を自動再探索
3. **演奏がさらに先なら → を連打** — 各押下で次の未発火 trigger に進む
4. **演奏が手前なら ← を 1 回** — 直近 trigger 手前 0.2 秒に戻し、再到達で自動発火
5. **完全に外れた / 楽章が分からなくなった** — `R` で現在楽章を再ロード（OLTW を冒頭から再起動）
6. **冒頭の `init_search_width=30` が狭すぎて起動時に外す** — config の `oltw_kwargs.init_search_width` を 60〜90 に上げる（指揮者の取り方が遅い・ルバート気味の冒頭で効く）

### 本番で詰まりやすい落とし穴

| 症状 | 原因 | 事前対処 |
|---|---|---|
| 起動直後に 5〜20 秒先にロックする | `init_search_width` がリファレンスと冒頭テンポが違う指揮者では狭すぎ | ゲネプロ録音をリファレンスにする。または `init_search_width` を上げる |
| 繰り返し記号で先のリピートにテレポート | `stuck_rematch_seconds > 0` だとスコア全体探索が走る | デフォルト `0.0` を維持。変更しない |
| 長い pp / pizzicato で OLTW が止まる | （旧挙動）暗騒音閾値以下に音圧が下がり silence gate が発火していた。現在は演奏確定後の gate は freeze を発火しないため、閾値割れでは止まらない | DP がそのまま追う。それでも停滞する場合はマイク経路の SNR を改善（PA LINE OUT 推奨） |
| 慣性 cap (10s) を超えても演奏が再開しない | 長休符 or 長フェルマータでの想定オーバー | `max_inertia_seconds` を 20〜30 に増やす。または cap 到達時に手動 → で trigger を進める |
| 慣性中の表示位置が実演奏より明らかにずれる | 慣性 rate 推定窓 (`inertia_history_frames=40` ≈3.7s) が rubato に追従しきれない | `inertia_history_frames` を 20 に下げる（応答性 ↑、滑らかさ ↓） |
| マイク経路の confidence が常に 0.2 以下 | ホール残響 or マイク距離 or ゲイン不足 | PA LINE OUT に切り替え、`mic=-20 dBFS 以上` を verbose ログで確認 |

## 診断ワークフロー

問題切り分けの順序：

1. **A. 同録音 file-input**: `--input-wav <リファレンスと同じ音源>` で 100% カバレッジ・confidence 0.95+ になるはず → OLTW 自体は OK
2. **B. 別演奏 file-input**: `--input-wav <別演奏>` で 96-100% カバレッジ目安。conf 0.3〜0.5 は仕様（chroma の差で margin が出にくい）
   - **テスト録音の選び方が保証範囲を決める**: プロ録音（別指揮者・スタジオ）で合格 = 最悪条件でもアルゴリズムが壊れていない確認。**当日ゲネプロ録音（同ホール・同日）で合格 = マイク経路に問題がなければ本番は動く**、という強い確信が得られる。B が通っても C が NG な場合の原因は専らマイク経路。
3. **C. マイク経由**: A/B が OK でこれが NG → マイク経路の SNR 問題が主因
   - PA ミキサーの LINE OUT 分岐 → USB オーディオ I/F に切り替える。内蔵マイクや客席後方マイクはホール残響で CENS が劣化するため最終手段。

`grep 'OLTW' verbose.log | head -50` で起動直後の挙動が追える。`mic=-20dBFS 以上` を確認。

## プロジェクト構成

「この作業をするならどのファイルか」という観点の逆引きは
[docs/architecture.md](docs/architecture.md) のコード地図にある。

```
audio_score_follower/
├── core/
│   ├── score_mapper.py       # 拍 ↔ 小節 (アウフタクト対応)
│   ├── slide_controller.py   # Playwright: 聴衆向け画面（Slides + 追随パネル）
│   ├── state_manager.py      # GUI 状態管理 (lock-in / inertia / mic level 等を atomic に保持)
│   ├── audio_level.py        # silence gate (マイク dBFS 監視)
│   ├── mic_effects_probe.py  # マイクの NC (ノイズ抑制) フィルター検出 (WinRT)
│   ├── cooldown_timer.py     # クールダウン + 手動 unmark
│   ├── feature_extractor.py  # CENS + onset 特徴抽出 (librosa)。オフライン/オンラインで唯一の経路
│   ├── reference_builder.py  # オフライン MrMsDTW + 先頭/末尾トリム検出
│   ├── oltw_follower.py      # Online DTW 本体 + lock-in / inertia / mismatch 検知
│   ├── warp_lookup.py        # ref_time ↔ score_time ↔ measure (双方向) + warp path 検証
│   ├── synth_locator.py      # FluidSynth / SoundFont の検出
│   ├── viz_feed.py           # --viz 用のスレッド安全なデータ供給層
│   └── follower_worker.py    # マイク (FollowerWorker) + ファイル (FileWorker) + loopback
├── ui/                       # Tkinter GUI シェル + 起動ランチャー + ビルド画面 + viz ウィンドウ
├── config/                   # config.json loader + oltw_kwargs デフォルト定義
├── cli/
│   ├── build_reference.py    # オフラインビルド CLI (asf-build)
│   └── follow.py             # ライブ追随 CLI (asf-follow)
├── launch_options.py         # 起動オプション検証 (CLI/ランチャー共通の純ロジック)
└── main.py                   # GUI エントリ + キーバインディング + silence-gate poll + trigger loop
tasks/
├── generate_score_wav.py     # XML → 合成 WAV (music21 → MIDI → FluidSynth)
└── eval_tracking.py          # 追従品質のヘッドレス計測
tests/                        # pytest
data/                         # gitignore
```

## ライセンス

MIT
