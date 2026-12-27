"""作り物のCSVによるテスト(実データではない)。"""
import sys, unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parents[1] / "scripts"))
import fetch

HEAD = ["観測所番号","都道府県","地点","現在時刻(年)","現在時刻(月)","現在時刻(日)","現在時刻(時)","現在時刻(分)","現在の積雪の深さ(cm)","現在の積雪の深さの品質情報"]
def make(*vals, head=HEAD):
    rows = [head] + [[str(i), "山形県", "テスト", "2026","12","27","17","00", v, q] for i,(v,q) in enumerate(vals)]
    return "\r\n".join(",".join(r) for r in rows).encode("cp932")

class T(unittest.TestCase):
    def test_missing_is_never_zero(self):
        d = fetch.depth(make(("0","8"), ("","1"), ("0","4"), ("0","0")))
        self.assertEqual([(x["depth"]["v"], x["depth"]["s"]) for x in d.values()],
                         [(0,"正常"), (None,"欠測"), (None,"欠測"), (None,"観測なし")])
    def test_failure_keeps_previous(self):
        old = {"depth": {"a": 1}, "positions": {"a": [0,0]}, "runs": {"depth": {"ok": True, "last_success": "T"}}}
        new = fetch.update(old, fetch=lambda u: make(("1","8"), head=HEAD[:-1]+["変更"]))
        self.assertEqual(new["depth"], {"a": 1})
        self.assertEqual((new["runs"]["depth"]["ok"], new["runs"]["depth"]["last_success"]), (False, "T"))

if __name__ == "__main__": unittest.main()
