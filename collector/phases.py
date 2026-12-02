"""4 pha dòng tiền trong một đợt tăng (BTC → ETH → altcoin lớn/vừa → meme), đo bằng giá 30 ngày.

Dữ liệu: data/btc_daily.csv và giá đóng cửa ngày của 39 altcoin (data/compass_cache.json, OKX, từ 2020).
Mỗi pha "bật" khi nhóm đó tăng mạnh VÀ thắng BTC rõ (riêng pha 1: BTC tăng mạnh và dẫn trước altcoin).
Ngưỡng chọn để bắt đúng các đợt đã biết 2020–2025, không tối ưu theo lợi nhuận. Lưu data/phases.json.
"""
from __future__ import annotations

import csv
import json
import os
import statistics as stx
from datetime import datetime, timezone

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT = os.path.join(DATA, "phases.json")
DAY = 86400
BIG = ["XRP", "BNB", "SOL", "ADA", "LINK", "AVAX", "TRX", "DOT", "LTC", "BCH", "XLM", "UNI", "AAVE", "NEAR", "ATOM", "FIL", "ALGO",
       "HBAR", "ETC", "ICP", "CRV", "STX", "IMX", "LDO", "OP", "ARB", "APT", "SUI", "INJ", "TIA", "SEI", "ENA", "ONDO", "POL", "WLD"]
MEME = ["DOGE", "SHIB", "PEPE"]
PH = [
    {"k": 1, "name": "BTC tăng trước", "need": "BTC tăng từ 15% trong 30 ngày và tăng hơn altcoin"},
    {"k": 2, "name": "ETH chạy theo", "need": "ETH tăng từ 15% trong 30 ngày và hơn BTC từ 15 điểm %"},
    {"k": 3, "name": "Altcoin lớn và vừa", "need": "35 altcoin lớn/vừa (trung vị) tăng từ 15% và hơn BTC từ 10 điểm %"},
    {"k": 4, "name": "Meme coin bùng nổ", "need": "DOGE, SHIB, PEPE (trung vị) tăng từ 40% và hơn BTC từ 30 điểm %"},
    {"k": 5, "name": "Bloodbath", "need": "BTC thấp hơn đỉnh 90 ngày từ 20% và altcoin (trung vị 39 đồng) giảm từ 20% trong 30 ngày"},
]


def _ch(s: dict, d: int, n: int):
    a, b = s.get(d - n * DAY), s.get(d)
    return (b / a - 1) * 100 if a and b else None


def _med(xs):
    xs = [x for x in xs if x is not None]
    return stx.median(xs) if xs else None


def flags(b, e, g, m) -> list:
    return [b is not None and g is not None and b >= 15 and g - b <= 0,
            e is not None and b is not None and e >= 15 and e - b >= 15,
            g is not None and b is not None and g >= 15 and g - b >= 10,
            m is not None and b is not None and m >= 40 and m - b >= 30]


def run() -> dict:
    B = {}
    with open(os.path.join(DATA, "btc_daily.csv"), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            B[int(r["day_utc"])] = float(r["close"])
    A = {a: {int(k): v for k, v in s.items()} for a, s in (json.load(open(os.path.join(DATA, "compass_cache.json"), encoding="utf-8")).get("alts") or {}).items()}
    if "ETH" not in A:
        return {"error": "thiếu giá altcoin"}
    days = sorted(d for d in A["ETH"] if d in B)
    rows = []
    for d in days:
        b = _ch(B, d, 30)
        if b is None:
            continue
        e = _ch(A["ETH"], d, 30)
        g = _med([_ch(A[a], d, 30) for a in BIG if a in A])
        m = _med([_ch(A[a], d, 30) for a in MEME if a in A])
        hi90 = max(v for t, v in ((d - k * DAY, B.get(d - k * DAY)) for k in range(91)) if v)
        dd90 = (B[d] / hi90 - 1) * 100
        aa = _med([_ch(A[a], d, 30) for a in A])
        rows.append((d, b, e, g, m, flags(b, e, g, m) + [aa is not None and dd90 <= -20 and aa <= -20], dd90, aa))
    if not rows:
        return {"error": "chưa đủ dữ liệu"}
    d, b, e, g, m, fl, dd90, aa = rows[-1]
    ymd = lambda t: datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d")
    out_ph = []
    for i, p in enumerate(PH):
        on_days = [r[0] for r in rows if r[5][i]]
        ev, last = [], -1e18
        for t in on_days:
            if t - last > 45 * DAY:
                ev.append(t)
            last = t
        since = None
        if fl[i]:
            j = len(rows) - 1
            while j > 0 and rows[j - 1][5][i]:
                j -= 1
            since = ymd(rows[j][0])
        val = [(b, None), (e, b), (g, b), (m, b), (dd90, None)][i]
        out_ph.append({**p, "on": fl[i], "since": since, "last_on": ymd(on_days[-1]) if on_days else None,
                       "v": round(val[0], 1) if val[0] is not None else None,
                       "rel": round(val[0] - val[1], 1) if val[0] is not None and val[1] is not None else (round(b - g, 1) if i == 0 and g is not None else round(aa, 1) if i == 4 and aa is not None else None),
                       "n_ev": len(ev), "ev": [ymd(t) for t in ev], "days_on": len(on_days)})
    # dải lịch sử: mỗi 3 ngày một điểm (gọn cho trang); pha tính là bật nếu bật bất kỳ ngày nào trong 3 ngày đó
    hist = {"t": [], "px": [], "on": []}
    for j in range(0, len(rows), 3):
        grp = rows[j:j + 3]
        hist["t"].append(ymd(grp[0][0]))
        hist["px"].append(round(B[grp[0][0]]))
        hist["on"].append("".join("1" if any(r[5][i] for r in grp) else "0" for i in range(5)))
    # Meme bùng nổ khi BTC còn gần đỉnh 1 năm (cách dưới 20%) = giai đoạn cuối của đợt tăng.
    # Kiểm lại 2020–2026: 6/6 lần như vậy, BTC lập đỉnh trong 12–149 ngày sau rồi giảm 19–48% từ đỉnh đó.
    hi = max(v for t, v in B.items() if d - 365 * DAY <= t <= d)
    off = (B[d] / hi - 1) * 100
    out_ph[3]["late"] = bool(fl[3] and off >= -20)
    # các lần pha 4 bật khi BTC gần đỉnh 1 năm: đỉnh sau bao lâu, rồi giảm bao nhiêu từ đỉnh (trong 180 ngày)
    late = []
    for e in out_ph[3]["ev"]:
        t = int(datetime.strptime(e, "%Y-%m-%d").replace(tzinfo=timezone.utc).timestamp())
        if t not in B:
            continue
        h1 = max(v for tt, v in B.items() if t - 365 * DAY <= tt <= t)
        if B[t] / h1 - 1 < -0.20:
            continue
        fut = [(k, B[t + k * DAY]) for k in range(0, 181) if t + k * DAY in B]
        if len(fut) < 170:
            late.append({"d": e, "open": True})
            continue
        kp, pk = max(fut, key=lambda x: x[1])
        low = min(v for k, v in fut if k >= kp)
        late.append({"d": e, "peak_days": kp, "drop": round((low / pk - 1) * 100)})
    out_ph[3]["late_ev"] = late
    res = {"asof": ymd(d), "btc30": round(b, 1), "btc_off_hi": round(off, 1), "phases": out_ph, "hist": hist, "since": ymd(rows[0][0]),
           "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, separators=(",", ":"))
    return {"asof": res["asof"], "on": [p["k"] for p in out_ph if p["on"]],
            "late": out_ph[3]["late"], "btc_off_hi": res["btc_off_hi"],
            "ph": [{k: p[k] for k in ("k", "name", "on", "since", "v", "rel", "last_on")} for p in out_ph]}


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False)[:800])
