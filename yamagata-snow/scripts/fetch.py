"""気象庁CSVを取得して data/data.json を作る。失敗した対象は前回の値を残す。"""
import csv, io, json, re, sys, unicodedata, urllib.request, zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASE = "https://www.data.jma.go.jp/stats/data/mdrr/snc_rct/alltable/"
# 観測所の位置。公式仕様が保証されないJSONのため、採否は要判断(README)
POS = "https://www.jma.go.jp/bosai/amedas/const/amedastable.json"
JST = timezone(timedelta(hours=9))
HOURS = (3, 6, 12, 24, 48, 72)

def norm(s): return unicodedata.normalize("NFKC", s).replace(" ", "")

def parse(raw):
    rows = list(csv.reader(io.StringIO(raw.decode("cp932"))))
    head = [norm(h) for h in rows[0]]
    return [dict(zip(head, r)) for r in rows[1:] if r]

def col(row, name):
    key = norm(name)
    if key not in row:
        raise ValueError(f"項目名が想定と違います: {name}")
    return row[key]

def value(row, name, quality):
    v, q = col(row, name).strip(), col(row, quality).strip()
    if q == "0": return {"v": None, "s": "観測なし"}
    if q in ("5", "8") and v: return {"v": int(v), "s": "正常"}
    return {"v": None, "s": "欠測"}

def when(row, kind):
    y, m, d, h, mi = (int(col(row, f"{kind}({u})")) for u in "年月日時分")
    return (datetime(y, m, d, tzinfo=JST) + timedelta(hours=h, minutes=mi)).isoformat()

def pref(rows): return [r for r in rows if col(r, "都道府県").startswith("山形")]

def depth(raw):
    return {col(r, "観測所番号"): {"name": col(r, "地点").split("(")[0].split("（")[0],
            "at": when(r, "現在時刻"),
            "depth": value(r, "現在の積雪の深さ(cm)", "現在の積雪の深さの品質情報")}
            for r in pref(parse(raw))}

def snowfall(raw):
    return {col(r, "観測所番号"): {"at": when(r, "現在時刻"),
            **{f"h{h}": value(r, f"{h}時間降雪量 現在値(cm)", f"{h}時間降雪量 現在値の品質情報") for h in HOURS}}
            for r in pref(parse(raw))}

def cumulative(raw):
    return {col(r, "観測所番号"): {
            "date": f"{int(col(r,'観測時刻(年)')):04d}-{int(col(r,'観測時刻(月)')):02d}-{int(col(r,'観測時刻(日)')):02d}",
            "since": f"{col(r,'起算年')}-{col(r,'起算月')}-{col(r,'起算日')}",
            "total": value(r, "累積降雪量(cm)", "累積降雪量の品質情報")}
            for r in pref(parse(raw))}

FORECAST_PDF = "https://www.data.jma.go.jp/yoho/data/jishin/snow_jpdd_latest.pdf"
FORECAST_POINTS = ("山形", "米沢", "酒田", "新庄")

def pdf_text(raw):
    """気象庁の降雪量予想PDFから文字を取り出す（標準ライブラリのみ）。"""
    cmap = {}
    streams = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", raw, re.S):
        try: streams.append(zlib.decompress(m.group(1)))
        except Exception: pass
    for d in streams:
        if b"beginbfchar" in d:
            for a, u in re.findall(rb"<([0-9a-fA-F]{4})>\s*<([0-9a-fA-F]{4})>", d):
                cmap[int(a, 16)] = chr(int(u, 16))
        if b"beginbfrange" in d:
            seg = d.split(b"beginbfrange", 1)[1].split(b"endbfrange", 1)[0]
            for a, z, u in re.findall(rb"<([0-9a-fA-F]{4})>\s*<([0-9a-fA-F]{4})>\s*<([0-9a-fA-F]{4})>", seg):
                for i, code in enumerate(range(int(a, 16), int(z, 16) + 1)):
                    cmap[code] = chr(int(u, 16) + i)
    out = []
    for d in streams:
        if b"TJ" not in d: continue
        for hexs in re.findall(rb"\[<([0-9a-fA-F]+)>\]\s*TJ", d):
            text = "".join(cmap.get(int(hexs[i:i+4], 16), "") for i in range(0, len(hexs), 4))
            if text: out.append(text)
    return "\n".join(out)

def forecast(raw):
    text = unicodedata.normalize("NFKC", pdf_text(raw))
    m = re.search(r"令和(\d+)年(\d+)月(\d+)日(\d+)時", text)
    if not m: raise ValueError("予報の発表時刻が読めません")
    year, month, day, hour = 2018 + int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    issued = datetime(year, month, day, hour, tzinfo=JST)
    points = {}
    for name in FORECAST_POINTS:
        mm = re.search(name + r"\s*(\d+)-(\d+)", text)
        if not mm: raise ValueError(f"予報の{name}が読めません")
        points[name] = {"min_cm": int(mm.group(1)), "max_cm": int(mm.group(2))}
    return {"issued_at": issued.isoformat(),
            "period_start": issued.isoformat(),
            "period_end": (issued + timedelta(hours=12)).isoformat(),
            "points": points,
            "source": "山形地方気象台「山形県降雪量予想」"}

def get(url):
    with urllib.request.urlopen(url, timeout=30) as res:
        return res.read()

def update(old, fetch=get, now=None):
    now = now or datetime.now(JST)
    data = {**old, "runs": {**old.get("runs", {})}}
    day = lambda n: f"{BASE}smsnd_sm{now - timedelta(days=n):%m%d}.csv"
    def cum():
        # 前日分のファイルは、公開前だと1年前の同じ日付のファイルが残っている。
        # 中身の日付が期待どおりのものだけ使う。
        for n in (1, 2):
            try:
                result = cumulative(fetch(day(n)))
            except OSError:
                continue
            if {v["date"] for v in result.values()} == {f"{now - timedelta(days=n):%Y-%m-%d}"}:
                return result
        raise ValueError("累積降雪量の日付が合いません")
    jobs = {"depth": lambda: depth(fetch(BASE + "snc00_rct.csv")),
            "snowfall": lambda: snowfall(fetch(BASE + "sndall00_rct.csv")),
            "cumulative": cum,
            "forecast": lambda: forecast(fetch(FORECAST_PDF))}
    for key, job in jobs.items():
        last = data["runs"].get(key, {}).get("last_success")
        try:
            result = job()
            if not result: raise ValueError("山形県の行がありません")
            data[key] = result
            data["runs"][key] = {"ok": True, "last_success": now.isoformat()}
        except Exception as e:
            data["runs"][key] = {"ok": False, "last_success": last, "error": str(e)[:200]}
    try:
        cfg = json.loads((ROOT / "config.json").read_text("utf-8"))
        if cfg.get("positions_official"):
            data["positions"] = cfg["positions_official"]
    except Exception:
        pass
    if not data.get("positions"):
        try:
            table = json.loads(fetch(POS))
            data["positions"] = {k: [s["lat"][0] + s["lat"][1] / 60, s["lon"][0] + s["lon"][1] / 60]
                                 for k, s in table.items() if k in data.get("depth", {})}
        except Exception as e:
            print("位置の取得に失敗:", e)
    return data

if __name__ == "__main__":
    path = ROOT / "data/data.json"
    old = json.loads(path.read_text("utf-8")) if path.exists() else {}
    new = update(old)
    path.write_text(json.dumps(new, ensure_ascii=False, indent=1), "utf-8")
    failed = {k: r["error"] for k, r in new["runs"].items() if not r["ok"]}
    if failed:
        sys.exit(f"取得失敗: {failed}")  # Actionsが失敗になり、GitHubから通知される
