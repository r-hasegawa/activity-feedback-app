"""サマリから個人向けフィードバックレポート (PDF) を作る。

背景画像 (assets/backgrounds/background_*.png) の決まった位置に4つのグラフと氏名を描く。
背景画像は公開リポジトリに含めないので、無ければ位置だけを示した仮の画像
(assets/placeholder/、tools/make_placeholders.py で作成) を使う。
  背景画像: 推奨値の達成状況で選ぶ
    1: 身体活動量・歩数とも達成 / 2: 身体活動量のみ / 3: どちらも未達成 / 4: 歩数のみ
    error: 装着400分以上の日が1日もない
"""
import io
from pathlib import Path

import matplotlib
matplotlib.use("Agg")  # 画面に出さずに画像として描く (Tk の GUI と干渉させない)
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.backends.backend_agg import FigureCanvasAgg
from PIL import Image, ImageDraw, ImageFont

FONT_FILE = "rounded-mplus-1c-black.ttf"


def background_path(assets_dir, name: str) -> Path:
    """背景画像を次の順に探す。

    1. アプリと同じフォルダの backgrounds/ (配布したアプリに後から本物の画像を添える場合)
    2. assets/backgrounds/ (開発用。アプリに同梱される)
    3. assets/placeholder/ (位置だけを示した仮の画像)
    """
    from .. import paths
    for folder in (paths.app_dir() / "backgrounds", Path(assets_dir) / "backgrounds"):
        if (folder / name).exists():
            return folder / name
    return Path(assets_dir) / "placeholder" / name

# 各グラフの配置 (背景画像の座標系での左上と右下: x1, y1, x2, y2)
#   0: 1週間の活動量と推奨値 / 1: 日ごとの Ex / 2: 歩数と推奨値 / 3: 日ごとの中高強度活動時間
GRAPH_POSITIONS = [
    (530, 700, 530 + 1080, 700 + 720),
    (2750, 650, 2750 + 1080, 650 + 720),
    (1300, 2000, 1300 + 1080, 2000 + 720),
    (2800, 2000, 2800 + 1080, 2000 + 720),
]
NAME_POSITION = (595, 150)
NAME_FONT_SIZE = 100
ERROR_NAME_POSITION = (540, 1080)  # 有効なデータが無いときの画像 (background_error.png)
ERROR_NAME_FONT_SIZE = 65
NOTE_POSITIONS = [(2950, 600 + 770), (3050, 1950 + 770)]  # 「*補正値です。」

# 抽出の閾値 (秒)
WEAR_TIME_MIN = 24000   # 400分未満の日は使わない
WEAR_TIME_FULL = 36000  # 600分未満の日は600分に換算する


def create_report(summary_df, name, age, output_pdf, assets_dir):
    """
    サマリデータを基に4つのグラフを作り、背景画像に配置して PDF で保存します。

    Args:
        summary_df: 1日1行のサマリ (0補正ありの場合は補正後の値を補正前の列名で渡す)
        name: 被験者氏名
        age: 被験者の年齢 (推奨値の基準に使う)
        output_pdf: 出力PDFファイルのパス
        assets_dir: 背景画像とフォントのあるフォルダ
    """
    image_path = assets_dir
    font_path = f'{assets_dir}/{FONT_FILE}'
    positions = GRAPH_POSITIONS

    # 抽出方針
    # 1. 400分(24000秒)未満の日付を除外する
    # 2. 600分以上、なければ400分以上で、連続した7日間があるか調べる
    # 3-1. [2.で連続した7日間がある場合] 最も装着時間の長い連続した7日間を抜粋
    # 3-2. [2.で連続した7日間がない場合] 最も装着時間の長い順に7日間を抜粋
    # 4. 400分(24000秒)以上600分(36000秒)未満のデータに対して、600分換算に変更
    # 5. [4.で7日間に満たない場合] 残りの日数をすべて平均値として7日間とする
    summary_df = extract_seven_days(summary_df, WEAR_TIME_MIN, WEAR_TIME_FULL)

    # 400分以上の日が1日もない場合
    if summary_df['装着時間(秒)'].isna().all():
        # 背景画像を開く
        background_image = Image.open(background_path(image_path, 'background_error.png'))

        # テキストを貼り付ける
        draw = ImageDraw.Draw(background_image)
        font = ImageFont.truetype(font_path, ERROR_NAME_FONT_SIZE)
        draw.text(ERROR_NAME_POSITION, name, fill="black", font=font, anchor='mm') # 中央寄せ

        # 結果をPDFで保存
        background_image.save(output_pdf, "PDF")
        return


    days_jp = {0: '月', 1: '火', 2: '水', 3: '木', 4: '金', 5: '土', 6: '日'}
    date = summary_df['日付'].apply(lambda d: d.strftime('%m/%d') + ' (' + days_jp[d.weekday()] + ')' if d.year >= 2000 else '推測値')
    date.reset_index(drop=True, inplace=True)  # インデックスの振り直し
    Sat=date.index[date.str.contains('土')].tolist()
    Sun=date.index[date.str.contains('日')].tolist()
    Mean=date.index[date.str.contains('推測値')].tolist()
    if "換算" in summary_df.columns:
        Conv=summary_df[summary_df["換算"] == 1].index.tolist()
        date[Conv] = date[Conv] + "*"
    else:
        Conv = []


    padding = ""
    for i in range(len(date)):
        if date[i] == '推測値':
            date[i] = f'{padding}推測値'
            padding = padding + " "


    text_data = [(name, NAME_POSITION, NAME_FONT_SIZE)]

    if age < 65:
        recommendation_text = "18〜64歳"
        recommendation_mets = 23.0
        recommendation_walk = 8000.0
    else:
        recommendation_text = "65歳以上"
        recommendation_mets = 15.0
        recommendation_walk = 6000.0

    # 達成度 (推奨値に対する割合 %)
    percent_mets = summary_df['合計Ex'].sum() / recommendation_mets * 100
    percent_walk = summary_df['歩数合計(歩)'].mean() / recommendation_walk * 100

    # 各グラフを個別に画像として保存
    graph_images = []

    #文字の大きさ
    fontsize_default = 20
    fm.fontManager.addfont(font_path)
    font_prop = fm.FontProperties(fname=font_path)

    for i in range(4):
        # グラフを作成
        plt.rcParams['font.size'] = fontsize_default
        plt.rcParams['font.family'] = font_prop.get_name()
        fig, ax = plt.subplots(facecolor='none')
        ax.set_facecolor('none')

        # それぞれのグラフの描画
        if i == 0:
            categories = ["あなたの\n1週間の活動量", f"{recommendation_text}の推奨値\n(厚生労働省)"]
            values = [summary_df['合計Ex'].sum(), recommendation_mets]
            # 基準値（推奨値）
            base_value = recommendation_mets
            ax.axhline(y=100, color='black', linestyle='--', zorder=1)
            # y軸の値をパーセンテージに変換
            values = [value / base_value * 100 for value in values]
            bars = ax.bar(categories, values, color='lightpink')
            bars[1].set_color('lightgray')
            # 棒グラフの中に数値と単位を表示
            y_max = ax.get_ylim()[1]
            for j, bar in enumerate(bars):
                height = bar.get_height()
                if height < y_max * 0.15:
                    text_height = height + y_max * 0.1
                else:
                    text_height = height / 2
                ax.text(
                    bar.get_x() + bar.get_width() / 2,  # 棒の中央に配置
                    text_height,  # 棒の高さの中間に配置
                    f'{values[j] * base_value / 100:.1f} \n[メッツ・時]',  # 数値に単位を追加
                    ha='center',  # 水平方向で中央揃え
                    va='center',  # 垂直方向で中央揃え
                    color='black',  # 文字色
                    fontsize=20  # フォントサイズ
                )
            if values[0] < values[1] * 2:
                plt.yticks(np.arange(0, 101, 25))
            elif values[1] * 2 < values[0] < values[1] * 4:
                plt.yticks(np.arange(0, 101, 50)) 
            else:
                plt.yticks(np.arange(0, 101, 100)) 
        elif i == 1:
            bars_walk = ax.bar(date, summary_df['歩行Ex'],
                tick_label=date, align="center",
                color="cornflowerblue")
            bars_life = ax.bar(date, summary_df['生活活動Ex'],
                tick_label=date, align="center",
                color="darkorange", bottom=summary_df['歩行Ex'])
            # 棒グラフの中に数値と単位を表示
            for bar in bars_walk:
                height = bar.get_height()
                ax.text(
                    bar.get_x() + bar.get_width() / 2,  # 棒の中央に配置
                    height / 2,  # 棒の高さの中間に配置
                    f'{height:.1f}',  # 数値に単位を追加
                    ha='center',  # 水平方向で中央揃え
                    va='center',  # 垂直方向で中央揃え
                    color='black',  # 文字色
                    fontsize=20  # フォントサイズ
                )
            y_max = ax.get_ylim()[1]
            for  bar, bar2 in zip(bars_life, bars_walk):
                height = bar.get_height()
                if height < y_max * 0.1:
                    ax.text(
                        bar.get_x() + bar.get_width() / 2,  # 棒の中央に配置
                        height + bar2.get_height() + y_max * 0.1,  # 棒の上部に配置
                        f'{height:.1f}',  # 数値に単位を追加
                        ha='center',  # 水平方向で中央揃え
                        va='center',  # 垂直方向で中央揃え
                        color='black',  # 文字色
                        fontsize=20  # フォントサイズ
                    )
                else:
                    ax.text(
                        bar.get_x() + bar.get_width() / 2,  # 棒の中央に配置
                        height / 2 + bar2.get_height(),  # 棒の高さの中間に配置
                        f'{height:.1f}',  # 数値に単位を追加
                        ha='center',  # 水平方向で中央揃え
                        va='center',  # 垂直方向で中央揃え
                        color='black',  # 文字色
                        fontsize=20  # フォントサイズ
                    )
            plt.xticks(np.arange(len(date))-0.2, labels=date, rotation=70)
            for sat in Sat:
                plt.gca().get_xticklabels()[sat].set_color('mediumblue')
            for sun in Sun:
                plt.gca().get_xticklabels()[sun].set_color('crimson')
            for mean_x in Mean:
                bars_life[mean_x].set_color('gray')
                bars_walk[mean_x].set_color('lightgray')
            for conv in Conv:
                bars_life[conv].set_color('gray')
                bars_walk[conv].set_color('lightgray')
            ax.set_xticklabels([t.get_text() for t in ax.get_xticklabels()])
        elif i == 2:
            categories = ["あなたの\n歩数(1日平均)", f"{recommendation_text}の推奨値\n(厚生労働省)"]
            values = [summary_df['歩数合計(歩)'].mean(), recommendation_walk]
            # 基準値（推奨値）
            base_value = recommendation_walk
            ax.axhline(y=100, color='black', linestyle='--', zorder=1)
            # y軸の値をパーセンテージに変換
            values = [value / base_value * 100 for value in values]
            bars = ax.bar(categories, values, color='lightpink')
            bars[1].set_color('lightgray')
            # 棒グラフの中に数値と単位を表示
            y_max = ax.get_ylim()[1]
            for j, bar in enumerate(bars):
                height = bar.get_height()
                if height < y_max * 0.1:
                    text_height = height + y_max * 0.1
                else:
                    text_height = height / 2
                ax.text(
                    bar.get_x() + bar.get_width() / 2,  # 棒の中央に配置
                    text_height,  # 棒の高さの中間に配置
                    f'{int(values[j] * base_value / 100)} 歩',  # 数値に単位を追加
                    ha='center',  # 水平方向で中央揃え
                    va='center',  # 垂直方向で中央揃え
                    color='black',  # 文字色
                    fontsize=20  # フォントサイズ
                )
            plt.yticks(np.arange(0, 101, 25))
        elif i == 3:
            bars_mpa = ax.bar(date, summary_df['MPA(秒)']/60,
                tick_label=date, align="center",
                color="#ff99cc")
            bars_vpa = ax.bar(date, summary_df['VPA(秒)']/60,
                tick_label=date, align="center",
                color="red", bottom=summary_df['MPA(秒)']/60)
            ax.axhline(y=22, color='black', linestyle='--')
            plt.xticks(np.arange(len(date))-0.2, labels=date, rotation=70)
            for sat in Sat:
                plt.gca().get_xticklabels()[sat].set_color('mediumblue')
            for sun in Sun:
                plt.gca().get_xticklabels()[sun].set_color('crimson')
            for mean_x in Mean:
                bars_vpa[mean_x].set_color('gray')
                bars_mpa[mean_x].set_color('lightgray')
            for conv in Conv:
                bars_vpa[conv].set_color('gray')
                bars_mpa[conv].set_color('lightgray')
        else:
            pass

        plt.gca().spines['right'].set_visible(False)
        plt.gca().spines['top'].set_visible(False)
        plt.tight_layout()

        # グラフを画像に変換
        canvas = FigureCanvasAgg(fig)
        canvas.draw()
        buf = io.BytesIO()
        canvas.print_png(buf)
        buf.seek(0)
        graph_images.append(Image.open(buf).convert("RGBA"))

        # メモリ解放
        plt.close(fig)


    # 背景画像を開く
    if percent_mets >= 100:
        if percent_walk >= 100:
            background_image_path = background_path(image_path, 'background_1.png') # 両方達成
        else:
            background_image_path = background_path(image_path, 'background_2.png') # 身体活動量のみ達成
    else:
        if percent_walk >= 100:
            background_image_path = background_path(image_path, 'background_4.png') # 歩数のみ達成
        else:
            background_image_path = background_path(image_path, 'background_3.png') # 両方達成せず
    background_image = Image.open(background_image_path)

    # グラフ画像を背景画像に貼り付ける
    for i, (graph_image, pos) in enumerate(zip(graph_images, positions)):
        # グラフ画像のサイズを指定された位置に合わせてリサイズ
        graph_image_resized = graph_image.resize((pos[2] - pos[0], pos[3] - pos[1]))
        # 背景画像に貼り付ける（マスクで透明部分を除外）
        background_image.paste(graph_image_resized, box=pos, mask=graph_image_resized)


    # テキストを貼り付ける
    draw = ImageDraw.Draw(background_image)
    for text, position, size in text_data:
        # フォントの設定 (フォントパスとサイズを指定)
        font_size = size  # フォントサイズ
        font = ImageFont.truetype(font_path, font_size)
        draw.text(position, text, fill="black", font=font, anchor='mm')

    # 換算値に関するテキストを貼り付ける
    if "換算" in summary_df.columns:
        font_size = 30  # フォントサイズ
        font = ImageFont.truetype(font_path, font_size)
        for position in NOTE_POSITIONS:
            draw.text(position, '*補正値です。', fill="black", font=font, align="left")


    # 結果をPDFで保存
    background_image.save(output_pdf, "PDF", dpi=(350, 350))


# 条件に基づいて7日間を抽出
def extract_seven_days(summary_df, th1, th2):
    # 1. 400分(24000秒)未満の日付を除外したデータと600分(24000秒)未満の日付を除外したデータを作成
    filtered_df_th1 = summary_df[summary_df['装着時間(秒)'] >= th1].reset_index(drop=True)
    filtered_df_th2 = summary_df[summary_df['装着時間(秒)'] >= th2].reset_index(drop=True)
    
    # 2.1 400分(24000秒)以上で連続した7日間の合計装着時間が最も長い期間を探す
    max_sum = 0
    best_7_days = pd.DataFrame()
    for i in range(len(filtered_df_th2) - 6):  # 連続した7日間を取り出せる範囲までループ
        week_df = filtered_df_th2.iloc[i:i + 7]  # 連続する7日間をスライス
        if (week_df['日付'].diff().dropna() == pd.Timedelta(days=1)).all():  # 7日間が連続しているか確認
            week_sum = week_df['装着時間(秒)'].sum()
            if week_sum > max_sum:  # 合計装着時間が最大の7日間を記録
                max_sum = week_sum
                best_7_days = week_df

    # 2.2 2.1で見つからなかった場合は400分(24000秒)以上で連続した7日間の合計装着時間が最も長い期間を探す
    if best_7_days.empty:
        max_sum = 0
        best_7_days = pd.DataFrame()
        for i in range(len(filtered_df_th1) - 6):  # 連続した7日間を取り出せる範囲までループ
            week_df = filtered_df_th1.iloc[i:i + 7]  # 連続する7日間をスライス
            if (week_df['日付'].diff().dropna() == pd.Timedelta(days=1)).all():  # 7日間が連続しているか確認
                week_sum = week_df['装着時間(秒)'].sum()
                if week_sum > max_sum:  # 合計装着時間が最大の7日間を記録
                    max_sum = week_sum
                    best_7_days = week_df

    # 3. 7日間の抜粋
    if best_7_days.empty:
        # 3-2. 最も装着時間の長い順に7日間を抜粋(400分以上も含む)
        top_7_days = filtered_df_th1.nlargest(7, '装着時間(秒)')
    else:
        # 3-1. 装着時間が閾値を超えたのが連続した7日間で、その中でも合計時間が最も長い7日間を抜粋
        top_7_days = best_7_days

    # 日付でソートして戻す
    top_7_days = top_7_days.sort_values('日付').reset_index(drop=True)


    # 4. 第一閾値以上、第二閾値以下の装着時間の場合、
    for index, row in top_7_days.iterrows():
        if th1 <= row['装着時間(秒)'] < th2:
            # 条件に合致する場合の値変更
            ratio = float(th2/row['装着時間(秒)'])
            top_7_days.at[index, '装着時間(秒)'] = int(top_7_days.at[index, '装着時間(秒)'] * ratio)
            top_7_days.at[index, '歩数合計(歩)'] = int(top_7_days.at[index, '歩数合計(歩)'] * ratio)
            top_7_days.at[index, '歩行Ex'] = top_7_days.at[index, '歩行Ex'] * ratio
            top_7_days.at[index, '生活活動Ex'] = top_7_days.at[index, '生活活動Ex'] * ratio
            top_7_days.at[index, '合計Ex'] = top_7_days.at[index, '合計Ex'] * ratio
            top_7_days.at[index, 'MPA(秒)'] = int(top_7_days.at[index, 'MPA(秒)'] * ratio)
            top_7_days.at[index, 'VPA(秒)'] = int(top_7_days.at[index, 'VPA(秒)'] * ratio)
            top_7_days.at[index, '換算'] = 1

        
    # 5. 7日間に満たない場合、残りの日数をすべて平均値として7日間とする
    if 1 <= len(top_7_days) < 7:
        mean_row = pd.DataFrame({
            '日付':  [pd.Timestamp('1990-01-01')],
            '装着時間(秒)': [int(top_7_days['装着時間(秒)'].mean())],
            '歩数合計(歩)': [int(top_7_days['歩数合計(歩)'].mean())],
            '歩行Ex': [top_7_days['歩行Ex'].mean()],
            '生活活動Ex': [top_7_days['生活活動Ex'].mean()],
            '合計Ex': [top_7_days['合計Ex'].mean()],
            'MPA(秒)': [int(top_7_days['MPA(秒)'].mean())],
            'VPA(秒)': [int(top_7_days['VPA(秒)'].mean())],
        })
        # 残りの日数分を平均値行で埋める
        while len(top_7_days) < 7:
            top_7_days = pd.concat([top_7_days, mean_row], ignore_index=True)
            mean_row['日付'] = mean_row['日付'] + pd.Timedelta(days=7)
        

        
    return top_7_days
