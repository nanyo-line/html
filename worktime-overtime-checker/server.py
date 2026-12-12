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


def make_staff(sid, name, dept, role, password, dept_from="2000-01-01"):
    salt, digest = hash_password(password)
    return {"id": sid, "name": name, "dept": dept, "role": role,
            "active": True, "salt": salt, "password_hash": digest,
            "dept_history": [{"dept": dept, "from": dept_from}]}


def seed():
    """初期データは架空のサンプルだけ。"""
    staff = [
        make_staff("S001", "架空 太郎", "○○課○○係", "一般の職員", "sample001"),
        make_staff("S002", "架空 花子", "○○課○○係", "一般の職員", "sample002"),
        make_staff("K001", "架空 課長", "○○課○○係", "幹部職員", "samplek01"),
        make_staff("P001", "架空 給与", "△△課給与係", "給与担当", "samplep01"),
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
            return json.load(f)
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
    return {k: s[k] for k in ("id", "name", "dept", "role", "active")}


def public_record(data, rec, today):
    r = dict(rec)
    if r["kind"] == "振替・代休":
        r["remaining_minutes"] = r["minutes"] - r.get("taken_minutes", 0)
        r["leave_status"] = leave_status(r, today)
    return r


def summary(data, viewer, today):
    """入口の画面の数字と、判断が要る状態の帯。"""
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

    people, band = [], []
    for s in targets:
        work = active_records(data, s["id"], "勤務日")
        over = active_records(data, s["id"], "時間外")
        leave = [r for r in active_records(data, s["id"], "振替・代休")]
        week_total = sum_minutes(work, period[0], period[1]) if period else None
        month_over = sum_minutes(over, month_start, month_end)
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
        people.append({
            "staff": public_staff(s),
            "week_period": [period[0].isoformat(), period[1].isoformat()] if period else None,
            "week_total_minutes": week_total,
            "week_diff_minutes": (frame - week_total) if week_total is not None else None,
            "month_period": [month_start.isoformat(), month_end.isoformat()],
            "month_overtime_minutes": month_over,
            "overtime_cap_minutes": cap,
            "overtime_remaining_minutes": (cap - month_over) if cap is not None else None,
            "alert_level": level,
            "leave_near_ids": near, "leave_expired_ids": expired,
            "pending_count": len(pending),
        })
        if level in ("警告", "超過", "上限ちょうど"):
            band.append(f"{s['name']}さんの今月の時間外は{fmt_minutes(month_over)}で、状態は「{level}」です")
        if expired:
            band.append(f"{s['name']}さんに期限切れの振替・代休が{len(expired)}件あります")
        if near:
            band.append(f"{s['name']}さんに期限が近い振替・代休が{len(near)}件あります")
    if viewer["role"] == "幹部職員":
        total_pending = sum(p["pending_count"] for p in people
                            if p["staff"]["id"] != viewer["id"])
        if total_pending:
            band.insert(0, f"承認待ちの記録が{total_pending}件あります")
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
                sid = SESSIONS.get(part[len("session="):])
                return next((s for s in data["staff"] if s["id"] == sid and s["active"]), None)
        return None

    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path == "/api/me":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です。職員IDと合言葉を入力してください", 401)
                return self.send_json({"ok": True, "me": public_staff(v),
                                       "summary": summary(data, v, today_jst())})
        if parsed.path == "/api/records":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                q = parse_qs(parsed.query)
                month = (q.get("month") or [""])[0]
                today = today_jst()
                recs = [public_record(data, r, today) for r in data["records"]
                        if can_view(data, v, r)
                        and (not month or r["date"].startswith(month))]
                recs.sort(key=lambda r: (r["date"], r["id"]))
                names = {s["id"]: s["name"] for s in data["staff"]}
                for r in recs:
                    r["staff_name"] = names.get(r["staff_id"], r["staff_id"])
                return self.send_json({"ok": True, "records": recs})
        if parsed.path == "/api/history":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
                visible = {r["id"] for r in data["records"] if can_view(data, v, r)}
                hist = [h for h in data["history"]
                        if h["target_id"] in visible or h["actor_id"] == v["id"]
                        or (h["target_id"] == "設定" and v["role"] == "給与担当")]
                return self.send_json({"ok": True, "history": hist[-100:]})
        if parsed.path == "/api/staff":
            with LOCK:
                data = load(); v = self.viewer(data)
                if not v:
                    return self.error("ログインが必要です", 401)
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
                q = parse_qs(parsed.query)
                month = (q.get("month") or [today_jst().strftime("%Y-%m")])[0]
                rows = [r for r in data["records"]
                        if r["status"] == "承認済み" and r["date"].startswith(month)]
                rows.sort(key=lambda r: (r["staff_id"], r["date"], r["id"]))
                names = {s["id"]: s["name"] for s in data["staff"]}
                out = io.StringIO()
                w = csv.writer(out)
                # 列の形は未受領のため仮の列。実物を受け取ったらここを直す
                w.writerow(["職員ID", "名前", "日付", "種類", "時間（分）", "理由", "承認者"])
                for r in rows:
                    w.writerow([r["staff_id"], names.get(r["staff_id"], ""), r["date"],
                                r["kind"], r["minutes"], r.get("reason", ""),
                                r.get("approved_by", "")])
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
        # data.json は配らない
        if parsed.path in ("/data.json", "/server.py"):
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
                SESSIONS[token] = s["id"]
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
            handler = {
                "/api/records": self.create_record,
                "/api/records/update": self.update_record,
                "/api/records/cancel": self.cancel_record,
                "/api/records/approve": self.approve_record,
                "/api/records/return": self.return_record,
                "/api/staff/import": self.import_staff,
                "/api/staff/dept": self.change_dept,
                "/api/settings": self.change_settings,
            }.get(parsed.path)
            if not handler:
                return self.error("その操作はありません。画面を読み直してください", 404)
            return handler(data, v, body)

    # ---- 記録の操作 ----
    def validate_record(self, data, v, body, existing=None):
        kind = body.get("kind")
        if kind not in KINDS:
            return None, "記録の種類を選んでください（勤務日／時間外／振替・代休）"
        try:
            d = date.fromisoformat(str(body.get("date", "")))
        except ValueError:
            return None, "日付が正しくありません。実在する日付を入力してください"
        minutes = body.get("minutes")
        if not isinstance(minutes, int) or minutes < 0:
            return None, "時間は0以上の分で入力してください"
        if kind == "振替・代休":
            if body.get("leave_kind") not in ("振替", "代休"):
                return None, "振替か代休かを選んでください"
            taken = body.get("taken_minutes", 0)
            if not isinstance(taken, int) or taken < 0 or taken > minutes:
                return None, "取得した時間は、元の休日出勤の時間以下で入力してください"
        if kind == "勤務日":
            dup = [r for r in data["records"]
                   if r["staff_id"] == v["id"] and r["kind"] == "勤務日"
                   and r["date"] == d.isoformat() and r["status"] != "取り消し"
                   and (existing is None or r["id"] != existing["id"])]
            if dup and (existing is None or existing["staff_id"] == v["id"]):
                return None, "同じ日の勤務日の記録が既にあります。その記録を直してください"
        return d, None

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
        if body["kind"] == "勤務日":
            rec.update({"start": body.get("start") or None,
                        "end": body.get("end") or None,
                        "break_minutes": body.get("break_minutes"),
                        "holiday_work": bool(body.get("holiday_work"))})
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
        merged = dict(rec); merged.update(body)
        d, err = self.validate_record(data, v, merged, existing=rec)
        if err:
            return self.error(err)
        before = f"{rec['date']}、{fmt_minutes(rec['minutes'])}"
        rec["date"] = d.isoformat(); rec["minutes"] = body.get("minutes", rec["minutes"])
        rec["reason"] = str(body.get("reason", rec.get("reason", "")))
        if rec["kind"] == "勤務日":
            rec["holiday_work"] = bool(body.get("holiday_work", rec.get("holiday_work")))
            rec["break_minutes"] = body.get("break_minutes", rec.get("break_minutes"))
        if rec["kind"] == "振替・代休":
            rec["taken_minutes"] = body.get("taken_minutes", rec.get("taken_minutes", 0))
            rec["taken_date"] = body.get("taken_date", rec.get("taken_date"))
            rec["planned_date"] = body.get("planned_date", rec.get("planned_date"))
            days = data["settings"]["deadline_days"]
            rec["deadline"] = calc_deadline(rec["date"], days["value"])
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
        rec["approved_by"] = v["id"]
        rec["approved_at"] = now_jst().isoformat(timespec="seconds")
        add_history(data, v["id"], rec["id"], "記録を承認しました")
        save(data)
        return self.send_json({"ok": True})

    def return_record(self, data, v, body):
        rec = self.find_record(data, body)
        if not rec or not can_view(data, v, rec):
            return self.error("その記録は見つかりません。一覧を読み直してください", 404)
        if v["role"] != "幹部職員":
            return self.error("差し戻しは幹部職員が行います", 403)
        if rec["status"] != "承認済み":
            return self.error(f"この記録は「{rec['status']}」のため差し戻せません", 400)
        if not str(body.get("reason", "")).strip():
            return self.error("差し戻しの理由を入力してください")
        exported = rec.get("csv_exported")
        rec["status"] = "入力済み"
        rec["approved_by"] = None; rec["approved_at"] = None
        note = "（給与CSVに出力済みの記録です。給与担当へ連絡してください）" if exported else ""
        add_history(data, v["id"], rec["id"],
                    f"承認を取り消して差し戻しました。理由: {body['reason']}{note}")
        save(data)
        return self.send_json({"ok": True, "csv_exported": bool(exported),
                               "message": ("給与CSVに出力済みの記録を差し戻しました。"
                                           "給与担当へ連絡してください" if exported else "差し戻しました")})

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
            data["staff"].append(make_staff(
                sid, row["名前"].strip(), row["所属"].strip(), row["立場"],
                row["合言葉"].strip(), dept_from=today_jst().isoformat()))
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

    def change_settings(self, data, v, body):
        if v["role"] != "給与担当":
            return self.error("設定の変更は給与担当だけが行えます", 403)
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
