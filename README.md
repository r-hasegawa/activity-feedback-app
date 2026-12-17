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

## 背景画像

PDF の背景画像 (研究室の連絡先・ロゴ入り) はリポジトリに含めていない。
背景画像は次の順に探す。

1. アプリと同じフォルダの `backgrounds/` (配布したアプリに後から本物の画像を添える場合)
2. `assets/backgrounds/` (開発用。ここに置いてビルドするとアプリに同梱される)
3. `assets/placeholder/` (グラフや氏名が入る位置だけを示した仮の画像)

| ファイル | 使う場面 |
|---|---|
| `background_1.png` | 身体活動量・歩数とも推奨値を達成 |
| `background_2.png` | 身体活動量のみ達成 |
| `background_3.png` | どちらも未達成 |
| `background_4.png` | 歩数のみ達成 |
| `background_error.png` | 装着400分以上の日が1日もない |

大きさは 1〜4 が 4900×3674、error が 2625×3791。グラフの位置は `feedback_app/report/report.py` の
`GRAPH_POSITIONS` などで決まっていて、仮の画像は `tools/make_placeholders.py` でそこから作る。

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
| `feedback_app/report/` | 0補正・日ごとの集計・PDF 作成 |
| `feedback_app/pipeline.py` | 生データ → CSV → PDF |
| `feedback_app/gui.py` | 画面 |
| `tools/probe_tray.py` | USB 通信トレイの動作確認 |
| `tools/download.py` | 画面なしで抽出だけ行う |
| `tools/make_placeholders.py` | 仮の背景画像を作る |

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
本物の背景画像は入らないので、配るときはアプリと同じフォルダに `backgrounds/` を作って画像を入れる。
