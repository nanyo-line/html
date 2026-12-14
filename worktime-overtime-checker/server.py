#!/usr/bin/env python3
"""勤務時間・時間外・振替休日管理チェッカー サーバー

自治体のサーバーに置き、職員がブラウザで使う。Python標準ライブラリのみ。
計算（週の枠・時間外の集計とアラート・振替/代休の期限）と
見られる範囲の判定は、すべてこのファイルの1か所で行う。
制度の数値が未確定（None）の間は判定せず、画面に「未確定」と示す。
"""
import csv
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import threading
from datetime import date, datetime, timedelta, timezone
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_PATH = os.environ.get("WORKTIME_DATA", os.path.join(BASE, "data.json"))
PORT = int(os.environ.get("WORKTIME_PORT", "8766"))
JST = timezone(timedelta(hours=9))
LOCK = threading.Lock()
SESSIONS = {}

ROLES = ("一般", "係長", "課長補佐", "主務課長", "給与担当")
MANAGER_ROLES = ("係長", "課長補佐", "主務課長")
# 承認は順番に進む。給与審査まで終わって初めて給与CSVの対象になる
APPROVAL_STAGES = ("係長", "課長補佐", "主務課長", "給与審査")
ROLE_ALIASES = {"一般の職員": "一般", "幹部職員": "主務課長", "課長": "主務課長"}
KINDS = ("勤務日", "時間外", "振替・代休")
DAY_TYPES = ("勤務日", "週休日", "休日")
# 割増ロジックはパラメータ方式（2026-12-12、佐野さんの指摘）。
# 深夜の境目、区分の率、累計の境目と超えた分の率、週超の割増は
# コードに埋め込まず、設定（settings）のパラメータとして持つ。
# 初期値は時間外勤務命令簿の様式（2026-12-12に本人が提供した帳票）が根拠。
# 人が設定画面で見て確かめ、出典と適用日を付けて変えられる形にする。
LEDGER_SOURCE = "時間外勤務命令簿の様式（2026-12-12に本人が提供した帳票）"
PREMIUM_PARAM_DEFAULTS = {
    "night_start_minutes": 22 * 60,        # 深夜の開始（22時）
    "night_end_minutes": 5 * 60,           # 深夜の終了（翌5時）
    "rate_a_percent": 125,                 # 勤務日（深夜以外）
    "rate_b_percent": 150,                 # 勤務日の深夜
    "rate_c_percent": 135,                 # 週休日・休日（深夜以外）
    "rate_d_percent": 160,                 # 週休日・休日の深夜
    "cumulative_threshold_minutes": 60 * 60,  # 累計の境目（60時間）
    "rate_over_normal_percent": 150,       # 境目を超えた分・通常
    "rate_over_night_percent": 175,        # 境目を超えた分・深夜
    "weekly_excess_rate_percent": 25,      # 週38時間45分超の割増0.25
}
# 休憩の法的な最低時間（2026-12-12追加）。
# 根拠は労働基準法第34条（労働時間が6時間を超える場合は少なくとも45分、
# 8時間を超える場合は少なくとも1時間の休憩を労働時間の途中に与える）。
# 地方公務員は地方公務員法第24条第5項に基づく各自治体の勤務時間条例で
# 定める形であり、南陽市の条例条文は未確認。そのため数値はコードに
# 埋め込まずパラメータとして持ち、出典を明記して設定画面で変えられる。
BREAK_SOURCE = ("労働基準法第34条（6時間超で45分、8時間超で1時間）。"
                "地方公務員は勤務時間条例で定める形で、南陽市の条例条文は未確認")
BREAK_PARAM_DEFAULTS = {
    "break_threshold1_minutes": 6 * 60,   # この労働時間を超えたら休憩が要る
    "break_min1_minutes": 45,             # そのときの休憩の最低時間
    "break_threshold2_minutes": 8 * 60,   # この労働時間を超えたら休憩が増える
    "break_min2_minutes": 60,             # そのときの休憩の最低時間
}
BREAK_PARAM_LABELS = {
    "break_threshold1_minutes": "休憩パラメータ: 休憩が要る労働時間の境目（分。360=6時間）",
    "break_min1_minutes": "休憩パラメータ: 境目1を超えたときの休憩の最低時間（分）",
    "break_threshold2_minutes": "休憩パラメータ: 休憩が増える労働時間の境目（分。480=8時間）",
    "break_min2_minutes": "休憩パラメータ: 境目2を超えたときの休憩の最低時間（分）",
}
PREMIUM_PARAM_LABELS = {
    "night_start_minutes": "深夜の開始時刻（0時からの分）",
    "night_end_minutes": "深夜の終了時刻（0時からの分）",
    "rate_a_percent": "割増率 勤務日（深夜以外）%",
    "rate_b_percent": "割増率 勤務日の深夜%",
    "rate_c_percent": "割増率 週休日・休日（深夜以外）%",
    "rate_d_percent": "割増率 週休日・休日の深夜%",
    "cumulative_threshold_minutes": "累計の境目（分）",
    "rate_over_normal_percent": "累計の境目を超えた分の割増率（通常）%",
    "rate_over_night_percent": "累計の境目を超えた分の割増率（深夜）%",
    "weekly_excess_rate_percent": "週の枠を超えた分の割増率（%）",
}


def premium_params(data=None, settings=None):
    """設定から割増パラメータを取り出す。無い項目は初期値（帳票の様式）。"""
    settings = settings if settings is not None else (
        (data or {}).get("settings") or {})
    params = {}
    for key, default in PREMIUM_PARAM_DEFAULTS.items():
        item = settings.get(key) or {}
        value = item.get("value")
        params[key] = default if value is None else value
        params[key + "_source"] = item.get("source") or LEDGER_SOURCE
        params[key + "_effective"] = item.get("effective")
    cd_item = settings.get("cross_day_mode") or {}
    params["cross_day_mode"] = cd_item.get("value") or "by_clock"
    params["cross_day_mode_source"] = cd_item.get("source") or LEDGER_SOURCE
    iw_item = settings.get("include_weekly_holiday_in_cumulative") or {}
    iw_val = iw_item.get("value")
    params["include_weekly_holiday_in_cumulative"] = True if iw_val is None else bool(iw_val)
    params["include_weekly_holiday_in_cumulative_source"] = iw_item.get("source") or LEDGER_SOURCE
    for key, default in BREAK_PARAM_DEFAULTS.items():
        item = settings.get(key) or {}
        value = item.get("value")
        params[key] = default if value is None else value
        params[key + "_source"] = item.get("source") or BREAK_SOURCE
        params[key + "_effective"] = item.get("effective")
    return params


def category_rates(params):
    return {"A": params["rate_a_percent"], "B": params["rate_b_percent"],
            "C": params["rate_c_percent"], "D": params["rate_d_percent"],
            "B_125": params["rate_over_normal_percent"],
            "B_135": params["rate_over_normal_percent"],
            "E_150": params["rate_over_night_percent"],
            "E_160": params["rate_over_night_percent"]}


def category_labels(params):
    """画面では記号を主役にせず言葉で示す（2026-12-12、佐野さんの指摘）。
    記号A・B・C・Dは帳票の表とPDFだけに付ける。"""
    return {"A": f"勤務日（深夜以外）{params['rate_a_percent']}%",
            "B": f"勤務日の深夜{params['rate_b_percent']}%",
            "C": f"週休日・休日（深夜以外）{params['rate_c_percent']}%",
            "D": f"週休日・休日の深夜{params['rate_d_percent']}%",
            "B_125": f"累計の境目を超えた分・勤務日（深夜以外）{params['rate_over_normal_percent']}%",
            "B_135": f"累計の境目を超えた分・週休日・休日（深夜以外）{params['rate_over_normal_percent']}%",
            "E_150": f"累計の境目を超えた分・勤務日の深夜{params['rate_over_night_percent']}%",
            "E_160": f"累計の境目を超えた分・週休日・休日の深夜{params['rate_over_night_percent']}%",
            "時刻なし": "時刻なし（区分未定）"}


def clock_text(minutes):
    minutes = int(minutes) % (24 * 60)
    return f"{minutes // 60}時{minutes % 60:02d}分"


def premium_parameter_text(params):
    """どのパラメータで計算したか、人が追える形の文にする。"""
    night = (f"深夜は{clock_text(params['night_start_minutes'])}〜"
             f"{'翌' if params['night_end_minutes'] <= params['night_start_minutes'] else ''}"
             f"{clock_text(params['night_end_minutes'])}")
    # ECRS: 長文にしない。出典と適用日は設定画面で確かめる。
    return [
        night,
        f"勤務日（深夜以外）{params['rate_a_percent']}%／勤務日の深夜{params['rate_b_percent']}%／"
        f"週休日・休日（深夜以外）{params['rate_c_percent']}%／週休日・休日の深夜{params['rate_d_percent']}%",
        f"累計{fmt_minutes(params['cumulative_threshold_minutes'])}超は"
        f"通常{params['rate_over_normal_percent']}%・深夜{params['rate_over_night_percent']}%",
        f"週超は{params['weekly_excess_rate_percent'] / 100:g}",
    ]


STAMP_STAGES = ("起票", "従事者確認", "係長", "課長補佐", "主務課長", "確認", "審査",
                "振替確認（本人）", "未消化分振替確認")


def now_jst():
    return datetime.now(JST)


def today_jst():
    return now_jst().date()


def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                  bytes.fromhex(salt), 100_000).hex()
    return salt, digest


def check_password(staff, password):
    _, digest = hash_password(password, staff["salt"])
    return hmac.compare_digest(digest, staff["password_hash"])


def make_staff(sid, name, dept, role, password, dept_from="2000-01-01",
               title="", expense=None, is_sample=False,
               must_change_password=False):
    salt, digest = hash_password(password)
    return {"id": sid, "name": name, "dept": dept, "role": role,
            "title": title,  # 職（役職）。振替等命令確認簿の「職」欄
            # 支出費目（会計・款・項・目・事業・予算所属）。時間外勤務命令簿の欄
            "expense": expense or {"account": "", "kan": "", "kou": "", "moku": "",
                                   "business": "", "budget_dept": ""},
            "active": True, "salt": salt, "password_hash": digest,
            # 架空のサンプル職員かどうか。ログイン画面の試用注記は、
            # 有効なサンプル職員が残っている間だけ出す（実運用で確実に消える形）
            "is_sample": is_sample,
            # 初期化・一括登録の直後は、次回ログインで本人が合言葉を変える
            "must_change_password": must_change_password,
            "dept_history": [{"dept": dept, "from": dept_from}]}


def _seed_settings():
    """初期設定だけを返す（合言葉の計算をしないので読み込みが速い）。"""
    return {
        "trial_mode": {"value": True, "source": "試用・検証モード。実運用へ移るとき、給与担当がサンプル職員を全員無効にすると自動で終わる", "effective": None},
        "weekly_frame_minutes": {"value": 2325, "source": "本人の提示（2026-12-12）。条例・規則での確認は未了", "effective": None},
        "overtime_cap_minutes": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "alert_warning_minutes": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "deadline_days": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "week_start_weekday": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "rounding_rule": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "break_rule": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "fiscal_start_month": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        "cross_day_mode": {"value": "by_clock", "source": LEDGER_SOURCE + "（案：0時で翌日の区分に切替）", "effective": None},
        "include_weekly_holiday_in_cumulative": {"value": True, "source": LEDGER_SOURCE + "（案：休日のみ累計から除く）", "effective": None},
        # 割増パラメータ（初期値は時間外勤務命令簿の様式が根拠）
        **{key: {"value": value, "source": LEDGER_SOURCE, "effective": None}
        for key, value in PREMIUM_PARAM_DEFAULTS.items()},
        # 休憩の最低時間（初期値は労働基準法第34条。南陽市の条例は未確認）
        **{key: {"value": value, "source": BREAK_SOURCE, "effective": None}
        for key, value in BREAK_PARAM_DEFAULTS.items()},
    }


def seed():
    """初期データは架空のサンプルだけ。"""
    sample_expense = {"account": "一般会計（架空）", "kan": "2", "kou": "1", "moku": "1",
                      "business": "○○事業（架空）", "budget_dept": "○○課"}
    staff = [
        make_staff("S001", "架空 太郎", "○○課○○係", "一般", "sample001",
                   title="主事", expense=dict(sample_expense), is_sample=True),
        make_staff("S002", "架空 花子", "○○課○○係", "一般", "sample002",
                   title="主事", expense=dict(sample_expense), is_sample=True),
        make_staff("K101", "架空 係長", "○○課○○係", "係長", "samplek11",
                   title="係長", expense=dict(sample_expense), is_sample=True),
        make_staff("K102", "架空 補佐", "○○課○○係", "課長補佐", "samplek12",
                   title="課長補佐", expense=dict(sample_expense), is_sample=True),
        make_staff("K001", "架空 課長", "○○課○○係", "主務課長", "samplek01",
                   title="主務課長", expense=dict(sample_expense), is_sample=True),
        make_staff("P001", "架空 給与", "△△課給与係", "給与担当", "samplep01",
                   title="主事", is_sample=True),
    ]
    return {
        "staff": staff,
        "records": [],
        "history": [],
        "settings": _seed_settings(),
        "seq": 0,
        "proxies": [],
    }


def load():
    if os.path.exists(DATA_PATH):
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
        for key, item in _seed_settings().items():
            data.setdefault("settings", {}).setdefault(key, item)
        data.setdefault("proxies", [])
        for s in data.get("staff", []):
            s.setdefault("must_change_password", False)
            if "is_sample" not in s:
                s["is_sample"] = (s.get("id") in ("S001", "S002", "K001", "K101", "K102", "P001")
                                  and str(s.get("name", "")).startswith("架空"))
            # 旧い立場名を新しい5つの立場へ読み替える
            if s.get("role") in ROLE_ALIASES:
                s["role"] = ROLE_ALIASES[s["role"]]
            if s.get("title") == "課長":
                s["title"] = "主務課長"
        # 試用・検証モードは、サンプル職員の有効・無効で暗黙に決めない。
        # 設定 trial_mode で明示する。旧データに設定が無く、実在の職員が
        # まだ登録されていない場合は試用中として扱い、サンプルを補う。
        # これにより、旧データが残ったサーバーでも、IDと合言葉なしで
        # 立場を選んで試せる。実運用は trial_mode=False で明示する。
        settings = data.setdefault("settings", {})
        if "trial_mode" not in settings:
            has_real = any(not x.get("is_sample") for x in data.get("staff", []))
            settings["trial_mode"] = {"value": not has_real,
                                      "source": "旧データからの移行（実在の職員が未登録なら試用中）",
                                      "effective": None}
        have = {x["id"] for x in data.get("staff", [])}
        if settings["trial_mode"].get("value"):
            for sample in seed()["staff"]:
                if sample["is_sample"] and sample["id"] not in have:
                    data["staff"].append(sample)
        for r in data.get("records", []):
            r.setdefault("approvals", [])
            if "approval_step" not in r:
                r["approval_step"] = 3 if r.get("status") == "承認済み" else 0
        return data
    data = seed()
    save(data)
    return data


def save(data):
    tmp = DATA_PATH + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, DATA_PATH)


def add_history(data, actor_id, target_id, content):
    data["history"].append({
        "target_id": target_id, "actor_id": actor_id,
        "at": now_jst().isoformat(timespec="seconds"), "content": content,
    })


# ---- 計算はここ1か所（分単位の整数） ----

def fmt_minutes(minutes):
    sign = "-" if minutes < 0 else ""
    m = abs(int(minutes))
    return f"{sign}{m // 60}時間{m % 60}分"


def active_records(data, staff_id, kind=None):
    return [r for r in data["records"]
            if r["staff_id"] == staff_id and r["status"] != "取り消し"
            and (kind is None or r["kind"] == kind)]


def sum_minutes(records, start, end):
    """start以上end以下の日付の記録の分を合計する。"""
    return sum(r["minutes"] for r in records
               if start.isoformat() <= r["date"] <= end.isoformat())


def week_period(today, week_start_weekday):
    """週の起算日（月=0）から今週の期間を返す。未確定ならNone。"""
    if week_start_weekday is None:
        return None
    delta = (today.weekday() - int(week_start_weekday)) % 7
    start = today - timedelta(days=delta)
    return start, start + timedelta(days=6)


def alert_level(total, cap, warning):
    """上限・境目が未確定なら判定しない（None）。"""
    if cap is None:
        return None
    if total > cap:
        return "超過"
    if warning is not None and total >= warning:
        return "警告"
    if total == cap:
        return "上限ちょうど"
    return "通常"


def calc_deadline(origin_date, deadline_days):
    """期限の決め方が未確定なら計算しない（None）。"""
    if deadline_days is None:
        return None
    return (date.fromisoformat(origin_date) + timedelta(days=int(deadline_days))).isoformat()


def leave_status(rec, today):
    if rec["status"] == "取り消し":
        return "取り消し"
    remaining = rec["minutes"] - rec.get("taken_minutes", 0)
    if remaining <= 0:
        return "取得済み"
    if rec.get("deadline") and rec["deadline"] < today.isoformat():
        return "期限切れ"
    if rec.get("taken_minutes", 0) > 0:
        return "一部取得"
    return "未取得"


def recalc_deadlines(data, actor_id):
    """設定変更時に過去の期限を計算し直し、履歴に残す。"""
    days = data["settings"]["deadline_days"]["value"]
    source = data["settings"]["deadline_days"]["source"]
    changed = 0
    for r in data["records"]:
        if r["kind"] != "振替・代休" or r["status"] == "取り消し":
            continue
        new = calc_deadline(r["date"], days)
        if new != r.get("deadline"):
            r["deadline"] = new
            r["deadline_basis"] = (f"元の休日出勤 {r['date']} から {days} 日後（出典: {source}）"
                                   if new else "期限の決め方が未確定のため計算していません")
            changed += 1
    if changed:
        add_history(data, actor_id, "設定",
                    f"期限の決め方の変更により、振替・代休 {changed} 件の期限を計算し直しました")
    return changed


def parse_time(value):
    """'HH:MM' を0時からの分に直す。不正ならNone。"""
    if not value or not isinstance(value, str):
        return None
    parts = value.split(":")
    if len(parts) != 2:
        return None
    try:
        h, m = int(parts[0]), int(parts[1])
    except ValueError:
        return None
    if not (0 <= h <= 23 and 0 <= m <= 59):
        return None
    return h * 60 + m


def interval_minutes(start, end, next_day=None):
    """自・至の時刻を（開始分, 終了分）にする。

    next_day=True なら終了は翌日として24時間を足す。
    next_day=False なら日をまたがない（終了が開始以前ならそのまま返し、
    入力の検査で止める）。next_day=None は旧データ用で、終了が開始より
    前なら日をまたいだとみなす。
    """
    s, e = parse_time(start), parse_time(end)
    if s is None or e is None:
        return None
    if next_day:
        e += 24 * 60
    elif next_day is None and e < s:
        e += 24 * 60
    return s, e


def actual_interval(rec):
    """実際に働いた時間（開始・終了）。計算はすべてこれを正とする。

    旧データ（開始・終了が無い記録）は、勤務命令の変更・勤務命令の順に
    読み替える。新規入力では開始・終了が必須のため、旧データだけの扱い。
    """
    iv = interval_minutes(rec.get("start_time"), rec.get("end_time"),
                          bool(rec.get("end_next_day")))
    if iv:
        return iv
    for prefix in ("change", "order"):
        iv = interval_minutes(rec.get(f"{prefix}_start"), rec.get(f"{prefix}_end"),
                              rec.get(f"{prefix}_end_next_day"))
        if iv:
            return iv
    return interval_minutes(rec.get("start"), rec.get("end"))  # 旧データ


def order_interval(rec, prefix):
    """勤務命令（order）または勤務命令の変更（change）の時間。"""
    return interval_minutes(rec.get(f"{prefix}_start"), rec.get(f"{prefix}_end"),
                            rec.get(f"{prefix}_end_next_day"))


def effective_order_interval(rec):
    """命令として有効な時間。変更があれば変更、無ければ当初の命令。"""
    return order_interval(rec, "change") or order_interval(rec, "order")


def effective_interval(rec):
    """計算に使う時間。実際に働いた時間を正とする（2026-12-12の指摘）。"""
    return actual_interval(rec)


def normalized_breaks(rec):
    """休憩を実際の勤務時間にそろえた一覧。

    戻り値は dict の一覧。各要素は start/end（開始分・終了分、時刻で
    入力した場合）、minutes（長さだけ入力した場合）、note（内容）。
    日をまたぐ勤務では、深夜0時過ぎの休憩を翌日分としてそろえる。
    """
    iv = actual_interval(rec)
    out = []
    for b in rec.get("breaks") or []:
        if b.get("start") and b.get("end"):
            biv = interval_minutes(b.get("start"), b.get("end"),
                                   b.get("end_next_day"))
            if not biv:
                continue
            bs, be = biv
            if iv:
                while be <= iv[0]:
                    bs += 24 * 60; be += 24 * 60
            out.append({"start": bs, "end": be, "minutes": be - bs,
                        "note": b.get("note", ""), "timed": True})
        elif isinstance(b.get("minutes"), int) and b["minutes"] > 0:
            out.append({"start": None, "end": None, "minutes": b["minutes"],
                        "note": b.get("note", ""), "timed": False})
    return out


def break_total_minutes(rec):
    """休憩の合計（分）。時刻の休憩と、長さだけの休憩の両方を数える。"""
    return sum(b["minutes"] for b in normalized_breaks(rec))


def required_break_minutes(actual_minutes, params=None):
    """労働時間に対する休憩の法的な最低時間（分）。

    境目ちょうどは「超える」に当たらない（6時間ちょうどは不要、
    8時間ちょうどは45分）。数値はパラメータで決まる。
    """
    params = params or premium_params()
    if actual_minutes > params["break_threshold2_minutes"]:
        return params["break_min2_minutes"]
    if actual_minutes > params["break_threshold1_minutes"]:
        return params["break_min1_minutes"]
    return 0


def break_check(data, rec):
    """休憩が法的な最低時間に足りているかの確認。

    前提を疑った結果（#840）:
    - この1件だけがその日の労働とは限らない。通常勤務と時間外は
      別の記録になるため、同日の記録を合計して見る。
    - 記録に無い休憩（通常勤務の中の昼休憩など）があり得るため、
      足りない場合も確定は止めず、警告として示す。休憩を与える
      義務は任命権者側にあり、止めると事実の記録自体ができず、
      記録の正確さが損なわれるためである。
    日をまたぐ記録は、記録の日付の分として数える（未確認事項）。
    取り消し済みの記録は数えない。
    """
    params = premium_params(data)
    staff_id, day = rec.get("staff_id"), str(rec.get("date", ""))
    day_actual = day_break = 0
    counted_ids = set()
    for r in data.get("records", []):
        if (r.get("staff_id") != staff_id or r.get("date") != day
                or r.get("status") == "取り消し"):
            continue
        if rec.get("id") not in (None, "PREVIEW") and r.get("id") == rec.get("id"):
            continue  # 編集中の記録は、入力中の内容で置き換える
        day_actual += record_minutes(r)
        day_break += break_total_minutes(r)
        counted_ids.add(r.get("id"))
    own_actual = record_minutes(rec)
    own_break = break_total_minutes(rec)
    day_actual += own_actual
    day_break += own_break
    required = required_break_minutes(day_actual, params)
    short = max(0, required - day_break)
    # 先回り: 長さだけでなく「途中に置かれているか」も入力時点で分かる。
    # 開始直後・終了直前の休憩や、休憩なしの長い連続勤務は警告する（止めない）。
    iv = actual_interval(rec)
    timed = sorted((b["start"], b["end"]) for b in normalized_breaks(rec)
                   if b["timed"])
    placement_warnings = []
    longest_stretch = own_actual
    if iv and timed:
        if timed[0][0] <= iv[0]:
            placement_warnings.append("休憩が開始時刻から始まっています。休憩は労働時間の途中に置くものです")
        if timed[-1][1] >= iv[1]:
            placement_warnings.append("休憩が終了時刻まで続いています。休憩は労働時間の途中に置くものです")
        points = [iv[0]] + [x for pair in timed for x in pair] + [iv[1]]
        stretches = [points[i + 1] - points[i] for i in range(0, len(points) - 1, 2)]
        longest_stretch = max(stretches) if stretches else own_actual
    if longest_stretch > params["break_threshold2_minutes"]:
        placement_warnings.append(
            f"休憩なしの連続勤務が{fmt_minutes(longest_stretch)}あります")
    return {
        "actual_minutes": own_actual,
        "break_minutes": own_break,
        "day_actual_minutes": day_actual,
        "day_break_minutes": day_break,
        "required_minutes": required,
        "short_minutes": short,
        "ok": short == 0 and not placement_warnings,
        "warning": short > 0 or bool(placement_warnings),
        "placement_warnings": placement_warnings,
        "longest_stretch_minutes": longest_stretch,
        "threshold1_minutes": params["break_threshold1_minutes"],
        "min1_minutes": params["break_min1_minutes"],
        "threshold2_minutes": params["break_threshold2_minutes"],
        "min2_minutes": params["break_min2_minutes"],
        "source": params["break_min1_minutes_source"],
        "note": ("同日の記録（通常勤務・時間外・振替・代休）を合計して見ています。"
                 "記録に無い休憩がある場合は、その分は数えられていません。"
                 "日をまたぐ記録は記録の日付の分として数えています。"),
    }


def gross_minutes(rec):
    """休憩を引く前の、開始から終了までの長さ（分）。"""
    iv = actual_interval(rec)
    return iv[1] - iv[0] if iv else rec.get("minutes", 0)


def order_difference(rec):
    """命令（変更があれば変更）と実際の時間の違い。

    戻り値は None（命令が無い、または同じ）か、
    {"order_minutes": 命令の長さ, "actual_minutes": 実際の長さ（休憩前）,
     "diff_minutes": 実際−命令}。計算は実際で行い、違いは見える形にする。
    """
    oiv = effective_order_interval(rec)
    aiv = actual_interval(rec)
    if not oiv or not aiv or oiv == aiv:
        return None
    return {"order_minutes": oiv[1] - oiv[0],
            "actual_minutes": aiv[1] - aiv[0],
            "diff_minutes": (aiv[1] - aiv[0]) - (oiv[1] - oiv[0])}


def break_intervals(rec):
    """休憩・休息の時刻の一覧（開始分, 終了分, 内容）。計算から除く。

    長さだけの休憩は時刻が分からないため、ここには入れない
    （合計からは record_minutes で引く。時間外・振替・代休では
    深夜の判定に休憩の時刻が要るため、入力で時刻を必須にする）。
    """
    return [(b["start"], b["end"], b["note"])
            for b in normalized_breaks(rec) if b["timed"]]


def is_night(clock, params):
    """時刻（0時からの分）が深夜の帯に入るか。帯はパラメータで決まる。"""
    ns, ne = params["night_start_minutes"], params["night_end_minutes"]
    if ns <= ne:
        return ns <= clock < ne
    return clock >= ns or clock < ne  # 22時〜翌5時のように日をまたぐ帯


def work_segments(rec, params=None):
    """勤務の時間を、深夜と通常、休憩を除いて分ける。

    深夜の帯はパラメータ（深夜の開始・終了時刻）で決まる。
    戻り値は [(開始分, 終了分, 深夜かどうか)] の一覧。時刻が無ければ空。
    """
    params = params or premium_params()
    iv = effective_interval(rec)
    if not iv:
        return []
    start, end = iv
    points = {start, end}
    for day in (-1, 0, 1, 2):
        for boundary in (day * 24 * 60 + params["night_start_minutes"],
                         day * 24 * 60 + params["night_end_minutes"],
                         day * 24 * 60):
            if start < boundary < end:
                points.add(boundary)
    breaks = break_intervals(rec)
    for bs, be, _ in breaks:
        for pt in (bs, be):
            if start < pt < end:
                points.add(pt)
    ordered = sorted(points)
    segments = []
    for a, b in zip(ordered, ordered[1:]):
        if b <= a:
            continue
        mid = (a + b) / 2
        in_break = False
        for bs, be, _ in breaks:
            if bs <= mid < be:
                in_break = True
        if in_break:
            continue
        clock = mid % (24 * 60)
        night = is_night(clock, params)
        segments.append((a, b, night))
    return segments


def base_category(day_type, night):
    if day_type == "勤務日":
        return "B" if night else "A"
    return "D" if night else "C"  # 週休日・休日


def over_category(base):
    """累計60時間を超えた分の区分（60時間超用様式）。"""
    return {"A": "B_125", "C": "B_135", "B": "E_150", "D": "E_160"}[base]


MANUAL_CATEGORY_KEYS = ("A", "B", "C", "D", "B_125", "B_135",
                        "E_150", "E_160", "時刻なし")


def manual_correction(rec):
    """幹部職員の手修正（区分ごとの時間数）。無ければ None。"""
    mc = rec.get("manual_correction")
    return mc if isinstance(mc, dict) and mc.get("categories") else None


def segment_day_type(rec, seg_start_min, params):
    """日をまたぐ場合の区間ごとの区分。パラメータで0時切替／開始日固定を切り替える。"""
    base = rec.get("day_type") or ("週休日" if rec.get("holiday_work") else "勤務日")
    if seg_start_min >= 24 * 60 and params.get("cross_day_mode", "by_clock") == "by_clock":
        nxt = rec.get("next_day_type")
        if nxt in DAY_TYPES:
            return nxt
    return base


def is_counted_in_cumulative(day_type, params):
    """月の60時間累計に含める区分か。休日は除外。週休日はパラメータで切替。"""
    if day_type == "休日":
        return False
    if day_type == "週休日" and not params.get("include_weekly_holiday_in_cumulative", True):
        return False
    return True


def classify_record(rec, cumulative_before=0, params=None, ignore_manual=False):
    """1件の時間を割増区分へ分ける。累計の扱いはパラメータ（休日除外・週休日切替）に従う。

    cumulative_before は、その月のこの記録より前の累計（分）。
    戻り値: 区分ごとの分、合計、累計に入る分、この記録の後の累計。
    """
    day_type = rec.get("day_type") or ("週休日" if rec.get("holiday_work") else "勤務日")
    params = params or premium_params()
    counted = is_counted_in_cumulative(day_type, params)
    mc = None if ignore_manual else manual_correction(rec)
    if mc:
        # 手修正: 区分ごとの時間数は幹部職員の修正値を正とする。
        categories = {k: int(v) for k, v in mc["categories"].items() if int(v)}
        total = sum(categories.values())
        counted_minutes = total if counted else 0
        return {"categories": categories, "total_minutes": total,
                "counted_minutes": counted_minutes,
                "cumulative_after": cumulative_before + counted_minutes,
                "day_type": day_type, "manual": True}
    categories = {}
    segments = work_segments(rec, params)
    if not segments:
        minutes = rec.get("minutes", 0)
        categories["時刻なし"] = minutes
        counted_minutes = minutes if counted else 0
        return {"categories": categories, "total_minutes": minutes,
                "counted_minutes": counted_minutes,
                "cumulative_after": cumulative_before + counted_minutes,
                "day_type": day_type}
    cumulative = cumulative_before
    total = 0
    counted_total = 0
    for a, b, night in segments:
        length = b - a
        total += length
        seg_dt = segment_day_type(rec, a, params)
        seg_counted = is_counted_in_cumulative(seg_dt, params)
        base = base_category(seg_dt, night)
        if not seg_counted:
            categories[base] = categories.get(base, 0) + length
            continue
        # 累計の境目（パラメータ）で分ける
        room = max(0, params["cumulative_threshold_minutes"] - cumulative)
        under = min(length, room)
        over = length - under
        if under:
            categories[base] = categories.get(base, 0) + under
        if over:
            oc = over_category(base)
            categories[oc] = categories.get(oc, 0) + over
        cumulative += length
        counted_total += length
    return {"categories": categories, "total_minutes": total,
            "counted_minutes": counted_total,
            "cumulative_after": cumulative, "day_type": day_type}


def record_minutes(rec):
    """実際の時間（分）＝ 終了 − 開始 − 休憩。これがすべての計算の正。

    時刻のある休憩は区間で除き、長さだけの休憩は合計から引く。
    開始・終了が無い旧データだけ、保存された分を使う。
    """
    if not actual_interval(rec):
        return rec.get("minutes", 0)
    segments = work_segments(rec)
    total = sum(b - a for a, b, _ in segments)
    total -= sum(b["minutes"] for b in normalized_breaks(rec) if not b["timed"])
    return total


def weekly_excess_by_record(data, staff_id):
    """週38時間45分超の割増0.25の対象分を、記録ごとに返す。

    週の起算日が未確定なら計算しない（手修正分のみ）。
    - 時間外: 振替分（sub_date あり）は除く。
    - 振替（週休日の振替）: 同じ週の中で休む場合は相殺（割増0%）。
      週をまたいで休む場合は、出勤週に加算して枠超分を25%対象とし、
      休む週の勤務時間から差し引く。
    - 代休（休日の代休）: 週休日の振替と区別し、週枠の振替相殺には入れない。
    """
    settings = data["settings"]
    week_start = settings["week_start_weekday"]["value"]
    manual_weekly = {}
    for r in active_records(data, staff_id, "時間外"):
        mc = manual_correction(r)
        if mc and mc.get("weekly_excess_minutes") is not None:
            manual_weekly[r["id"]] = int(mc["weekly_excess_minutes"])
    if week_start is None:
        # 週の起算日が未確定でも、手修正で明示された週超の対象分は出す
        return manual_weekly
    frame = settings["weekly_frame_minutes"]["value"]
    recs = [r for r in active_records(data, staff_id)
            if r["kind"] in ("勤務日", "時間外")
            or (r["kind"] == "振替・代休" and r.get("leave_kind") == "振替")]
    recs.sort(key=lambda r: (r["date"], effective_interval(r)[0]
                             if effective_interval(r) else 0, r["id"]))
    result = {}
    weeks = {}
    week_deductions = {}
    same_week_sub_ids = set()
    for r in recs:
        d = date.fromisoformat(r["date"])
        wk_key = week_period(d, week_start)[0].isoformat()
        if r["kind"] == "振替・代休" and r.get("leave_kind") == "振替":
            rest_date_str = r.get("taken_date") or r.get("planned_date")
            if rest_date_str:
                try:
                    rd = date.fromisoformat(str(rest_date_str))
                    rest_wk_key = week_period(rd, week_start)[0].isoformat()
                except ValueError:
                    rest_wk_key = None
                if rest_wk_key == wk_key:
                    same_week_sub_ids.add(r["id"])
                    continue  # 同じ週の振替は相殺（割増0%）
                if rest_wk_key and rest_wk_key != wk_key:
                    rest_mins = (int(r.get("taken_minutes", 0) or 0)
                                 if r.get("taken_date") else record_minutes(r))
                    week_deductions[rest_wk_key] = week_deductions.get(rest_wk_key, 0) + rest_mins
        weeks.setdefault(wk_key, []).append(r)
    for wk_key, week_recs in weeks.items():
        deduction = week_deductions.get(wk_key, 0)
        running = 0
        for r in week_recs:
            if r["id"] in same_week_sub_ids:
                continue
            minutes = record_minutes(r)
            if r["kind"] == "時間外" and r.get("sub_date"):
                continue  # 振替分を除く
            if r["kind"] == "勤務日" and deduction > 0:
                used_ded = min(minutes, deduction)
                minutes -= used_ded
                deduction -= used_ded
            if r["kind"] == "時間外" or (r["kind"] == "振替・代休" and r.get("leave_kind") == "振替"):
                excess = max(0, running + minutes - frame)
                excess = min(excess, minutes)
                if excess:
                    result[r["id"]] = excess
            running += minutes
    result.update(manual_weekly)
    return result


def can_view_staff(data, viewer, staff_id):
    target = next((s for s in data["staff"] if s["id"] == staff_id), None)
    if target is None:
        return None
    if viewer["id"] == staff_id or viewer["role"] == "給与担当":
        return target
    if viewer["role"] in MANAGER_ROLES and target["dept"] == viewer["dept"]:
        return target
    return None


def order_book(data, viewer, staff_id, month, approved_only=False):
    """時間外勤務命令簿（職員1人・月1枚）の行と合計を作る。"""
    target = can_view_staff(data, viewer, staff_id)
    if target is None:
        return None
    rows_recs = [r for r in data["records"]
                 if r["staff_id"] == staff_id and r["kind"] == "時間外"
                 and r["status"] != "取り消し" and r["date"].startswith(month)
                 and can_view(data, viewer, r)
                 and (not approved_only or r["status"] == "承認済み")]
    rows_recs.sort(key=lambda r: (r["date"],
                                  effective_interval(r)[0] if effective_interval(r) else 0,
                                  r["id"]))
    params = premium_params(data)
    threshold = params["cumulative_threshold_minutes"]
    weekly = weekly_excess_by_record(data, staff_id)
    week_known = data["settings"]["week_start_weekday"]["value"] is not None
    # 累計の母集団は承認済みの記録に統一する（給与CSVと同じ計算。指摘6）。
    # 承認前の行は、承認済み累計を起点に区分を仮に示し、累計は進めない。
    cumulative = 0
    rows, totals = [], {}
    totals_approved, totals_pending = {}, {}
    for r in rows_recs:
        cls = classify_record(r, cumulative, params)
        system_cls = classify_record(r, cumulative, params, ignore_manual=True)
        if r["status"] == "承認済み":
            cumulative = cls["cumulative_after"]
        for k, v in cls["categories"].items():
            totals[k] = totals.get(k, 0) + v
            bucket = totals_approved if r["status"] == "承認済み" else totals_pending
            bucket[k] = bucket.get(k, 0) + v
        row = public_record(data, r, today_jst())
        row.update({"day_type": cls["day_type"], "categories": cls["categories"],
                    "system_categories": system_cls["categories"],
                    "manual_correction": manual_correction(r),
                    "total_minutes": cls["total_minutes"],
                    "cumulative_minutes": cumulative,
                    "cumulative_basis": "承認済みの記録だけの累計（休日勤務を含めない。週休日は含める）",
                    "weekly_excess_minutes": weekly.get(
                        r["id"], 0 if week_known else None),
                    "weekday": "月火水木金土日"[date.fromisoformat(r["date"]).weekday()]})
        rows.append(row)
    return {
        "staff": public_staff(target), "month": month, "rows": rows,
        "totals": totals, "totals_approved": totals_approved,
        "totals_pending": totals_pending,
        "cumulative_minutes": cumulative,
        "weekly_excess_total": (
            sum(r["weekly_excess_minutes"] or 0 for r in rows)
            if (week_known or any(r["weekly_excess_minutes"] is not None
                                  for r in rows)) else None),
        "premium_summary": {
            "cumulative_minutes": cumulative,
            "remaining_to_sixty_minutes": threshold - cumulative,
            "sixty_hour_minutes": threshold,
            "threshold_minutes": threshold,
            "parameters": params,
            "parameter_text": premium_parameter_text(params),
            "note": "累計は承認済みの記録だけを数え、休日勤務を含めません（週休日の分は含めます）",
        },
        "form": (f"{threshold // 60}時間超用" if cumulative > threshold
                 else f"{threshold // 60}時間以下用"),
        "near_sixty": cumulative > threshold - 5 * 60,
        "category_labels": category_labels(params),
        "category_rates": category_rates(params),
        "parameters": params,
        "parameter_text": premium_parameter_text(params),
        "ledger_source": LEDGER_SOURCE,
    }


def taken_minutes_as_of(rec, as_of_date_iso=None):
    """指定日（as_of_date_iso）までに消化された振替・代休の時間（分）を返す。"""
    entries = rec.get("taken_entries")
    if isinstance(entries, list):
        return sum(int(e.get("minutes", 0) or 0) for e in entries
                   if as_of_date_iso is None or (e.get("date") or "") <= as_of_date_iso)
    tm = int(rec.get("taken_minutes", 0) or 0)
    if tm <= 0:
        return 0
    td = rec.get("taken_date")
    if as_of_date_iso is None or not td or str(td) <= as_of_date_iso:
        return tm
    return 0


def leave_book(data, viewer, staff_id, month):
    """振替等命令確認簿の行と、未消化分の繰り越しを作る（対象月の末日時点で集計）。"""
    target = can_view_staff(data, viewer, staff_id)
    if target is None:
        return None
    recs = [r for r in data["records"]
            if r["staff_id"] == staff_id and r["kind"] == "振替・代休"
            and r["status"] != "取り消し" and can_view(data, viewer, r)]
    recs.sort(key=lambda r: (r["date"], r["id"]))
    month_start = month + "-01"
    prev_month_end = (date.fromisoformat(month_start) - timedelta(days=1)).isoformat()
    month_end = ((date.fromisoformat(month_start) + timedelta(days=32)).replace(day=1)
                 - timedelta(days=1))
    month_end_iso = month_end.isoformat()
    carryover = sum(r["minutes"] - taken_minutes_as_of(r, prev_month_end)
                    for r in recs if r["date"] < month_start)
    work_cum = taken_cum = 0
    rows = []
    for r in recs:
        if r["date"] > month_end_iso:
            continue
        taken_as_of = taken_minutes_as_of(r, month_end_iso)
        work_cum += r["minutes"]
        taken_cum += taken_as_of
        if not r["date"].startswith(month):
            continue
        row = public_record(data, r, today_jst())
        row.update({"work_cumulative": work_cum, "taken_cumulative": taken_cum,
                    "taken_minutes_as_of": taken_as_of,
                    "balance_minutes": r["minutes"] - taken_as_of})
        rows.append(row)
    return {"staff": public_staff(target), "month": month, "rows": rows,
            "carryover_minutes": carryover,
            # 未消化分は対象月の終わり時点。後の月の消化で過去の帳票が変わらない
            "undigested_minutes": sum(r["minutes"] - taken_minutes_as_of(r, month_end_iso)
                                      for r in recs
                                      if r["date"] <= month_end_iso),
            "ledger_source": LEDGER_SOURCE}


# ---- 見られる範囲の判定はここ1か所 ----

def dept_since(staff):
    hist = staff.get("dept_history") or []
    return hist[-1]["from"] if hist else "2000-01-01"


def can_view(data, viewer, rec):
    owner = next((s for s in data["staff"] if s["id"] == rec["staff_id"]), None)
    if owner is None:
        return False
    if viewer["id"] == rec["staff_id"]:
        return True
    if viewer["role"] == "給与担当":
        # 承認済みだけ。取り消しは、承認されていたものだけ履歴として見られる
        return rec["status"] == "承認済み" or (
            rec["status"] == "取り消し" and rec.get("approved_by"))
    if viewer["role"] in MANAGER_ROLES:
        # 自分の課・係の部下だけ。異動前の過去の記録は見られない
        # （異動者の過去は本人と給与担当だけが見られる）
        if (owner["dept"] == viewer["dept"]
                and rec["date"] >= dept_since(owner)):
            return True
    # 不在代理は、いま自分の番の段階の記録だけ見られる
    return approver_for(data, viewer, rec) is not None


def can_edit(data, viewer, rec):
    if rec["status"] == "取り消し" or not can_view(data, viewer, rec):
        return False
    if viewer["id"] == rec["staff_id"]:
        # 承認が始まった後・承認後は本人は直せない（差し戻しで戻る）
        return rec["status"] == "入力済み" and approval_step(rec) == 0
    return False  # 幹部・給与は承認・審査だけ。他人の記録は直せない


def public_staff(s):
    out = {k: s.get(k, "") for k in ("id", "name", "dept", "role", "title", "active")}
    out["is_sample"] = bool(s.get("is_sample"))
    out["must_change_password"] = bool(s.get("must_change_password"))
    out["expense"] = s.get("expense") or {"account": "", "kan": "", "kou": "",
                                          "moku": "", "business": "", "budget_dept": ""}
    return out


def stamp_progress(rec):
    """決裁・確認の印の進み具合。承認の条件にはしないが、そろっていないことが分かる形にする。"""
    if rec["kind"] == "振替・代休":
        stages = ["起票", "振替確認（本人）", "未消化分振替確認",
                  "係長", "課長補佐", "主務課長", "確認", "審査"]
    else:
        stages = ["起票", "従事者確認", "係長", "課長補佐", "主務課長", "確認", "審査"]
    stamps = rec.get("stamps") or {}
    done = [s for s in stages if s in stamps]
    return {"stages": stages, "done": done,
            "missing": [s for s in stages if s not in stamps]}



def approval_step(rec):
    """承認の進み具合 0〜4。次に承認する段階は APPROVAL_STAGES[step]。"""
    step = rec.get("approval_step")
    if isinstance(step, int):
        return max(0, min(len(APPROVAL_STAGES), step))
    return 3 if rec.get("status") == "承認済み" else 0


def approval_state(rec):
    """承認状態を人が読める形にする（画面・一覧・承認画面で共通）。"""
    step = approval_step(rec)
    if rec.get("status") == "取り消し":
        label = "取り消し"
    elif step >= len(APPROVAL_STAGES):
        label = "承認済み（給与審査まで完了）"
    elif step == 3:
        label = "主務課長まで承認済み・給与審査待ち"
    else:
        label = f"{APPROVAL_STAGES[step]}の承認待ち"
    return {"step": step, "stages": list(APPROVAL_STAGES),
            "next_stage": (APPROVAL_STAGES[step]
                           if step < len(APPROVAL_STAGES) else None),
            "label": label,
            "approvals": rec.get("approvals") or []}


def active_proxy(data, absent_id, proxy_id, today=None):
    """不在代理が今日有効か。期間（開始日〜終了日）の中でだけ効く。"""
    today = (today or today_jst()).isoformat()
    for px in data.get("proxies") or []:
        if (px.get("absent_id") == absent_id and px.get("proxy_id") == proxy_id
                and px.get("from", "") <= today <= px.get("to", "")):
            return px
    return None


def approver_for(data, viewer, rec):
    """viewer が次の段階を承認できるか。できる場合は (段階, 代理の不在者) を返す。

    本人の記録は自分で承認できない。段階の立場本人か、その段階の
    立場の不在者から期間登録された代理だけが承認できる。
    """
    step = approval_step(rec)
    if step >= len(APPROVAL_STAGES) or rec.get("status") == "取り消し":
        return None
    if viewer["id"] == rec["staff_id"]:
        return None
    stage = APPROVAL_STAGES[step]
    owner = next((x for x in data["staff"] if x["id"] == rec["staff_id"]), None)
    if stage == "給与審査":
        if viewer["role"] == "給与担当":
            return stage, None
        # 給与担当の不在代理（給与担当から登録された期間内だけ）
        for px in data.get("proxies") or []:
            absent = next((x for x in data["staff"]
                           if x["id"] == px.get("absent_id")), None)
            if (absent and absent["role"] == "給与担当"
                    and active_proxy(data, absent["id"], viewer["id"])):
                return stage, absent
        return None
    # 係長・課長補佐・主務課長: 自分の課・係の部下の記録だけ
    if owner is None or viewer["dept"] != owner["dept"]:
        return None
    if rec["date"] < dept_since(owner):
        return None  # 異動者の過去は幹部には見えない・承認もできない
    if viewer["role"] == stage:
        return stage, None
    for px in data.get("proxies") or []:
        absent = next((x for x in data["staff"]
                       if x["id"] == px.get("absent_id")), None)
        if (absent and absent["role"] == stage
                and absent["dept"] == owner["dept"]
                and active_proxy(data, absent["id"], viewer["id"])):
            return stage, absent
    return None


def advance_vacant_stages(data, rec):
    """課に係長・課長補佐が空席の場合、その段を自動で省略し履歴に残す。

    主務課長・給与審査は絶対に省略しない。一時不在（職員が存在する場合）も省略しない。
    """
    owner = next((x for x in data["staff"] if x["id"] == rec["staff_id"]), None)
    if owner is None or rec.get("status") == "取り消し":
        return []
    skipped = []
    while approval_step(rec) < 2:  # 0=係長, 1=課長補佐 のみ対象
        stage = APPROVAL_STAGES[approval_step(rec)]
        has_role = any(
            s.get("active") and s.get("dept") == owner["dept"]
            and s.get("role") == stage and s["id"] != rec["staff_id"]
            for s in data["staff"]
        )
        if has_role:
            break
        rec.setdefault("approvals", []).append({
            "stage": stage, "by": "SYSTEM", "skipped": True,
            "reason": "空席のため省略",
            "at": now_jst().isoformat(timespec="seconds"),
        })
        rec["approval_step"] = approval_step(rec) + 1
        skipped.append(stage)
    return skipped


def mark_affected_reconfirm(data, staff_id, month, changed_date, reason_text):
    """過去日付の追加・更新や手修正で同月の後続承認済み記録に影響がある場合、再確認印を付ける。"""
    affected = []
    for r in data["records"]:
        if (r["staff_id"] == staff_id and r["kind"] == "時間外"
                and r["status"] == "承認済み"
                and r["date"].startswith(month)
                and r["date"] > changed_date):
            r["needs_reconfirm"] = True
            r["reconfirm_reason"] = reason_text
            affected.append(r["id"])
    return affected


SAMPLE_PASSWORDS = {"S001": "sample001", "S002": "sample002",
                    "K101": "samplek11", "K102": "samplek12",
                    "K001": "samplek01", "P001": "samplep01"}


def trial_staff(data):
    """試用・検証モードで切り替えられる職員（架空のサンプルだけ）。

    試用中は、サンプルが無効になっていても立場として選べる。
    選んだときに有効へ戻す。無効化の操作で試用が黙って終わり、
    IDと合言葉でも入れない状態を作らないためである。
    """
    if not trial_mode(data):
        return []
    return [s for s in data["staff"] if s.get("is_sample")]


def trial_mode(data):
    """試用・検証モードかどうか。設定で明示する。

    給与担当がサンプル職員を全員無効にすると、設定も自動で
    実運用（False）になり、合言葉なしの切り替えはサーバー側でも
    できなくなる（画面で隠すだけにしない）。
    """
    item = (data.get("settings") or {}).get("trial_mode") or {}
    return bool(item.get("value"))


def trial_payload(data):
    staff = trial_staff(data)
    return {"trial_mode": bool(staff),
            "trial_staff": [{"id": s["id"], "name": s["name"],
                             "role": s["role"], "dept": s["dept"]}
                            for s in staff]}


def premium_snapshot(data, params):
    """全職員の時間外の区分の内訳を、パラメータごとに比べるための写し。

    命令簿・給与CSVと同じ母集団（承認済みの累計を起点）で数える。
    設定変更の影響（過去の集計がどう変わるか）を先に示すために使う。
    """
    result = {}
    groups = {}
    for r in data["records"]:
        if r["kind"] == "時間外" and r["status"] != "取り消し":
            groups.setdefault((r["staff_id"], r["date"][:7]), []).append(r)
    for group in groups.values():
        group.sort(key=lambda r: (r["date"],
                                  effective_interval(r)[0]
                                  if effective_interval(r) else 0, r["id"]))
        cumulative = 0
        for r in group:
            cls = classify_record(r, cumulative, params)
            result[r["id"]] = cls["categories"]
            if r["status"] == "承認済み":
                cumulative = cls["cumulative_after"]
    return result


def _example_interval(params, band):
    """場面の例の開始・終了（分）を、パラメータの深夜の帯から作る。

    例の数字は手書きにせず、実際の計算（classify_record）で出すため、
    開始・終了だけを帯に合わせて作り、結果は計算に任せる。
    """
    ns, ne = params["night_start_minutes"], params["night_end_minutes"]
    if band == "通常のみ":
        # 深夜の開始の2時間前から開始まで（通常の帯の中）
        return ns - 120, ns
    if band == "深夜のみ":
        return ns, ns + 120
    # 境目をまたぐ: 深夜の開始の1時間前から1時間後まで
    return ns - 60, ns + 60


def _time_fields(start, end):
    def hhmm(m):
        m %= 24 * 60
        return f"{m // 60:02d}:{m % 60:02d}"
    return {"start_time": hhmm(start), "end_time": hhmm(end),
            "end_next_day": end >= 24 * 60 or end <= start}


def premium_logic_table(data):
    """割増ロジックの確認画面の場面表。例は実際の計算で出す。

    場面は、その日の区分（勤務日・週休日・休日）×時間帯（通常のみ・
    深夜のみ・境目をまたぐ）×月の累計（境目以下・境目をまたぐ・境目超）
    の組み合わせを漏れなく並べる。週の合計（枠以下・超）は、区分とは
    別に重なる割増として、別の表で示す。100%は通常勤務の分であり、
    割増率は「100%＋割増分」として読む。
    """
    params = premium_params(data)
    threshold = params["cumulative_threshold_minutes"]
    labels = category_labels(params)
    rates = category_rates(params)
    dates = {"勤務日": "2026-12-07", "週休日": "2026-12-05",
             "休日": "2026-12-06"}
    scenes = []
    number = 0
    for day_type in ("勤務日", "週休日", "休日"):
        for band in ("通常のみ", "深夜のみ", "境目をまたぐ"):
            for cum_label, before in (
                    ("境目以下", 0),
                    ("境目をまたぐ", max(0, threshold - 60)),
                    ("境目超", threshold)):
                number += 1
                start, end = _example_interval(params, band)
                rec = {"id": f"EX{number:02d}", "staff_id": "EXAMPLE",
                       "kind": "時間外", "date": dates[day_type],
                       "day_type": day_type, "status": "入力済み",
                       "minutes": end - start, "breaks": [],
                       **_time_fields(start, end)}
                cls = classify_record(rec, before, params)
                cats = cls["categories"]
                result = "、".join(
                    f"{labels.get(k, k)} {fmt_minutes(v)}"
                    for k, v in cats.items())
                rate_text = "、".join(
                    f"{labels.get(k, k)}（100%＋{rates[k] - 100}%）"
                    for k in cats)
                scenes.append({
                    "id": f"L{number:02d}",
                    "day_type": day_type, "band": band,
                    "cumulative": cum_label,
                    "cumulative_before_minutes": before,
                    "example": (
                        f"{day_type}の{clock_text(start)}〜"
                        f"{'翌' if end >= 24 * 60 else ''}{clock_text(end)}"
                        f"（休憩なし、実際の時間{fmt_minutes(end - start)}）"
                        f"で、月の累計が{cum_label}"
                        f"（この記録の前は{fmt_minutes(before)}）なら、{result}"),
                    "categories": cats,
                    "category_labels": {k: labels.get(k, k) for k in cats},
                    "rate_text": rate_text,
                    "counted_minutes": cls["counted_minutes"],
                    "test": "PremiumLogicTableTest.test_all_scenes",
                })
    # 休憩が境目をまたぐ例（実際の計算で出す）
    ns = params["night_start_minutes"]
    rec = {"id": "EXB", "staff_id": "EXAMPLE", "kind": "時間外",
           "date": dates["勤務日"], "day_type": "勤務日",
           "status": "入力済み", "minutes": 150,
           "breaks": [{"start": _time_fields(ns, ns + 30)["start_time"],
                       "end": _time_fields(ns, ns + 30)["end_time"],
                       "end_next_day": ns + 30 >= 24 * 60, "note": "休息"}],
           **_time_fields(ns - 60, ns + 120)}
    cls = classify_record(rec, 0, params)
    break_example = {
        "id": "LB", "day_type": "勤務日", "band": "境目をまたぐ（休憩あり）",
        "cumulative": "境目以下", "cumulative_before_minutes": 0,
        "example": (f"勤務日の{clock_text(ns - 60)}〜"
                    f"{'翌' if ns + 120 >= 24 * 60 else ''}{clock_text(ns + 120)}で、"
                    f"休憩が{clock_text(ns)}〜{clock_text(ns + 30)}なら、"
                    f"休憩は深夜の帯から引かれ、"
                    + "、".join(f"{labels.get(k, k)} {fmt_minutes(v)}"
                                for k, v in cls["categories"].items())),
        "categories": cls["categories"],
        "category_labels": {k: labels.get(k, k) for k in cls["categories"]},
        "rate_text": "、".join(
            f"{labels.get(k, k)}（100%＋{rates[k] - 100}%）"
            for k in cls["categories"]),
        "counted_minutes": cls["counted_minutes"],
        "test": "PremiumLogicTableTest.test_break_example",
    }
    # 週の合計の場面（区分とは別に重なる割増）。合成データで実際に計算する
    frame = data["settings"]["weekly_frame_minutes"]["value"] or 2325
    weekly_scenes = []
    def weekly_example(label, work_days, overtime, sub=False):
        settings = dict(data["settings"])
        settings["week_start_weekday"] = {
            "value": 0, "source": "割増ロジック確認画面の例", "effective": None}
        records = []
        for i in range(work_days):
            records.append({
                "id": f"W{i}", "staff_id": "EXAMPLE", "kind": "勤務日",
                "date": f"2026-12-{7 + i:02d}", "day_type": "勤務日",
                "status": "承認済み", "minutes": 465, "breaks": [],
                "start_time": "08:30", "end_time": "17:15",
                "end_next_day": False})
        records.append({
            "id": "WO", "staff_id": "EXAMPLE", "kind": "時間外",
            "date": "2026-12-11", "day_type": "勤務日",
            "status": "承認済み", "minutes": overtime, "breaks": [],
            "start_time": "17:15",
            "end_time": _time_fields(17 * 60 + 15,
                                     17 * 60 + 15 + overtime)["end_time"],
            "end_next_day": False,
            "sub_date": "2026-12-14" if sub else None})
        fake = {"staff": data["staff"], "records": records,
                "settings": settings, "history": [], "seq": 0}
        excess = weekly_excess_by_record(fake, "EXAMPLE").get("WO", 0)
        total = work_days * 465 + overtime
        return {"label": label, "week_total_minutes": total,
                "frame_minutes": frame,
                "diff_minutes": frame - total,
                "weekly_excess_minutes": excess,
                "rate_percent": params["weekly_excess_rate_percent"],
                "example": (f"週の合計が{fmt_minutes(total)}"
                            f"（枠{fmt_minutes(frame)}との差{fmt_minutes(frame - total)}）"
                            f"の週に、時間外{fmt_minutes(overtime)}がある場合、"
                            f"週の枠を超えた分の割増{params['weekly_excess_rate_percent']}%"
                            f"（{params['weekly_excess_rate_percent'] / 100:g}）の対象は"
                            f"{fmt_minutes(excess)}です"
                            + ("。振替・代休の指定がある時間外は対象から除きます"
                               if sub else "")),
                "test": "PremiumLogicTableTest.test_weekly_scenes"}
    weekly_scenes.append(weekly_example("週の合計が枠以下", 4, 60))
    weekly_scenes.append(weekly_example("週の合計が枠を超える", 5, 120))
    weekly_scenes.append(weekly_example(
        "週の合計が枠を超えるが、振替・代休の指定がある", 5, 120, sub=True))
    # 場面当てはめ表: 区分 × 通常/深夜 × 累計60h以下/超 × 週38:45以下/超
    matrix = []
    for day_type in ("勤務日", "週休日", "休日"):
        for band, night in (("通常", False), ("深夜", True)):
            for cum_label, before in (("累計の境目以下", 0),
                                      ("累計の境目超", threshold)):
                for week_label, week_over in (("週の枠以下", False),
                                              ("週の枠超", True)):
                    start, end = _example_interval(
                        params, "深夜のみ" if night else "通常のみ")
                    ex = {"id": "MX", "staff_id": "EXAMPLE", "kind": "時間外",
                          "date": dates[day_type], "day_type": day_type,
                          "status": "入力済み", "minutes": end - start,
                          "breaks": [], **_time_fields(start, end)}
                    cls = classify_record(ex, before, params)
                    cats = cls["categories"]
                    base_text = "、".join(
                        f"{labels.get(k, k)} {fmt_minutes(v)}"
                        for k, v in cats.items())
                    matrix.append({
                        "day_type": day_type, "band": band,
                        "cumulative": cum_label, "week": week_label,
                        "rate_text": base_text + (
                            f" ＋ 週超の割増{params['weekly_excess_rate_percent']}%"
                            f"（{params['weekly_excess_rate_percent'] / 100:g}）が重なる"
                            if week_over else "（週超の割増なし）"),
                        "categories": cats,
                        "weekly_rate_percent": (
                            params["weekly_excess_rate_percent"] if week_over else 0),
                        "test": "PremiumLogicTableTest.test_matrix"})
    parameter_rows = [
        {"key": key, "label": PREMIUM_PARAM_LABELS[key], "value": params[key],
         "source": params[key + "_source"],
         "effective": params[key + "_effective"]}
        for key in PREMIUM_PARAM_DEFAULTS]
    return {
        "parameters": params,
        "parameter_rows": parameter_rows,
        "matrix": matrix,
        "parameter_text": premium_parameter_text(params),
        "base_rows": [
            {"label": "通常勤務（勤務日の通常の時間）", "rate_percent": 100,
             "scene": "割増なし。週の合計には入るが、時間外の区分には入らない",
             "test": "PremiumLogicTableTest.test_base_rows"},
            {"label": "時間外の割増率の読み方", "rate_percent": None,
             "scene": "勤務日（深夜以外）125%は「100%＋25%」、週休日・休日（深夜以外）135%は「100%＋35%」のように、"
                      "100%の通常分に割増分が乗った率として読む",
             "test": "PremiumLogicTableTest.test_base_rows"},
        ],
        "scenes": scenes,
        "break_example": break_example,
        "weekly_scenes": weekly_scenes,
        "note": ("休日勤務は月の累計に入らないため、累計が境目を超えていても"
                 "区分は週休日・休日の率のままです。週の枠を超えた分の割増は、区分とは"
                 "別の欄で対象分を数えます。金額の計算はしません。"),
    }


def timeline_segments(data, rec, cumulative_before=0):
    """確定前のロジック確認用に、時間帯ごとの場面と割増率を並べる。

    例: 21:00〜22:00 勤務日（深夜以外）125% / 22:00〜22:30 休憩 /
        22:30〜翌1:00 勤務日の深夜150%
    累計の境目をまたぐ勤務は、境目のところで分けて表示する。
    計算は classify_record と同じパラメータ・同じ境目を使う。
    """
    params = premium_params(data)
    labels, rates = category_labels(params), category_rates(params)
    day_type = rec.get("day_type") or "勤務日"
    counted = day_type != "休日"
    iv = actual_interval(rec)
    if not iv:
        return []
    start, end = iv
    points = {start, end}
    for day in (-1, 0, 1, 2):
        for boundary in (day * 24 * 60 + params["night_start_minutes"],
                         day * 24 * 60 + params["night_end_minutes"],
                         day * 24 * 60):
            if start < boundary < end:
                points.add(boundary)
    breaks = break_intervals(rec)
    for bs, be, _ in breaks:
        for pt in (bs, be):
            if start < pt < end:
                points.add(pt)

    def clock(m):
        return ("翌" if m >= 24 * 60 else "") + f"{(m % (24*60))//60}:{(m % 60):02d}"

    out, cumulative = [], cumulative_before
    ordered = sorted(points)
    for a, b in zip(ordered, ordered[1:]):
        if b <= a:
            continue
        mid = (a + b) / 2
        br = next(((bs, be, note) for bs, be, note in breaks
                   if bs <= mid < be), None)
        if br:
            out.append({"start": clock(a), "end": clock(b), "minutes": b - a,
                        "kind": "休憩", "scene": f"休憩（{br[2] or '内容の記入なし'}）",
                        "category": None, "rate_percent": None,
                        "rate_text": "割増の対象外（実際の時間から除く）"})
            continue
        night = is_night(mid % (24 * 60), params)
        base = base_category(day_type, night)
        band = "深夜" if night else "通常"
        # 累計の境目で分ける
        pieces = [(a, b, base)]
        if counted:
            room = max(0, params["cumulative_threshold_minutes"] - cumulative)
            if 0 < room < b - a:
                pieces = [(a, a + room, base),
                          (a + room, b, over_category(base))]
            elif room == 0:
                pieces = [(a, b, over_category(base))]
            cumulative += b - a
        for pa, pb, cat in pieces:
            over = cat not in ("A", "B", "C", "D")
            out.append({
                "start": clock(pa), "end": clock(pb), "minutes": pb - pa,
                "kind": "勤務",
                "scene": (f"{day_type}・{band}"
                          + ("・累計の境目を超えた分" if over else "")),
                "category": cat, "rate_percent": rates.get(cat),
                "rate_text": f"{labels.get(cat, cat)}"})
    # 0時で分かれただけの同じ場面は、表示では1つにまとめる
    merged = []
    for seg in out:
        if (merged and seg["kind"] == "勤務"
                and merged[-1]["kind"] == "勤務"
                and merged[-1]["scene"] == seg["scene"]
                and merged[-1]["category"] == seg["category"]
                and merged[-1]["end"] == seg["start"]):
            merged[-1]["end"] = seg["end"]
            merged[-1]["minutes"] += seg["minutes"]
        else:
            merged.append(dict(seg))
    out = merged
    for br in normalized_breaks(rec):
        if not br["timed"]:
            out.append({"start": "時刻なし", "end": "", "minutes": br["minutes"],
                        "kind": "休憩",
                        "scene": f"休憩（長さだけ。{br['note'] or '内容の記入なし'}）",
                        "category": None, "rate_percent": None,
                        "rate_text": "割増の対象外（実際の時間から除く）"})
    return out


def preview_record(data, viewer, body, existing=None):
    """保存せずに、入力内容のロジック確認（時間帯・場面・率）を作る。"""
    rec = dict(existing or {})
    rec.update(body)
    rec.setdefault("id", "PREVIEW")
    rec["staff_id"] = (existing or {}).get("staff_id", viewer["id"])
    rec["status"] = (existing or {}).get("status", "入力済み")
    rec["minutes"] = record_minutes(rec)
    params = premium_params(data)
    # 累計の起点は承認済みの記録だけ（命令簿・CSVと同じ母集団）
    cumulative_before = 0
    month_recs = [r for r in data["records"]
                  if r["staff_id"] == rec["staff_id"] and r["kind"] == "時間外"
                  and r["status"] == "承認済み"
                  and r["date"][:7] == str(rec.get("date", ""))[:7]
                  and (existing is None or r["id"] != existing["id"])]
    month_recs.sort(key=lambda r: (r["date"], r["id"]))
    for r in month_recs:
        if r["date"] <= str(rec.get("date", "")):
            cumulative_before = classify_record(
                r, cumulative_before, params)["cumulative_after"]
    return {"record": {k: rec.get(k) for k in
                       ("kind", "date", "day_type", "reason", "purpose", "remarks", "start_time",
                        "end_time", "end_next_day", "breaks", "minutes")},
            "timeline": timeline_segments(data, rec, cumulative_before),
            "cumulative_before_minutes": cumulative_before,
            "premium_check": premium_check(data, rec),
            "break_check": break_check(data, rec),
            "parameters": params,
            "parameter_text": premium_parameter_text(params)}


def premium_check(data, rec):
    """入れた後に本人が割増状態を確認するための数字を、計算の置き場で作る。

    区分は命令簿・給与CSVと同じ母集団（承認済みの累計を起点）で数える。
    承認前の記録は「仮」と分かる形にし、今月の累計は承認済み・承認待ち・
    合計を分けて示す。週の合計は、週の起算日が未確定なら計算しない。
    """
    params = premium_params(data)
    threshold = params["cumulative_threshold_minutes"]
    month = rec["date"][:7]
    month_recs = [r for r in data["records"]
                  if r["staff_id"] == rec["staff_id"] and r["kind"] == "時間外"
                  and r["status"] != "取り消し" and r["date"].startswith(month)]
    month_recs.sort(key=lambda r: (r["date"],
                                   effective_interval(r)[0]
                                   if effective_interval(r) else 0, r["id"]))
    cumulative_before = 0
    approved_counted = pending_counted = 0
    for r in month_recs:
        counted = classify_record(r, 0, params)["counted_minutes"]
        if r["status"] == "承認済み":
            approved_counted += counted
        elif r["status"] == "入力済み":
            pending_counted += counted
        if r["id"] == rec["id"]:
            break
        if r["status"] == "承認済み":
            cumulative_before = classify_record(r, cumulative_before, params)["cumulative_after"]
    else:
        # 取り消し済みなど、その月の時間外一覧に無い記録は承認済み累計の末尾で見る
        cumulative_before = approved_counted
    cls = classify_record(rec, cumulative_before, params)
    day_type = cls["day_type"]
    applicable = (rec["kind"] in ("時間外", "振替・代休")
                  or day_type != "勤務日" or bool(rec.get("holiday_work")))
    categories = cls["categories"] if applicable else {}
    over_sixty = sum(v for k, v in categories.items()
                     if k in ("B_125", "B_135", "E_150", "E_160"))
    combined = approved_counted + pending_counted
    settings = data["settings"]
    frame = settings["weekly_frame_minutes"]["value"]
    period = week_period(date.fromisoformat(rec["date"]),
                         settings["week_start_weekday"]["value"])
    if period is None:
        week = {"known": False, "period": None, "total_minutes": None,
                "diff_minutes": None, "frame_minutes": frame,
                "note": "週の起算日が未確定のため、週の合計と枠との差は計算していません"}
    else:
        total = sum(record_minutes(r) for r in data["records"]
                    if r["staff_id"] == rec["staff_id"]
                    and r["kind"] in ("勤務日", "時間外")
                    and r["status"] != "取り消し"
                    and period[0].isoformat() <= r["date"] <= period[1].isoformat())
        week = {"known": True,
                "period": [period[0].isoformat(), period[1].isoformat()],
                "total_minutes": total,
                "diff_minutes": (frame - total) if frame is not None else None,
                "frame_minutes": frame,
                "note": "週の合計は通常勤務（勤務日）と時間外を合わせた、入力済み・承認済みの分です"}
    return {
        "applicable": applicable,
        "provisional": rec["status"] != "承認済み",
        "status": rec["status"], "day_type": day_type,
        "actual_minutes": record_minutes(rec),
        "gross_minutes": gross_minutes(rec),
        "break_minutes_total": break_total_minutes(rec),
        "categories": categories,
        "category_labels": {k: category_labels(params).get(k, k) for k in categories},
        "over_sixty_minutes": over_sixty,
        "cumulative_before_minutes": cumulative_before,
        "cumulative_after_minutes": cls["cumulative_after"],
        "month": month,
        "month_approved_counted_minutes": approved_counted,
        "month_pending_counted_minutes": pending_counted,
        "month_combined_counted_minutes": combined,
        "remaining_to_sixty_approved_minutes": threshold - approved_counted,
        "remaining_to_sixty_combined_minutes": threshold - combined,
        "sixty_hour_minutes": threshold,
        "threshold_minutes": threshold,
        "parameters": params,
        "parameter_text": premium_parameter_text(params),
        "week": week,
        "break_check": break_check(data, rec),
        "basis_note": ("累計は休日勤務を含めません（週休日の分は含めます）。"
                       "区分は承認済みの累計を起点に数え、承認前の記録は仮の表示です。"
                       if applicable else
                       "通常勤務（勤務日）は割増の対象ではありません。週の合計で確認してください。"),
    }


def public_record(data, rec, today):
    r = dict(rec)
    r.setdefault("purpose", "")
    r.setdefault("remarks", "")
    r.setdefault("stamps", {})
    names = {s["id"]: s["name"] for s in data["staff"]}
    r["stamps"] = {stage: {**stamp, "by_name": names.get(stamp.get("by"), stamp.get("by", ""))}
                   for stage, stamp in r["stamps"].items()}
    r["approved_by_name"] = names.get(rec.get("approved_by"), rec.get("approved_by") or "")
    r["stamp_progress"] = stamp_progress(rec)
    if r["kind"] in ("時間外", "勤務日"):
        cls = classify_record(r, 0, premium_params(data))
        r["day_type"] = cls["day_type"]
        r["categories"] = cls["categories"]
        r["total_minutes"] = cls["total_minutes"]
    if r["kind"] == "振替・代休":
        r["remaining_minutes"] = r["minutes"] - r.get("taken_minutes", 0)
        r["leave_status"] = leave_status(r, today)
    # 実際の時間の内訳（開始・終了・休憩・実際）と、命令との違い
    r["gross_minutes"] = gross_minutes(r)
    r["break_minutes_total"] = break_total_minutes(r)
    r["actual_minutes"] = record_minutes(r)
    r["order_difference"] = order_difference(r)
    mc = manual_correction(rec)
    r["manual_correction"] = mc
    if mc:
        names_mc = {s["id"]: s["name"] for s in data["staff"]}
        r["manual_correction"] = {**mc,
                                  "by_name": names_mc.get(mc.get("by"), mc.get("by", ""))}
        r["system_categories"] = classify_record(
            rec, 0, premium_params(data), ignore_manual=True)["categories"]
    submitted = rec.get("submitted_at") or rec.get("created_at") or ""
    try:
        submitted_day = date.fromisoformat(str(submitted)[:10])
        r["waiting_days"] = max(0, (today - submitted_day).days)
    except ValueError:
        r["waiting_days"] = None
    r["premium_check"] = premium_check(data, rec)
    r["approval"] = approval_state(rec)
    names2 = {s["id"]: s["name"] for s in data["staff"]}
    for a in r["approval"]["approvals"]:
        a["by_name"] = names2.get(a.get("by"), a.get("by", ""))
        if a.get("proxy_for"):
            a["proxy_for_name"] = names2.get(a["proxy_for"], a["proxy_for"])
    return r


def summary(data, viewer, today):
    """入口の画面の数字と、判断が要る状態の帯。

    見られる範囲の記録だけを数える（指摘1）。給与担当は承認済みだけ。
    今月の時間外は、今日までの承認済み／承認待ち／未来の予定に分ける（指摘5）。
    """
    settings = data["settings"]
    frame = settings["weekly_frame_minutes"]["value"]
    cap = settings["overtime_cap_minutes"]["value"]
    warning = settings["alert_warning_minutes"]["value"]
    period = week_period(today, settings["week_start_weekday"]["value"])
    month_start = today.replace(day=1)
    month_end = (month_start + timedelta(days=32)).replace(day=1) - timedelta(days=1)

    if viewer["role"] == "一般":
        targets = [viewer]
    elif viewer["role"] in MANAGER_ROLES:
        targets = [s for s in data["staff"] if s["active"] and s["dept"] == viewer["dept"]]
    else:
        targets = [s for s in data["staff"] if s["active"]]
    # 自分の分は末尾に置く（指摘16）
    targets = sorted(targets, key=lambda s: (s["id"] == viewer["id"], s["id"]))

    people, band = [], []
    for s in targets:
        def visible(kind):
            return [r for r in active_records(data, s["id"], kind)
                    if can_view(data, viewer, r)]
        work, over, leave = visible("勤務日"), visible("時間外"), visible("振替・代休")
        week_end = min(period[1], today) if period else None
        # 週の勤務合計は通常勤務（勤務日）と時間外の両方。時間外は別に記録する決まりのため
        week_total = (sum_minutes(work, period[0], week_end)
                      + sum_minutes(over, period[0], week_end)) if period else None
        week_future = (sum_minutes(work, today + timedelta(days=1), period[1])
                       + sum_minutes(over, today + timedelta(days=1), period[1])
                       if period and period[1] > today else 0)
        def counted(recs, lo, hi, statuses):
            return sum(classify_record(r, 0, premium_params(data))["counted_minutes"] for r in recs
                       if lo.isoformat() <= r["date"] <= hi.isoformat()
                       and r["status"] in statuses)
        approved = counted(over, month_start, today, ("承認済み",))
        pending_m = counted(over, month_start, today, ("入力済み",))
        future = counted(over, today + timedelta(days=1), month_end,
                         ("入力済み", "承認済み"))
        # 上限の判定は、今日までの分（承認済み＋承認待ち）で行う。
        # 給与担当は承認済みだけが見えるため、自動的に承認済みだけになる。
        month_over = approved + pending_m
        level = alert_level(month_over, cap, warning)
        near, expired = [], []
        for r in leave:
            st = leave_status(r, today)
            if st == "期限切れ":
                expired.append(r["id"])
            elif st in ("未取得", "一部取得") and r.get("deadline"):
                if (date.fromisoformat(r["deadline"]) - today).days <= 7:
                    near.append(r["id"])
        pending = [r for r in data["records"]
                   if r["staff_id"] == s["id"] and r["status"] == "入力済み"
                   and can_view(data, viewer, r)]
        returned = [r for r in data["records"]
                    if r["staff_id"] == s["id"] and r.get("returned_at")
                    and r["status"] == "入力済み" and can_view(data, viewer, r)]
        people.append({
            "staff": public_staff(s), "is_self": s["id"] == viewer["id"],
            "week_period": [period[0].isoformat(), period[1].isoformat()] if period else None,
            "week_total_minutes": week_total,
            "week_future_minutes": week_future,
            "week_diff_minutes": (frame - week_total) if week_total is not None else None,
            "month_period": [month_start.isoformat(), month_end.isoformat()],
            "month_overtime_minutes": month_over,
            "month_overtime_approved_minutes": approved,
            "month_overtime_pending_minutes": pending_m,
            "month_overtime_future_minutes": future,
            "overtime_cap_minutes": cap,
            "overtime_remaining_minutes": (cap - month_over) if cap is not None else None,
            "alert_level": level,
            "leave_near_ids": near, "leave_expired_ids": expired,
            "pending_count": len(pending),
            "returned_count": len(returned),
        })
        who = "あなた" if s["id"] == viewer["id"] else f"{s['name']}さん"
        if level in ("警告", "超過", "上限ちょうど"):
            band.append(f"{who}の今月の時間外（今日まで、承認待ちを含む）は"
                        f"{fmt_minutes(month_over)}で、状態は「{level}」です")
        if expired:
            band.append(f"{who}に期限切れの振替・代休が{len(expired)}件あります")
        if near:
            band.append(f"{who}に期限が近い振替・代休が{len(near)}件あります")
    if viewer["role"] in MANAGER_ROLES:
        total_pending = sum(p["pending_count"] for p in people
                            if p["staff"]["id"] != viewer["id"])
        if total_pending:
            band.insert(0, f"承認待ちの記録が{total_pending}件あります")
    if viewer["role"] == "一般":
        mine = people[0] if people else {}
        manual_mine = [r for r in data["records"]
                       if r["staff_id"] == viewer["id"]
                       and r["status"] == "入力済み" and manual_correction(r)]
        if manual_mine:
            band.insert(0, f"幹部職員が割増区分を手修正した記録が{len(manual_mine)}件あります。"
                           "一覧で、システムの計算値と手修正の値、理由を確かめてください")
        if mine.get("returned_count"):
            band.insert(0, f"差し戻された記録が{mine['returned_count']}件あります。"
                           "一覧で理由を確かめて直してください")
        elif mine.get("pending_count"):
            band.insert(0, f"あなたの記録{mine['pending_count']}件が承認待ちです（係長→課長補佐→主務課長→給与審査の順）")
    # 自分が次に承認・審査する件数（代理を含む）
    awaiting_me = sum(1 for r in data["records"]
                      if approver_for(data, viewer, r) is not None)
    # 先回り: 締め・承認で後から困る状態を、入口で件数だけ先に出す。
    # 給与担当には未承認の内容は見せない（件数と段階の内訳だけ）。
    month_key = today.strftime("%Y-%m")
    month_overtime = [r for r in data["records"] if r["kind"] == "時間外"
                      and r["status"] != "取り消し"
                      and r["date"].startswith(month_key)]
    closing = {
        "month": month_key,
        "unapproved_count": sum(1 for r in month_overtime
                                if approval_step(r) < len(APPROVAL_STAGES)),
        "unapproved_by_stage": {
            stage: sum(1 for r in month_overtime
                       if approval_step(r) == i)
            for i, stage in enumerate(APPROVAL_STAGES)},
        "approved_count": sum(1 for r in month_overtime
                              if r["status"] == "承認済み"),
        "approved_minutes": sum(record_minutes(r) for r in month_overtime
                                if r["status"] == "承認済み"),
        "exported_count": sum(1 for r in month_overtime
                              if r.get("csv_exported")),
        "reconfirm_count": sum(1 for r in month_overtime
                               if r.get("needs_reconfirm")),
        "manual_correction_count": sum(1 for r in month_overtime
                                       if manual_correction(r)),
    }
    visible_records = [r for r in data["records"]
                       if r["status"] != "取り消し" and can_view(data, viewer, r)]
    attention = {
        "reconfirm_count": sum(1 for r in visible_records
                               if r.get("needs_reconfirm")),
        "break_warning_count": sum(
            1 for r in visible_records
            if r["staff_id"] == viewer["id"] and r["status"] == "入力済み"
            and break_check(data, r)["warning"]),
        "leave_expired_count": sum(p["leave_expired_ids"].__len__() for p in people),
        "leave_near_count": sum(len(p["leave_near_ids"]) for p in people),
    }
    if viewer["role"] == "給与担当" and closing["unapproved_count"]:
        band.insert(0, f"今月の時間外に未承認が{closing['unapproved_count']}件あります。"
                       "このままでは給与CSVは出せません（内容は承認後に見えます）")
    if attention["reconfirm_count"]:
        band.insert(0, f"再確認が必要な記録が{attention['reconfirm_count']}件あります")
    undecided = [k for k, v in settings.items() if v["value"] is None]
    if awaiting_me:
        band.insert(0, f"あなたが承認・審査する記録が{awaiting_me}件あります（承認の画面で確かめてください）")
    return {"today": today.isoformat(), "people": people, "band": band,
            "awaiting_me": awaiting_me, "closing": closing,
            "attention": attention,
            "undecided_settings": undecided,
            "settings": settings}


# ---- PDF出力（標準ライブラリのみ） ----
# Excel帳票（時間外勤務命令簿・振替等命令確認簿）の形に基づいて、
# 職員1人・月1枚のPDFをサーバー側で作る。送付に使える形にする。
# 日本語はPDF標準のCIDフォント（HeiseiKakuGo-W5 / UniJIS-UCS2-H）を
# 参照する。フォントを埋め込まないため、表示は閲覧ソフトの日本語
# フォントに依存する（一般的なPDF閲覧ソフトでは表示できる）。

def _pdf_escape_text(text):
    """文字列をUTF-16BEの16進文字列にする（UniJIS-UCS2-H用）。"""
    return "<" + str(text).encode("utf-16-be").hex().upper() + ">"


def _text_width(text, size):
    """おおよその文字幅。全角はsize、半角はsizeの半分として数える。"""
    w = 0.0
    for ch in str(text):
        w += size if ord(ch) > 0xFF else size * 0.52
    return w


def _wrap_text(text, size, max_width):
    lines = []
    for part in str(text).split("\n"):
        if part == "":
            lines.append("")
            continue
        line = ""
        for ch in part:
            if line and _text_width(line + ch, size) > max_width:
                lines.append(line)
                line = ch
            else:
                line += ch
        lines.append(line)
    return lines or [""]


class _Pdf:
    """A4横の表形式PDFを組み立てる最小の道具。"""

    W, H = 841.89, 595.28  # A4横（pt）
    MARGIN = 28.0

    def __init__(self, title):
        self.title = title
        self.pages = []
        self.ops = []
        self.y = self.H - self.MARGIN

    def new_page(self):
        self.pages.append(self.ops)
        self.ops = []
        self.y = self.H - self.MARGIN

    def text(self, x, y, s, size=9, bold=False):
        # 太字の標準フォントが無いため、太字は同じ位置に重ねて描く
        for dx in ((0, 0.35) if bold else (0,)):
            self.ops.append(
                f"BT /F1 {size} Tf {x + dx:.1f} {y:.1f} Td "
                f"{_pdf_escape_text(s)} Tj ET")

    def line(self, x1, y1, x2, y2, width=0.5):
        self.ops.append(f"{width} w {x1:.1f} {y1:.1f} m {x2:.1f} {y2:.1f} l S")

    def rect(self, x, y, w, h, width=0.5):
        self.ops.append(f"{width} w {x:.1f} {y:.1f} {w:.1f} {h:.1f} re S")

    def heading(self, s, size=15):
        self.text(self.MARGIN, self.y - size, s, size, bold=True)
        self.y -= size + 8

    def note(self, s, size=8.5):
        for ln in _wrap_text(s, size, self.W - 2 * self.MARGIN):
            if self.y < self.MARGIN + 14:
                self.new_page()
            self.text(self.MARGIN, self.y - size, ln, size)
            self.y -= size + 3

    def table(self, headers, rows, widths, size=8, header_size=8):
        """headers/rows は文字列の表。widths の合計はページ幅に合わせる。"""
        total_w = self.W - 2 * self.MARGIN
        scale = total_w / sum(widths)
        widths = [w * scale for w in widths]
        xs = [self.MARGIN]
        for w in widths:
            xs.append(xs[-1] + w)

        def draw_row(cells, bold=False, fill=False):
            wrapped = [_wrap_text(c, size, w - 4)
                       for c, w in zip(cells, widths)]
            height = max(len(x) for x in wrapped) * (size + 2.5) + 5
            if self.y - height < self.MARGIN:
                self.new_page()
                if not bold:
                    draw_row(headers, bold=True, fill=True)
            top = self.y
            if fill:
                self.ops.append(
                    f"0.92 g {xs[0]:.1f} {top - height:.1f} "
                    f"{total_w:.1f} {height:.1f} re f 0 g")
            for i, lines in enumerate(wrapped):
                for j, ln in enumerate(lines):
                    self.text(xs[i] + 2, top - size - 3 - j * (size + 2.5),
                              ln, size, bold=bold)
            for x in xs:
                self.line(x, top, x, top - height)
            self.line(xs[0], top, xs[-1], top)
            self.line(xs[0], top - height, xs[-1], top - height)
            self.y -= height

        draw_row(headers, bold=True, fill=True)
        for row in rows:
            draw_row(row)

    def _embedded_font(self, used_text):
        """日本語フォントを部分埋め込みする。できない場合は None。

        送付先の閲覧ソフトに日本語フォントが無くても表示できるよう、
        使った文字だけを埋め込む。fontTools と Noto Sans CJK が
        ある環境でのみ行い、無い環境では標準CIDフォント参照に落ちる。
        """
        try:
            from fontTools.ttLib import TTFont, TTCollection
            from fontTools import subset as ft_subset
            import io as _io
            candidates = [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
            ]
            path = next((c for c in candidates if os.path.exists(c)), None)
            if not path:
                return None
            collection = TTCollection(path)
            font = None
            for candidate in collection.fonts:
                names = " ".join(
                    str(n) for n in candidate["name"].names
                    if n.nameID in (1, 4, 16))
                if "JP" in names:
                    font = candidate
                    break
            if font is None:
                font = collection.fonts[0]
            unicodes = sorted({ord(ch) for ch in used_text})
            subsetter = ft_subset.Subsetter(
                options=ft_subset.Options(
                    glyph_names=False, notdef_glyph=True,
                    notdef_outline=True, recommended_glyphs=True,
                    layout_features=[], name_IDs=[], name_legacy=False,
                    name_languages=[], drop_tables=["GSUB", "GPOS", "GDEF"]))
            subsetter.populate(unicodes=unicodes)
            subsetter.subset(font)
            buf = _io.BytesIO()
            font.flavor = None
            font.save(buf)
            cmap = font.getBestCmap()
            glyph_order = font.getGlyphOrder()
            gid_of = {name: i for i, name in enumerate(glyph_order)}
            char_to_gid = {}
            for ch in set(used_text):
                name = cmap.get(ord(ch))
                char_to_gid[ch] = gid_of.get(name, 0) if name else 0
            upem = font["head"].unitsPerEm
            widths = []
            hmtx = font["hmtx"]
            for name in glyph_order:
                advance = hmtx[name][0]
                widths.append(int(round(advance * 1000 / upem)))
            return {"data": buf.getvalue(), "char_to_gid": char_to_gid,
                    "widths": widths}
        except Exception:
            return None

    def build(self):
        self.pages.append(self.ops)
        # 使った文字を集める（内容ストリームの16進文字列から戻す）
        used = []
        for ops in self.pages:
            for op in ops:
                for hex_text in re.findall(r"<([0-9A-F]+)> Tj", op):
                    try:
                        used.append(bytes.fromhex(hex_text).decode("utf-16-be"))
                    except Exception:
                        pass
        embedded = self._embedded_font("".join(used) + self.title)
        page_ids, content_ids = [], []
        next_id = 8
        for _ in self.pages:
            page_ids.append(next_id); next_id += 1
            content_ids.append(next_id); next_id += 1
        info_id = next_id
        objs = {}
        objs[1] = "<< /Type /Catalog /Pages 2 0 R >>"
        kids = " ".join(f"{i} 0 R" for i in page_ids)
        objs[2] = f"<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>"
        if embedded:
            # 3: Type0, 4: CIDFontType0, 5: FontDescriptor,
            # 6: FontFile3, 7: ToUnicode
            objs[3] = ("<< /Type /Font /Subtype /Type0 "
                       "/BaseFont /WorktimeSansCJK /Encoding /Identity-H "
                       "/DescendantFonts [4 0 R] /ToUnicode 7 0 R >>")
            w_entries = " ".join(
                f"{i} [{w}]" for i, w in enumerate(embedded["widths"]))
            objs[4] = ("<< /Type /Font /Subtype /CIDFontType0 "
                       "/BaseFont /WorktimeSansCJK "
                       "/CIDSystemInfo << /Registry (Adobe) "
                       "/Ordering (Identity) /Supplement 0 >> "
                       f"/FontDescriptor 5 0 R /DW 1000 /W [{w_entries}] >>")
            objs[5] = ("<< /Type /FontDescriptor /FontName /WorktimeSansCJK "
                       "/Flags 4 /FontBBox [0 -200 1000 900] "
                       "/ItalicAngle 0 /Ascent 880 /Descent -120 "
                       "/CapHeight 700 /StemV 80 /FontFile3 6 0 R >>")
            font_data = embedded["data"]
            objs[6] = (b"<< /Length " + str(len(font_data)).encode()
                       + b" /Subtype /OpenType >>\nstream\n"
                       + font_data + b"\nendstream")
            mappings = sorted(
                (gid, ord(ch)) for ch, gid
                in embedded["char_to_gid"].items() if gid)
            chunks = []
            for i in range(0, len(mappings), 100):
                part = mappings[i:i + 100]
                chunks.append(f"{len(part)} beginbfchar")
                chunks += [f"<{gid:04X}> <{uni:04X}>" for gid, uni in part]
                chunks.append("endbfchar")
            cmap_text = ("\n".join([
                "/CIDInit /ProcSet findresource begin",
                "12 dict begin", "begincmap",
                "/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) "
                "/Supplement 0 >> def",
                "/CMapName /Adobe-Identity-UCS def", "/CMapType 2 def",
                "1 begincodespacerange", "<0000> <FFFF>",
                "endcodespacerange", *chunks,
                "endcmap", "CMapName currentdict /CMap defineresource pop",
                "end", "end"]))
            cmap_bytes = cmap_text.encode("ascii")
            objs[7] = (b"<< /Length " + str(len(cmap_bytes)).encode()
                       + b" >>\nstream\n" + cmap_bytes + b"\nendstream")
        else:
            objs[3] = ("<< /Type /Font /Subtype /Type0 "
                       "/BaseFont /HeiseiKakuGo-W5 "
                       "/Encoding /UniJIS-UCS2-H /DescendantFonts [4 0 R] >>")
            objs[4] = ("<< /Type /Font /Subtype /CIDFontType2 "
                       "/BaseFont /HeiseiKakuGo-W5 "
                       "/CIDSystemInfo << /Registry (Adobe) "
                       "/Ordering (Japan1) /Supplement 2 >> /DW 1000 >>")
            objs[5] = "<< /Length 0 >>"
            objs[6] = "<< /Length 0 >>"
            objs[7] = "<< /Length 0 >>"
        for pid, cid, ops in zip(page_ids, content_ids, self.pages):
            objs[pid] = (f"<< /Type /Page /Parent 2 0 R "
                         f"/MediaBox [0 0 {self.W} {self.H}] "
                         f"/Resources << /Font << /F1 3 0 R >> >> "
                         f"/Contents {cid} 0 R >>")
            if embedded:
                def to_gid_hex(match):
                    try:
                        text = bytes.fromhex(match.group(1)).decode("utf-16-be")
                    except Exception:
                        return match.group(0)
                    return "<" + "".join(
                        f"{embedded['char_to_gid'].get(ch, 0):04X}"
                        for ch in text) + "> Tj"
                ops = [re.sub(r"<([0-9A-F]+)> Tj", to_gid_hex, op)
                       for op in ops]
            stream = "\n".join(ops).encode("ascii")
            objs[cid] = (b"<< /Length " + str(len(stream)).encode()
                         + b" >>\nstream\n" + stream + b"\nendstream")
        objs[info_id] = ("<< /Title " + _pdf_escape_text(self.title)
                         + " /Creator (worktime-overtime-checker) >>")
        out = bytearray(b"%PDF-1.4\n")
        offsets = {}
        for i in range(1, info_id + 1):
            offsets[i] = len(out)
            body = objs[i]
            if isinstance(body, str):
                body = body.encode("utf-8")
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {info_id + 1}\n".encode()
        out += b"0000000000 65535 f \n"
        for i in range(1, info_id + 1):
            out += f"{offsets[i]:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {info_id + 1} /Root 1 0 R "
                f"/Info {info_id} 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
        return bytes(out)


def _hours_text(minutes):
    if minutes is None:
        return "未確定"
    return f"{minutes / 60:.2f}".rstrip("0").rstrip(".")


def _stamp_pdf(stamps, stage):
    s = (stamps or {}).get(stage)
    if not s:
        return "―（まだ）"
    return f"{s.get('by_name') or s.get('by', '')}\n{str(s.get('at', ''))[:10]}"


def orderbook_pdf(data, viewer, staff_id, month):
    """時間外勤務命令簿のPDF（職員1人・月1枚、Excel帳票の形）。"""
    book = order_book(data, viewer, staff_id, month)
    if book is None:
        return None
    s, exp = book["staff"], book["staff"].get("expense") or {}
    params = book["parameters"]
    pdf = _Pdf(f"時間外勤務命令簿 {month} {s['name']}")
    pdf.heading(f"時間外勤務命令簿【{book['form']}】　{month}")
    if trial_mode(data):
        pdf.note("試用・検証モードです（架空のサンプルデータ）。実在の職員の記録ではありません。")
    pdf.table(
        ["会計", "款・項・目", "事業", "予算所属", "課", "職員番号", "氏名", "職"],
        [[exp.get("account") or "未記入",
          f"{exp.get('kan') or '―'}・{exp.get('kou') or '―'}・{exp.get('moku') or '―'}",
          exp.get("business") or "未記入", exp.get("budget_dept") or "未記入",
          s["dept"], s["id"], s["name"], s.get("title") or "未記入"]],
        [12, 12, 14, 12, 16, 10, 12, 10], size=8.5)
    pdf.note("決裁: 主務課長／課長補佐／係長（各行の決裁欄）。"
             f"今月の累計（承認済みだけ、休日勤務を含めない）は"
             f"{fmt_minutes(book['cumulative_minutes'])}、累計の境目"
             f"（{fmt_minutes(book['premium_summary']['threshold_minutes'])}）まで"
             f"{fmt_minutes(book['premium_summary']['remaining_to_sixty_minutes'])}。"
             "使ったパラメータ: " + "。".join(book["parameter_text"]) + "。")
    headers = ["日付・区分・状態・累計", "従事事務の内容・時間外の目的",
               "実際・勤務命令・変更・命令者・従事者",
               f"A\n{params['rate_a_percent']}%",
               f"B\n{params['rate_b_percent']}%",
               f"C\n{params['rate_c_percent']}%",
               f"D\n{params['rate_d_percent']}%",
               f"B境目超・通常\n{params['rate_over_normal_percent']}%",
               f"E境目超・深夜\n{params['rate_over_night_percent']}%",
               f"週超{params['weekly_excess_rate_percent'] / 100:g}対象",
               "振替・代休の指定", "備考（休憩・休息等／自由記入）", "決裁"]
    rows = []
    manual_notes = []
    for r in book["rows"]:
        cats = r["categories"]
        over = cats.get("B_125", 0) + cats.get("B_135", 0)
        over_night = cats.get("E_150", 0) + cats.get("E_160", 0)
        mc = r.get("manual_correction")
        mark = "【手修正】" if mc else ""
        breaks = "\n".join(
            (f"{b['start']}〜{'翌日' if b.get('end_next_day') else ''}{b['end']} {b.get('note', '')}"
             if b.get("start") else f"{fmt_minutes(b.get('minutes', 0))} {b.get('note', '')}")
            for b in r.get("breaks") or [])
        rows.append([
            f"{r['date'][5:]}（{r['weekday']}）\n{r['day_type']}\n{r['status']}"
            + ("" if r["status"] == "承認済み" else "\n（累計外）")
            + f"\n累計 {_hours_text(r['cumulative_minutes'])}",
            f"従事事務: {r.get('reason') or '記入なし'}\n目的: {r.get('purpose') or '記入なし'}{mark}",
            f"実際 {r.get('start_time') or '―'}〜{'翌日' if r.get('end_next_day') else ''}"
            f"{r.get('end_time') or ''}（{fmt_minutes(r['minutes'])}）\n"
            f"命令 {r.get('order_start') or '―'}〜{r.get('order_end') or ''}"
            + (f"\n変更 {r.get('change_start')}〜{r.get('change_end')}"
               if r.get("change_start") else "")
            + f"\n命令者 {r.get('commander') or '―'}\n従事者 "
            + _stamp_pdf(r.get("stamps"), "従事者確認"),
            _hours_text(cats.get("A", 0)) if cats.get("A") else "",
            _hours_text(cats.get("B", 0)) if cats.get("B") else "",
            _hours_text(cats.get("C", 0)) if cats.get("C") else "",
            _hours_text(cats.get("D", 0)) if cats.get("D") else "",
            _hours_text(over) if over else "",
            _hours_text(over_night) if over_night else "",
            _hours_text(r["weekly_excess_minutes"]),
            (f"{r['sub_date']}\n{r.get('sub_start') or ''}〜{r.get('sub_end') or ''}"
             if r.get("sub_date") else "―"),
            (breaks or "―") + (f"\n備考: {r['remarks']}" if r.get("remarks") else ""),
            f"係長 {_stamp_pdf(r.get('stamps'), '係長')}\n"
            f"課長補佐 {_stamp_pdf(r.get('stamps'), '課長補佐')}\n"
            f"主務課長 {_stamp_pdf(r.get('stamps'), '主務課長')}",
        ])
        if mc:
            sys_cats = r.get("system_categories") or {}
            manual_notes.append(
                f"{r['date']} は幹部職員の手修正です。"
                f"システムの計算値: "
                + ("、".join(f"{k} {fmt_minutes(v)}" for k, v in sys_cats.items()) or "なし")
                + f"／手修正の値: "
                + "、".join(f"{k} {fmt_minutes(v)}" for k, v in cats.items())
                + f"。理由: {mc.get('reason', '')}。"
                f"修正した人: {mc.get('by_name') or mc.get('by', '')}"
                f"（{str(mc.get('at', ''))[:16].replace('T', ' ')}）")
    def total_row(label, totals, weekly):
        over = totals.get("B_125", 0) + totals.get("B_135", 0)
        over_night = totals.get("E_150", 0) + totals.get("E_160", 0)
        return [label, "", "",
                _hours_text(totals.get("A", 0)), _hours_text(totals.get("B", 0)),
                _hours_text(totals.get("C", 0)), _hours_text(totals.get("D", 0)),
                _hours_text(over), _hours_text(over_night),
                _hours_text(weekly), "", "", ""]
    approved_weekly = sum(
        r["weekly_excess_minutes"] or 0 for r in book["rows"]
        if r["status"] == "承認済み")
    rows.append(total_row("合計（承認済み。時間数）", book["totals_approved"],
                          approved_weekly))
    rows.append(total_row("承認待ち（仮の区分）", book["totals_pending"], None))
    # 起票・確認・審査（行の印から最新のものを出す）
    def latest_stamp(stage):
        found = [r["stamps"][stage] for r in book["rows"]
                 if (r.get("stamps") or {}).get(stage)]
        if not found:
            return "―（まだ）"
        s0 = sorted(found, key=lambda x: x.get("at", ""))[-1]
        return f"{s0.get('by_name') or s0.get('by', '')} {str(s0.get('at', ''))[:10]}"
    pdf.table(headers, rows,
              [13, 20, 24, 6, 6, 6, 6, 9, 9, 9, 13, 20, 18], size=7.5)
    pdf.note(f"起票: {latest_stamp('起票')}／確認: {latest_stamp('確認')}／"
             f"審査: {latest_stamp('審査')}")
    for note_text in manual_notes:
        pdf.note(note_text)
    pdf.note(f"区分の率・深夜の帯・累計の境目は設定のパラメータで決まります"
             f"（初期値の根拠は{book['ledger_source']}）。累計は承認済みの記録だけを"
             "数え、休日勤務を含めません（週休日の分は含めます）。"
             "承認前の行の区分は仮の表示です。金額（時間単価・手当額）は計算しません。")
    return pdf.build()


def leavebook_pdf(data, viewer, staff_id, month):
    """振替等命令確認簿のPDF（職員1人・月1枚、Excel帳票の形）。"""
    book = leave_book(data, viewer, staff_id, month)
    if book is None:
        return None
    s = book["staff"]
    pdf = _Pdf(f"振替等命令確認簿 {month} {s['name']}")
    pdf.heading(f"振替等命令（代休日指定）確認簿　{month}")
    if trial_mode(data):
        pdf.note("試用・検証モードです（架空のサンプルデータ）。実在の職員の記録ではありません。")
    pdf.table(
        ["所属（係）", "職", "氏名", "前月までの未消化分（繰り越し）",
         "未消化分 合計"],
        [[s["dept"], s.get("title") or "未記入", s["name"],
          f"{_hours_text(book['carryover_minutes'])}時間",
          f"{_hours_text(book['undigested_minutes'])}時間"]],
        [24, 12, 16, 24, 16], size=8.5)
    headers = ["命令者", "勤務 日付・時間・従事事務・目的・備考", "時間数",
               "累計", "振替 日付・時間", "時間数", "累計", "差引時間数",
               "振替確認（本人）", "未消化分振替確認", "決裁検印", "状態・期限"]
    rows = []
    for r in book["rows"]:
        rows.append([
            r.get("commander") or "―",
            f"{r['date']}\n実際 {r.get('start_time') or '―'}〜"
            f"{'翌日' if r.get('end_next_day') else ''}{r.get('end_time') or ''}"
            + (f"\n命令 {r.get('order_start')}〜{r.get('order_end')}"
               if r.get("order_start") else "")
            + f"\n従事事務: {r.get('reason') or '記入なし'}"
            f"\n目的: {r.get('purpose') or '記入なし'}"
            + (f"\n備考: {r['remarks']}" if r.get("remarks") else ""),
            _hours_text(r["minutes"]), _hours_text(r["work_cumulative"]),
            f"{r.get('leave_kind') or ''}\n{r.get('taken_date') or '未取得'}"
            + (f"\n{r.get('taken_start')}〜{r.get('taken_end')}"
               if r.get("taken_start") else ""),
            _hours_text(r.get("taken_minutes") or 0),
            _hours_text(r["taken_cumulative"]),
            f"{fmt_minutes(r['balance_minutes'])}\n（{_hours_text(r['balance_minutes'])}時間）",
            _stamp_pdf(r.get("stamps"), "振替確認（本人）"),
            _stamp_pdf(r.get("stamps"), "未消化分振替確認"),
            f"課長 {_stamp_pdf(r.get('stamps'), '主務課長')}\n"
            f"課長補佐 {_stamp_pdf(r.get('stamps'), '課長補佐')}\n"
            f"係長 {_stamp_pdf(r.get('stamps'), '係長')}",
            f"{r.get('leave_status') or ''}\n"
            + (f"期限 {r['deadline']}" if r.get("deadline") else "期限は未確定"),
        ])
    pdf.table(headers, rows,
              [10, 30, 8, 8, 16, 8, 8, 13, 14, 14, 20, 13], size=7.5)
    pdf.note("時間数は小数（例: 7.75時間）で示しています。"
             "期限の決まりが未確定の間は、期限切れの判定をしません。")
    return pdf.build()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE, **kwargs)

    def log_message(self, fmt, *args):
        pass

    def end_headers(self):
        # 画面のファイルを古い写しのまま使わない。版を替えたらすぐ届く。
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def error(self, message, code=400):
        self.send_json({"ok": False, "error": message}, code)

    def viewer(self, data):
        cookie = self.headers.get("Cookie", "")
        for part in cookie.split(";"):
            part = part.strip()
            if part.startswith("session="):
                entry = SESSIONS.get(part[len("session="):])
                if not entry:
                    return None
                sid, expires = entry
                if expires < now_jst().isoformat(timespec="seconds"):
                    SESSIONS.pop(part[len("session="):], None)
                    return None
                return next((s for s in data["staff"] if s["id"] == sid and s["active"]), None)
        return None

    def must_change_block(self, v):
        """合言葉の変更が済むまで、変更とログアウト以外の操作を止める。"""
        if v.get("must_change_password"):
            return self.error("合言葉を変更してから使ってください。"
                              "画面の「合言葉の変更」から新しい合言葉を設定できます", 403)
        return None

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path in ("/api/sample-note", "/api/trial"):
            with LOCK:
                data = load()
                payload = trial_payload(data)
                return self.send_json({"ok": True,
                                       "show_sample_note": payload["trial_mode"],
                                       **payload})
        if parsed.path == "/api/premium-logic":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                return self.send_json({"ok": True,
                                       "logic": premium_logic_table(data)})
        if parsed.path == "/api/me":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です。職員IDと合言葉を入力してください", 401)
                if v.get("must_change_password"):
                    return self.send_json({"ok": True, "me": public_staff(v),
                                           "summary": None, **trial_payload(data)})
                return self.send_json({"ok": True, "me": public_staff(v),
                                       "summary": summary(data, v, today_jst()),
                                       **trial_payload(data)})
        if parsed.path == "/api/proxies":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                names = {x["id"]: x for x in data["staff"]}
                out = []
                for px in data.get("proxies") or []:
                    absent = names.get(px["absent_id"], {})
                    proxy = names.get(px["proxy_id"], {})
                    if not (v["role"] == "給与担当" or v["id"] in
                            (px["absent_id"], px["proxy_id"])
                            or (v["role"] in MANAGER_ROLES
                                and absent.get("dept") == v["dept"])):
                        continue
                    out.append({**px,
                                "absent_name": absent.get("name", px["absent_id"]),
                                "absent_role": absent.get("role", ""),
                                "proxy_name": proxy.get("name", px["proxy_id"]),
                                "active_today": bool(active_proxy(
                                    data, px["absent_id"], px["proxy_id"]))})
                staff_opts = [public_staff(x) for x in data["staff"]
                              if x["active"] and (v["role"] == "給与担当"
                                                  or x["dept"] == v["dept"])]
                return self.send_json({"ok": True, "proxies": out,
                                       "staff": staff_opts})
        if parsed.path == "/api/records":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                q = parse_qs(parsed.query)
                month = (q.get("month") or [""])[0]
                today = today_jst()
                recs = [public_record(data, r, today) for r in data["records"]
                        if can_view(data, v, r)
                        and (not month or r["date"].startswith(month))]
                recs.sort(key=lambda r: (r["date"], r["id"]))
                # 区分の内訳は命令簿と同じ計算（承認済みの累計、60時間の境目）にする
                by_staff_month = {}
                for r in recs:
                    if r["kind"] == "時間外" and r["status"] != "取り消し":
                        by_staff_month.setdefault(
                            (r["staff_id"], r["date"][:7]), []).append(r)
                for group in by_staff_month.values():
                    cumulative = 0
                    for r in group:
                        cls = classify_record(r, cumulative, premium_params(data))
                        r["categories"] = cls["categories"]
                        r["total_minutes"] = cls["total_minutes"]
                        if r["status"] == "承認済み":
                            cumulative = cls["cumulative_after"]
                names = {s["id"]: s["name"] for s in data["staff"]}
                for r in recs:
                    r["staff_name"] = names.get(r["staff_id"], r["staff_id"])
                    found = approver_for(data, v, r)
                    r["can_approve"] = found is not None
                    r["approve_stage"] = found[0] if found else None
                    r["approve_proxy_for_name"] = (
                        found[1]["name"] if found and found[1] else None)
                return self.send_json({"ok": True, "records": recs})
        if parsed.path in ("/api/orderbook", "/api/leavebook"):
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                q = parse_qs(parsed.query)
                staff_id = (q.get("staff_id") or [v["id"]])[0]
                month = (q.get("month") or [today_jst().strftime("%Y-%m")])[0]
                if not re.fullmatch(r"\d{4}-\d{2}", month):
                    return self.error("対象の月を YYYY-MM の形で指定してください")
                book = (order_book(data, v, staff_id, month)
                        if parsed.path == "/api/orderbook"
                        else leave_book(data, v, staff_id, month))
                if book is None:
                    return self.error("その職員の帳票は見られません", 403)
                return self.send_json({"ok": True, "book": book})
        if parsed.path in ("/api/orderbook.pdf", "/api/leavebook.pdf"):
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                q = parse_qs(parsed.query)
                staff_id = (q.get("staff_id") or [v["id"]])[0]
                month = (q.get("month") or [today_jst().strftime("%Y-%m")])[0]
                if not re.fullmatch(r"\d{4}-\d{2}", month):
                    return self.error("対象の月を YYYY-MM の形で指定してください")
                is_order = parsed.path == "/api/orderbook.pdf"
                body = (orderbook_pdf(data, v, staff_id, month) if is_order
                        else leavebook_pdf(data, v, staff_id, month))
                if body is None:
                    return self.error("その職員の帳票は見られません", 403)
                kind = "orderbook" if is_order else "leavebook"
                add_history(data, v["id"], staff_id,
                            f"{'時間外勤務命令簿' if is_order else '振替等命令確認簿'}"
                            f"のPDFを出力しました（対象 {month}）")
                save(data)
                self.send_response(200)
                self.send_header("Content-Type", "application/pdf")
                self.send_header(
                    "Content-Disposition",
                    f'attachment; filename="{kind}-{staff_id}-{month}.pdf"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if parsed.path == "/api/history":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                visible = {r["id"] for r in data["records"] if can_view(data, v, r)}
                hist = [h for h in data["history"]
                        if h["target_id"] in visible or h["actor_id"] == v["id"]
                        or h["target_id"] == v["id"]
                        or (h["target_id"] == "設定" and v["role"] == "給与担当")]
                names = {s["id"]: s["name"] for s in data["staff"]}
                for h in hist:
                    h["actor_name"] = names.get(h["actor_id"], h["actor_id"])
                return self.send_json({"ok": True, "history": hist[-200:]})
        if parsed.path == "/api/staff":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                if self.must_change_block(v):
                    return
                if v["role"] == "給与担当":
                    staff = data["staff"]
                elif v["role"] in MANAGER_ROLES:
                    staff = [s for s in data["staff"] if s["dept"] == v["dept"]]
                else:
                    staff = [v]
                return self.send_json({"ok": True, "staff": [public_staff(s) for s in staff]})
        if parsed.path == "/api/payroll/precheck":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v or v["role"] != "給与担当":
                    return self.error("給与CSVの確認は給与担当だけが行えます", 403)
                if self.must_change_block(v):
                    return
                q = parse_qs(parsed.query)
                month = (q.get("month") or [today_jst().strftime("%Y-%m")])[0]
                if not re.fullmatch(r"\d{4}-\d{2}", month):
                    return self.error("対象の月を YYYY-MM の形で指定してください")
                recs = [r for r in data["records"] if r["kind"] == "時間外"
                        and r["status"] != "取り消し"
                        and r["date"].startswith(month)]
                approved = [r for r in recs if r["status"] == "承認済み"]
                staff_by_id = {x["id"]: x for x in data["staff"]}
                missing_expense = sum(
                    1 for r in approved
                    if not any((staff_by_id.get(r["staff_id"], {}).get("expense") or {}).values()))
                return self.send_json({"ok": True, "precheck": {
                    "month": month,
                    "unapproved_count": sum(1 for r in recs
                                            if approval_step(r) < len(APPROVAL_STAGES)),
                    "unapproved_by_stage": {
                        stage: sum(1 for r in recs if approval_step(r) == i)
                        for i, stage in enumerate(APPROVAL_STAGES)},
                    "approved_count": len(approved),
                    "approved_minutes": sum(record_minutes(r) for r in approved),
                    "exported_count": sum(1 for r in recs if r.get("csv_exported")),
                    "reconfirm_count": sum(1 for r in recs if r.get("needs_reconfirm")),
                    "manual_correction_count": sum(1 for r in recs if manual_correction(r)),
                    "break_warning_count": sum(1 for r in approved
                                               if break_check(data, r)["warning"]),
                    "missing_expense_count": missing_expense,
                    "can_export": not any(approval_step(r) < len(APPROVAL_STAGES)
                                          for r in recs),
                }})
        if parsed.path == "/api/payroll.csv":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v or v["role"] != "給与担当":
                    return self.error("給与CSVの出力は給与担当だけが行えます", 403)
                if self.must_change_block(v):
                    return
                q = parse_qs(parsed.query)
                month = (q.get("month") or [today_jst().strftime("%Y-%m")])[0]
                if not re.fullmatch(r"\d{4}-\d{2}", month):
                    return self.error("対象の月を YYYY-MM の形で指定してください")
                # 締め: その月に未承認（給与審査まで終わっていない）時間外が
                # 残っている間はCSVを出さない。承認済みだけを黙って出すと
                # 締め漏れに気づけないため、件数を示して止める
                unapproved = [r for r in data["records"]
                              if r["kind"] == "時間外"
                              and r["status"] != "取り消し"
                              and r["date"].startswith(month)
                              and approval_step(r) < len(APPROVAL_STAGES)]
                if unapproved:
                    names_u = {x["id"]: x["name"] for x in data["staff"]}
                    detail = "、".join(
                        f"{names_u.get(r['staff_id'], r['staff_id'])}さん"
                        f"{r['date']}（{approval_state(r)['label']}）"
                        for r in sorted(unapproved,
                                        key=lambda r: (r["date"], r["id"]))[:10])
                    return self.error(
                        f"{month}には未承認の時間外が{len(unapproved)}件あるため、"
                        f"給与CSVは出せません。係長→課長補佐→主務課長→給与審査まで"
                        f"終わらせてから出力してください。未承認: {detail}", 409)
                # 給与CSVに出すのは時間外の記録だけ（勤務日・振替は出さない。指摘6）
                rows = [r for r in data["records"]
                        if r["status"] == "承認済み" and r["kind"] == "時間外"
                        and r["date"].startswith(month)]
                rows.sort(key=lambda r: (r["staff_id"], r["date"], r["id"]))
                staff_by_id = {s["id"]: s for s in data["staff"]}
                out = io.StringIO()
                w = csv.writer(out)
                # 列の形は未受領のため仮の列。実物を受け取ったらここを直す。
                # 区分別の時間は時間外勤務命令簿の様式の区分で集計する。
                params = premium_params(data)
                labels = category_labels(params)
                w.writerow(["職員ID", "名前", "職", "所属", "会計", "款", "項", "目",
                            "事業", "予算所属", "日付", "種類", "区分（勤務日/週休日/休日）",
                            "時間（分）", f"{labels['A']}（分）", f"{labels['B']}（分）",
                            f"{labels['C']}（分）", f"{labels['D']}（分）",
                            f"累計{fmt_minutes(params['cumulative_threshold_minutes'])}超・深夜以外"
                            f"{params['rate_over_normal_percent']}%（分）",
                            f"累計{fmt_minutes(params['cumulative_threshold_minutes'])}超・深夜"
                            f"{params['rate_over_night_percent']}%（分）",
                            "時刻なし（分）",
                            f"週の枠超{params['weekly_excess_rate_percent'] / 100:g}対象（分）",
                            "従事事務の内容", "時間外の目的", "備考", "承認者",
                            "手修正", "手修正の理由", "手修正者",
                            "システム計算の区分（参考）"])
                # 60時間超の割り当ては、職員ごとに承認済みの記録の累計で行う
                books = {}
                cat_by_id = {}
                for sid in {r["staff_id"] for r in rows}:
                    book = order_book(data, v, sid, month, approved_only=True)
                    if book:
                        books[sid] = book
                        for row in book["rows"]:
                            cat_by_id[row["id"]] = row
                for r in rows:
                    s = staff_by_id.get(r["staff_id"], {})
                    exp = s.get("expense") or {}
                    row = cat_by_id.get(r["id"], {})
                    cats = row.get("categories") or {}
                    w.writerow([r["staff_id"], s.get("name", ""), s.get("title", ""),
                                s.get("dept", ""), exp.get("account", ""), exp.get("kan", ""),
                                exp.get("kou", ""), exp.get("moku", ""),
                                exp.get("business", ""), exp.get("budget_dept", ""),
                                r["date"], r["kind"], row.get("day_type", ""),
                                r["minutes"], cats.get("A", 0), cats.get("B", 0),
                                cats.get("C", 0), cats.get("D", 0),
                                cats.get("B_125", 0) + cats.get("B_135", 0),
                                cats.get("E_150", 0) + cats.get("E_160", 0),
                                cats.get("時刻なし", 0),
                                row.get("weekly_excess_minutes")
                                if row.get("weekly_excess_minutes") is not None else "未確定",
                                r.get("reason", ""), r.get("purpose", ""), r.get("remarks", ""), staff_by_id.get(r.get("approved_by"), {}).get("name", r.get("approved_by", "")),
                                "手修正あり" if manual_correction(r) else "",
                                (manual_correction(r) or {}).get("reason", ""),
                                staff_by_id.get((manual_correction(r) or {}).get("by"), {}).get("name", (manual_correction(r) or {}).get("by", "")),
                                "、".join(f"{k}:{v}分" for k, v in (row.get("system_categories") or {}).items()) if manual_correction(r) else ""])
                    r["csv_exported"] = True
                add_history(data, v["id"], "設定",
                            f"給与CSVを出力しました（対象 {month}、{len(rows)}件。列の形は未確定のため仮）")
                save(data)
                body = out.getvalue().encode("utf-8-sig")
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition",
                                 f'attachment; filename="payroll-{month}.csv"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
        if parsed.path.startswith("/api/"):
            return self.error("その操作はありません。画面を読み直してください", 404)
        # 配るのは画面のファイルだけ。データやコードは表示しない
        if parsed.path not in ("/", "/index.html", "/app.js", "/style.css",
                               "/favicon.ico"):
            return self.error("このファイルは表示できません", 403)
        return super().do_GET()

    def do_POST(self):
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", 0))
        try:
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except Exception:
            return self.error("送られた内容を読み取れませんでした。画面を読み直して、もう一度試してください")
        with LOCK:
            data = load()
            if parsed.path == "/api/trial/login":
                # 試用・検証モードの切り替え。サンプル職員が有効な間だけ、
                # 立場を選ぶだけで合言葉なしで切り替えられる。
                # 実運用（サンプル職員を全員無効化した後）はサーバー側で止める。
                if not trial_mode(data):
                    return self.error(
                        "試用・検証モードは終わっています。"
                        "職員IDと合言葉でログインしてください", 403)
                target = None
                if body.get("staff_id"):
                    target = next((x for x in trial_staff(data)
                                   if x["id"] == body.get("staff_id")), None)
                elif body.get("role"):
                    want = ROLE_ALIASES.get(body.get("role"), body.get("role"))
                    target = next((x for x in trial_staff(data)
                                   if x["role"] == want), None)
                if target is None:
                    return self.error(
                        "切り替えられるのは、有効なサンプル職員の立場だけです。"
                        "一般・係長・課長補佐・主務課長・給与担当から選んでください", 403)
                target["active"] = True
                target["must_change_password"] = False
                known = SAMPLE_PASSWORDS.get(target["id"])
                if known:
                    salt, digest = hash_password(known)
                    target["salt"], target["password_hash"] = salt, digest
                save(data)
                token = secrets.token_hex(24)
                SESSIONS[token] = (target["id"],
                                   (now_jst() + timedelta(hours=12))
                                   .isoformat(timespec="seconds"))
                payload = json.dumps(
                    {"ok": True, "me": public_staff(target),
                     **trial_payload(data)}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie",
                                 f"session={token}; Path=/; HttpOnly; SameSite=Lax")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if parsed.path == "/api/login":
                s = next((x for x in data["staff"]
                          if x["id"] == body.get("id") and x["active"]), None)
                if not s or not check_password(s, str(body.get("password", ""))):
                    return self.error("職員IDか合言葉が違います。入力を確かめて、もう一度試してください", 401)
                token = secrets.token_hex(24)
                SESSIONS[token] = (s["id"], (now_jst() + timedelta(hours=12))
                                   .isoformat(timespec="seconds"))
                payload = json.dumps({"ok": True, "me": public_staff(s),
                                      **trial_payload(data)},
                                     ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie",
                                 f"session={token}; Path=/; HttpOnly; SameSite=Lax")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            v = self.viewer(data)
            if not v:
                return self.error("ログインが必要です。職員IDと合言葉を入力してください", 401)
            if parsed.path == "/api/logout":
                cookie = self.headers.get("Cookie", "")
                for part in cookie.split(";"):
                    part = part.strip()
                    if part.startswith("session="):
                        SESSIONS.pop(part[len("session="):], None)
                return self.send_json({"ok": True})
            if parsed.path not in ("/api/logout", "/api/password/change"):
                if self.must_change_block(v):
                    return
            handler = {
                "/api/password/change": self.change_password,
                "/api/staff/reset-password": self.reset_password,
                "/api/staff/active": self.change_active,
                "/api/records": self.create_record,
                "/api/records/preview": self.preview_record_api,
                "/api/proxies": self.create_proxy,
                "/api/proxies/delete": self.delete_proxy,
                "/api/records/update": self.update_record,
                "/api/records/cancel": self.cancel_record,
                "/api/records/approve": self.approve_record,
                "/api/records/reconfirm": self.reconfirm_record,
                "/api/records/return": self.return_record,
                "/api/records/manual-correction": self.manual_correction_record,
                "/api/records/stage": self.stamp_record,
                "/api/staff/import": self.import_staff,
                "/api/staff/profile": self.change_profile,
                "/api/staff/dept": self.change_dept,
                "/api/settings": self.change_settings,
                "/api/settings/preview": self.preview_settings,
            }.get(parsed.path)
            if not handler:
                return self.error("その操作はありません。画面を読み直してください", 404)
            return handler(data, v, body)

    # ---- 記録の操作 ----
    def validate_record(self, data, v, body, existing=None):
        """入力の検査。実際の開始・終了が必須で、時間は自動計算する。

        実際の時間 ＝ 終了 − 開始 − 休憩。時間（分）の手入力は受け付けない
        （送られても使わない）。時刻が無い記録は作れない。
        """
        kind = body.get("kind")
        if kind not in KINDS:
            return None, "記録の種類を選んでください（勤務日／時間外／振替・代休）"
        # 時間外・休日出勤の目的（なぜ必要か）は必須。従事事務の内容
        # （何をしたか）とは分け、承認する人の判断材料にする。
        purpose = str(body.get("purpose", "") or "").strip()
        if kind in ("時間外", "振替・代休") and not purpose:
            return None, ("時間外・休日出勤の目的を入力してください。"
                          "なぜ時間外・休日出勤が必要かを書いてください"
                          "（例: 期限のある提出物のため、窓口の混雑対応のため）。"
                          "従事事務の内容（何をしたか）とは分けて入力します")
        body["purpose"] = purpose if kind in ("時間外", "振替・代休") else ""
        # 先回り: 承認する人は「何をしたか」が無ければ判断できない。
        reason = str(body.get("reason", "") or "").strip()
        if kind in ("時間外", "振替・代休") and not reason:
            return None, ("従事事務の内容（何をしたか）を入力してください。"
                          "承認する人の判断材料になります（例: 提出物の作成、窓口対応）")
        body["reason"] = reason
        # 備考（自由記入）。帳票の備考欄に当たる。休憩の内容とは分ける
        body["remarks"] = str(body.get("remarks", "") or "").strip()
        try:
            d = date.fromisoformat(str(body.get("date", "")))
        except ValueError:
            return None, "日付が正しくありません。実在する日付を年-月-日で入力してください"
        if body.get("day_type") and body["day_type"] not in DAY_TYPES:
            return None, "区分は「勤務日／週休日／休日」のどれかを選んでください"
        # --- 実際の開始・終了（必須） ---
        start_time, end_time = body.get("start_time"), body.get("end_time")
        if not start_time or not end_time:
            return None, ("開始時間と終了時間を入力してください。"
                          "実際の時間は「終了−開始−休憩」で自動で計算します")
        if parse_time(start_time) is None or parse_time(end_time) is None:
            return None, "開始時間・終了時間の形が正しくありません。HH:MMで入力してください"
        end_next_day = bool(body.get("end_next_day"))
        iv = interval_minutes(start_time, end_time, end_next_day)
        if iv[1] <= iv[0]:
            return None, ("終了時間が開始時間より前です。日をまたぐ場合は"
                          "「終了は翌日」に印を付けてください")
        if iv[1] - iv[0] >= 24 * 60:
            return None, "開始から終了までが24時間以上です。日付と時刻を確かめてください"
        # --- 休憩（開始・終了と内容、または長さ） ---
        breaks = body.get("breaks") or []
        if not isinstance(breaks, list):
            return None, "休憩の入力が正しくありません。画面を読み直してください"
        # 旧い形の break_minutes（長さだけ）も受ける。勤務日だけ
        if body.get("break_minutes") not in (None, "", 0) and not breaks:
            breaks = [{"minutes": body.get("break_minutes"),
                       "note": str(body.get("break_note", "") or "")}]
            body["breaks"] = breaks
        probe = {"start_time": start_time, "end_time": end_time,
                 "end_next_day": end_next_day, "breaks": breaks}
        timed = []
        for b in breaks:
            if not isinstance(b, dict):
                return None, "休憩の入力が正しくありません。画面を読み直してください"
            has_times = bool(b.get("start") or b.get("end"))
            length = b.get("minutes")
            if has_times:
                if not b.get("start") or not b.get("end"):
                    return None, "休憩の開始と終了は、両方を入力してください"
                if parse_time(b["start"]) is None or parse_time(b["end"]) is None:
                    return None, "休憩の時刻の形が正しくありません。HH:MMで入力してください"
                biv = interval_minutes(b["start"], b["end"], b.get("end_next_day"))
                if biv[1] <= biv[0]:
                    return None, ("休憩の終了が開始より前です。日をまたぐ休憩は"
                                  "「休憩の終了は翌日」に印を付けてください")
                if length not in (None, "", 0) and length != biv[1] - biv[0]:
                    return None, ("休憩の長さと、休憩の開始・終了から計算した長さが"
                                  "食い違っています。どちらか一方にそろえてください")
            elif length not in (None, "", 0):
                if not isinstance(length, int) or isinstance(length, bool) or length < 0:
                    return None, "休憩の長さは0以上の分で入力してください"
                if kind != "勤務日":
                    return None, ("時間外・振替・代休の休憩は、開始と終了の時刻で"
                                  "入力してください。深夜（22時〜翌5時）にかかる休憩は、"
                                  "その帯から引くため、時刻が要ります")
            else:
                return None, "休憩を入力する場合は、開始と終了（または長さ）を入力してください"
        for b in normalized_breaks(probe):
            if b["timed"]:
                if b["start"] < iv[0] or b["end"] > iv[1]:
                    return None, ("休憩が、開始から終了までの間に入っていません。"
                                  "休憩の時刻を確かめてください")
                timed.append(b)
        timed.sort(key=lambda b: b["start"])
        for a, b in zip(timed, timed[1:]):
            if b["start"] < a["end"]:
                return None, "休憩の時間が重なっています。休憩の時刻を確かめてください"
        break_total = break_total_minutes(probe)
        if break_total >= iv[1] - iv[0]:
            return None, ("休憩が、開始から終了までの長さ以上です。"
                          "実際の時間が0分以下になります。時刻と休憩を確かめてください")
        minutes = record_minutes(probe)
        if minutes <= 0:
            return None, "休憩を除くと実際の時間が0分以下になります。時刻と休憩を確かめてください"
        body["minutes"] = minutes
        body["break_minutes"] = break_total
        # --- 命令・変更・指定・取得の時刻 ---
        for key in ("order_start", "order_end", "change_start", "change_end",
                    "sub_start", "sub_end", "taken_start", "taken_end"):
            if body.get(key) and parse_time(body[key]) is None:
                return None, "時刻の形が正しくありません。HH:MMで入力してください"
        labels = {"order": "勤務命令", "change": "勤務命令の変更",
                  "sub": "振替・代休の指定", "taken": "取得した時間"}
        for prefix, label in labels.items():
            a, b_ = body.get(f"{prefix}_start"), body.get(f"{prefix}_end")
            if bool(a) != bool(b_):
                return None, f"{label}の開始と終了は、両方を入力してください"
            if a:
                piv = interval_minutes(a, b_, bool(body.get(f"{prefix}_end_next_day")))
                if piv[1] <= piv[0]:
                    return None, (f"{label}の終了が開始より前です。日をまたぐ場合は"
                                  f"「{label}の終了は翌日」に印を付けてください")
                if piv[1] - piv[0] >= 24 * 60:
                    return None, f"{label}の開始から終了までが24時間以上です"
        if (body.get("order_start") or body.get("change_start")) \
                and not str(body.get("commander", "") or "").strip():
            return None, ("勤務命令を入力したら、命令者も入力してください。"
                          "誰の命令かが分からないと承認で判断できません")
        if body.get("change_start") and not body.get("order_start"):
            return None, ("勤務命令の変更を入力する場合は、当初の勤務命令の"
                          "開始と終了も入力してください")
        # 未来日の勤務日・時間外は実績として入力できない（振替・代休の予定は可）
        if kind in ("勤務日", "時間外") and d > today_jst():
            return None, ("未来の日付の記録は入力できません。実績は勤務した日に入力してください"
                          "（振替・代休の予定日は「取得の予定日」に入力できます）")
        # 区分と曜日の食い違い
        day_type = body.get("day_type")
        if day_type == "勤務日" and d.weekday() >= 5:
            return None, "土曜・日曜は区分「勤務日」にはできません。週休日か休日を選んでください"
        if day_type == "週休日" and d.weekday() < 5:
            return None, "平日は区分「週休日」にはできません。勤務日か休日（祝日など）を選んでください"
        # 種類とその日の区分の食い違いは、入力時点で分かるので先に止める
        if kind == "振替・代休" and day_type == "勤務日":
            return None, ("振替・代休は、週休日・休日に出勤した記録です。"
                          "その日の区分を「週休日」か「休日」にしてください。"
                          "通常の勤務日なら種類を「勤務日」か「時間外」にしてください")
        if kind == "勤務日" and day_type in ("週休日", "休日") \
                and not body.get("holiday_work"):
            return None, ("週休日・休日に出勤した記録は、種類を「振替・代休」にしてください。"
                          "休日出勤として数える場合は「休日出勤である」に印を付けてください")
        for key, label in (("planned_date", "取得の予定日"), ("sub_date", "振替・代休の指定日")):
            if body.get(key):
                try:
                    date.fromisoformat(str(body[key]))
                except ValueError:
                    return None, f"{label}が正しくありません。年-月-日で入力してください"
        if body.get("sub_date") and not body.get("sub_start"):
            # 休む日だけ決まっていて時間が未定の場合もあるため、止めない
            pass
        # 振替か通常かは、時間を入れるときに選ぶ（2026-12-12、佐野さんの訂正）。
        # 振替は命じる側が休む日とあわせて命じ、本人は確認する。
        treatment = body.get("treatment")
        if treatment not in (None, "通常", "通常の時間外", "振替"):
            return None, "扱いは「通常の時間外」か「振替」を選んでください"
        if treatment == "振替" or kind == "振替・代休":
            rest_day = body.get("planned_date") or body.get("sub_date")
            if not rest_day and not body.get("taken_date"):
                return None, "振替の場合は、代わりに休む日を選んでください"
            if not str(body.get("commander", "") or "").strip():
                return None, ("振替を命じた命令者を入力してください。"
                              "振替は本人が決めるものではなく、命じる側が"
                              "休む日とあわせて命じ、本人は確認します")
            if kind == "時間外" and rest_day and not body.get("sub_date"):
                body["sub_date"] = rest_day
        if kind == "振替・代休":
            if body.get("leave_kind") not in ("振替", "代休"):
                return None, "振替か代休かを選んでください"
            # 取得した時間も開始・終了から計算する（手入力の分は使わない）
            taken_break = body.get("taken_break_minutes") or 0
            if not isinstance(taken_break, int) or isinstance(taken_break, bool) \
                    or taken_break < 0:
                return None, "取得した時間の中の休憩は0以上の分で入力してください"
            if body.get("taken_date") and not body.get("taken_start"):
                return None, ("取得した日を入力したら、取得した時間の開始と終了も"
                              "入力してください")
            if body.get("taken_start") and not body.get("taken_date"):
                return None, "取得した時間の開始・終了を入力したら、取得した日も入力してください"
            taken = 0
            if body.get("taken_start"):
                tiv = interval_minutes(body["taken_start"], body["taken_end"],
                                       bool(body.get("taken_end_next_day")))
                taken = tiv[1] - tiv[0] - taken_break
                if taken <= 0:
                    return None, ("取得した時間から休憩を除くと0分以下になります。"
                                  "時刻と休憩を確かめてください")
            if taken > minutes:
                return None, "取得した時間は、元の休日出勤の実際の時間以下で入力してください"
            body["taken_minutes"] = taken
            if body.get("taken_date"):
                try:
                    td = date.fromisoformat(str(body["taken_date"]))
                except ValueError:
                    return None, "取得した日が正しくありません"
                if td > today_jst():
                    return None, "取得した日が未来の日付です。予定は「取得の予定日」に入力してください"
        # 同じ職員の同じ日の実際の時間の重なり（種類をまたいでも二重に数えない）
        owner_id = existing["staff_id"] if existing else v["id"]
        others = [r for r in data["records"]
                  if r["staff_id"] == owner_id
                  and r["date"] == d.isoformat() and r["status"] != "取り消し"
                  and (existing is None or r["id"] != existing["id"])]
        if kind == "勤務日" and any(r["kind"] == "勤務日" for r in others):
            return None, "同じ日の勤務日の記録が既にあります。その記録を直してください"
        for r in others:
            old_iv = actual_interval(r)
            if old_iv and iv[0] < old_iv[1] and old_iv[0] < iv[1]:
                return None, (f"同じ日に時間が重なる{r['kind']}の記録が既にあります。"
                              "一覧で確かめて、その記録を直してください")
        return d, None

    def ledger_fields(self, body, existing=None):
        """実際の時間・命令・変更・休憩・振替指定・命令者などを取り出す。"""
        src = dict(existing or {}); src.update(body)
        def breaks_out():
            out = []
            for b in src.get("breaks") or []:
                if b.get("start") and b.get("end"):
                    out.append({"start": b["start"], "end": b["end"],
                                "end_next_day": bool(b.get("end_next_day")),
                                "note": str(b.get("note", "") or "")})
                elif isinstance(b.get("minutes"), int) and b["minutes"] > 0:
                    out.append({"minutes": b["minutes"],
                                "note": str(b.get("note", "") or "")})
            return out
        return {
            "day_type": src.get("day_type") or ("週休日" if src.get("holiday_work") else "勤務日"),
            "next_day_type": (src.get("next_day_type")
                              if src.get("next_day_type") in DAY_TYPES else None),
            "start_time": src.get("start_time") or None,
            "end_time": src.get("end_time") or None,
            "end_next_day": bool(src.get("end_next_day")),
            "order_start": src.get("order_start") or None,
            "order_end": src.get("order_end") or None,
            "order_end_next_day": bool(src.get("order_end_next_day")),
            "change_start": src.get("change_start") or None,
            "change_end": src.get("change_end") or None,
            "change_end_next_day": bool(src.get("change_end_next_day")),
            "commander": str(src.get("commander", "") or ""),
            "breaks": breaks_out(),
            "sub_date": src.get("sub_date") or None,
            "sub_start": src.get("sub_start") or None,
            "sub_end": src.get("sub_end") or None,
            "sub_end_next_day": bool(src.get("sub_end_next_day")),
            "taken_start": src.get("taken_start") or None,
            "taken_end": src.get("taken_end") or None,
            "taken_end_next_day": bool(src.get("taken_end_next_day")),
            "taken_break_minutes": src.get("taken_break_minutes") or 0,
        }

    def create_record(self, data, v, body):
        d, err = self.validate_record(data, v, body)
        if err:
            return self.error(err)
        data["seq"] += 1
        rec = {
            "id": f"R{data['seq']:06d}", "staff_id": v["id"],
            "kind": body["kind"], "date": d.isoformat(),
            "minutes": body["minutes"], "reason": str(body.get("reason", "")),
            "purpose": str(body.get("purpose", "") or ""),
            "remarks": str(body.get("remarks", "") or ""),
            "status": "入力済み", "approved_by": None, "approved_at": None,
            "approval_step": 0, "approvals": [],
            "csv_exported": False,
            "created_at": now_jst().isoformat(timespec="seconds"),
            "submitted_at": now_jst().isoformat(timespec="seconds"),
        }
        rec.update(self.ledger_fields(body))
        rec["break_minutes"] = body.get("break_minutes", 0)
        rec["stamps"] = {}
        if body.get("worker_confirmed"):
            rec["stamps"]["従事者確認"] = {"by": v["id"],
                                           "at": now_jst().isoformat(timespec="seconds")}
            rec["stamps"]["起票"] = dict(rec["stamps"]["従事者確認"])
        # 実際の時間（終了−開始−休憩）を正とする
        rec["minutes"] = record_minutes(rec)
        if body["kind"] == "勤務日":
            rec.update({"holiday_work": bool(body.get("holiday_work"))})
        if body["kind"] == "振替・代休":
            days = data["settings"]["deadline_days"]
            rec.update({
                "leave_kind": body["leave_kind"],
                "planned_date": body.get("planned_date") or None,
                "taken_date": body.get("taken_date") or None,
                "taken_minutes": body.get("taken_minutes", 0),
                "deadline": calc_deadline(rec["date"], days["value"]),
                "deadline_basis": (f"元の休日出勤 {rec['date']} から {days['value']} 日後（出典: {days['source']}）"
                                   if days["value"] is not None
                                   else "期限の決め方が未確定のため計算していません"),
            })
        data["records"].append(rec)
        skipped = advance_vacant_stages(data, rec)
        affected = []
        if rec["kind"] == "時間外":
            affected = mark_affected_reconfirm(
                data, rec["staff_id"], rec["date"][:7], rec["date"],
                f"過去日付（{rec['date']}）の記録追加により累計・割増区分の再確認が必要")
        skip_note = f"（空席のため省略: {'・'.join(skipped)}）" if skipped else ""
        reconf_note = f"（後続の承認済み記録 {len(affected)} 件に再確認印を付けました）" if affected else ""
        add_history(data, v["id"], rec["id"],
                    f"{rec['kind']}の記録を入力しました（{rec['date']}、{fmt_minutes(rec['minutes'])}）"
                    f"{skip_note}{reconf_note}")
        save(data)
        return self.send_json({"ok": True, "record": public_record(data, rec, today_jst()),
                               "skipped_stages": skipped, "affected_reconfirm": affected})

    def find_record(self, data, body):
        return next((r for r in data["records"] if r["id"] == body.get("id")), None)

    def update_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if not can_edit(data, v, rec):
            if v["id"] == rec["staff_id"] and rec["status"] == "承認済み":
                return self.error("承認が始まった後・承認後は本人は直せません。承認する人に差し戻しを頼んでください", 403)
            return self.error("この記録を直す権限がありません", 403)
        if body.get("kind") and body["kind"] != rec["kind"]:
            return self.error("記録の種類は変えられません。"
                              "取り消して、正しい種類で入力し直してください")
        merged = dict(rec); merged.update(body)
        d, err = self.validate_record(data, v, merged, existing=rec)
        if err:
            return self.error(err)
        before = f"{rec['date']}、{fmt_minutes(rec['minutes'])}"
        rec.update(self.ledger_fields(body, existing=rec))
        rec["date"] = d.isoformat()
        rec["submitted_at"] = now_jst().isoformat(timespec="seconds")
        rec.pop("returned_at", None); rec.pop("return_reason", None)
        rec["minutes"] = record_minutes(rec)
        rec["break_minutes"] = break_total_minutes(rec)
        rec["reason"] = str(body.get("reason", rec.get("reason", "")))
        rec["purpose"] = str(body.get("purpose", rec.get("purpose", "")) or "")
        rec["remarks"] = str(body.get("remarks", rec.get("remarks", "")) or "")
        if rec["kind"] == "勤務日":
            rec["holiday_work"] = bool(body.get("holiday_work", rec.get("holiday_work")))
        if rec["kind"] == "振替・代休":
            rec["taken_minutes"] = body.get("taken_minutes", rec.get("taken_minutes", 0))
            rec["taken_date"] = body.get("taken_date", rec.get("taken_date"))
            rec["planned_date"] = body.get("planned_date", rec.get("planned_date"))
            days = data["settings"]["deadline_days"]
            rec["deadline"] = calc_deadline(rec["date"], days["value"])
            rec["deadline_basis"] = (
                f"元の休日出勤 {rec['date']} から {days['value']} 日後（出典: {days['source']}）"
                if days["value"] is not None
                else "期限の決め方が未確定のため計算していません")
        affected = []
        if rec["kind"] == "時間外":
            affected = mark_affected_reconfirm(
                data, rec["staff_id"], rec["date"][:7], rec["date"],
                f"過去日付（{rec['date']}）の記録修正により累計・割増区分の再確認が必要")
        add_history(data, v["id"], rec["id"],
                    f"記録を直しました（{before} → {rec['date']}、{fmt_minutes(rec['minutes'])}）")
        save(data)
        return self.send_json({"ok": True, "record": public_record(data, rec, today_jst()),
                               "affected_reconfirm": affected})

    def cancel_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if not can_edit(data, v, rec):
            return self.error("この記録を取り消す権限がありません。承認後は本人は取り消せません", 403)
        if not str(body.get("reason", "")).strip():
            return self.error("取り消しの理由を入力してください")
        rec["status"] = "取り消し"
        add_history(data, v["id"], rec["id"],
                    f"記録を取り消しました。理由: {body.get('reason') or '（理由の記入なし）'}")
        save(data)
        return self.send_json({"ok": True})

    def preview_record_api(self, data, v, body):
        """確定前のロジック確認。保存しない。"""
        existing = None
        if body.get("id"):
            existing = self.find_record(data, body)
            if not existing or not can_view(data, v, existing):
                return self.error("その記録は見つかりません。一覧を読み直してください", 404)
            if not can_edit(data, v, existing):
                return self.error("承認が始まった後・承認後は本人は直せません", 403)
            merged = dict(existing); merged.update(body); body = merged
        d, err = self.validate_record(data, v, body, existing=existing)
        if err:
            return self.error(err)
        body["date"] = d.isoformat()
        body.update(self.ledger_fields(body, existing=existing))
        return self.send_json({"ok": True,
                               "preview": preview_record(data, v, body, existing)})

    def create_proxy(self, data, v, body):
        """不在代理の期間登録。給与担当か、不在者本人（幹部・給与）が登録する。"""
        absent = next((x for x in data["staff"]
                       if x["id"] == body.get("absent_id")), None)
        proxy = next((x for x in data["staff"]
                      if x["id"] == body.get("proxy_id")), None)
        if not absent or not proxy:
            return self.error("不在者と代理の人を選んでください", 404)
        if v["role"] != "給与担当" and v["id"] != absent["id"]:
            return self.error("不在代理の登録は、給与担当か不在者本人が行います", 403)
        if absent["role"] not in MANAGER_ROLES + ("給与担当",):
            return self.error("不在代理を登録できるのは、係長・課長補佐・主務課長・給与担当の不在です")
        if proxy["id"] == absent["id"]:
            return self.error("自分自身を代理にはできません")
        if not proxy["active"]:
            return self.error("無効になっている職員は代理にできません")
        try:
            frm = date.fromisoformat(str(body.get("from", "")))
            to = date.fromisoformat(str(body.get("to", "")))
        except ValueError:
            return self.error("代理の期間を、開始日と終了日（年-月-日）で入力してください")
        if to < frm:
            return self.error("代理の終了日が開始日より前です")
        if (to - frm).days > 366:
            return self.error("代理の期間が長すぎます（1年以内で登録してください）")
        data["seq"] += 1
        entry = {"id": f"PX{data['seq']:06d}", "absent_id": absent["id"],
                 "proxy_id": proxy["id"], "from": frm.isoformat(),
                 "to": to.isoformat(),
                 "reason": str(body.get("reason", "") or ""),
                 "created_by": v["id"]}
        data.setdefault("proxies", []).append(entry)
        add_history(data, v["id"], "設定",
                    f"不在代理を登録しました（{absent['name']}さんの代理: "
                    f"{proxy['name']}さん、{frm.isoformat()}〜{to.isoformat()}）")
        save(data)
        return self.send_json({"ok": True, "proxy": entry})

    def delete_proxy(self, data, v, body):
        entry = next((x for x in data.get("proxies") or []
                      if x["id"] == body.get("id")), None)
        if not entry:
            return self.error("その不在代理の登録は見つかりません", 404)
        if v["role"] != "給与担当" and v["id"] not in (entry["absent_id"], entry["created_by"]):
            return self.error("不在代理の取り消しは、給与担当か不在者本人が行います", 403)
        data["proxies"] = [x for x in data["proxies"] if x["id"] != entry["id"]]
        add_history(data, v["id"], "設定", "不在代理の登録を取り消しました")
        save(data)
        return self.send_json({"ok": True})

    def approve_record(self, data, v, body):
        """順番承認の次の段階を1つ進める（係長→課長補佐→主務課長→給与審査）。"""
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            # 給与審査待ちは給与担当に見える。代理は見える範囲で判定する
            if not rec or approver_for(data, v, rec) is None:
                return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["id"] == rec["staff_id"]:
            return self.error("自分の記録は自分で承認できません", 403)
        found = approver_for(data, v, rec)
        if found is None:
            step = approval_step(rec)
            nxt = (APPROVAL_STAGES[step] if step < len(APPROVAL_STAGES)
                   else "（完了）")
            return self.error(
                f"いま承認できるのは「{nxt}」の段階です。承認は係長→課長補佐→"
                "主務課長→給与審査の順に進みます（不在の場合は期間登録された"
                "代理だけが代わりに承認できます）", 403)
        stage, absent = found
        if stage == "給与審査" and rec.get("needs_reconfirm"):
            return self.error(
                "再確認が必要な記録のため、給与審査へ進めません。"
                "先に主務課長が再確認を完了してください", 409)
        at = now_jst().isoformat(timespec="seconds")
        entry = {"stage": stage, "by": v["id"], "at": at}
        if absent:
            entry["proxy_for"] = absent["id"]
        rec.setdefault("approvals", []).append(entry)
        rec["approval_step"] = approval_step(rec) + 1
        skipped = advance_vacant_stages(data, rec)
        stamps = rec.setdefault("stamps", {})
        stamp_stage = "審査" if stage == "給与審査" else stage
        stamps[stamp_stage] = {"by": v["id"], "at": at}
        if absent:
            stamps[stamp_stage]["proxy_for"] = absent["id"]
        if stage == "主務課長":
            rec["status"] = "承認済み"
            rec["approved_by"] = v["id"]; rec["approved_at"] = at
            stamps["確認"] = {"by": v["id"], "at": at}
        rec.pop("returned_at", None); rec.pop("return_reason", None)
        proxy_note = f"（{absent['name']}さんの代理）" if absent else ""
        skip_note = f"（空席のため省略: {'・'.join(skipped)}）" if skipped else ""
        add_history(data, v["id"], rec["id"],
                    f"「{stage}」の承認をしました{proxy_note}{skip_note}。"
                    f"いまの状態: {approval_state(rec)['label']}")
        save(data)
        return self.send_json({"ok": True, "approval": approval_state(rec),
                               "skipped_stages": skipped,
                               "message": f"「{stage}」の承認をしました{proxy_note}{skip_note}。"
                                          f"{approval_state(rec)['label']}です。"})

    def reconfirm_record(self, data, v, body):
        """累計変動で『再確認が必要』印が付いた承認済み記録を、主務課長（または代理）が再確認完了する。"""
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["id"] == rec["staff_id"]:
            return self.error("自分の記録は自分で再確認できません", 403)
        if not rec.get("needs_reconfirm"):
            return self.error("この記録は再確認が必要ではありません")
        owner = next((x for x in data["staff"] if x["id"] == rec["staff_id"]), None)
        if owner is None or owner["dept"] != v["dept"]:
            return self.error("自分の課の部下の記録だけ再確認できます", 403)
        is_chief = v["role"] == "主務課長"
        proxy_absent = None
        if not is_chief:
            for px in data.get("proxies") or []:
                absent = next((x for x in data["staff"] if x["id"] == px.get("absent_id")), None)
                if (absent and absent["role"] == "主務課長"
                        and absent["dept"] == owner["dept"]
                        and active_proxy(data, absent["id"], v["id"])):
                    is_chief = True
                    proxy_absent = absent
                    break
        if not is_chief:
            return self.error("再確認を完了できるのは主務課長（または代理）だけです", 403)
        at = now_jst().isoformat(timespec="seconds")
        rec["needs_reconfirm"] = False
        rec["reconfirmed_by"] = v["id"]
        rec["reconfirmed_at"] = at
        proxy_note = f"（{proxy_absent['name']}さんの代理）" if proxy_absent else ""
        add_history(data, v["id"], rec["id"],
                    f"累計・割増区分の再確認を完了しました{proxy_note}")
        save(data)
        return self.send_json({"ok": True, "record": public_record(data, rec, today_jst()),
                               "message": f"再確認を完了しました{proxy_note}。給与審査へ進めます。"})

    def return_record(self, data, v, body):
        """差し戻し。理由必須。承認の途中でも、承認後でも戻せる。"""
        rec = self.find_record(data, body)
        if not rec:
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["id"] == rec["staff_id"]:
            return self.error("自分の記録は自分で差し戻せません", 403)
        if rec["status"] == "取り消し":
            return self.error("取り消し済みの記録は差し戻せません", 400)
        # 次の段階の承認者か、既に承認した段階の人・給与担当が戻せる
        can = approver_for(data, v, rec) is not None or (
            v["role"] == "給与担当" and rec["status"] == "承認済み") or (
            v["role"] in MANAGER_ROLES
            and any(a.get("by") == v["id"] for a in rec.get("approvals") or []))
        if not can or not can_view(data, v, rec):
            return self.error("差し戻しは、いまの段階の承認者（代理を含む）か、"
                              "既に承認した人が行います", 403)
        if not str(body.get("reason", "")).strip():
            return self.error("差し戻しの理由を入力してください（理由は必須です）")
        exported = rec.get("csv_exported")
        rec["status"] = "入力済み"
        rec["approval_step"] = 0
        rec["approvals"] = []
        rec["returned_at"] = now_jst().isoformat(timespec="seconds")
        rec["return_reason"] = str(body["reason"]).strip()
        rec["approved_by"] = None; rec["approved_at"] = None
        for st in ("係長", "課長補佐", "主務課長", "確認", "審査"):
            rec.setdefault("stamps", {}).pop(st, None)
        note = "（給与CSVに出力済みの記録です。給与担当へ連絡してください）" if exported else ""
        add_history(data, v["id"], rec["id"],
                    f"差し戻しました。理由: {rec['return_reason']}{note}")
        save(data)
        return self.send_json({"ok": True, "csv_exported": bool(exported),
                               "message": ("給与CSVに出力済みの記録を差し戻しました。"
                                           "給与担当へ連絡してください" if exported
                                           else "差し戻しました。本人が直して、"
                                                "係長の承認からやり直します。")})

    def manual_correction_record(self, data, v, body):
        """幹部職員が割増区分ごとの時間数を手修正する。

        システムで区分を計算できない場合や、計算結果と実態が違う場合に使う。
        - できるのは幹部職員（係長・課長補佐・主務課長）だけ。本人と
          給与担当はできない（給与担当の扱いは運用判断として記録）
        - 理由は必須。誰がいつ何をどう直したかを履歴に残す
        - 合計が実際の時間と合わない修正は止める（集計ずれを防ぐため。
          警告で通すと、給与CSVの合計が実際の時間と食い違う）
        - 主務課長の承認が終わった記録は直接直せない。差し戻して
          本人が直すか、訂正版で再承認する
        - 承認の途中（係長・課長補佐が承認済み）で直したら、承認は
          最初からやり直す。内容が変わったのに古い承認を残さないため。
          本人には一覧と入口の帯で知らせる
        """
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if rec["kind"] != "時間外":
            return self.error("手修正できるのは時間外の記録だけです。"
                              "振替・代休の時間数は確認簿の差引で管理します")
        if v["id"] == rec["staff_id"]:
            return self.error("自分の記録の割増区分は手修正できません。"
                              "入力を直すか、幹部職員に相談してください", 403)
        if v["role"] == "給与担当":
            return self.error("給与担当は割増区分を手修正できません。"
                              "幹部職員（係長・課長補佐・主務課長）に差し戻しを"
                              "頼んでください", 403)
        if v["role"] not in MANAGER_ROLES:
            return self.error("割増区分を手修正できるのは幹部職員"
                              "（係長・課長補佐・主務課長）だけです", 403)
        owner = next((x for x in data["staff"] if x["id"] == rec["staff_id"]), None)
        if owner is None or owner["dept"] != v["dept"] \
                or rec["date"] < dept_since(owner):
            return self.error("自分の課・係の部下の記録だけ手修正できます", 403)
        if rec["status"] == "取り消し":
            return self.error("取り消された記録は手修正できません")
        if approval_step(rec) >= 3 or rec["status"] == "承認済み":
            return self.error(
                "主務課長の承認が終わった記録は、割増区分を直接手修正できません。"
                "差し戻して本人が直すか、訂正版を作って再承認してください", 409)
        reason = str(body.get("reason", "") or "").strip()
        if not reason:
            return self.error("手修正の理由を入力してください。"
                              "なぜシステムの計算と違うのかを書いてください"
                              "（例: 命令の区分が実態と違うため）")
        params = premium_params(data)
        # 累計の起点は命令簿と同じ（承認済みの累計）
        cumulative_before = 0
        month_recs = [r for r in data["records"]
                      if r["staff_id"] == rec["staff_id"] and r["kind"] == "時間外"
                      and r["status"] == "承認済み"
                      and r["date"][:7] == rec["date"][:7] and r["id"] != rec["id"]]
        month_recs.sort(key=lambda r: (r["date"], r["id"]))
        for r in month_recs:
            if r["date"] <= rec["date"]:
                cumulative_before = classify_record(
                    r, cumulative_before, params)["cumulative_after"]
        system_cats = classify_record(
            rec, cumulative_before, params, ignore_manual=True)["categories"]
        before_mc = manual_correction(rec)
        before_cats = (before_mc or {}).get("categories") or system_cats
        if body.get("clear"):
            if not before_mc:
                return self.error("この記録には手修正がありません")
            rec.pop("manual_correction", None)
            new_cats = system_cats
            action = "手修正を取り消し、システムの計算値に戻しました"
        else:
            cats_in = body.get("categories")
            if not isinstance(cats_in, dict) or not cats_in:
                return self.error("手修正する区分ごとの時間数（分）を入力してください")
            cats = {}
            for key, value in cats_in.items():
                if key not in MANUAL_CATEGORY_KEYS:
                    return self.error(f"区分「{key}」はありません。"
                                      "A・B・C・D・境目超の区分で入力してください")
                if not isinstance(value, int) or isinstance(value, bool) or value < 0:
                    return self.error("区分ごとの時間数は0以上の分（整数）で入力してください")
                if value:
                    cats[key] = value
            actual = record_minutes(rec)
            if sum(cats.values()) != actual:
                return self.error(
                    f"手修正の合計（{fmt_minutes(sum(cats.values()))}）が、実際の時間"
                    f"（{fmt_minutes(actual)}）と合いません。合計が実際の時間と"
                    "合うように直してください。合わないまま通すと、給与CSVの合計が"
                    "実際の時間と食い違います")
            weekly = body.get("weekly_excess_minutes")
            if weekly is not None:
                if not isinstance(weekly, int) or isinstance(weekly, bool) \
                        or weekly < 0 or weekly > actual:
                    return self.error("週の枠を超えた分の対象は、0以上で実際の時間"
                                      "以下の分（整数）で入力してください")
            rec["manual_correction"] = {
                "categories": cats,
                "weekly_excess_minutes": weekly,
                "system_categories": system_cats,
                "reason": reason, "by": v["id"],
                "at": now_jst().isoformat(timespec="seconds"),
            }
            new_cats = cats
            action = "割増区分を手修正しました"
        # 承認の途中なら最初から。本人へ知らせる（入口の帯と一覧）
        reset_note = ""
        if approval_step(rec) > 0:
            rec["approval_step"] = 0
            rec["approvals"] = []
            for stage in ("係長", "課長補佐", "主務課長", "確認", "審査"):
                (rec.get("stamps") or {}).pop(stage, None)
            reset_note = "承認は最初からやり直しになります。"
        affected = mark_affected_reconfirm(
            data, rec["staff_id"], rec["date"][:7], rec["date"],
            f"手修正（{rec['date']}）により後続記録の累計・割増区分の再確認が必要")
        fmt_cats = lambda c: "、".join(f"{k} {fmt_minutes(x)}" for k, x in c.items()) or "なし"
        add_history(data, v["id"], rec["id"],
                    f"{action}（システムの計算値: {fmt_cats(system_cats)}／"
                    f"修正前: {fmt_cats(before_cats)}／修正後: {fmt_cats(new_cats)}）。"
                    f"理由: {reason}。{reset_note}本人へ知らせます")
        save(data)
        return self.send_json({
            "ok": True, "record": public_record(data, rec, today_jst()),
            "affected_reconfirm": affected,
            "message": f"{action}。理由と、システムの計算値・手修正の値は、"
                       f"一覧・命令簿・PDF・給与CSVで見えます。{reset_note}"})

    def stamp_record(self, data, v, body):
        """決裁欄・確認欄へ印を付ける。承認の段階は承認ボタンで進める。"""
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        stage = body.get("stage")
        if stage not in STAMP_STAGES:
            return self.error("印を付ける欄を選んでください")
        mine = v["id"] == rec["staff_id"]
        if stage in ("係長", "課長補佐", "主務課長", "確認", "審査"):
            # 印だけ付けて順番を飛ばすことはできない。承認の操作へ寄せる
            return self.approve_record(data, v, body)
        if stage in ("起票", "従事者確認", "振替確認（本人）"):
            if not mine:
                return self.error(f"「{stage}」は本人が行います", 403)
        elif stage == "未消化分振替確認":
            if not (mine or v["role"] in MANAGER_ROLES):
                return self.error("未消化分の振替確認は、本人か幹部（係長・課長補佐・主務課長）が行います", 403)
        rec.setdefault("stamps", {})[stage] = {
            "by": v["id"], "at": now_jst().isoformat(timespec="seconds")}
        add_history(data, v["id"], rec["id"], f"「{stage}」に印を付けました")
        save(data)
        return self.send_json({"ok": True, "stamps": rec["stamps"]})

    def change_profile(self, data, v, body):
        """職と支出費目の修正（給与担当）。"""
        if v["role"] != "給与担当":
            return self.error("職と支出費目の修正は給与担当だけが行えます", 403)
        s = next((x for x in data["staff"] if x["id"] == body.get("id")), None)
        if not s:
            return self.error("職員が見つかりません。一覧を読み直してください", 404)
        if "title" in body:
            s["title"] = str(body.get("title", "") or "")
        if "dept" in body and str(body["dept"]).strip() and body["dept"] != s["dept"]:
            old = s["dept"]; s["dept"] = str(body["dept"]).strip()
            s["dept_history"].append({"dept": s["dept"],
                                      "from": today_jst().isoformat()})
            add_history(data, v["id"], "設定",
                        f"{s['name']}さんの所属を「{old}」から「{s['dept']}」へ修正しました")
        exp = s.setdefault("expense", {})
        for key in ("account", "kan", "kou", "moku", "business", "budget_dept"):
            if key in body:
                exp[key] = str(body.get(key, "") or "")
        add_history(data, v["id"], "設定", f"{s['name']}さんの職と支出費目を修正しました")
        save(data)
        return self.send_json({"ok": True, "staff": public_staff(s)})

    # ---- 職員と設定 ----
    def import_staff(self, data, v, body):
        if v["role"] != "給与担当":
            return self.error("職員のCSV一括登録は給与担当だけが行えます", 403)
        text = str(body.get("csv", ""))
        reader = csv.DictReader(io.StringIO(text))
        # 列の形は未受領のため仮の列: 職員ID,名前,所属,立場,合言葉
        required = {"職員ID", "名前", "所属", "立場", "合言葉"}
        if not reader.fieldnames or not required.issubset(set(reader.fieldnames)):
            return self.error("CSVの1行目に「職員ID,名前,所属,立場,合言葉」が必要です"
                              "（列の形は未確定のため仮の形です）")
        ok, failed = 0, []
        existing = {s["id"] for s in data["staff"]}
        for i, row in enumerate(reader, start=2):
            sid = (row.get("職員ID") or "").strip()
            if not sid or sid in existing:
                failed.append(f"{i}行目: 職員IDが空か、既に登録されています")
                continue
            row_role = ROLE_ALIASES.get(row.get("立場"), row.get("立場"))
            if row_role not in ROLES:
                failed.append(f"{i}行目: 立場は「一般／係長／課長補佐／主務課長／給与担当」のどれかです")
                continue
            if not (row.get("名前") or "").strip() or not (row.get("所属") or "").strip() \
                    or not (row.get("合言葉") or "").strip():
                failed.append(f"{i}行目: 名前・所属・合言葉が空です")
                continue
            expense = {"account": (row.get("会計") or "").strip(),
                       "kan": (row.get("款") or "").strip(),
                       "kou": (row.get("項") or "").strip(),
                       "moku": (row.get("目") or "").strip(),
                       "business": (row.get("事業") or "").strip(),
                       "budget_dept": (row.get("予算所属") or "").strip()}
            data["staff"].append(make_staff(
                sid, row["名前"].strip(), row["所属"].strip(), row_role,
                row["合言葉"].strip(), dept_from=today_jst().isoformat(),
                title=(row.get("職") or "").strip(), expense=expense,
                must_change_password=True))
            existing.add(sid); ok += 1
        add_history(data, v["id"], "設定",
                    f"職員をCSVで一括登録しました（成功 {ok}件、失敗 {len(failed)}件）")
        save(data)
        return self.send_json({"ok": True, "imported": ok, "failed": failed})

    def change_dept(self, data, v, body):
        if v["role"] != "給与担当":
            return self.error("所属の修正は給与担当だけが行えます", 403)
        s = next((x for x in data["staff"] if x["id"] == body.get("id")), None)
        dept = str(body.get("dept", "")).strip()
        if not s or not dept:
            return self.error("職員と新しい所属を入力してください")
        old = s["dept"]
        s["dept"] = dept
        s["dept_history"].append({"dept": dept, "from": today_jst().isoformat()})
        add_history(data, v["id"], "設定",
                    f"{s['name']}さんの所属を「{old}」から「{dept}」へ修正しました")
        save(data)
        return self.send_json({"ok": True})

    def validate_settings(self, proposed, data=None):
        """設定の値の形と、パラメータ同士の大小を確かめる。

        割増パラメータは空欄（未確定）にできない。初期値は帳票の様式が
        根拠であり、変えるときは出典と適用日を入れる。率の大小が
        逆転するような値（深夜より通常が高い等）は止める。
        """
        ranges = {"weekly_frame_minutes": (1, 7 * 24 * 60),
                  "overtime_cap_minutes": (0, 31 * 24 * 60),
                  "alert_warning_minutes": (0, 31 * 24 * 60),
                  "deadline_days": (0, 3660),
                  "week_start_weekday": (0, 6),
                  "fiscal_start_month": (1, 12),
                  "night_start_minutes": (0, 24 * 60 - 1),
                  "night_end_minutes": (0, 24 * 60 - 1),
                  "rate_a_percent": (100, 300),
                  "rate_b_percent": (100, 300),
                  "rate_c_percent": (100, 300),
                  "rate_d_percent": (100, 300),
                  "cumulative_threshold_minutes": (1, 31 * 24 * 60),
                  "rate_over_normal_percent": (100, 300),
                  "rate_over_night_percent": (100, 300),
                  "weekly_excess_rate_percent": (0, 100),
                  "break_threshold1_minutes": (1, 24 * 60),
                  "break_min1_minutes": (0, 24 * 60),
                  "break_threshold2_minutes": (1, 24 * 60),
                  "break_min2_minutes": (0, 24 * 60)}
        labels = {**PREMIUM_PARAM_LABELS, **BREAK_PARAM_LABELS}
        for key, item in (proposed or {}).items():
            if key not in ranges and key not in (
                "rounding_rule", "break_rule",
                "cross_day_mode", "include_weekly_holiday_in_cumulative", "trial_mode",
            ):
                return f"知らない設定です: {key}"
            value = item.get("value")
            if key in {**PREMIUM_PARAM_DEFAULTS, **BREAK_PARAM_DEFAULTS} and value is None:
                return (f"「{labels[key]}」は空欄にできません。"
                        "パラメータは、出典を入れて値を決めてください")
            if value is not None:
                if key == "cross_day_mode":
                    if value not in ("by_clock", "by_start_day"):
                        return "「日またぎの区分の決め方」は by_clock または by_start_day で指定してください"
                elif key == "include_weekly_holiday_in_cumulative":
                    if not isinstance(value, bool):
                        return "「累計に週休日を含めるか」は真偽値（true/false）で指定してください"
                elif key in ranges:
                    if not isinstance(value, int) or isinstance(value, bool):
                        return f"「{labels.get(key, key)}」の値は整数で入力してください"
                    lo, hi = ranges[key]
                    if not lo <= value <= hi:
                        return (f"「{labels.get(key, key)}」の値が範囲（{lo}〜{hi}）の外です。"
                                "入力を確かめてください")
                elif not isinstance(value, str) or not value.strip():
                    return f"「{key}」の値は文字で入力してください"
                if not str(item.get("source", "")).strip():
                    return "値を入れる設定には、根拠の出典も入力してください"
            if item.get("effective"):
                try:
                    date.fromisoformat(str(item["effective"]))
                except ValueError:
                    return "適用日が正しくありません。年-月-日で入力してください"
        # パラメータ同士の大小（現在の設定と合わせた全体で見る）
        merged = dict((data or {}).get("settings") or {})
        for key, item in (proposed or {}).items():
            if key in {**PREMIUM_PARAM_DEFAULTS, **BREAK_PARAM_DEFAULTS}:
                merged[key] = item
        params = premium_params(settings=merged)
        if params["night_start_minutes"] == params["night_end_minutes"]:
            return "深夜の開始時刻と終了時刻が同じです。深夜の帯を確かめてください"
        checks = [
            ("rate_b_percent", "rate_a_percent",
             "勤務日の深夜の率は、勤務日（深夜以外）の率以上にしてください"),
            ("rate_d_percent", "rate_c_percent",
             "週休日・休日の深夜の率は、週休日・休日（深夜以外）の率以上にしてください"),
            ("rate_c_percent", "rate_a_percent",
             "週休日・休日（深夜以外）の率は、勤務日（深夜以外）の率以上にしてください"),
            ("rate_d_percent", "rate_b_percent",
             "週休日・休日の深夜の率は、勤務日の深夜の率以上にしてください"),
            ("rate_over_normal_percent", "rate_a_percent",
             "累計の境目を超えた分（深夜以外）は、勤務日（深夜以外）の率以上にしてください"),
            ("rate_over_normal_percent", "rate_c_percent",
             "累計の境目を超えた分（深夜以外）は、週休日・休日（深夜以外）の率以上にしてください"),
            ("rate_over_night_percent", "rate_b_percent",
             "累計の境目を超えた分（深夜）は、勤務日の深夜の率以上にしてください"),
            ("rate_over_night_percent", "rate_d_percent",
             "累計の境目を超えた分（深夜）は、週休日・休日の深夜の率以上にしてください"),
            ("rate_over_night_percent", "rate_over_normal_percent",
             "累計の境目を超えた分は、深夜を通常以上にしてください"),
        ]
        for hi_key, lo_key, message in checks:
            if params[hi_key] < params[lo_key]:
                return (f"{message}（いまは {labels[hi_key]}={params[hi_key]}、"
                        f"{labels[lo_key]}={params[lo_key]} です）")
        if params["break_threshold2_minutes"] <= params["break_threshold1_minutes"]:
            return "休憩の境目2は、境目1より大きくしてください"
        if params["break_min2_minutes"] < params["break_min1_minutes"]:
            return "境目2を超えたときの休憩の最低時間は、境目1のとき以上にしてください"
        return None

    def change_password(self, data, v, body):
        """本人が合言葉を変える。初期化の直後はこの操作だけができる。"""
        current = str(body.get("current_password", ""))
        new = str(body.get("new_password", ""))
        if not check_password(v, current):
            return self.error("今の合言葉が違います。入力を確かめてください", 401)
        if len(new) < 8:
            return self.error("新しい合言葉は8文字以上にしてください")
        if new == current:
            return self.error("今の合言葉と同じです。別の合言葉にしてください")
        salt, digest = hash_password(new)
        v["salt"], v["password_hash"] = salt, digest
        v["must_change_password"] = False
        # 自分以外のログインを切る
        cookie = self.headers.get("Cookie", "")
        mine = [p.strip()[len("session="):] for p in cookie.split(";")
                if p.strip().startswith("session=")]
        for token, (sid, _exp) in list(SESSIONS.items()):
            if sid == v["id"] and token not in mine:
                SESSIONS.pop(token, None)
        add_history(data, v["id"], v["id"], "合言葉を変更しました")
        save(data)
        return self.send_json({"ok": True, "me": public_staff(v)})

    def reset_password(self, data, v, body):
        """合言葉を忘れたとき、給与担当が仮の合言葉へ初期化する。"""
        if v["role"] != "給与担当":
            return self.error("合言葉の初期化は給与担当だけが行えます", 403)
        s = next((x for x in data["staff"] if x["id"] == body.get("id")), None)
        if not s:
            return self.error("職員が見つかりません。一覧を読み直してください", 404)
        if s["id"] == v["id"]:
            return self.error("自分の合言葉は初期化できません。"
                              "「合言葉の変更」から変えてください")
        temporary = "tmp-" + secrets.token_hex(4)
        salt, digest = hash_password(temporary)
        s["salt"], s["password_hash"] = salt, digest
        s["must_change_password"] = True
        for token, (sid, _exp) in list(SESSIONS.items()):
            if sid == s["id"]:
                SESSIONS.pop(token, None)
        add_history(data, v["id"], s["id"],
                    f"{s['name']}さんの合言葉を初期化しました"
                    "（仮の合言葉でログインし、本人が新しい合言葉に変えます）")
        save(data)
        return self.send_json({"ok": True, "temporary_password": temporary,
                               "staff": public_staff(s)})

    def change_active(self, data, v, body):
        """職員を無効・有効にする。サンプル職員の削除（無効化）にも使う。"""
        if v["role"] != "給与担当":
            return self.error("職員の無効化・有効化は給与担当だけが行えます", 403)
        s = next((x for x in data["staff"] if x["id"] == body.get("id")), None)
        if not s:
            return self.error("職員が見つかりません。一覧を読み直してください", 404)
        active = bool(body.get("active"))
        if not active and s["id"] == v["id"]:
            return self.error("自分自身は無効にできません")
        if not active and s["role"] == "給与担当" and not any(
                x["role"] == "給与担当" and x["active"] and x["id"] != s["id"]
                for x in data["staff"]):
            return self.error("給与担当が0人になるため無効にできません。"
                              "先に別の給与担当を登録してください")
        s["active"] = active
        if active and s.get("is_sample"):
            data.setdefault("settings", {})["trial_mode"] = {
                "value": True, "source": "給与担当がサンプル職員を有効に戻したため試用・検証モード",
                "effective": None}
        if not active and s.get("is_sample") and not any(
                x.get("is_sample") and x.get("active") for x in data["staff"]):
            # サンプルを全員無効にした時点で、試用を明示的に終わらせる
            data.setdefault("settings", {})["trial_mode"] = {
                "value": False, "source": "給与担当がサンプル職員を全員無効にしたため実運用へ移行",
                "effective": None}
        if not active:
            for token, (sid, _exp) in list(SESSIONS.items()):
                if sid == s["id"]:
                    SESSIONS.pop(token, None)
        add_history(data, v["id"], s["id"],
                    f"{s['name']}さんを{'有効にしました' if active else '無効にしました'}")
        save(data)
        return self.send_json({"ok": True, "staff": public_staff(s)})

    def preview_settings(self, data, v, body):
        """設定を変える前に、影響する件数を示す（指摘24）。"""
        if v["role"] != "給与担当":
            return self.error("設定の変更は給与担当だけが行えます", 403)
        proposed = body.get("settings") or {}
        err = self.validate_settings(proposed, data)
        if err:
            return self.error(err)
        changed_keys, deadline_affected = [], 0
        for key, item in proposed.items():
            if key not in data["settings"]:
                return self.error(f"知らない設定です: {key}")
            old = data["settings"][key]
            if item.get("value") != old["value"]:
                changed_keys.append(key)
        if "deadline_days" in changed_keys:
            new_days = proposed["deadline_days"].get("value")
            deadline_affected = sum(
                1 for r in data["records"]
                if r["kind"] == "振替・代休" and r["status"] != "取り消し"
                and calc_deadline(r["date"], new_days) != r.get("deadline"))
        active = sum(1 for r in data["records"] if r["status"] != "取り消し")
        # 割増パラメータを変えた場合、過去の集計（区分の内訳）が
        # どう変わるかを、記録の件数と区分ごとの合計の差で示す
        premium_affected, premium_diff = 0, {}
        if any(k in PREMIUM_PARAM_DEFAULTS for k in changed_keys):
            merged = dict(data["settings"])
            for key, item in proposed.items():
                merged[key] = item
            before = premium_snapshot(data, premium_params(data))
            after = premium_snapshot(data, premium_params(settings=merged))
            for rid in before:
                if before[rid] != after.get(rid):
                    premium_affected += 1
                    for cat in set(before[rid]) | set(after.get(rid, {})):
                        diff = after[rid].get(cat, 0) - before[rid].get(cat, 0)
                        if diff:
                            label = category_labels(
                                premium_params(settings=merged)).get(cat, cat)
                            premium_diff[label] = premium_diff.get(label, 0) + diff
        return self.send_json({"ok": True, "changed_keys": changed_keys,
                               "deadline_affected": deadline_affected,
                               "premium_affected": premium_affected,
                               "premium_diff_minutes": premium_diff,
                               "active_records": active})

    def change_settings(self, data, v, body):
        if v["role"] != "給与担当":
            return self.error("設定の変更は給与担当だけが行えます", 403)
        err = self.validate_settings(body.get("settings") or {}, data)
        if err:
            return self.error(err)
        changes = []
        for key, item in (body.get("settings") or {}).items():
            if key not in data["settings"]:
                return self.error(f"知らない設定です: {key}")
            old = data["settings"][key]
            new = {"value": item.get("value"),
                   "source": str(item.get("source", old["source"])),
                   "effective": item.get("effective")}
            if new != old:
                data["settings"][key] = new
                changes.append(f"{key}: {old['value']} → {new['value']}"
                               f"（出典: {new['source']}、適用日: {new['effective'] or '未定'}）")
        if changes:
            add_history(data, v["id"], "設定", "設定を変更しました。" + "／".join(changes))
            recalc_deadlines(data, v["id"])
            save(data)
        return self.send_json({"ok": True, "changed": changes,
                               "settings": data["settings"]})


if __name__ == "__main__":
    load()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"勤務時間・時間外・振替休日管理チェッカーを起動しました: http://localhost:{PORT}/")
    print("終わるときは Ctrl+C を押してください")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
