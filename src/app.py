import streamlit as st
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots
import numpy as np
import os
import json
from datetime import datetime
from scipy.signal import find_peaks
import requests
import io


# このファイルは Streamlit の画面を作るメインアプリ。
# 役割は大きく3つ:
# 1. CSVをローカルから読む、またはAPIサーバーから取得する
# 2. 読み込んだデータを解析して、表・グラフ・アドバイスとして表示する
# 3. サイドバーに入力したPID値やAPI URLを保存して、次回起動時に復元する


def fetch_results(api_url):
    """APIサーバーから、保存済み解析結果の一覧を取得する。"""
    try:
        # API側の /results は、過去にアップロードされた解析結果の概要を返す。
        response = requests.get(f"{api_url}/results", timeout=3.0)
        if response.status_code == 200:
            return response.json()
    except Exception:
        # サーバー未起動やURL間違いなどの場合は、画面側でエラーメッセージを出す。
        pass
    return None


def fetch_result_csv(api_url, timestamp_key):
    """選択された解析結果に対応するCSV本体をAPIサーバーから取得する。"""
    try:
        # timestamp_key は APIサーバー側で保存時に作った一意なキー。
        response = requests.get(f"{api_url}/results/{timestamp_key}/csv", timeout=5.0)
        if response.status_code == 200:
            # pandas.read_csv が読めるように、バイト列をメモリ上のファイルに変換する。
            return io.BytesIO(response.content)
    except Exception:
        pass
    return None



def detect_hunting(speed, target):
    """波形が上下に振動している回数を数える。"""
    speed = np.array(speed)
    # 入力を中心化して上下振動成分を抽出しやすくする
    centered = speed - np.mean(speed)

    # 正方向のピーク（速度上昇時の山）を検出
    peaks, _ = find_peaks(
        centered,
        prominence=target * 0.01
    )

    # 負方向のピーク（速度下降時の谷）を検出
    valleys, _ = find_peaks(
        -centered,
        prominence=target * 0.01
    )

    cycle_count = min(len(peaks), len(valleys))

    return {
        "peaks": len(peaks),
        "valleys": len(valleys),
        "cycles": cycle_count
    }

st.set_page_config(page_title="総合調整補助ツール", layout="wide")

# 調整履歴をローカルに保存するCSV。
HISTORY_FILE = "history.csv"

# サイドバーの入力値を保存するJSON。
# Git管理には入れず、使う人ごとのローカル設定として扱う。
SIDEBAR_STATE_FILE = "sidebar_state.json"

# Streamlitのradioで使う選択肢。文字列を使い回すことでタイプミスを防ぐ。
DATA_SOURCE_OPTIONS = ["ローカルCSVファイルをアップロード", "サーバーと同期（最新データ）"]

# PID関連の初期値。アプリ初回起動時や、保存JSONが壊れている場合に使う。
CONTROL_PARAM_DEFAULTS = {
    "speed_target": 500.0,
    "kp_l": 1.00,
    "ki_l": 0.00,
    "kd_l": 0.00,
    "kp_r": 1.00,
    "ki_r": 0.00,
    "kd_r": 0.00,
}

# サイドバーで保存・復元したい値の一覧。
# ここに入れたキーだけが sidebar_state.json に保存される。
SIDEBAR_DEFAULTS = {
    **CONTROL_PARAM_DEFAULTS,
    "data_source": DATA_SOURCE_OPTIONS[0],
    "api_url": "http://localhost:8000",
}


def load_sidebar_state():
    """sidebar_state.json を読み込み、保存済みのサイドバー値を辞書で返す。"""
    try:
        with open(SIDEBAR_STATE_FILE, "r", encoding="utf-8") as f:
            state = json.load(f)
    except (OSError, json.JSONDecodeError):
        # ファイルがない、またはJSONとして壊れている場合は、保存値なしとして扱う。
        return {}

    # JSONの中身が辞書でない場合も、想定外なので無視する。
    return state if isinstance(state, dict) else {}


def save_sidebar_state():
    """現在のサイドバー入力値を sidebar_state.json に保存する。"""
    state = {}

    for key, default in SIDEBAR_DEFAULTS.items():
        # session_state は Streamlit が画面部品の値を保持している場所。
        value = st.session_state.get(key, default)

        if key in CONTROL_PARAM_DEFAULTS:
            # number_input の値はJSONに保存しやすいよう float にそろえる。
            value = float(value)

        state[key] = value

    try:
        with open(SIDEBAR_STATE_FILE, "w", encoding="utf-8") as f:
            # ensure_ascii=False にすると、日本語もそのまま保存されて読みやすい。
            json.dump(state, f, ensure_ascii=False, indent=2)
    except OSError:
        # 保存に失敗しても、アプリの表示自体は止めない。
        pass


def init_sidebar_state():
    """アプリ起動時に、サイドバーの初期値を session_state に入れる。"""
    saved_state = load_sidebar_state()

    for key, default in SIDEBAR_DEFAULTS.items():
        # すでにStreamlitが値を持っている場合は、それを優先する。
        # これにより、画面操作中の再実行で値がリセットされない。
        if key in st.session_state:
            continue

        # 保存済みJSONがあればその値を使い、なければデフォルト値を使う。
        value = saved_state.get(key, default)

        if key in CONTROL_PARAM_DEFAULTS:
            try:
                value = float(value)
            except (TypeError, ValueError):
                # 保存JSONに変な値が入っていた場合は、安全にデフォルトへ戻す。
                value = default
        elif key == "data_source" and value not in DATA_SOURCE_OPTIONS:
            value = default

        st.session_state[key] = value

st.title("総合調整補助ツール")
st.caption("PIDゲイン調整・速度応答解析・パワー解析・左右バランス調整・動画解析")

# session_state の初期化
init_sidebar_state()

# サーバーから読み込んだ履歴のうち、現在選ばれているものを覚えておくキー。
if "loaded_run_key" not in st.session_state:
    st.session_state["loaded_run_key"] = None

st.sidebar.header("データソース設定")
data_source = st.sidebar.radio(
    "データ入力モード",
    DATA_SOURCE_OPTIONS,
    key="data_source",
    # 選択が変わったタイミングでJSONに保存する。
    on_change=save_sidebar_state
)

api_url = st.session_state["api_url"]
results = None
run_options = {}

if data_source == "サーバーと同期（最新データ）":
    api_url = st.sidebar.text_input(
        "APIサーバーURL",
        key="api_url",
        # localhost以外のURLに変更した場合も、次回起動時に復元する。
        on_change=save_sidebar_state
    )
    if st.sidebar.button("サーバーからデータを再読込"):
        # Streamlitは上から順に再実行される仕組み。
        # rerun すると、APIから最新の一覧を取り直せる。
        st.rerun()

    results = fetch_results(api_url)
    if results:
        for r in results:
            try:
                # APIのISO形式時刻を、人が読みやすい表示に変換する。
                dt = datetime.fromisoformat(r["timestamp"])
                formatted_time = dt.strftime("%Y-%m-%d %H:%M:%S")
            except Exception:
                # 変換できない場合は、APIから来た文字列をそのまま使う。
                formatted_time = r["timestamp"]

            # selectboxに表示する文字列。
            # 同時に、表示文字列から元データを引けるよう run_options に保存する。
            display_str = f"{formatted_time} (左スコア: {r['left_score']:.1f}, 右スコア: {r['right_score']:.1f})"
            run_options[display_str] = r

        # 前回選んでいた履歴がまだ存在するなら、その選択を維持する。
        if "selected_run_display" in st.session_state and st.session_state["selected_run_display"] in run_options:
            selected_display = st.session_state["selected_run_display"]
        else:
            # 初回や、前回選んだ履歴が消えていた場合は先頭を選ぶ。
            selected_display = list(run_options.keys())[0] if run_options else None
            if selected_display:
                st.session_state["selected_run_display"] = selected_display

        if selected_display:
            selected_run = run_options[selected_display]
            selected_key = selected_run["timestamp_key"]
            st.session_state["loaded_run_key"] = selected_key

            # ボタンを押したときのみサイドバーの値を同期データのもので上書きする
            if st.sidebar.button("選択中データのパラメータを反映"):
                # 自動で上書きすると手入力中の値が消えてしまうため、ボタン操作時だけ反映する。
                st.session_state["speed_target"] = float(selected_run["speed_target"])
                st.session_state["kp_l"] = float(selected_run["kp_l"])
                st.session_state["ki_l"] = float(selected_run["ki_l"])
                st.session_state["kd_l"] = float(selected_run["kd_l"])
                st.session_state["kp_r"] = float(selected_run["kp_r"])
                st.session_state["ki_r"] = float(selected_run["ki_r"])
                st.session_state["kd_r"] = float(selected_run["kd_r"])
                save_sidebar_state()
                # session_stateを書き換えた直後に再実行し、number_input表示にも反映させる。
                st.rerun()

st.sidebar.markdown("---")
st.sidebar.header("現在の制御パラメータ")

speed_target = st.sidebar.number_input(
    "速度目標値",
    key="speed_target",
    step=50.0,
    # 値が変わるたびに直前値として保存する。
    on_change=save_sidebar_state
)

st.sidebar.markdown("---")

st.sidebar.subheader("左モーター")
kp_l = st.sidebar.number_input(
    "Kp (左)",
    key="kp_l",
    step=0.001,
    format="%.5f",
    on_change=save_sidebar_state
)
ki_l = st.sidebar.number_input(
    "Ki (左)",
    key="ki_l",
    step=0.0005,
    format="%.5f",
    on_change=save_sidebar_state
)
kd_l = st.sidebar.number_input(
    "Kd (左)",
    key="kd_l",
    step=0.0005,
    format="%.5f",
    on_change=save_sidebar_state
)

st.sidebar.markdown("---")

st.sidebar.subheader("右モーター")
kp_r = st.sidebar.number_input(
    "Kp (右)",
    key="kp_r",
    step=0.001,
    format="%.5f",
    on_change=save_sidebar_state
)
ki_r = st.sidebar.number_input(
    "Ki (右)",
    key="ki_r",
    step=0.0005,
    format="%.5f",
    on_change=save_sidebar_state
)
kd_r = st.sidebar.number_input(
    "Kd (右)",
    key="kd_r",
    step=0.0005,
    format="%.5f",
    on_change=save_sidebar_state
)


def analyze_wave(time, speed, power, target):
    """速度波形を解析し、スコア計算に使う指標を返す。"""
    # 入力が十分でない場合は解析しない
    if len(speed) < 10:
        return None

    # 末尾70%を安定領域とみなして解析する
    stable_start = int(len(speed) * 0.7)
    stable_speed = speed[stable_start:]

    # 安定領域のハンチング（周期的な上下振動）を検出
    hunting = detect_hunting(stable_speed, target)
    stable_power = power[stable_start:]

    # 解析対象全体の最大値
    max_speed = np.max(speed)

    # 99パーセンタイルを使って極端なピーク影響を抑えたオーバーシュート評価
    overshoot = max(
        0,
        (np.percentile(speed, 99) - target) / target * 100
    )

    # 安定領域の平均値との差分で定常偏差を算出
    steady_error = target - np.mean(stable_speed)

    # 安定領域の揺らぎ量を標準偏差で評価
    stable_std = np.std(stable_speed)

    reached = np.where(speed >= target * 0.8)[0]

    # 目標値の80%に到達した最初の時刻を立ち上がり時間にする。
    rise_time = (
        float(time[reached[0]])
        if len(reached) > 0
        else None
    )

    # 出力が±95%以上に張り付いている割合。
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

def calculate_score(result, target):
    """速度解析結果を0〜100点に変換する。"""
    score = 100.0

    # オーバーシュートが大きいほど減点
    score -= result["overshoot"] * 1.5

    # 定常偏差、揺らぎ、飽和の影響を正規化して減点
    score -= abs(result["steady_error"]) / target * 100
    score -= result["stable_std"] / target * 100
    score -= result["saturation_ratio"] * 0.1

    # ハンチングサイクルが多い場合は追従性が悪いとみなして減点
    if result["hunting_cycles"] >= 5:
        score -= 5

    # スコアを0〜100にクランプ
    return max(0, min(100, score))


def suggest_gain(result, kp, ki, kd, target):
    """速度解析結果から次に試すPIDゲインを提案する。"""
    # 今のゲインを元に提案値を計算
    new_kp = kp
    new_ki = ki
    new_kd = kd

    # 定常偏差が大きければ積分ゲインを追加
    if abs(result["steady_error"]) > target * 0.03:
        new_ki += 0.05

    # オーバーシュートが大きい場合は微分を強め、比例を抑える
    if result["overshoot"] > 10:
        new_kd += 0.05
        new_kp *= 0.95

    # 変動が大きい場合も微分強化と比例抑制
    if result["stable_std"] > target * 0.05:
        new_kd += 0.05
        new_kp *= 0.95

    # ハンチング周期が多い場合は追従性改善のため微分を強化
    if result["hunting_cycles"] >= 5:
        new_kd += 0.05
        new_kp *= 0.95

    # 立ち上がりが遅いなら比例ゲインを増加
    if result["rise_time"] is not None and result["rise_time"] > 0.4:
        new_kp *= 1.10

    return (
        round(new_kp, 5),
        round(new_ki, 5),
        round(new_kd, 5)
    )


def create_advice(result, target):
    """速度解析結果を画面表示用の短いアドバイス文に変換する。"""
    advice = []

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

    # どの指標にも該当しない場合は良好判定を出力
    if not advice:
        advice.append("追従性は良好です")

    return advice


def analyze_position(time, current_val, target):
    """位置制御の現在値と目標値から、誤差や収束時間を計算する。"""
    current_val = np.array(current_val)

    # 誤差は「目標 - 現在値」。0に近いほどよく追従している。
    error = target - current_val

    # 最大誤差と平均誤差は、制御のズレ量を直感的に見るための指標。
    max_error = np.max(np.abs(error))
    mean_error = np.mean(np.abs(error))

    # RMSEは大きな誤差を強めに評価する指標。
    rmse = np.sqrt(
        np.mean(error ** 2)
    )

    # ハンチング検出
    hunting = detect_hunting(
        error,
        max(1, np.std(error))
    )

    # 収束時間
    tolerance = max(3, target * 0.03)

    settling_time = None

    for i in range(len(error)):
        remain = np.abs(error[i:])

        if np.all(remain <= tolerance):
            settling_time = float(time[i])
            break

    # オーバーシュート
    overshoot = 0

    crossed = np.where(
        np.sign(error[:-1]) != np.sign(error[1:])
    )[0]

    if len(crossed) > 0:
        idx = crossed[0]

        overshoot = np.max(
            np.abs(error[idx:])
        )

    return {
        "max_error": max_error,
        "mean_error": mean_error,
        "rmse": rmse,
        "settling_time": settling_time,
        "hunting_cycles": hunting["cycles"],
        "overshoot": overshoot
    }


def split_position_sections(df):
    """位置制御データを、設定値が変わった区間ごとに分ける。"""

    columns = [
        "target",
        "kp",
        "ki",
        "kd"
    ]

    for col in columns:
        if col not in df.columns:
            # 古いCSVなどで列がない場合も、位置タブを落とさないため0で補う。
            df[col] = 0

    df[columns] = df[columns].fillna(0)

    # 前の行と比べて、target/kp/ki/kd のどれかが変わった場所を区間の境目にする。
    mask = (
        df["target"].ne(df["target"].shift())
        | df["kp"].ne(df["kp"].shift())
        | df["ki"].ne(df["ki"].shift())
        | df["kd"].ne(df["kd"].shift())
    )

    # Trueの累積和を取ることで、同じ設定が続く範囲に同じ番号が付く。
    df["section"] = mask.cumsum()

    return [
        sec
        for _,
        sec
        in df.groupby("section")
    ]


def calculate_position_score(result):
    """位置制御の解析結果を0〜100点に変換する。"""
    score = 100.0

    # 誤差・最大誤差・ハンチングが大きいほど減点する。
    score -= result["rmse"] * 2
    score -= result["max_error"] * 0.5
    score -= result["hunting_cycles"] * 3

    if result["settling_time"] is not None:
        score -= result["settling_time"] * 0.01

    return max(0, min(100, score))


def suggest_position_gain(
    result,
    kp,
    ki,
    kd
):
    """位置制御の解析結果から次に試すPIDゲインを提案する。"""
    new_kp = kp
    new_ki = ki
    new_kd = kd

    if result["mean_error"] > 3:
        new_ki += 0.05

    if result["settling_time"] is not None:
        if result["settling_time"] > 500:
            new_kp *= 1.10

    if result["hunting_cycles"] >= 5:
        new_kd += 0.05
        new_kp *= 0.95

    if result["overshoot"] > 10:
        new_kd += 0.05
        new_kp *= 0.95

    return (
        round(new_kp, 5),
        round(new_ki, 5),
        round(new_kd, 5)
    )


def create_position_advice(result):
    """位置制御の解析結果を画面表示用のアドバイス文に変換する。"""

    advice = []

    if result["mean_error"] > 3:
        advice.append(
            "平均誤差が大きいためKi増加を推奨"
        )

    if (
        result["settling_time"] is not None
        and result["settling_time"] > 500
    ):
        advice.append(
            "収束が遅いためKp増加を推奨"
        )

    if result["hunting_cycles"] >= 5:
        advice.append(
            "ハンチングが発生しているためKd増加を推奨"
        )

    if result["overshoot"] > 10:
        advice.append(
            "オーバーシュートが大きいためKd増加またはKp減少を推奨"
        )

    if not advice:
        advice.append(
            "位置制御は良好です"
        )

    return advice


# 速度制御と位置制御で画面を分ける。
# Streamlitのtabsは、返ってきたタブオブジェクトを with で囲むと、その中身が各タブに表示される。
tab_speed, tab_position = st.tabs(["速度PID調整", "位置PID調整"])

# ========== タブ1: 速度PID解析 ==========
with tab_speed:

    # df は解析対象のCSVデータ。
    # ローカルアップロードでもサーバー同期でも、最終的にはここにDataFrameを入れる。
    df = None
    
    if data_source == "ローカルCSVファイルをアップロード":
        st.header("実機データの読み込み")
        # CSVファイルをユーザに選択してもらい、データを読み込む
        uploaded_file = st.file_uploader(
            "CSVファイルを選択してください",
            type=["csv"]
        )
        if uploaded_file is not None:
            # file_uploader の戻り値はファイル風オブジェクトなので、pandasで直接読める。
            df = pd.read_csv(uploaded_file)
            
    else:  # "サーバーと同期（最新データ）"
        st.header("サーバーから測定結果を同期中")
        if results is None:
            st.error(f"APIサーバー ({api_url}) に接続できませんでした。サーバーが起動しているか確認してください。")
            st.info("※ ローカル環境での起動手順：\n`python api.py` を実行してAPIサーバーを起動してください。")
        elif len(results) == 0:
            st.warning("APIサーバーにはまだ解析データがアップロードされていません。")
            st.info("PowerShellスクリプトやcurl等でデータを送信すると、ここに自動同期されます。")
        else:
            selected_display = st.selectbox(
                "同期されたデータ履歴を選択してください",
                options=list(run_options.keys()),
                key="selected_run_display"
            )
            
            if selected_display:
                # selectboxで選ばれた表示文字列から、対応するAPI結果を取り出す。
                selected_run = run_options[selected_display]
                selected_key = selected_run["timestamp_key"]
                
                # CSVデータをロード
                csv_bytes = fetch_result_csv(api_url, selected_key)
                if csv_bytes is not None:
                    df = pd.read_csv(csv_bytes)
                else:
                    st.error("サーバーからのCSVデータの取得に失敗しました。")

    if df is not None:
        # 速度タブで最低限必要なCSV列。
        required_cols = [
            "time",
            "leftSpeed",
            "rightSpeed",
            "leftPower",
            "rightPower"
        ]

        if not all(c in df.columns for c in required_cols):
            st.error(f"必要列: {required_cols}")
            # これ以上処理を続けても列参照でエラーになるため、ここで止める。
            st.stop()

        # 左右それぞれの速度応答を解析する。
        left_result = analyze_wave(
            df["time"].values,
            df["leftSpeed"].values,
            df["leftPower"].values,
            speed_target
        )

        right_result = analyze_wave(
            df["time"].values,
            df["rightSpeed"].values,
            df["rightPower"].values,
            speed_target
        )

        left_score = calculate_score(left_result, speed_target)
        right_score = calculate_score(right_result, speed_target)

        st.header("評価スコア")

        c1, c2 = st.columns(2)

        c1.metric("左スコア", f"{left_score:.1f}")
        c2.metric("右スコア", f"{right_score:.1f}")

        st.header("解析結果")

        metrics = pd.DataFrame({
            "項目": [
                "最大速度",
                "オーバーシュート[%]",
                "定常偏差",
                "立上り時間",
                "標準偏差",
                "ハンチング周期",
                "Power飽和率[%]"
            ],
            "左": [
                left_result["max_speed"],
                left_result["overshoot"],
                left_result["steady_error"],
                left_result["rise_time"],
                left_result["stable_std"],
                left_result["hunting_cycles"],
                left_result["saturation_ratio"]
            ],
            "右": [
                right_result["max_speed"],
                right_result["overshoot"],
                right_result["steady_error"],
                right_result["rise_time"],
                right_result["stable_std"],
                right_result["hunting_cycles"],
                right_result["saturation_ratio"]
            ]
        })

        # use_container_width=True は、画面幅に合わせて表を広げる指定。
        st.dataframe(metrics, use_container_width=True)

        st.header("左右差分析")

        left_avg = df["leftSpeed"].mean()
        right_avg = df["rightSpeed"].mean()

        diff_ratio = abs(left_avg - right_avg) / speed_target * 100

        if diff_ratio > 5:
            if left_avg < right_avg:
                st.warning(f"左モーターが {diff_ratio:.1f}% 遅いです")
            else:
                st.warning(f"右モーターが {diff_ratio:.1f}% 遅いです")
        else:
            st.success("左右差は小さいです")

        # 回帰直線の計算
        # 左右速度差が時間とともにどう変化しているかを直線で近似する。
        diff = (df["leftSpeed"] - df["rightSpeed"]).values
        time = df["time"].values
        
        regression_y_ave = diff.mean()
        regression_x_ave = time.mean()

        ar_Num = ((time - regression_x_ave) * (diff - regression_y_ave)).sum()
        ar_Den = ((time - regression_x_ave) ** 2).sum()

        # ar_Den が0の場合は、時間が全部同じなどで傾きを計算できないため0にする。
        regression_a = ar_Num / ar_Den if ar_Den != 0 else 0
        regression_b = regression_y_ave - regression_a * regression_x_ave
        
        # 回帰直線を計算
        regression_line = regression_a * time + regression_b
        
        # グラフに回帰直線を追加
        fig_diff = go.Figure()
        
        fig_diff.add_trace(
            go.Scatter(x=time, y=diff, name="実測値", mode="lines")
        )
        
        fig_diff.add_trace(
            go.Scatter(x=time, y=regression_line, name="回帰直線", mode="lines",
                       line=dict(dash="dash", color="red"))
        )
        
        fig_diff.update_layout(
            title="左右速度差の推移",
            xaxis_title="時間",
            yaxis_title="速度差",
            hovermode="x unified"
        )
        
        st.plotly_chart(fig_diff, use_container_width=True)


        st.header("ゲイン提案")

        # 左右の解析結果をもとに、次に試すPID値を計算する。
        lkp, lki, lkd = suggest_gain(
            left_result,
            kp_l,
            ki_l,
            kd_l,
            speed_target
        )

        rkp, rki, rkd = suggest_gain(
            right_result,
            kp_r,
            ki_r,
            kd_r,
            speed_target
        )

        col1, col2 = st.columns(2)

        with col1:
            st.subheader("左モーター")
            st.write(f"Kp: {lkp}")
            st.write(f"Ki: {lki}")
            st.write(f"Kd: {lkd}")
            for a in create_advice(left_result, speed_target):
                st.write("- " + a)

        with col2:
            st.subheader("右モーター")
            st.write(f"Kp: {rkp}")
            st.write(f"Ki: {rki}")
            st.write(f"Kd: {rkd}")
            for a in create_advice(right_result, speed_target):
                st.write("- " + a)

        st.header("波形表示")

        # 2行×2列のグラフ領域を作り、速度とPowerを左右別に表示する。
        fig = make_subplots(
            rows=2,
            cols=2,
            subplot_titles=(
                "Left Speed",
                "Right Speed",
                "Left Power",
                "Right Power"
            )
        )

        fig.add_trace(
            go.Scatter(x=df["time"], y=df["leftSpeed"]),
            row=1, col=1
        )

        fig.add_trace(
            go.Scatter(x=df["time"], y=df["rightSpeed"]),
            row=1, col=2
        )

        fig.add_trace(
            go.Scatter(x=df["time"], y=df["leftPower"]),
            row=2, col=1
        )

        fig.add_trace(
            go.Scatter(x=df["time"], y=df["rightPower"]),
            row=2, col=2
        )

        # ターゲット値の横線を追加
        fig.add_hline(y=speed_target, line_dash="dash", line_color="red",
                      row=1, col=1, annotation_text="Target", annotation_position="right")
        
        fig.add_hline(y=speed_target, line_dash="dash", line_color="red",
                      row=1, col=2, annotation_text="Target", annotation_position="right")

        st.plotly_chart(fig, use_container_width=True)

        if st.button("調整履歴を保存"):
            # 現在のPID値とスコアを1行分のDataFrameにする。
            row = pd.DataFrame([{
                "datetime": datetime.now(),
                "kp_l": kp_l,
                "ki_l": ki_l,
                "kd_l": kd_l,
                "kp_r": kp_r,
                "ki_r": ki_r,
                "kd_r": kd_r,
                "score_l": left_score,
                "score_r": right_score
            }])

            if os.path.exists(HISTORY_FILE):
                # 既存履歴がある場合は、読み込んで新しい行を追加する。
                history = pd.read_csv(HISTORY_FILE)
                history = pd.concat([history, row])
            else:
                history = row

            # index=False にすると、pandasの行番号をCSVに書き出さない。
            history.to_csv(HISTORY_FILE, index=False)
            st.success("履歴保存完了")

        if os.path.exists(HISTORY_FILE):
            # 保存済みの調整履歴があれば、表とスコア推移グラフを表示する。
            st.header("調整履歴")
            history = pd.read_csv(HISTORY_FILE)
            st.dataframe(history, use_container_width=True)

            fig_history = go.Figure()

            fig_history.add_trace(
                go.Scatter(
                    y=history["score_l"],
                    name="Left Score"
                )
            )

            fig_history.add_trace(
                go.Scatter(
                    y=history["score_r"],
                    name="Right Score"
                )
            )

            st.plotly_chart(
                fig_history,
                use_container_width=True
            )

with tab_position:

    if df is None:
        # 位置タブも同じCSVデータを使うため、先に速度タブ側でCSVを読み込む必要がある。
        st.info("CSVを読み込んでください")
        st.stop()

    # target/kp/ki/kd が変わるごとに、位置制御の評価区間を分ける。
    sections = split_position_sections(df)

    tab_names = []

    for idx, sec in enumerate(sections):

        # 各区間を S1, S2 ... のタブ名で表示する。
        target = sec["target"].iloc[0]
        kp = sec["kp"].iloc[0]

        tab_names.append(
            f"S{idx+1}"
        )

    section_tabs = st.tabs(tab_names)

    for idx, sec in enumerate(sections):

        with section_tabs[idx]:

            # 区間内では target は同じ想定なので、先頭行の値を代表値として使う。
            target = sec["target"].iloc[0]

            # 位置応答を解析する。
            result = analyze_position(
                sec["time"].values,
                sec["currentVal"].values,
                target
            )

            score = calculate_position_score(
                result
            )

            # 区間に記録されていたPID値を表示・提案計算に使う。
            kp = float(sec["kp"].iloc[0])
            ki = float(sec["ki"].iloc[0])
            kd = float(sec["kd"].iloc[0])

            # 解析結果から次に試すPID値を提案する。
            skp, ski, skd = suggest_position_gain(
                result,
                kp,
                ki,
                kd
            )

            st.metric(
                "スコア",
                f"{score:.1f}"
            )

            st.info(
                f"目標値: {target} | P={kp:.5f} I={ki:.5f} D={kd:.5f}"
            )

            st.subheader("推奨ゲイン")

            c1, c2, c3 = st.columns(3)

            c1.metric(
                "Kp",
                f"{skp:.5f}",
                f"{skp-kp:+.5f}"
            )

            c2.metric(
                "Ki",
                f"{ski:.5f}",
                f"{ski-ki:+.5f}"
            )

            c3.metric(
                "Kd",
                f"{skd:.5f}",
                f"{skd-kd:+.5f}"
            )

            st.dataframe(
                pd.DataFrame(
                    {
                        "項目":[
                            "最大誤差",
                            "平均誤差",
                            "RMSE",
                            "収束時間",
                            "ハンチング"
                        ],
                        "値":[
                            result["max_error"],
                            result["mean_error"],
                            result["rmse"],
                            result["settling_time"],
                            result["hunting_cycles"]
                        ]
                    }
                )
            )

            st.subheader("位置応答")

            # currentVal と target を同じグラフに出し、追従の様子を見やすくする。
            fig_pos = go.Figure()

            fig_pos.add_trace(
                go.Scatter(
                    x=sec["time"],
                    y=sec["currentVal"],
                    name="CurrentVal"
                )
            )

            fig_pos.add_trace(
                go.Scatter(
                    x=sec["time"],
                    y=[target] * len(sec),
                    name="Target",
                    line=dict(dash="dash")
                )
            )

            fig_pos.update_layout(
                xaxis_title="Time",
                yaxis_title="Position",
                hovermode="x unified"
            )

            st.plotly_chart(
                fig_pos,
                use_container_width=True
            )

            st.subheader("誤差波形")

            # 目標値との差を別グラフにすると、収束や揺れが見やすい。
            error = target - sec["currentVal"]

            fig_err = go.Figure()

            fig_err.add_trace(
                go.Scatter(
                    x=sec["time"],
                    y=error,
                    name="Error"
                )
            )

            fig_err.add_hline(
                y=0,
                line_dash="dash"
            )

            fig_err.update_layout(
                xaxis_title="Time",
                yaxis_title="Error",
                hovermode="x unified"
            )

            st.plotly_chart(
                fig_err,
                use_container_width=True
            )

            st.subheader("アドバイス")

            for a in create_position_advice(result):
                st.write("- " + a)
