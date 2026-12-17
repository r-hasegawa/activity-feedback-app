"""0補正: 装着しているのに活動強度0と記録された区間を推定して補正する。

1分METs データを使って
  1. optimTh    : その日の0の割合から閾値を決める
  2. zeroProb   : 前後60分で値が出現する割合が閾値以上なら 0→1 に補正
  3. zeroConsec : 0が10分以上続く区間は非装着とみなす
  4. zeroSynth  : 2 の結果のうち 3 に当たる区間を 0 に戻す
の順で処理し、結果を10秒単位に引き伸ばして10秒METsデータに当てはめる。
"""
import numpy as np
import pandas as pd

from .csvio import read_mets_csv


def optimTh(data_array):
    
    i = 0
    while i<len(data_array):
        tmets = data_array[i]
        i += 1
        if tmets != 0:
            break
    i = i - 1
    j = 1439 
    while j>=0:
        tmets = data_array[j]
        j -= 1    
        if tmets != 0:
            break
    j = j + 1

    # 全部0の場合
    if i == 1439 and j == 0:
        return 1.0

    trackingdata = data_array[i:j]
    zeronum = len(trackingdata)-np.count_nonzero(trackingdata)
    active = np.where(trackingdata > 1.5)
    numsed = len(trackingdata) -  len(active)
    # numsedが0の場合
    if numsed == 0:
        return 1.0
    zeroRatio_original = zeronum/numsed
    coef = -0.669  #回帰係数
    intercept = 0.684 #切片(誤差)
    
    optim_thlethold = coef*zeroRatio_original+intercept
    
    return optim_thlethold


def zeroProb(data_array,define_range,ratio,visualize):
    judge_1 = np.zeros((1440,1440))
    judge_2 = np.zeros((1440,1440))
    judge_1[:,:] = np.nan
    judge_2[:,:] = np.nan
    i = 0
    while i<len(data_array): 
    #breakまで無限ループの繰り返し
        tmets = data_array[i]
        #print(i)
        i += 1  # i = i+ 1 に同じ
        if tmets != 0: # tmets が0と異なる場合
            break
        #ここで記録される[i]は最初に[0]以外の数字が出てくるフレーム数
    i = i - 1
    
    j = 1439 
    while j>=0:
        tmets = data_array[j]
        #print(j)
        j -= 1    
        if tmets != 0:
            break
        #ここで記録される[j]は最後に[0]以外の数字が出てくるフレーム数
    j = j + 1

    # 全部0の場合
    if i == 1439 and j == 0:
        return np.zeros(1440)
    
    for a in range(i,j+1):        
        
        if a > j-define_range:
            if a == j:
                hourdata = data_array[a]
                nonzeronum = np.count_nonzero(hourdata)
                xx = 1.0
                judge_1[a,a] = xx
            else:
                hourdata = data_array[a:j+1]
                nonzeronum = np.count_nonzero(hourdata)
                xx = nonzeronum/len(hourdata)
                judge_1[a,a:j+1] = xx
              
        else:
            hourdata = data_array[a:a+define_range]
            nonzeronum = np.count_nonzero(hourdata)
            xx = nonzeronum/len(hourdata)
            judge_1[a,a:a+(define_range)] = xx
             
    for a in reversed(range(i,j+1)):     
        if a - define_range < i:
            if a == i:
                hourdata = data_array[a:a+1]
                nonzeronum = np.count_nonzero(hourdata)
                xx = 1.0
                judge_2[a,a] = xx
            else:
                hourdata = data_array[i:a+1]
                nonzeronum = np.count_nonzero(hourdata)
                xx = nonzeronum/len(hourdata)
                judge_2[a,i:a+1] = xx
        else:
            hourdata = data_array[a+1-define_range:a+1]
            nonzeronum = np.count_nonzero(hourdata)
            xx = nonzeronum/len(hourdata)
            judge_2[a,a+1-define_range:a+1] = xx
        # print(a, len(hourdata), xx)
        # print(a, xx)
            
    
    out1 = np.zeros((1440,1))
    out2 = np.zeros((1440,1))
    r_wear = np.zeros((1440,1))
    corrected_prob = []
    init_zeros = np.zeros(i)
    corrected_prob = np.append(corrected_prob,init_zeros)

    for a in range(i,j+1):
        eachtime1 = judge_1[:,a]
        mean_judge1 = np.nanmean(eachtime1)
        out1[a] = mean_judge1
        eachtime2 = judge_2[:,a]
        mean_judge2 = np.nanmean(eachtime2)
        out2[a] = mean_judge2    
        r_wear[a] = np.mean([mean_judge1,mean_judge2])
        
        if r_wear[a] >= ratio:#閾値よりも高い場合
            if data_array[a] == 0:#閾値よりも高いというif文の中で、その時のdata_1minが[0]だったら
               corrected_prob = np.append(corrected_prob,1)#[1]で埋める（本当は補間でもいい）
            else:#閾値よりも高い中で、その時のdata_1minが[0]でない（計測できている）
                corrected_prob = np.append(corrected_prob,data_array[a])#元々のdata_1minの値が採用される
        else:
            corrected_prob = np.append(corrected_prob,0)#閾値よりも低い（非着用区間と判断）場合 
   
    fin_zeros = np.zeros(1440-(j+1))
    corrected_prob = np.append(corrected_prob,fin_zeros)

    return corrected_prob


def zeroConsec(data_array):

    frame_len=len(data_array)
    label= np.zeros((frame_len,))
    label[data_array > 0] = 1
    label[data_array == 0] = 0
    label_count = np.empty(0)

    for j in range(len(label)):
        if j == 0:
            label_count = np.append(label_count,1)
        else:
            param = label[j]+label[j-1]
            if param == 0:
                indata = label_count[j-1]+1
                label_count = np.append(label_count,indata)
            else:
                label_count = np.append(label_count,1)


    zero_count = np.empty(0)
    for j in range(len(label_count)-1):
        diff = label_count[j] - label_count[j+1]+1
        zero_count = np.append(zero_count,diff)   
    zero_count = np.append(zero_count,label_count[-1])

    corrected_consec_binary = np.ones((frame_len))
    over_th_idx = np.array(np.where(zero_count >=10))
    over_th_idx = over_th_idx.T
    over_th = zero_count[over_th_idx]

    for j in range(len(over_th)):
        corrected_consec_binary[int(over_th_idx[j,0]-over_th[j,0]+1):int(over_th_idx[j,0]+1)]=0
    
    
    return corrected_consec_binary


def zeroSynth(corrected_prob_copy, corrected_consec_binary):
    corrected_prob_copy[corrected_consec_binary == 0]=0;
    
    return corrected_prob_copy



def correction_from_1min_data(filename):
    """
    filename: 10秒METsのCSVファイル名 = [ユーザ名]10SECMETS_[日付].csv
    対応する1分METsのCSVファイルで0補正を行い、10秒刻みに引き伸ばした
    「時刻」「synth_data」(補正後に装着中なら1, そうでなければ0) を含む DataFrame を返す。
    """
    data_1min = read_mets_csv(filename.replace("10SECMETS", "METS"))
    data_1min_array = np.array(data_1min.iloc[:, 1])

    optim_th = optimTh(data_1min_array)
    corrected_prob = zeroProb(data_1min_array, 60, optim_th, 0)
    corrected_consec_binary = zeroConsec(data_1min_array)
    synth_data = zeroSynth(corrected_prob, corrected_consec_binary)

    # 10秒値にアップサンプリング (0:00:10〜0:00:50 は 0:00:00 の値で埋める)
    data_1min["synth_data"] = np.where(synth_data > 0, 1.0, 0.0)
    data_1min["時刻"] = pd.to_datetime(data_1min["時刻"], format="%H:%M:%S").dt.time
    new_time_range = pd.date_range("00:00:00", "23:59:50", freq="10s").time
    expanded_df = pd.DataFrame({"時刻": new_time_range})
    expanded_df = expanded_df.merge(data_1min, on="時刻", how="left").ffill()
    expanded_df["時刻"] = expanded_df["時刻"].astype(str)
    return expanded_df


def corrected_intensity_and_type(df, filename):
    """10秒METsデータ df に0補正を当てはめた (活動強度, 運動種別) の Series を返す。

    補正で装着中と判定された時間は、活動強度を最低 1.0 にし、
    運動種別が「計測なし」なら「生活活動」にする。
    """
    synth = df[["時刻"]].merge(
        correction_from_1min_data(filename)[["時刻", "synth_data"]], on="時刻", how="left"
    )["synth_data"]
    synth.index = df.index
    intensity = np.maximum(synth, df["活動強度"])
    kind = df["運動種別"].copy()
    kind[(synth > 0) & (df["運動種別"] == "計測なし")] = "生活活動"
    return intensity, kind
