# 活動量計 フィードバック作成 (新規アプリ)

活動量計を USB 通信トレイに置いてボタンを押すと、
データを抽出してフィードバック PDF を作る。Windows / Mac 両対応 (Python)。

## 動かし方

```sh
python3 -m venv venv
venv/bin/pip install -r requirements.txt     # Windows は venv\Scripts\pip
venv/bin/python main.py
```

画面は 3 つのタブに分かれている。

### 1人ずつ
- 対象者の 氏名・生年月日・性別・身長・体重 を入れて「活動量計から抽出して PDF を作成」
- 保存済みの生データ (rawData/*.csv) からも「保存済みの生データから作成」で作れる

### まとめて作成
名簿の全員分を、通信トレイに置かれた順にどんどん抽出して PDF を作る。USB 通信トレイは複数台つなげられ、
台数分を同時に抽出する (1日分で約 22 秒。2週間分なら1台あたり約 5 分)。

1. 「名簿を開く…」で名簿 (CSV) を開く
2. センサをトレイに置く → シリアル番号 → センサ台帳で管理番号 → 名簿の人、とたどって自動で抽出・PDF 作成
3. 終わったトレイは「取り外してください」になる (音が鳴る)。外して次のセンサを置く

- 表で、全員の状態 (まだ / 抽出中 / 完了 / 要対応) が分かる。抽出に失敗したら、置き直せばやり直す
- トレイの反応がおかしいときは「通信トレイをつなぎ直す」(抽出中は押せない)。それでも直らなければ USB ケーブルを抜き差しする
- 台帳に無いセンサも抽出だけは行い「未割り当て」として残す。表でダブルクリックして管理番号を入れると、
  台帳に登録してその人の PDF を作る (完了済みの人の番号なら、作り直すか確認する)
- 抽出済みの人のセンサを置いても抽出しない (やり直すときは表で選んで「再抽出」)
- 進み具合は記録してあるので、アプリを閉じても同じ名簿を開けば続きから。
  記録には氏名と生年月日も残しており、同じファイル名でも同じ管理番号に別の人が書かれていれば、
  その人たちを一覧で示して「違う人の記録だけ消して『まだ』から始める」か「やめる」かを選べる
- 出力: `output/まとめて作成/[名簿の名前]/PDF/[管理番号]_[氏名].pdf` (全員分)。一人ずつの CSV もその横に

名簿の1行目は `管理番号,氏名,ID,生年月日,性別,身長,体重`。
管理番号はセンサに貼ったシールの番号 (数字。001 と 1 は同じ)、生年月日は YYYY/MM/DD、性別は 男性 / 女性。
Excel の「CSV」でも「CSV UTF-8」でも読める。「空の名簿を保存…」でひな形 (Shift_JIS) を作れる。

### センサの登録
センサをトレイに置くとシリアル番号を読み取る (数秒) ので、シールの管理番号を入力して Enter。
対応表はアプリと同じフォルダの `sensors.csv` (センサ台帳。どの名簿でも共通) に保存する。
番号を変えるときは、表でセンサを選んで「番号を変更…」(トレイに置かなくてよい)。その番号を使っていた別のセンサは
未登録に戻る。配っている途中で変えると別の人のデータとして PDF ができるおそれがあるので、全員の抽出が終わってから変える。

### 測定開始

活動量計を通信トレイに置くと、時計をこのパソコンの時刻に合わせて測定を開始する (数秒。2台同時に使える)。

- 記録方式は「45 日で計測を止める」(初期値) か「45 日を過ぎたら古い順に消して続ける」。本体の表示は時刻・歩数・METs
- 書き込むと、活動量計の中の前のデータは読めなくなる。このアプリでまだ抽出していない (`output/rawData/` に無い) データが入っているものは、書き込まずに止める。消してよい場合だけ「抽出していないデータがあっても開始する」にチェックを入れる
- 毎時 59 分 49 秒〜0 分は、時刻の切り替わりを避けて少し待ってから書き込む

### レポートの名前と印刷 (どのタブでも共通)
- 名前: 「氏名」か「ID」を選ぶ。「ID」にすると、テンプレートの `{name}` の所に氏名の代わりに ID を印字する
  (ファイル名や表は氏名のまま)。ID が空の人は PDF を作らずに知らせる
- プリンタ・部数を選び、「作ったらすぐ印刷」にすると PDF ができるたびに印刷する
  (まとめて作成では抽出が終わった順。「全員の PDF を作り直す」で作り直した分は印刷しない)。
  まとめて作成では、表で選んだ人や完了した全員 (管理番号順) を後から印刷することもできる
- 印刷の画面は出さない。用紙の大きさと向きは PDF に合わせ、印刷できる範囲に収まるように縮める。
  カラー/白黒・両面などは、プリンタ側の既定値になる
  (Mac は lp コマンド、Windows は PDF を画像にして Windows の印刷の仕組みで送る)

## レポートのテンプレート

PDF の見た目は「テンプレート」で決まる。事業者ごとにテンプレートのフォルダを作り、画面の
「レポートのテンプレート」で選ぶ (前回選んだものを覚えておく)。

**テンプレートの作成ツール**: https://activity-feedback.onrender.com/
(ブラウザで開くだけで使える。画像などはパソコンの外に送らない。中身は `docs/index.html`。
Render の Static Site で `docs/` だけを公開していて、`docs/` を変えて push すると自動で公開し直す)。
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
| `[氏名]_[開始日]/csv/` | CSV (サマリ・10秒METs・1分METs・時間別の歩数/カロリー/エクササイズ) |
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
| `feedback_app/tray_watch.py` | 通信トレイ1台ごとの見張り (置かれたら抽出、外されたら次へ。抜き差しに追従) |
| `feedback_app/sensors.py` | センサ台帳 (管理番号 ↔ シリアル番号) |
| `feedback_app/roster.py` | 名簿 (CSV) の読み込み |
| `feedback_app/batch.py` | まとめて作成の進み具合と PDF 作成 |
| `feedback_app/printing.py` | プリンタの一覧と印刷 (Mac / Windows) |
| `feedback_app/gui.py` / `gui_multi.py` | 画面 (1人ずつ / まとめて作成・センサの登録) |
| `feedback_app/selfcheck.py` | ビルドしたアプリの確かめ (`FeedbackApp --self-check フォルダ`。GitHub のビルドで使う) |
| `tools/probe_tray.py` | USB 通信トレイの動作確認 |
| `tools/probe_multi.py` | つながっている全トレイで同時に抽出する確認 |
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
`FeedbackApp-windows` (.exe) と `FeedbackApp-mac` (.app の zip) をダウンロードする (ログインが必要・90日で消える)。

Run workflow のときに「Releases に置く版」へ `v1.0.0` のような版を入れると、Windows と Mac の両方が
できてから Releases にも置く。こちらはログインなしでダウンロードでき、消えない。いつも最新を取れる URL:
- Windows: `https://github.com/r-hasegawa/activity-feedback-app/releases/latest/download/FeedbackApp-windows.exe`
- Mac: `https://github.com/r-hasegawa/activity-feedback-app/releases/latest/download/FeedbackApp-mac.zip`
アプリのバージョンは、ウィンドウのタイトルとログの起動の行 (`start v1.0.4 …`) に出る。Releases に置かない
ビルドは「開発版 (commit の先頭 7 文字)」、手元で `main.py` から動かすと「開発版」。

アプリに入っているのは見本のテンプレートだけなので、配るときはアプリと同じフォルダに
`templates/` を作って、事業者のテンプレートのフォルダを入れる。
