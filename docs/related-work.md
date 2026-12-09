# 先行研究との比較

このシステムと同じ発想の先行研究と、何が同じで何が違うかの記録。
「この方式は新しいか」「その問題は先行研究でどう扱われたか」を判断するときに読む。
自システムの数値は [calibration.md](calibration.md)、捨てた案は [experiments.md](experiments.md) が正本。

## Arzt ら「Artificial Intelligence in the Concertgebouw」(IJCAI 2015)

- 文献: A. Arzt, H. Frostel, T. Gadermaier, M. Gasser, M. Grachten, G. Widmer. *Artificial Intelligence in the Concertgebouw*. Proc. IJCAI 2015, pp. 2424–2429. <https://ijcai.org/proceedings/2015/0343.pdf>
- 関連: A. Arzt, G. Widmer. *Real-time Music Tracking using Multiple Performances as a Reference*. Proc. ISMIR 2015. <https://archives.ismir.net/ismir2015/paper/000150.pdf>
- 背景: EU FP7 プロジェクト **PHENICX**（2013–2016、契約番号 601166。UPF MTG・TU Delft・JKU/OFAI・ロイヤル・コンセルトヘボウ管弦楽団・VideoDock）の実演。<https://cordis.europa.eu/project/id/601166>

### 何をしたか

- **実演**: 2015-02-07、コンセルトヘボウ。ロイヤル・コンセルトヘボウ管弦楽団／ビシュコフ指揮、R. シュトラウス《アルプス交響曲》（1154 小節、約 50 分休憩なし）。演奏曲はこの 1 曲のみ
- **収音と配信**: 指揮者の数メートル上に AB 方式のマイク 2 本。控室のノート PC で追随し、WiFi で客席後方の試験聴衆（約 30 人）のタブレットへ送り、**用意しておいた可視化を適切なタイミングで発火**
- **聴衆向け表示**（聴衆が 3 種から選択）: 楽譜（現在小節のハイライト＋自動ページめくり）／解説テキスト／交響曲の物語を描く映像。UI と可視化は VideoDock
- **楽譜の表現**: MIDI は誤り・欠落で使えず、OMR も実用にならず、合成音はオーケストラでは実演奏と乖離すると判断。**Jansons/RCO (2007) の録音を楽譜の代わりにして**全小節の小節頭を手で注釈（約 12 時間）。テキスト・映像もこの小節時刻に紐づけた
- **特徴量**: onset 強調特徴＋和声（半音スケール）特徴の組み合わせ
- **追随**: On-line DTW (Dixon 2005)＋backward-forward strategy（過去の判断を見直して現在位置を補正）＋簡単なテンポモデル（リファレンスを動的に伸縮）
- **安全網（マルチエージェント）**: 7 本の録音をそれぞれリファレンスにした追随器を独立に並列実行し、**位置の中央値**を出力。手注釈は 1 本だけで、残り 6 本は録音同士のオフライン自動アライメントで小節位置を得た。7 本中 3 本が見失っても成立する

### 結果（論文の報告値）

| 指標 | 単一追随器 | マルチエージェント |
|---|---|---|
| 小節頭の誤差 ≤ 0.25 秒の割合 | 78.25% | 81.80% |
| 小節頭の誤差 ≤ 1 秒の割合 | 97.49% | 98.01% |
| 誤差の中央値 | 0.11 秒 | 0.10 秒 |
| 最大誤差 | 5.33 秒 | 5.38 秒 |

- 本番で大きな破綻なし。ただし冒頭の **弱音で単調な部分（14 小節付近）で追随器が「待って」しまい**、約 5 小節にわたり約 1 小節遅れた（最大誤差は 24 小節）。同じパターンの過去の位置に合わせにいくのが原因と分析している
- 今後の課題として、弱音部（特徴量の追加・テンポモデルの強化）、反復の有無などの構造差、オペラ字幕への応用を挙げている

## このシステムとの対応

| 要素 | Arzt ら 2015 | audio-score-follower |
|---|---|---|
| リファレンス | 楽譜と対応付けた実演奏録音（7 本） | 楽譜と対応付けた実演奏録音（1 本）（→ [architecture.md](architecture.md#このプロジェクトのコア発想)） |
| リファレンスと楽譜の対応付け | 1 本は手注釈、6 本は録音同士の自動アライメント | 楽譜の合成音と録音を MrMsDTW で自動対応付け（→ [offline-build.md](offline-build.md)） |
| 特徴量 | onset 強調＋半音スケールの和声 | CENS＋spectral-flux onset の融合コスト（→ [features.md](features.md)） |
| 追随 | OLTW＋backward-forward＋テンポモデル | OLTW＋lock-in／慣性／DP リセット／mismatch 検知の状態機械（→ [oltw.md](oltw.md)） |
| 見失いへの対策 | 複数リファレンスの中央値 | 単一リファレンス。stuck/rapid reset、mismatch 検知＋有界前方 probe、表示スルー |
| 出力 | 小節に紐づけた可視化をタブレットへ配信 | 指定小節で Google Slides のページ送り／シーン動画の再生 |
| 発火の抑止 | 記述なし | confidence 床・mismatch 中の抑止・小節単位クールダウン（→ [architecture.md](architecture.md#トリガーシステム)） |
| 人の介入 | 記述なし | 操作者の → / ← による seek と発火の取り消し、手動スタート |

### 読み取れること

- **中心の発想は先行研究と同じ**。「合成音ではオーケストラの実音と乖離するので、録音を楽譜の代わりにする」という判断理由まで一致している。新しさを主張できる部分ではない
- **弱音部の停滞は先行研究でも未解決の問題**。このシステムは低 confidence で自動的に慣性へ入れる案を試して捨て（→ [experiments.md](experiments.md#低-conf-自動-inertia-入り)）、弱音は DP にそのまま追わせ、残るずれは mismatch 検知と操作者の手動補正で扱う方針を取っている
- **複数リファレンスの中央値は未検討**。論文では頑健性が上がり精度もわずかに改善したが、別演奏の録音を複数揃えて楽譜と対応付けるコストがかかる。試す場合は、結果を [experiments.md](experiments.md) に記録すること
