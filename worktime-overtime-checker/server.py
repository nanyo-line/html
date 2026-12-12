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

ROLES = ("一般の職員", "幹部職員", "給与担当")
KINDS = ("勤務日", "時間外", "振替・代休")
DAY_TYPES = ("勤務日", "週休日", "休日")
# 割増区分の率と境目は時間外勤務命令簿の様式が根拠（2026-12-12に本人が提供した帳票）。
# A125%=勤務日・通常、B150%=勤務日・深夜、C135%=週休日・休日・通常、D160%=週休日・休日・深夜。
# 月の累計（休日勤務を含めない）が60時間を超えた分は、通常150%・深夜175%になる（60時間超用様式）。
CATEGORY_RATES = {"A": 125, "B": 150, "C": 135, "D": 160,
                  "B_125": 150, "B_135": 150, "E_150": 175, "E_160": 175}
CATEGORY_LABELS = {"A": "A125%", "B": "B150%", "C": "C135%", "D": "D160%",
                   "B_125": "B（125→150%）", "B_135": "B（135→150%）",
                   "E_150": "E（150→175%）", "E_160": "E（160→175%）",
                   "時刻なし": "時刻なし（区分未定）"}
NIGHT_START = 22 * 60          # 深夜は22時から翌5時（時間外勤務命令簿の様式）
NIGHT_END = 24 * 60 + 5 * 60
SIXTY_HOUR_MINUTES = 60 * 60   # 60時間以下用／60時間超用の境目（同上）
WEEKLY_EXCESS_RATE = 25        # 週38時間45分超の割増0.25（同上）
LEDGER_SOURCE = "時間外勤務命令簿の様式（2026-12-12に本人が提供した帳票）"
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


def seed():
    """初期データは架空のサンプルだけ。"""
    sample_expense = {"account": "一般会計（架空）", "kan": "2", "kou": "1", "moku": "1",
                      "business": "○○事業（架空）", "budget_dept": "○○課"}
    staff = [
        make_staff("S001", "架空 太郎", "○○課○○係", "一般の職員", "sample001",
                   title="主事", expense=dict(sample_expense), is_sample=True),
        make_staff("S002", "架空 花子", "○○課○○係", "一般の職員", "sample002",
                   title="主事", expense=dict(sample_expense), is_sample=True),
        make_staff("K001", "架空 課長", "○○課○○係", "幹部職員", "samplek01",
                   title="課長", expense=dict(sample_expense), is_sample=True),
        make_staff("P001", "架空 給与", "△△課給与係", "給与担当", "samplep01",
                   title="主事", is_sample=True),
    ]
    return {
        "staff": staff,
        "records": [],
        "history": [],
        "settings": {
            "weekly_frame_minutes": {"value": 2325, "source": "本人の提示（2026-12-12）。条例・規則での確認は未了", "effective": None},
            "overtime_cap_minutes": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "alert_warning_minutes": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "deadline_days": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "week_start_weekday": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "rounding_rule": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "break_rule": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
            "fiscal_start_month": {"value": None, "source": "南陽市の条例・規則とマニュアル（未受領）", "effective": None},
        },
        "seq": 0,
    }


def load():
    if os.path.exists(DATA_PATH):
        with open(DATA_PATH, encoding="utf-8") as f:
            data = json.load(f)
        for s in data.get("staff", []):
            s.setdefault("must_change_password", False)
            if "is_sample" not in s:
                s["is_sample"] = (s.get("id") in ("S001", "S002", "K001", "P001")
                                  and str(s.get("name", "")).startswith("架空"))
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


def work_segments(rec):
    """勤務の時間を、深夜（22時〜翌5時）と通常、休憩を除いて分ける。

    戻り値は [(開始分, 終了分, 深夜かどうか)] の一覧。時刻が無ければ空。
    """
    iv = effective_interval(rec)
    if not iv:
        return []
    start, end = iv
    points = {start, end}
    for boundary in (NIGHT_START, 24 * 60, NIGHT_END, 5 * 60, 24 * 60 + NIGHT_START):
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
        night = clock >= NIGHT_START or clock < 5 * 60
        segments.append((a, b, night))
    return segments


def base_category(day_type, night):
    if day_type == "勤務日":
        return "B" if night else "A"
    return "D" if night else "C"  # 週休日・休日


def over_category(base):
    """累計60時間を超えた分の区分（60時間超用様式）。"""
    return {"A": "B_125", "C": "B_135", "B": "E_150", "D": "E_160"}[base]


def classify_record(rec, cumulative_before=0):
    """1件の時間を割増区分へ分ける。累計は休日勤務を含めない（帳票の留意事項）。

    cumulative_before は、その月のこの記録より前の累計（分）。
    戻り値: 区分ごとの分、合計、累計に入る分、この記録の後の累計。
    """
    day_type = rec.get("day_type") or ("週休日" if rec.get("holiday_work") else "勤務日")
    counted = day_type != "休日"
    categories = {}
    segments = work_segments(rec)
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
    for a, b, night in segments:
        length = b - a
        total += length
        base = base_category(day_type, night)
        if not counted:
            categories[base] = categories.get(base, 0) + length
            continue
        # 累計60時間の境目で分ける
        room = max(0, SIXTY_HOUR_MINUTES - cumulative)
        under = min(length, room)
        over = length - under
        if under:
            categories[base] = categories.get(base, 0) + under
        if over:
            oc = over_category(base)
            categories[oc] = categories.get(oc, 0) + over
        cumulative += length
    return {"categories": categories, "total_minutes": total,
            "counted_minutes": total if counted else 0,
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

    週の起算日が未確定なら計算しない（空の辞書）。
    振替分（振替・代休の指定がある時間外）は除く（帳票の欄の注記）。
    週の勤務合計が枠を超えた分を、時間外の記録へ時刻の順に割り当てる。
    """
    settings = data["settings"]
    week_start = settings["week_start_weekday"]["value"]
    if week_start is None:
        return {}
    frame = settings["weekly_frame_minutes"]["value"]
    recs = [r for r in active_records(data, staff_id)
            if r["kind"] in ("勤務日", "時間外")]
    recs.sort(key=lambda r: (r["date"], effective_interval(r)[0]
                             if effective_interval(r) else 0, r["id"]))
    result = {}
    weeks = {}
    for r in recs:
        d = date.fromisoformat(r["date"])
        period = week_period(d, week_start)
        weeks.setdefault(period[0].isoformat(), []).append(r)
    for week_recs in weeks.values():
        running = 0
        for r in week_recs:
            minutes = record_minutes(r)
            if r["kind"] == "時間外" and r.get("sub_date"):
                continue  # 振替分を除く
            if r["kind"] == "時間外":
                excess = max(0, running + minutes - frame)
                excess = min(excess, minutes)
                if excess:
                    result[r["id"]] = excess
            running += minutes
    return result


def can_view_staff(data, viewer, staff_id):
    target = next((s for s in data["staff"] if s["id"] == staff_id), None)
    if target is None:
        return None
    if viewer["id"] == staff_id or viewer["role"] == "給与担当":
        return target
    if viewer["role"] == "幹部職員" and target["dept"] == viewer["dept"]:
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
    weekly = weekly_excess_by_record(data, staff_id)
    week_known = data["settings"]["week_start_weekday"]["value"] is not None
    # 累計の母集団は承認済みの記録に統一する（給与CSVと同じ計算。指摘6）。
    # 承認前の行は、承認済み累計を起点に区分を仮に示し、累計は進めない。
    cumulative = 0
    rows, totals = [], {}
    totals_approved, totals_pending = {}, {}
    for r in rows_recs:
        cls = classify_record(r, cumulative)
        if r["status"] == "承認済み":
            cumulative = cls["cumulative_after"]
        for k, v in cls["categories"].items():
            totals[k] = totals.get(k, 0) + v
            bucket = totals_approved if r["status"] == "承認済み" else totals_pending
            bucket[k] = bucket.get(k, 0) + v
        row = public_record(data, r, today_jst())
        row.update({"day_type": cls["day_type"], "categories": cls["categories"],
                    "total_minutes": cls["total_minutes"],
                    "cumulative_minutes": cumulative,
                    "cumulative_basis": "承認済みの記録だけの累計（休日勤務を含めない。週休日は含める）",
                    "weekly_excess_minutes": weekly.get(r["id"], 0) if week_known else None,
                    "weekday": "月火水木金土日"[date.fromisoformat(r["date"]).weekday()]})
        rows.append(row)
    return {
        "staff": public_staff(target), "month": month, "rows": rows,
        "totals": totals, "totals_approved": totals_approved,
        "totals_pending": totals_pending,
        "cumulative_minutes": cumulative,
        "weekly_excess_total": (sum(r["weekly_excess_minutes"] or 0 for r in rows)
                                if week_known else None),
        "form": "60時間超用" if cumulative > SIXTY_HOUR_MINUTES else "60時間以下用",
        "near_sixty": cumulative > SIXTY_HOUR_MINUTES - 5 * 60,
        "category_labels": CATEGORY_LABELS, "category_rates": CATEGORY_RATES,
        "ledger_source": LEDGER_SOURCE,
    }


def leave_book(data, viewer, staff_id, month):
    """振替等命令確認簿の行と、未消化分の繰り越しを作る。"""
    target = can_view_staff(data, viewer, staff_id)
    if target is None:
        return None
    recs = [r for r in data["records"]
            if r["staff_id"] == staff_id and r["kind"] == "振替・代休"
            and r["status"] != "取り消し" and can_view(data, viewer, r)]
    recs.sort(key=lambda r: (r["date"], r["id"]))
    month_start = month + "-01"
    carryover = sum(r["minutes"] - r.get("taken_minutes", 0)
                    for r in recs if r["date"] < month_start)
    work_cum = taken_cum = 0
    rows = []
    for r in recs:
        work_cum += r["minutes"]
        taken_cum += r.get("taken_minutes", 0)
        if not r["date"].startswith(month):
            continue
        row = public_record(data, r, today_jst())
        row.update({"work_cumulative": work_cum, "taken_cumulative": taken_cum,
                    "balance_minutes": r["minutes"] - r.get("taken_minutes", 0)})
        rows.append(row)
    month_end = (date.fromisoformat(month_start) + timedelta(days=32)).replace(day=1) \
        - timedelta(days=1)
    return {"staff": public_staff(target), "month": month, "rows": rows,
            "carryover_minutes": carryover,
            # 未消化分は対象月の終わり時点。後の月の記録を混ぜない
            "undigested_minutes": sum(r["minutes"] - r.get("taken_minutes", 0)
                                      for r in recs
                                      if r["date"] <= month_end.isoformat()),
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
    if viewer["role"] == "幹部職員":
        # 自分の課・係の部下だけ。異動前の過去の記録は見られない
        return (owner["dept"] == viewer["dept"]
                and rec["date"] >= dept_since(owner))
    return False


def can_edit(data, viewer, rec):
    if rec["status"] == "取り消し" or not can_view(data, viewer, rec):
        return False
    if viewer["id"] == rec["staff_id"]:
        return rec["status"] == "入力済み"  # 承認後は本人は直せない
    return viewer["role"] in ("幹部職員", "給与担当")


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


def public_record(data, rec, today):
    r = dict(rec)
    r.setdefault("stamps", {})
    names = {s["id"]: s["name"] for s in data["staff"]}
    r["stamps"] = {stage: {**stamp, "by_name": names.get(stamp.get("by"), stamp.get("by", ""))}
                   for stage, stamp in r["stamps"].items()}
    r["approved_by_name"] = names.get(rec.get("approved_by"), rec.get("approved_by") or "")
    r["stamp_progress"] = stamp_progress(rec)
    if r["kind"] in ("時間外", "勤務日"):
        cls = classify_record(r, 0)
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

    if viewer["role"] == "一般の職員":
        targets = [viewer]
    elif viewer["role"] == "幹部職員":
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
            return sum(classify_record(r, 0)["counted_minutes"] for r in recs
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
    if viewer["role"] == "幹部職員":
        total_pending = sum(p["pending_count"] for p in people
                            if p["staff"]["id"] != viewer["id"])
        if total_pending:
            band.insert(0, f"承認待ちの記録が{total_pending}件あります")
    if viewer["role"] == "一般の職員":
        mine = people[0] if people else {}
        if mine.get("returned_count"):
            band.insert(0, f"差し戻された記録が{mine['returned_count']}件あります。"
                           "一覧で理由を確かめて直してください")
        elif mine.get("pending_count"):
            band.insert(0, f"あなたの記録{mine['pending_count']}件が幹部職員の承認待ちです")
    undecided = [k for k, v in settings.items() if v["value"] is None]
    return {"today": today.isoformat(), "people": people, "band": band,
            "undecided_settings": undecided,
            "settings": settings}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=BASE, **kwargs)

    def log_message(self, fmt, *args):
        pass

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
        if parsed.path == "/api/sample-note":
            with LOCK:
                data = load()
                show = any(s.get("is_sample") and s.get("active")
                           for s in data["staff"])
                return self.send_json({"ok": True, "show_sample_note": show})
        if parsed.path == "/api/me":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です。職員IDと合言葉を入力してください", 401)
                if v.get("must_change_password"):
                    return self.send_json({"ok": True, "me": public_staff(v),
                                           "summary": None})
                return self.send_json({"ok": True, "me": public_staff(v),
                                       "summary": summary(data, v, today_jst())})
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
                        cls = classify_record(r, cumulative)
                        r["categories"] = cls["categories"]
                        r["total_minutes"] = cls["total_minutes"]
                        if r["status"] == "承認済み":
                            cumulative = cls["cumulative_after"]
                names = {s["id"]: s["name"] for s in data["staff"]}
                for r in recs:
                    r["staff_name"] = names.get(r["staff_id"], r["staff_id"])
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
                elif v["role"] == "幹部職員":
                    staff = [s for s in data["staff"] if s["dept"] == v["dept"]]
                else:
                    staff = [v]
                return self.send_json({"ok": True, "staff": [public_staff(s) for s in staff]})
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
                w.writerow(["職員ID", "名前", "職", "所属", "会計", "款", "項", "目",
                            "事業", "予算所属", "日付", "種類", "区分（勤務日/週休日/休日）",
                            "時間（分）", "A125%（分）", "B150%（分）", "C135%（分）",
                            "D160%（分）", "B60時間超通常（分）", "E60時間超深夜（分）",
                            "時刻なし（分）", "週38時間45分超0.25対象（分）",
                            "従事事務の内容", "承認者"])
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
                                r.get("reason", ""), staff_by_id.get(r.get("approved_by"), {}).get("name", r.get("approved_by", ""))])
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
            if parsed.path == "/api/login":
                s = next((x for x in data["staff"]
                          if x["id"] == body.get("id") and x["active"]), None)
                if not s or not check_password(s, str(body.get("password", ""))):
                    return self.error("職員IDか合言葉が違います。入力を確かめて、もう一度試してください", 401)
                token = secrets.token_hex(24)
                SESSIONS[token] = (s["id"], (now_jst() + timedelta(hours=12))
                                   .isoformat(timespec="seconds"))
                payload = json.dumps({"ok": True, "me": public_staff(s)},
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
                "/api/records/update": self.update_record,
                "/api/records/cancel": self.cancel_record,
                "/api/records/approve": self.approve_record,
                "/api/records/return": self.return_record,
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
        for key, label in (("planned_date", "取得の予定日"), ("sub_date", "振替・代休の指定日")):
            if body.get(key):
                try:
                    date.fromisoformat(str(body[key]))
                except ValueError:
                    return None, f"{label}が正しくありません。年-月-日で入力してください"
        if body.get("sub_date") and not body.get("sub_start"):
            return None, "振替・代休の指定日を入力したら、指定の開始と終了も入力してください"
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
            "status": "入力済み", "approved_by": None, "approved_at": None,
            "csv_exported": False,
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
        add_history(data, v["id"], rec["id"],
                    f"{rec['kind']}の記録を入力しました（{rec['date']}、{fmt_minutes(rec['minutes'])}）")
        save(data)
        return self.send_json({"ok": True, "record": public_record(data, rec, today_jst())})

    def find_record(self, data, body):
        return next((r for r in data["records"] if r["id"] == body.get("id")), None)

    def update_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if not can_edit(data, v, rec):
            if v["id"] == rec["staff_id"] and rec["status"] == "承認済み":
                return self.error("承認後は本人は直せません。幹部職員に差し戻しを頼んでください", 403)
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
        rec["minutes"] = record_minutes(rec)
        rec["break_minutes"] = break_total_minutes(rec)
        rec["reason"] = str(body.get("reason", rec.get("reason", "")))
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
        add_history(data, v["id"], rec["id"],
                    f"記録を直しました（{before} → {rec['date']}、{fmt_minutes(rec['minutes'])}）")
        save(data)
        return self.send_json({"ok": True, "record": public_record(data, rec, today_jst())})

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

    def approve_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["role"] != "幹部職員" or v["id"] == rec["staff_id"]:
            return self.error("承認は、自分の課・係の部下の記録について幹部職員が行います", 403)
        if rec["status"] != "入力済み":
            return self.error(f"この記録は「{rec['status']}」のため承認できません", 400)
        rec["status"] = "承認済み"
        rec.pop("returned_at", None); rec.pop("return_reason", None)
        rec["approved_by"] = v["id"]
        rec["approved_at"] = now_jst().isoformat(timespec="seconds")
        stamps = rec.setdefault("stamps", {})
        stamps["確認"] = {"by": v["id"], "at": rec["approved_at"]}
        stage = {"課長": "主務課長", "課長補佐": "課長補佐", "係長": "係長"}.get(v.get("title"))
        if stage:
            stamps[stage] = {"by": v["id"], "at": rec["approved_at"]}
        add_history(data, v["id"], rec["id"], "記録を承認しました")
        save(data)
        return self.send_json({"ok": True})

    def return_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["role"] != "幹部職員" or v["id"] == rec["staff_id"]:
            return self.error("差し戻しは、自分の課・係の部下の記録について幹部職員が行います", 403)
        if rec["status"] != "承認済み":
            return self.error(f"この記録は「{rec['status']}」のため差し戻せません", 400)
        if not str(body.get("reason", "")).strip():
            return self.error("差し戻しの理由を入力してください")
        exported = rec.get("csv_exported")
        rec["status"] = "入力済み"
        rec["returned_at"] = now_jst().isoformat(timespec="seconds")
        rec["return_reason"] = str(body["reason"])
        rec["approved_by"] = None; rec["approved_at"] = None
        rec.setdefault("stamps", {}).pop("確認", None)
        rec["stamps"].pop("審査", None)
        note = "（給与CSVに出力済みの記録です。給与担当へ連絡してください）" if exported else ""
        add_history(data, v["id"], rec["id"],
                    f"承認を取り消して差し戻しました。理由: {body['reason']}{note}")
        save(data)
        return self.send_json({"ok": True, "csv_exported": bool(exported),
                               "message": ("給与CSVに出力済みの記録を差し戻しました。"
                                           "給与担当へ連絡してください" if exported else "差し戻しました")})

    def stamp_record(self, data, v, body):
        """決裁欄・確認欄へ印を付ける。権限は広げない（設計メモ参照）。"""
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        stage = body.get("stage")
        if stage not in STAMP_STAGES:
            return self.error("印を付ける欄を選んでください")
        mine = v["id"] == rec["staff_id"]
        title_stage = {"課長": "主務課長", "課長補佐": "課長補佐", "係長": "係長"}
        if stage in ("起票", "従事者確認", "振替確認（本人）"):
            if not mine:
                return self.error(f"「{stage}」は本人が行います", 403)
        elif stage in ("係長", "課長補佐", "主務課長"):
            if mine:
                return self.error("自分の記録の決裁はできません", 403)
            if v["role"] != "幹部職員" or title_stage.get(v.get("title")) != stage:
                return self.error(f"「{stage}」の決裁は、その職の幹部職員が行います"
                                  "（職が登録されていない場合は給与担当へ相談してください）", 403)
        elif stage == "確認":
            return self.approve_record(data, v, body)
        elif stage == "審査":
            if mine:
                return self.error("自分の記録の審査はできません", 403)
            if v["role"] != "給与担当":
                return self.error("「審査」は給与担当が行います", 403)
            if rec["status"] != "承認済み":
                return self.error("審査は、幹部職員の承認の後に行います", 400)
        elif stage == "未消化分振替確認":
            if not (mine or v["role"] == "幹部職員"):
                return self.error("未消化分の振替確認は、本人か幹部職員が行います", 403)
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
            if row.get("立場") not in ROLES:
                failed.append(f"{i}行目: 立場は「一般の職員／幹部職員／給与担当」のどれかです")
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
                sid, row["名前"].strip(), row["所属"].strip(), row["立場"],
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

    def validate_settings(self, proposed):
        """設定の値の形を確かめる。数値の範囲外や出典なしを止める。"""
        ranges = {"weekly_frame_minutes": (1, 7 * 24 * 60),
                  "overtime_cap_minutes": (0, 31 * 24 * 60),
                  "alert_warning_minutes": (0, 31 * 24 * 60),
                  "deadline_days": (0, 3660),
                  "week_start_weekday": (0, 6),
                  "fiscal_start_month": (1, 12)}
        for key, item in (proposed or {}).items():
            if key not in ranges and key not in ("rounding_rule", "break_rule"):
                return f"知らない設定です: {key}"
            value = item.get("value")
            if value is not None:
                if key in ranges:
                    if not isinstance(value, int) or isinstance(value, bool):
                        return f"「{key}」の値は整数で入力してください"
                    lo, hi = ranges[key]
                    if not lo <= value <= hi:
                        return f"「{key}」の値が範囲（{lo}〜{hi}）の外です。入力を確かめてください"
                elif not isinstance(value, str) or not value.strip():
                    return f"「{key}」の値は文字で入力してください"
                if not str(item.get("source", "")).strip():
                    return "値を入れる設定には、根拠の出典も入力してください"
            if item.get("effective"):
                try:
                    date.fromisoformat(str(item["effective"]))
                except ValueError:
                    return "適用日が正しくありません。年-月-日で入力してください"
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
        err = self.validate_settings(proposed)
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
        return self.send_json({"ok": True, "changed_keys": changed_keys,
                               "deadline_affected": deadline_affected,
                               "active_records": active})

    def change_settings(self, data, v, body):
        if v["role"] != "給与担当":
            return self.error("設定の変更は給与担当だけが行えます", 403)
        err = self.validate_settings(body.get("settings") or {})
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
