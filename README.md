# 活動量計 フィードバック作成 (新規アプリ)

活動量計を USB 通信トレイに置いてボタンを押すと、
データを抽出してフィードバック PDF を作る。Windows / Mac 両対応 (Python)。

## 動かし方

```sh
python3 -m venv venv
venv/bin/pip install -r requirements.txt     # Windows は venv\Scripts\pip
venv/bin/python main.py
```

- 対象者の 氏名・生年月日・性別・身長・体重 を入れて「活動量計から抽出して PDF を作成」
- 保存済みの生データ (rawData/*.csv) からも「保存済みの生データから作成」で作れる

## レポートのテンプレート

PDF の見た目は「テンプレート」で決まる。事業者ごとにテンプレートのフォルダを作り、画面の
「レポートのテンプレート」で選ぶ (前回選んだものを覚えておく)。

**テンプレートの作成ツール**: https://r-hasegawa.github.io/activity-feedback-app/
(ブラウザで開くだけで使える。画像などはパソコンの外に送らない。中身は `docs/index.html`)。
部品をドラッグで配置し、「保存 (zip)」した zip をアプリと同じフォルダの `templates/` に入れると、
アプリが自動で展開して選択肢に出す。zip を新しくすれば展開し直す。

テンプレートは次の場所から探す (同じフォルダ名なら先のものを使う)。

1. アプリと同じフォルダの `templates/` (事業者ごとのテンプレート。リポジトリには含めない)
2. `assets/templates/` (アプリ同梱の見本 `sample`)

フォルダの中身:

```
templates/事業者名/
├── template.json   レイアウトと文章
├── images/         ロゴ・イラスト・背景画像 (任意)
└── fonts/          使いたいフォント (任意。無ければアプリ同梱の丸ゴシック)
```

`template.json` では、用紙の大きさ・向き (A3 / A4 / A5 / B4 / B5 / Letter、または mm で指定) と、
紙の上に置く部品を mm 単位で書く。部品は 文章・画像・四角形・グラフ (4 種類) の 4 つ。
どの部品にも「推奨値を達成したときだけ出す」などの表示する条件を付けられる。
有効なデータが 1 日も無い人向けのページ (`no_data`) は、別の用紙で作れる。
書き方の詳細は `feedback_app/report/template.py` の先頭にある。

| 表示する条件 (`when`) | 意味 |
|---|---|
| `ex_achieved` | 身体活動量が推奨値を達成 |
| `steps_achieved` | 歩数が推奨値を達成 |
| `both_achieved` | 両方達成 |
| `senior` | 65歳以上 |
| `has_converted` | 装着時間を換算した日がある |
| `has_estimated` | 7日に足りず推測値の日がある |

先頭に `!` を付けると「〜でないとき」になる (例: `"!ex_achieved"`)。

文章には `{name}` (氏名)、`{age}`、`{ex_week}`、`{steps_avg}`、`{period_start}`、`{period_end}` などを差し込める。

**試し刷り**: 画面の「試し刷り」ボタンを押すと、架空のデータで、表示が変わるすべての場合
(両方達成・片方だけ・未達成・65歳以上・データなし) の PDF を `output/preview/` に作る。
印刷の余白 (`margin`、mm) にかかる部品があれば、ログに注意を出す。
位置合わせには、10mm の目盛りと余白の線を重ねた PDF が使える。

```sh
venv/bin/python tools/preview_template.py templates/事業者名 --guides
```

## 出力 (output/)

| 場所 | 中身 |
|---|---|
| `rawData/` | 抽出した生データ。控えとして全部残す |
| `[氏名]_[開始日]/csv/` | CSV (サマリ・10秒METs・1分METs) |
| `[氏名]_[開始日]/[ID]_summary.csv` | 日ごとの集計 |
| `[氏名]_[開始日]/[氏名].pdf` | フィードバックレポート |
| `logs/` | 動作ログ (要点のみ。抽出に失敗したときは直近 20 回分の送受信も記録) |

## 構成

| ファイル | 役割 |
|---|---|
| `feedback_app/device.py` | USB 通信トレイとの通信・データ抽出 |
| `feedback_app/rawdata.py` | 生データの保存・読み込み・時刻順への変換 |
| `feedback_app/export.py` | CSV 作成 |
| `feedback_app/report/` | 0補正・日ごとの集計・7日間の選び方 (`feedback_data.py`)・グラフ (`charts.py`)・テンプレートから PDF 作成 (`template.py`)・試し刷り (`preview.py`) |
| `feedback_app/pipeline.py` | 生データ → CSV → PDF |
| `feedback_app/gui.py` | 画面 |
| `tools/probe_tray.py` | USB 通信トレイの動作確認 |
| `tools/download.py` | 画面なしで抽出だけ行う |
| `tools/preview_template.py` | テンプレートの試し刷り (画面なし) |

## テスト

```sh
venv/bin/python -m pytest tests
```

1分 METs の計算を参照データと照合するテストは、10秒・1分の METs CSV が入ったフォルダを
環境変数 `FEEDBACK_REFERENCE_DATA` で指定したときだけ動く。

## アプリにまとめる

```sh
venv/bin/pyinstaller --noconfirm FeedbackApp.spec   # Mac → dist/FeedbackApp.app, Windows → dist/FeedbackApp.exe
```

GitHub でも作れる: Actions タブ →「アプリのビルド」→ Run workflow。終わった実行のページの Artifacts から
`FeedbackApp-windows` (.exe) と `FeedbackApp-mac` (.app の zip) をダウンロードする。
アプリに入っているのは見本のテンプレートだけなので、配るときはアプリと同じフォルダに
`templates/` を作って、事業者のテンプレートのフォルダを入れる。
