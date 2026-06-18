import numpy as np
import pandas as pd
from scipy.signal import find_peaks
from datetime import datetime


# このファイルは「画面表示」や「API通信」は担当せず、
# CSVデータを受け取って、速度制御・位置制御の評価結果を計算する役割に集中している。
# Streamlit側(app.py)とAPI側(api.py)の両方から使われる共通ロジック。


def detect_hunting(speed, target):
    """速度や誤差の波形から、上下に振動している回数をざっくり数える。"""
    # list や pandas.Series のままだと数値計算しにくいので、NumPy配列に変換する。
    speed = np.array(speed)

    # 平均値を引くことで、波形の中心を0付近に移動する。
    # こうすると「山」と「谷」を検出しやすくなる。
    centered = speed - np.mean(speed)

    # find_peaks は「山」を探す関数。
    # prominence は、どれくらい目立つ山をピークとして扱うかのしきい値。
    peaks, _ = find_peaks(
        centered,
        prominence=target * 0.01
    )

    # -centered にすると上下が反転するため、元の波形の「谷」を山として検出できる。
    valleys, _ = find_peaks(
        -centered,
        prominence=target * 0.01
    )

    # 1回の振動は「山」と「谷」のペアで考える。
    # 山だけ多い、谷だけ多いケースもあるので、少ない方に合わせる。
    cycle_count = min(len(peaks), len(valleys))

    return {
        "peaks": len(peaks),
        "valleys": len(valleys),
        "cycles": cycle_count
    }


def analyze_wave(time, speed, power, target):
    """速度波形を解析して、追従性・揺れ・飽和などの指標を返す。"""
    # データ点が少なすぎると、平均や標準偏差を見ても信頼しづらいので解析しない。
    if len(speed) < 10:
        return None

    # 走行開始直後は立ち上がり途中で不安定になりやすい。
    # ここでは後半70%を「安定している区間」とみなして評価する。
    stable_start = int(len(speed) * 0.7)
    stable_speed = speed[stable_start:]

    # 安定区間の中でも上下に揺れ続けているかを確認する。
    hunting = detect_hunting(stable_speed, target)
    stable_power = power[stable_start:]

    # 解析対象全体で一番速かった値。
    max_speed = np.max(speed)

    # オーバーシュートは「目標値をどれだけ超えたか」。
    # 最大値そのものだとノイズ1点に引っ張られるため、99パーセンタイルを使っている。
    overshoot = max(
        0,
        (np.percentile(speed, 99) - target) / target * 100
    )

    # 定常偏差は「安定したあとも目標値からどれだけズレているか」。
    steady_error = target - np.mean(stable_speed)

    # 標準偏差は、安定区間の速度がどれくらい揺れているかを表す。
    stable_std = np.std(stable_speed)

    # 目標値の80%に初めて到達した時刻を、簡易的な立ち上がり時間として扱う。
    reached = np.where(speed >= target * 0.8)[0]

    rise_time = (
        float(time[reached[0]])
        if len(reached) > 0
        else None
    )

    # power が ±95% 以上に張り付いている割合。
    # 値が高い場合、制御の問題というよりモーター出力の限界に近い可能性がある。
    saturation_ratio = np.mean(np.abs(power) >= 95) * 100

    return {
        "max_speed": max_speed,
        "overshoot": overshoot,
        "steady_error": steady_error,
        "stable_std": stable_std,
        "rise_time": rise_time,
        "saturation_ratio": saturation_ratio,
        "stable_power": np.mean(stable_power),
        "hunting_cycles": hunting["cycles"]
    }


def analyze_position(time, current_val, target):
    """位置制御の波形を解析して、誤差・収束時間・オーバーシュートを返す。"""

    # current_val は現在位置。配列にしてまとめて計算できるようにする。
    current_val = np.array(current_val)

    # 目標値との差。正なら目標より下、負なら目標を超えているという意味になる。
    error = target - current_val

    # もっとも大きかった誤差。
    max_error = np.max(np.abs(error))

    # 平均的にどれくらいズレていたか。
    mean_error = np.mean(np.abs(error))

    # RMSEは大きい誤差をより重く見る平均誤差。
    # 制御の評価ではよく使われる。
    rmse = np.sqrt(
        np.mean(error ** 2)
    )

    # 位置の誤差が周期的に揺れていないかを見る。
    # target の代わりに std(error) を使い、誤差の大きさに応じたしきい値にする。
    hunting = detect_hunting(
        error,
        max(1, np.std(error))
    )

    # 収束時間がまだ見つかっていない状態を None で表す。
    settling_time = None

    # 目標値から±3以内に入り続けたら「収束した」とみなす。
    tolerance = max(3, target * 0.03)

    for i in range(len(error)):
        # i番目以降の全データが許容範囲内なら、そこから先は収束済みと判断する。
        if np.all(np.abs(error[i:]) <= tolerance):
            settling_time = float(time[i])
            break

    # 目標を通り過ぎたあとの最大ズレを、位置制御のオーバーシュートとして扱う。
    overshoot = 0

    # 誤差の符号が変わる点は、目標値をまたいだ可能性が高い。
    crossings = np.where(
        np.sign(error[:-1]) != np.sign(error[1:])
    )[0]

    if len(crossings) > 0:
        overshoot = np.max(
            np.abs(error[crossings[0]:])
        )

    return {
        "max_error": max_error,
        "mean_error": mean_error,
        "rmse": rmse,
        "settling_time": settling_time,
        "overshoot": overshoot,
        "hunting_cycles": hunting["cycles"]
    }


def calculate_score(result, target):
    """速度制御の解析結果から、0〜100点のスコアを計算する。"""
    # まず満点から始めて、悪い要素ごとに減点していく。
    score = 100.0

    # オーバーシュートは大きく超えすぎるほど危険なので強めに減点する。
    score -= result["overshoot"] * 1.5

    # 目標値に対する割合で減点すると、目標速度が変わっても評価しやすい。
    score -= abs(result["steady_error"]) / target * 100
    score -= result["stable_std"] / target * 100

    # 出力飽和が多いほど、制御に余裕がないとみなす。
    score -= result["saturation_ratio"] * 0.1

    if result["hunting_cycles"] >= 5:
        score -= 5

    # スコアがマイナスや100超えにならないように範囲を丸める。
    return max(0, min(100, score))


def suggest_gain(result, kp, ki, kd, target):
    """速度制御の結果から、次に試すPIDゲインをざっくり提案する。"""
    # まず現在値をコピーし、問題に応じて少しずつ調整する。
    new_kp = kp
    new_ki = ki
    new_kd = kd

    # 定常偏差が残る場合は、積分(I)でじわじわ補正する方向。
    if abs(result["steady_error"]) > target * 0.03:
        new_ki += 0.05

    # 目標値を超えすぎる場合は、微分(D)を増やしてブレーキを強める。
    # 同時に比例(P)を少し下げて勢いを抑える。
    if result["overshoot"] > 10:
        new_kd += 0.05
        new_kp *= 0.95

    # 安定区間で揺れが大きい場合も、Dを増やしてPを下げる方向にする。
    if result["stable_std"] > target * 0.05:
        new_kd += 0.05
        new_kp *= 0.95

    # ハンチングが多い場合は、反応が強すぎる可能性がある。
    if result["hunting_cycles"] >= 5:
        new_kd += 0.05
        new_kp *= 0.95

    # 立ち上がりが遅い場合は、Pを増やして反応を速くする。
    if result["rise_time"] is not None and result["rise_time"] > 0.4:
        new_kp *= 1.10

    # 小数が長くなりすぎないよう、表示や保存に扱いやすい桁数に丸める。
    return (
        round(new_kp, 5),
        round(new_ki, 5),
        round(new_kd, 5)
    )


def create_advice(result, target):
    """解析結果を、人が読みやすい短いアドバイス文に変換する。"""
    advice = []

    # Powerがほぼ最大出力に張り付いていると、ゲイン調整だけでは改善しにくい場合がある。
    if result["saturation_ratio"] > 80:
        advice.append("Powerが飽和しています。ハードウェア限界の可能性があります。")

    if result["overshoot"] > 10:
        advice.append("オーバーシュート大 → Kd増加またはKp減少を推奨")

    if abs(result["steady_error"]) > target * 0.03:
        advice.append("定常偏差あり → Ki増加を推奨")

    if result["stable_std"] > target * 0.05:
        advice.append("ハンチング傾向 → Kd増加またはKp低減を推奨")

    if result["hunting_cycles"] >= 5:
        advice.append("ハンチング周期が多い → Kd増加またはKp減少を検討してください")

    if not advice:
        advice.append("追従性は良好です")

    return advice


def calculate_position_score(result):
    """Calculate a 0-100 score for position-control analysis results."""
    score = 100.0

    score -= result["rmse"] * 2
    score -= result["max_error"] * 0.5
    score -= result["hunting_cycles"] * 3

    if result["settling_time"] is not None:
        score -= result["settling_time"] * 0.01

    return max(0, min(100, score))


def create_position_advice(result):
    """Create display advice for position-control analysis results."""
    advice = []

    if result["mean_error"] > 3:
        advice.append("平均誤差が大きいためKi増加を推奨")

    if (
        result["settling_time"] is not None
        and result["settling_time"] > 500
    ):
        advice.append("収束が遅いためKp増加を推奨")

    if result["hunting_cycles"] >= 5:
        advice.append("ハンチングが発生しているためKd増加を推奨")

    if result["overshoot"] > 10:
        advice.append("オーバーシュートが大きいためKd増加またはKp減少を推奨")

    if not advice:
        advice.append("位置制御は良好です")

    return advice


def suggest_position_gain(
    result,
    kp,
    ki,
    kd
):
    """位置制御の結果から、次に試すPIDゲインを提案する。"""
    new_kp = kp
    new_ki = ki
    new_kd = kd

    # 平均誤差が大きい場合は、残り続けるズレを消すためIを増やす。
    if result["mean_error"] > 3:
        new_ki += 0.05

    # 収束に時間がかかる場合は、Pを増やして目標へ向かう力を強める。
    if (
        result["settling_time"] is not None
        and result["settling_time"] > 500
    ):
        new_kp *= 1.10

    # 揺れが多い場合はDを増やして、Pを少し下げる。
    if result["hunting_cycles"] >= 5:
        new_kd += 0.05
        new_kp *= 0.95

    # 目標を超えすぎる場合も、Dを増やしてPを下げる。
    if result["overshoot"] > 10:
        new_kd += 0.05
        new_kp *= 0.95

    return (
        round(new_kp, 5),
        round(new_ki, 5),
        round(new_kd, 5)
    )


def split_position_sections(df):
    """位置制御ログを、target/kp/ki/kd が変わる区間ごとに分割する。"""

    # 位置制御の区間分割に必要な列。
    # ログによっては存在しないことがあるので、足りない列は0で補う。
    columns = [
        "target",
        "kp",
        "ki",
        "kd"
    ]

    for col in columns:
        if col not in df.columns:
            df[col] = 0

    # 欠損値(NaN)があると比較や計算が難しいため0で埋める。
    df[columns] = df[columns].fillna(0)

    # 直前の行と target/kp/ki/kd のどれかが変わった場所を True にする。
    # shift() は1行前の値を見るための pandas の関数。
    change_mask = (
        df["target"].ne(df["target"].shift())
        | df["kp"].ne(df["kp"].shift())
        | df["ki"].ne(df["ki"].shift())
        | df["kd"].ne(df["kd"].shift())
    )

    # True のたびに累積和が1増える。
    # これで「同じ設定が続いている区間」に同じ番号を付けられる。
    df["section"] = change_mask.cumsum()

    # groupby で同じ section 番号の行をまとめ、DataFrameのリストとして返す。
    return [
        section_df
        for _,
        section_df
        in df.groupby("section")
    ]


def analyze_csv(csv_data, speed_target, position_target, kp_l, ki_l, kd_l, kp_r, ki_r, kd_r):
    """CSVデータを解析して結果を返す"""
    # APIから渡される csv_data はファイル風オブジェクト。
    # pandasで読み込むと、表形式のDataFrameになる。
    df = pd.read_csv(csv_data)

    # 空欄があると計算途中でNaNが広がるため、まず0で埋めておく。
    df = df.fillna(0)

    # 位置制御用の列。古いCSVには入っていない可能性がある。
    position_columns = [
        "target",
        "kp",
        "ki",
        "kd"
    ]

    for col in position_columns:
        if col not in df.columns:
            df[col] = 0

    # 念のため、位置制御列だけもう一度欠損値を0で埋める。
    df[position_columns] = (
        df[position_columns]
        .fillna(0)
    )

    # 速度解析と位置解析に最低限必要な列。
    # これがないと、どの値を使えばよいか分からないためエラーにする。
    required_cols = [
        "time",
        "leftSpeed",
        "rightSpeed",
        "leftPower",
        "rightPower",
        "currentVal"
    ]
    if not all(c in df.columns for c in required_cols):
        raise ValueError(f"必要列: {required_cols}")
    
    # 左モーター解析
    left_result = analyze_wave(
        df["time"].values,
        df["leftSpeed"].values,
        df["leftPower"].values,
        speed_target
    )
    
    # 右モーター解析
    right_result = analyze_wave(
        df["time"].values,
        df["rightSpeed"].values,
        df["rightPower"].values,
        speed_target
    )
    
    left_score = calculate_score(left_result, speed_target)
    right_score = calculate_score(right_result, speed_target)
    
    # ゲイン提案
    lkp, lki, lkd = suggest_gain(left_result, kp_l, ki_l, kd_l, speed_target)
    rkp, rki, rkd = suggest_gain(right_result, kp_r, ki_r, kd_r, speed_target)
    
    # 左右差分析
    # 左右の平均速度を比べ、まっすぐ進みにくい原因が左右差にないかを見る。
    left_avg = df["leftSpeed"].mean()
    right_avg = df["rightSpeed"].mean()
    diff_ratio = abs(left_avg - right_avg) / speed_target * 100
    
    # 回帰直線
    # 左右速度差が時間とともに増えている/減っている傾向を見る。
    # y = ax + b の a が傾き、b が切片。
    diff = (df["leftSpeed"] - df["rightSpeed"]).values
    time = df["time"].values
    regression_y_ave = diff.mean()
    regression_x_ave = time.mean()
    ar_Num = ((time - regression_x_ave) * (diff - regression_y_ave)).sum()
    ar_Den = ((time - regression_x_ave) ** 2).sum()
    regression_a = ar_Num / ar_Den if ar_Den != 0 else 0
    regression_b = regression_y_ave - regression_a * regression_x_ave

    position_sections = []

    # 位置制御は、ログ中で目標値やPID値が切り替わることがある。
    # そのため、同じ設定ごとの区間に分けてから個別に解析する。
    sections = split_position_sections(df)

    for idx, section_df in enumerate(sections):

        # 区間内では target/kp/ki/kd が同じ想定なので、先頭行の値を代表値として使う。
        target = float(
            section_df["target"].iloc[0]
        )

        kp = float(
            section_df["kp"].iloc[0]
        )

        ki = float(
            section_df["ki"].iloc[0]
        )

        kd = float(
            section_df["kd"].iloc[0]
        )

        result = analyze_position(
            section_df["time"].values,
            section_df["currentVal"].values,
            target
        )

        # 位置制御のスコア。画面側とAPI側で同じ評価式を使う。
        score = calculate_position_score(result)

        skp, ski, skd = suggest_position_gain(
            result,
            kp,
            ki,
            kd
        )

        # APIレスポンスに入れるため、区間ごとの結果を辞書としてまとめる。
        position_sections.append({
            "section_id": idx + 1,
            "target": target,
            "kp": kp,
            "ki": ki,
            "kd": kd,
            "score": score,
            "analysis": result,
            "suggested_kp": skp,
            "suggested_ki": ski,
            "suggested_kd": skd
        })

    # APIやダッシュボードが扱いやすいよう、解析結果を1つの辞書にまとめて返す。
    # NumPyの数値型はJSONにしづらいことがあるため、float/intに変換している。
    return {
        "timestamp": datetime.now().isoformat(),
        "speed_target": speed_target,
        "position_target": position_target,
        "kp_l": float(kp_l),
        "ki_l": float(ki_l),
        "kd_l": float(kd_l),
        "kp_r": float(kp_r),
        "ki_r": float(ki_r),
        "kd_r": float(kd_r),
        "left_motor": {
            "score": float(left_score),
            "max_speed": float(left_result["max_speed"]),
            "overshoot": float(left_result["overshoot"]),
            "steady_error": float(left_result["steady_error"]),
            "stable_std": float(left_result["stable_std"]),
            "rise_time": float(left_result["rise_time"]) if left_result["rise_time"] else None,
            "saturation_ratio": float(left_result["saturation_ratio"]),
            "hunting_cycles": int(left_result["hunting_cycles"]),
            "suggested_kp": float(lkp),
            "suggested_ki": float(lki),
            "suggested_kd": float(lkd),
            "advice": create_advice(left_result, speed_target)
        },
        "right_motor": {
            "score": float(right_score),
            "max_speed": float(right_result["max_speed"]),
            "overshoot": float(right_result["overshoot"]),
            "steady_error": float(right_result["steady_error"]),
            "stable_std": float(right_result["stable_std"]),
            "rise_time": float(right_result["rise_time"]) if right_result["rise_time"] else None,
            "saturation_ratio": float(right_result["saturation_ratio"]),
            "hunting_cycles": int(right_result["hunting_cycles"]),
            "suggested_kp": float(rkp),
            "suggested_ki": float(rki),
            "suggested_kd": float(rkd),
            "advice": create_advice(right_result, speed_target)
        },
        "balance": {
            "left_avg_speed": float(left_avg),
            "right_avg_speed": float(right_avg),
            "diff_ratio": float(diff_ratio),
            "regression_a": float(regression_a),
            "regression_b": float(regression_b)
        },
        "position_sections": position_sections
    }
