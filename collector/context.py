"""Bối cảnh thị trường: bổ trợ cho phân tích kỹ thuật bằng dữ liệu ngoài biểu đồ giá.

Đọc data/research_features.csv (bảng chỉ số theo ngày, đã dời theo độ trễ công bố, do research.py dựng) và
data/cycles.json (giá đóng cửa ngày), ghi data/context.json cho trang Tổng quan và cho Telegram.

Gồm:
- 3 điểm 0–100 (thứ hạng so với lịch sử): Vĩ mô, Cá mập / tiền lớn, Định giá on-chain.
- Pha tâm lý đám đông theo lý thuyết Dow: Chán nản (vùng gom), Hồi phục, Hưng phấn, Suy yếu, Hoảng loạn.
- 2 kết luận theo tầm nhìn (1–3 tháng, 1–2 năm) và 3 dấu hiệu xu hướng đổi chiều đi lên.
- Bảng kiểm chứng: ở mỗi mức điểm / mỗi pha, giá BTC sau đó đi thế nào (tính lại mỗi lần chạy, toàn bộ lịch sử).

Các ngưỡng là quy tắc cố định, ghi rõ trong mã để ai cũng kiểm tra được. Không dùng đường trung bình giá ngắn hạn.
"""
from __future__ import annotations

import json
import os
import sys
import time
import traceback
from datetime import datetime, timezone

import numpy as np
import pandas as pd

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
CSV = os.path.join(DATA, "research_features.csv")
LOG = os.path.join(DATA, "context_log.csv")     # nhật ký trang đã nói gì mỗi ngày, để sau này đối chiếu với giá thật
OUT = os.path.join(DATA, "context.json")
V = 1

# nhóm -> {chỉ số: chiều (+1: cao là tốt cho BTC / đắt hơn với định giá)}
GROUPS = {
    "macro": {"usd": -1, "real": -1, "path": -1, "netliq": 1, "hy": -1, "vix": -1},
    "whale": {"etf20": 1, "spotnet": 1, "prem": 1, "stable": 1, "exbal": -1, "lth30": 1, "netout": 1},
    "value": {"mvrv": 1, "sthmvrv": 1, "rpl": 1},
}
WIN = {"macro": 365, "whale": 365, "value": 1460}     # cửa sổ xếp hạng (ngày)
NAMES = {"macro": "Vĩ mô", "whale": "Cá mập / tiền lớn", "value": "Định giá on-chain"}
ITEM = {   # tên hiển thị và cách viết giá trị
    "usd": ("Đồng đô la Mỹ, thay đổi 3 tháng", lambda x: f"{x*100:+.1f}%"),
    "real": ("Lợi suất thực 10 năm, thay đổi 3 tháng", lambda x: f"{x:+.2f} điểm %"),
    "path": ("Kỳ vọng lãi Fed (lợi suất 2 năm − lãi Fed)", lambda x: f"{x:+.2f} điểm %"),
    "netliq": ("Thanh khoản ròng của Fed, 13 tuần", lambda x: f"{x*100:+.1f}%"),
    "hy": ("Chênh lệch trái phiếu rủi ro cao", lambda x: f"{x:.2f}%"),
    "vix": ("VIX (sợ hãi chứng khoán Mỹ)", lambda x: f"{x:.1f}"),
    "etf20": ("ETF Bitcoin Mỹ, tổng 20 phiên", lambda x: f"{x/1000:+.2f} tỷ $" if abs(x) >= 1000 else f"{x:+.0f} triệu $"),
    "spotnet": ("Lực mua giao ngay ròng, 30 ngày", lambda x: f"{x*100:+.1f}% khối lượng"),
    "prem": ("Coinbase Premium (người Mỹ), 7 ngày", lambda x: f"{x:+.2f}%"),
    "stable": ("Nguồn stablecoin, 30 ngày", lambda x: f"{(np.exp(x)-1)*100:+.1f}%"),
    "exbal": ("BTC nằm trên sàn, 30 ngày (giảm là tốt)", lambda x: f"{(np.exp(x)-1)*100:+.1f}%"),
    "lth30": ("Tỷ lệ cung của người giữ lâu năm, 30 ngày", lambda x: f"{x:+.2f} điểm %"),
    "netout": ("BTC rút ròng khỏi sàn, trung bình 30 ngày", lambda x: f"{x:+,.0f} BTC/ngày"),
    "mvrv": ("MVRV (giá ÷ giá vốn thực)", lambda x: f"{np.exp(x):.2f} lần"),
    "sthmvrv": ("MVRV của người mới mua (dưới 155 ngày)", lambda x: f"{np.exp(x):.2f} lần"),
    "rpl": ("Lãi ÷ lỗ đã chốt trên chuỗi, 7 ngày", lambda x: f"{np.exp(x):.2f} lần"),
}
TESTED = {"real", "spotnet"}     # qua được kiểm tra walk-forward của research.py
PHASES = {   # khoá -> (tên, mô tả, màu)
    "apa": ("Chán nản", "Giá rẻ, đi ngang, biến động cạn, không ai quan tâm. Theo Dow đây là vùng gom.", "#3fb950"),
    "rec": ("Hồi phục", "Giá rời vùng rẻ, đám đông dần quay lại.", "#58a6ff"),
    "eu": ("Hưng phấn", "Giá đắt, tham lam cực độ.", "#f85149"),
    "wk": ("Suy yếu", "Giá đã giảm hơn 25% từ đỉnh nhưng chưa rẻ.", "#db6d28"),
    "pan": ("Hoảng loạn", "Giá rẻ nhưng còn rơi mạnh, cực sợ, bán tháo.", "#a371f7"),
}
ORDER = ["apa", "rec", "eu", "wk", "pan"]


def phase_next(ph: str, n: dict) -> dict:
    """Pha kế tiếp theo vòng Dow, các điều kiện còn thiếu và mức tiến tới (0–1). Dùng chung cho trang và Telegram."""
    cl = lambda x: max(0.0, min(1.0, x))  # noqa: E731
    w, v, f, dd = n["w"], n["volr"], n["fng"], n["dd"]
    if ph == "pan":
        conds = [("Fear & Greed (TB 7 ngày)", f"{f} (cần từ {FNG_PANIC})", f >= FNG_PANIC, cl(f / FNG_PANIC)),
                 ("Biến động 30 ngày, hạng", f"{v} (cần dưới {VOL_PANIC})", v < VOL_PANIC, cl((100 - v) / (100 - VOL_PANIC)))]
        nxt = "apa"
    elif ph == "apa":
        conds = [("Giá ÷ TB 200 tuần", f"{w:.2f} (cần từ {CHEAP:.2f})".replace(".", ","), w >= CHEAP, cl((w - 0.8) / (CHEAP - 0.8)))]
        nxt = "rec"
    elif ph == "rec":
        conds = [("Giá ÷ TB 200 tuần", f"{w:.2f} (cần từ {EUPH_W:.2f})".replace(".", ","), w >= EUPH_W, cl((w - CHEAP) / (EUPH_W - CHEAP)))]
        nxt = "eu"
    elif ph == "eu":
        conds = [("Cách đỉnh", f"{dd * 100:.0f}% (cần từ {DD_WEAK * 100:.0f}%)", dd <= DD_WEAK, cl(-dd / -DD_WEAK))]
        nxt = "wk"
    else:
        conds = [("Giá ÷ TB 200 tuần", f"{w:.2f} (cần dưới {CHEAP:.2f})".replace(".", ","), w < CHEAP, cl((EUPH_W - w) / (EUPH_W - CHEAP)))]
        nxt = "pan"
    prog = sum(c[3] for c in conds) / len(conds)
    return {"next": nxt, "prog": round(min(0.97, prog), 3), "conds": [{"name": a, "val": b, "ok": c} for a, b, c, _ in conds]}
# Ngưỡng pha (cố định)
CHEAP = 1.15       # giá ÷ trung bình 200 tuần dưới mức này là vùng rẻ
EUPH_W = 2.2       # trên mức này là vùng hưng phấn
VOL_PANIC = 60     # hạng biến động 30 ngày (so với 2 năm) từ mức này trở lên là hoảng loạn
FNG_PANIC = 25     # Fear & Greed dưới mức này là cực sợ
DD_WEAK = -0.25    # cách đỉnh hơn 25% là suy yếu
SIG_MACRO, SIG_WHALE = 40, 60


def vn(t: str) -> str:
    """Viết số kiểu Việt Nam: dấu phẩy thập phân, dấu chấm hàng nghìn."""
    return t.replace(",", "\0").replace(".", ",").replace("\0", ".").replace("-", "−")


def prank(s: pd.Series, w: int) -> pd.Series:
    """Thứ hạng % của giá trị hôm nay so với w ngày trước đó (chỉ dùng quá khứ)."""
    a = s.to_numpy(dtype=float)
    out = np.full(len(a), np.nan)
    mp = min(365, max(180, w // 2))
    for i in range(len(a)):
        if not np.isfinite(a[i]):
            continue
        h = a[max(0, i - w):i]
        h = h[np.isfinite(h)]
        if len(h) >= mp:
            out[i] = (h < a[i]).mean() * 100
    return pd.Series(out, index=s.index)


def load():
    X = pd.read_csv(CSV, parse_dates=["date"]).set_index("date")
    J = json.load(open(os.path.join(DATA, "cycles.json"), encoding="utf-8"))
    px = pd.Series(J["close"], index=pd.date_range(J["start"], periods=len(J["close"]), freq="D"), dtype=float).ffill()
    return X, px


def scores(X: pd.DataFrame):
    S, R = {}, {}
    for g, fs in GROUPS.items():
        cols = []
        for f, sgn in fs.items():
            if f not in X:
                continue
            r = prank(X[f].ffill(limit=10), WIN[g])
            R[f] = r if sgn > 0 else 100 - r
            cols.append(R[f])
        D = pd.concat(cols, axis=1)
        # cần ít nhất nửa số chỉ số có số liệu; định giá trước 2023 chỉ có MVRV (2 chỉ số kia mới có từ cuối 2022)
        need = 1 if g == "value" else max(2, int(np.ceil(D.shape[1] / 2)))
        m = D.mean(axis=1).where(D.notna().sum(axis=1) >= need)
        S[g] = m.rolling(3, min_periods=1).mean().where(m.notna())
    return pd.DataFrame(S), R


def phases(X: pd.DataFrame, px: pd.Series) -> pd.DataFrame:
    D = pd.DataFrame({"w": np.exp(X["w200"]), "dd": X["dd"], "fng": X["fng"].ffill(limit=5)}, index=X.index)
    D["volr"] = prank(X["vol30"], 730)
    D["rgr"] = prank(X["range60"], 730)
    D = D[D.index >= "2018-02-08"].dropna(subset=["w", "fng", "volr"])

    def one(r):
        if r.w >= EUPH_W or (r.fng >= 75 and r.w >= 1.5):
            return "eu"
        if r.w < CHEAP:
            return "pan" if (r.volr >= VOL_PANIC or r.fng < FNG_PANIC) else "apa"
        if r.dd <= DD_WEAK:
            return "wk"
        return "rec"
    raw = [one(r) for r in D.itertuples()]
    out = [raw[0]]
    for i in range(1, len(raw)):                 # đổi pha khi giữ nguyên 5 ngày liền, tránh nhảy qua lại
        w = raw[max(0, i - 4):i + 1]
        out.append(raw[i] if all(x == raw[i] for x in w) else out[-1])
    D["raw"], D["ph"] = raw, out
    D["px"] = px.reindex(D.index)
    return D


def fwd(px: pd.Series, h: int) -> pd.Series:
    return px.shift(-h) / px - 1


def bucket_stats(s: pd.Series, px: pd.Series, hs=(90, 365)) -> list:
    out = []
    F = {h: fwd(px, h).reindex(s.index) for h in hs}
    for lo in range(0, 100, 20):
        m = (s >= lo) & (s < lo + 20 if lo < 80 else s <= 100)
        row = {"lo": lo, "hi": lo + 20, "n": int(m.sum())}
        for h in hs:
            f = F[h][m].dropna()
            row[f"up{h}"] = round(float((f > 0).mean() * 100)) if len(f) >= 30 else None
            row[f"med{h}"] = round(float(f.median() * 100)) if len(f) >= 30 else None
        out.append(row)
    return out


# Dấu hiệu thoát hàng (Dow: cuối pha tăng, đám đông FOMO mua vào, tiền lớn phân phối)
EX_VALUE = 80        # điểm định giá từ mức này
EX_FNG, EX_FUND = 75, 85
EX_WHALE, EX_NEAR = 40, -0.15
EX_MACRO, EX_MDROP = 40, -20
TOPS = ["2021-04-14", "2021-11-10", "2024-03-14", "2025-10-06"]


def exits(S: pd.DataFrame, P: pd.DataFrame, X: pd.DataFrame, px: pd.Series) -> dict:
    D = P[["ph"]].join(S).join(px.rename("px"))
    D["fng"] = X["fng"].ffill(limit=5).reindex(D.index)
    D["fund"] = prank(X["funding"], 365).reindex(D.index) if "funding" in X else np.nan
    D["near"] = D.px / px.rolling(365).max().reindex(D.index) - 1
    D["mac60"] = D.macro - D.macro.shift(60)
    D["E1"] = D.value >= EX_VALUE
    D["E2"] = (D.fng >= EX_FNG) | (D.fund >= EX_FUND)
    D["E3"] = (D.whale <= EX_WHALE) & (D.near > EX_NEAR)
    D["E4"] = (D.macro <= EX_MACRO) | (D.mac60 <= EX_MDROP)
    E = ["E1", "E2", "E3", "E4"]
    D["k"] = D[E].sum(axis=1)
    f90 = fwd(px, 90).reindex(D.index)
    mn = px[::-1].rolling(91, min_periods=1).min()[::-1].reindex(D.index)      # giá thấp nhất trong 90 ngày tới
    D["dd90"] = mn / D.px - 1
    bull = D[D.ph.isin(["rec", "eu"]) & D.whale.notna() & D.value.notna() & D.macro.notna()]
    bull = bull[bull.index <= px.index[-1] - pd.Timedelta(days=90)]

    def st(g):
        f = f90.reindex(g.index).dropna()
        return {"n": int(len(g)), "up90": round(float((f > 0).mean() * 100)) if len(f) > 20 else None,
                "med90": round(float(f.median() * 100)) if len(f) > 20 else None,
                "dd90": round(float(g.dd90.median() * 100)) if len(g) > 20 else None,
                "dd90_p10": round(float(g.dd90.quantile(.1) * 100)) if len(g) > 20 else None}
    lv = {"0": st(bull[bull.k == 0]), "1": st(bull[bull.k == 1]), "2": st(bull[bull.k >= 2])}
    each = {e: st(bull[bull[e]]) for e in E}
    tops = []
    for t in TOPS:
        r = D.loc[pd.Timestamp(t) - pd.Timedelta(days=30):pd.Timestamp(t)]
        if len(r):
            km = int(r.k.max())
            tops.append({"date": t, "px": round(float(px.loc[t])), "k": km, "hit": km >= 2})
    last = D.iloc[-1]
    def fmt(x):
        return "–" if x is None or not np.isfinite(x) else str(int(round(float(x))))
    cond = [
        {"key": "E1", "name": "Định giá cao", "desc": f"điểm định giá từ {EX_VALUE}", "ok": bool(last.E1),
         "now": f"điểm định giá {fmt(last.value)}"},
        {"key": "E2", "name": "Đám đông FOMO", "desc": f"Fear & Greed từ {EX_FNG}, hoặc funding hạng từ {EX_FUND}", "ok": bool(last.E2),
         "now": f"F&G {fmt(last.fng)}" + (f" · funding hạng {fmt(last.fund)}" if np.isfinite(last.fund) else "")},
        {"key": "E3", "name": "Cá mập phân phối", "desc": f"điểm Cá mập ≤ {EX_WHALE} khi giá còn trong {abs(int(EX_NEAR * 100))}% quanh đỉnh 1 năm", "ok": bool(last.E3),
         "now": f"điểm Cá mập {fmt(last.whale)} · giá cách đỉnh 1 năm {fmt(last.near * 100)}%"},
        {"key": "E4", "name": "Vĩ mô quay sang thắt chặt", "desc": f"điểm Vĩ mô ≤ {EX_MACRO}, hoặc giảm ≥ {abs(EX_MDROP)} điểm trong 60 ngày", "ok": bool(last.E4),
         "now": f"điểm Vĩ mô {fmt(last.macro)} · 60 ngày {int(round(last.mac60)):+d} điểm" if np.isfinite(last.mac60) else f"điểm Vĩ mô {fmt(last.macro)}"},
    ]
    for c in cond:
        c["each"] = each[c["key"]]
        c["now"] = c["now"].replace("-", "−")
    k = int(last.k)
    return {"active": last.ph in ("rec", "eu"), "k": k, "level": ["Giữ", "Để ý", "Chốt dần"][min(k, 2)], "cond": cond, "levels": lv,
            "base90": st(bull)["up90"], "since": str(bull.index[0].date()) if len(bull) else None, "n": int(len(bull)), "tops": tops}


def rotation(px: pd.Series) -> dict | None:
    """Dòng tiền giữa BTC và altcoin: lấy từ phần Luân chuyển do compass.py tính mỗi ngày (data/latest.json)."""
    try:
        L = json.load(open(os.path.join(DATA, "latest.json"), encoding="utf-8"))
        C = (L.get("history_test") or {}).get("compass") or {}
        lens = next(x for x in C.get("lenses", []) if x.get("key") == "rot")
    except (OSError, ValueError, StopIteration):
        return None
    ser = [(pd.Timestamp(r[0], unit="ms").normalize(), r[8]) for r in C.get("series", []) if len(r) > 8 and r[8] is not None]
    ser = ser[-365:]
    it = {i["key"]: i for i in lens.get("items", [])}
    return {"score": lens.get("score"), "band": lens.get("band"), "d7": lens.get("d7"), "asof": lens.get("asof"),
            "season": it.get("season", {}).get("raw"), "season_p": it.get("season", {}).get("p"),
            "alt30": it.get("alt30", {}).get("raw"), "alt30_p": it.get("alt30", {}).get("p"),
            "t": [d.strftime("%Y-%m-%d") for d, _ in ser], "v": [v for _, v in ser],
            "px": [round(float(px.get(d))) if d in px.index else None for d, _ in ser]}


# Đô la Mỹ (chỉ số USD rộng của Fed, thay đổi 3 tháng) và BTC 90 ngày sau: kiểm chứng theo 5 nhóm, chia 2 giai đoạn
USD_BINS = [(-99, -3, "dn3", "USD giảm hơn 3%"), (-3, -1, "dn1", "USD giảm 1–3%"), (-1, 1, "flat", "USD đi ngang (±1%)"), (1, 3, "up1", "USD tăng 1–3%"), (3, 99, "up3", "USD tăng hơn 3%")]


def usd_block(X: pd.DataFrame, px: pd.Series) -> dict | None:
    if "usd" not in X:
        return None
    u = (np.exp(X["usd"].dropna()) - 1) * 100
    u = u[u.index >= "2015-01-01"]
    if u.empty:
        return None
    f90 = fwd(px, 90).reindex(u.index)
    cur = float(u.iloc[-1])
    key = next(k for lo, hi, k, _ in USD_BINS if lo <= cur < hi)
    rows = []
    for lo, hi, k, name in USD_BINS:
        m = (u >= lo) & (u < hi)
        r = {"key": k, "name": name, "n": int(m.sum())}
        for tag, sel in (("all", m), ("a", m & (u.index < "2022-01-01")), ("b", m & (u.index >= "2022-01-01"))):
            f = f90[sel].dropna()
            r[f"up_{tag}"] = round(float((f > 0).mean() * 100)) if len(f) >= 30 else None
            if tag == "all":
                r["med"] = round(float(f.median() * 100), 1) if len(f) >= 30 else None
        rows.append(r)
    s90 = u.iloc[-90:]
    return {"asof": str(u.index[-1].date()), "c3m": round(cur, 2), "key": key, "rows": rows,
            "hist": {"t": [d.strftime("%Y-%m-%d") for d in s90.index], "v": [round(float(v), 2) for v in s90]}}


# Thay đổi so với hôm qua / 7 ngày trước: chỉ báo điều gì vừa đổi trạng thái (không lặp lại những gì vẫn như cũ)
ZONE = {"macro": ["thắt rất chặt", "thắt chặt", "trung tính", "nới lỏng", "rất thuận"],
        "whale": ["bán mạnh", "đang bán", "chờ", "đang gom", "gom mạnh"],
        "value": ["rất rẻ", "rẻ", "trung bình", "đắt", "rất đắt"]}


def zone(v: float) -> int:
    return min(4, max(0, int(v // 20)))


def changes(S: pd.DataFrame, R: dict, P: pd.DataFrame, usd: dict | None, cur: dict, X: pd.DataFrame) -> dict:
    out = {}
    try:
        log = pd.read_csv(LOG, dtype=str) if os.path.exists(LOG) else None
    except Exception:  # noqa: BLE001
        log = None
    for key, d in (("d1", 1), ("d7", 7)):
        L = []
        for g in GROUPS:
            s = S[g].dropna()
            if len(s) <= d:
                continue
            a, b = float(s.iloc[-1 - d]), float(s.iloc[-1])
            za, zb = zone(a), zone(b)
            good = (b > a) if g != "value" else (b < a)
            if za != zb:
                L.append({"txt": f"{NAMES[g].split(' /')[0]} chuyển từ “{ZONE[g][za]}” sang “{ZONE[g][zb]}” ({round(a)} → {round(b)})", "tone": "good" if good else "bad"})
            elif abs(b - a) >= (4 if d == 1 else 8):
                L.append({"txt": f"{NAMES[g].split(' /')[0]} {'tăng' if b > a else 'giảm'} {abs(round(b - a))} điểm ({round(a)} → {round(b)})", "tone": "good" if good else "bad"})
        ph = P["ph"].dropna()
        if len(ph) > d and ph.iloc[-1 - d] != ph.iloc[-1]:
            L.append({"txt": f"Pha tâm lý đổi từ {PHASES[ph.iloc[-1 - d]][0]} sang {PHASES[ph.iloc[-1]][0]}", "tone": "neutral"})
        for g, fs in GROUPS.items():
            for f in fs:
                r = R.get(f)
                if r is None:
                    continue
                r = r.dropna()
                if len(r) <= d:
                    continue
                a, b = float(r.iloc[-1 - d]), float(r.iloc[-1])
                full = ITEM[f][0]
                nm = full.split(",")[0].split(" (")[0]
                tf = (full.split(", ")[1] if ", " in full else "").split(" (")[0]
                try:
                    raw = X[f].ffill(limit=10).dropna()
                    vtxt = vn(ITEM[f][1](float(raw.iloc[-1])))
                except Exception:  # noqa: BLE001
                    vtxt = ""
                nm = f"{nm} ({tf + ': ' if tf else ''}{vtxt})" if vtxt else nm
                if g == "value":
                    if a >= 20 > b:
                        L.append({"txt": f"{nm} vào vùng rẻ nhất (hạng {round(b)}/100 trong 4 năm)", "tone": "good"})
                    elif a < 80 <= b:
                        L.append({"txt": f"{nm} vào vùng đắt nhất (hạng {round(b)}/100 trong 4 năm)", "tone": "bad"})
                    continue
                if a >= 20 > b:
                    L.append({"txt": f"{nm} rơi vào vùng bất lợi nhất cho BTC (hạng {round(b)}/100 trong 1 năm)", "tone": "bad"})
                elif a < 80 <= b:
                    L.append({"txt": f"{nm} lên vùng thuận lợi nhất cho BTC (hạng {round(b)}/100 trong 1 năm)", "tone": "good"})
                elif a < 20 <= b:
                    L.append({"txt": f"{nm} thoát vùng bất lợi nhất cho BTC (hạng {round(b)}/100 trong 1 năm)", "tone": "good"})
                elif a >= 80 > b:
                    L.append({"txt": f"{nm} rời vùng thuận lợi nhất cho BTC (hạng {round(b)}/100 trong 1 năm)", "tone": "bad"})
        if usd and usd.get("hist") and len(usd["hist"]["v"]) > d:
            bk = lambda v: next(k for lo, hi, k, _ in USD_BINS if lo <= v < hi)  # noqa: E731
            nm = {k: n for _, _, k, n in USD_BINS}
            a, b = bk(usd["hist"]["v"][-1 - d]), bk(usd["hist"]["v"][-1])
            if a != b:
                L.append({"txt": f"Đô la Mỹ chuyển nhóm: {nm[a]} → {nm[b]}", "tone": "good" if b in ("dn3", "dn1") or (a in ("up3", "up1") and b == "flat") else "bad"})
        if log is not None and len(log):
            prev = log[log["asof"] < cur["asof"]]
            if len(prev) >= d:
                r = prev.iloc[-d]
                if r["short"] != cur["horizons"]["short"]["label"]:
                    L.append({"txt": f"Kết luận 1–3 tháng đổi: {r['short']} → {cur['horizons']['short']['label']}", "tone": "neutral"})
                if r["long"] != cur["horizons"]["long"]["label"]:
                    L.append({"txt": f"Kết luận 1–2 năm đổi: {r['long']} → {cur['horizons']['long']['label']}", "tone": "neutral"})
                if str(r["n_up"]) != str(cur["n_ok"]):
                    L.append({"txt": f"Dấu hiệu đảo chiều đi lên: {r['n_up']}/3 → {cur['n_ok']}/3", "tone": "good" if int(cur["n_ok"]) > int(r["n_up"]) else "bad"})
        out[key] = L
    return out


def bucket(v: float) -> int:
    return min(4, max(0, int(v // 20)))


def run() -> dict:
    t0 = time.time()
    X, px = load()
    S, R = scores(X)
    S = S[S.index >= "2015-01-01"]
    last = S.dropna(how="all").index[-1]
    P = phases(X, px)
    base90 = round(float((fwd(px, 90)[px.index >= "2015-01-01"].dropna() > 0).mean() * 100))

    sc = {}
    for g in GROUPS:
        s = S[g].dropna()
        v = float(s.iloc[-1])
        d7 = float(s.iloc[-1] - s.iloc[-8]) if len(s) > 8 else None
        items = []
        for f, sgn in GROUPS[g].items():
            if f not in X:
                continue
            raw = X[f].ffill(limit=10).dropna()
            if raw.empty:
                continue
            r = R[f].dropna()
            name, fmt = ITEM[f]
            # Bảng chỉ số đã tự lấp vài ngày trống của từng nguồn; còn trống ở ngày cuối nghĩa là nguồn đã ngừng quá lâu
            gap = (X.index[-1] - X[f].dropna().index[-1]).days
            items.append({"key": f, "name": name, "val": vn(fmt(float(raw.iloc[-1]))), "rank": round(float(r.iloc[-1])) if len(r) else None,
                          "asof": str(X[f].dropna().index[-1].date()), "stale": bool(gap >= 1), "tested": f in TESTED})
        mk = {}
        for lab, day in (("top21", "2021-11-10"), ("bot22", "2022-11-21"), ("top25", "2025-10-06")):
            try:
                mk[lab] = round(float(S[g].loc[day]))
            except (KeyError, ValueError, TypeError):
                mk[lab] = None
        sc[g] = {"name": NAMES[g], "score": round(v), "d7": round(d7) if d7 is not None else None, "asof": str(s.index[-1].date()),
                 "items": items, "marks": mk, "verify": bucket_stats(S[g].dropna(), px),
                 "verify23": bucket_stats(S[g].dropna()[S[g].dropna().index >= "2023-01-01"], px, hs=(90,)),
                 "used": sum(1 for i in items if not i["stale"]), "total": len(GROUPS[g]),
                 "stale": [i["name"].split(",")[0] for i in items if i["stale"]] + [ITEM[f][0].split(",")[0] for f in GROUPS[g] if f not in X]}

    # Pha tâm lý
    ph = P["ph"].iloc[-1]
    seg_start = P.index[-1]
    for t in reversed(P.index):
        if P.at[t, "ph"] != ph:
            break
        seg_start = t
    pst = {}
    for k in ORDER:
        g = P[P.ph == k]
        f90, f180 = fwd(px, 90).reindex(g.index).dropna(), fwd(px, 180).reindex(g.index).dropna()
        pst[k] = {"n": int(len(g)), "up90": round(float((f90 > 0).mean() * 100)) if len(f90) > 20 else None,
                  "up180": round(float((f180 > 0).mean() * 100)) if len(f180) > 20 else None,
                  "med180": round(float(f180.median() * 100)) if len(f180) > 20 else None,
                  "worst90": round(float(f90.min() * 100)) if len(f90) > 20 else None}
    eps, cur, st = [], None, None
    for t, p in P.ph.items():
        if p != cur:
            if cur == "apa" and (prev - st).days >= 7:   # noqa: F821
                f = fwd(px, 180).get(st)
                eps.append({"from": str(st.date()), "to": str(prev.date()), "px": round(float(px[st])),   # noqa: F821
                            "f180": None if f is None or not np.isfinite(f) else round(float(f * 100))})
            cur, st = p, t
        prev = t
    if cur == "apa":
        eps.append({"from": str(st.date()), "to": None, "px": round(float(px[st])), "f180": None})
    lr = P.iloc[-1]
    cond = [{"key": "cheap", "name": "Giá vẫn rẻ", "desc": f"giá ÷ trung bình 200 tuần dưới {CHEAP:.2f}".replace(".", ","),
             "now": round(float(lr.w), 2), "thr": CHEAP, "ok": bool(lr.w < CHEAP), "max": 2.0},
            {"key": "calm", "name": "Biến động dịu xuống", "desc": f"hạng biến động 30 ngày (so với 2 năm) dưới {VOL_PANIC}",
             "now": round(float(lr.volr)), "thr": VOL_PANIC, "ok": bool(lr.volr < VOL_PANIC), "max": 100},
            {"key": "fear", "name": "Hết cực sợ", "desc": f"Fear & Greed (trung bình 7 ngày) từ {FNG_PANIC} trở lên",
             "now": round(float(lr.fng)), "thr": FNG_PANIC, "ok": bool(lr.fng >= FNG_PANIC), "max": 100}]
    phase = {"key": ph, "name": PHASES[ph][0], "desc": PHASES[ph][1], "since": str(seg_start.date()), "asof": str(P.index[-1].date()),
             "stats": pst, "episodes": eps[-8:], "cond": cond, "now": (pn := {"w": round(float(lr.w), 3), "volr": round(float(lr.volr)), "fng": round(float(lr.fng)), "dd": round(float(lr.dd), 3)}), "to": phase_next(ph, pn), "names": {k: list(v) for k, v in PHASES.items()}, "order": ORDER}

    # Kết luận theo tầm nhìn
    m = sc["macro"]["score"]
    vb = sc["macro"]["verify"][bucket(m)]
    # Nhãn 1–3 tháng lấy thẳng từ kiểm chứng: tỷ lệ giá cao hơn sau 3 tháng so với bình thường (không đặt chữ theo cảm tính)
    dd_ = (vb["up90"] - base90) if vb.get("up90") is not None else 0
    st_short = (("Nghiêng giảm", "bad") if dd_ <= -10 else ("Hơi nghiêng giảm", "warn") if dd_ <= -4 else
                ("Trung lập", "neutral") if dd_ < 4 else ("Hơi nghiêng tăng", "good") if dd_ < 10 else ("Nghiêng tăng", "good"))
    mword = ["điều kiện tài chính rất thắt chặt", "điều kiện tài chính thắt chặt", "điều kiện tài chính trung tính",
             "điều kiện tài chính nới lỏng", "điều kiện tài chính rất nới lỏng"][bucket(m)]
    pword = {"pan": "thị trường còn hoảng loạn", "apa": "thị trường đang chán nản (vùng gom)", "rec": "thị trường đang hồi phục",
             "eu": "thị trường hưng phấn", "wk": "thị trường suy yếu sau đỉnh"}[ph]
    v23 = sc["macro"]["verify23"][bucket(m)]
    caveat = ("Lưu ý: kết luận này dựa chủ yếu vào nhóm Vĩ mô, mà mức báo trước của nhóm này đã yếu đi từ 2023"
              + (f" (từ 2023, ở mức này {v23['up90']}% số lần giá cao hơn sau 3 tháng, {v23['n']} ngày)." if v23.get("up90") is not None
                 else f" (từ 2023 mới có {v23['n']} ngày ở mức này, chưa đủ để kiểm)."))
    w = float(lr.w)
    vv = sc["value"]["score"]
    vb2 = sc["value"]["verify"][bucket(vv)]
    zones = [(0, 1.0, "Nghiêng tăng", "good", "giá dưới trung bình 200 tuần — rẻ so với lịch sử"),
             (1.0, 1.5, "Nghiêng tăng nhẹ", "good", "giá gần vùng giá vốn dài hạn"),
             (1.5, 2.5, "Trung tính", "neutral", "giá đã cao hơn giá vốn dài hạn"),
             (2.5, 99, "Rủi ro cao", "bad", "giá đắt so với lịch sử, thường gần đỉnh chu kỳ")]
    z = next(z for z in zones if z[0] <= w < z[1])
    wr = np.exp(X["w200"]).reindex(px.index)
    f365 = fwd(px, 365)
    zm = (wr >= z[0]) & (wr < z[1]) & (px.index >= "2014-01-01")
    zf = f365[zm].dropna()
    mv = next((i["val"] for i in sc["value"]["items"] if i["key"] == "mvrv"), None)
    horizons = {
        "short": {"title": "Xu hướng 1–3 tháng tới", "label": st_short[0], "tone": st_short[1],
                  "why": f"{mword[0].upper() + mword[1:]}, {pword}.",
                  "stat": f"Vĩ mô ở mức {vb['lo']}–{vb['hi']}: {vb['up90']}% số lần giá cao hơn sau 3 tháng (bình thường {base90}%)." if vb.get("up90") is not None else "",
                  "caveat": caveat},
        "long": {"title": "Xu hướng 1–2 năm tới", "label": z[2], "tone": z[3],
                 "why": f"{z[4][0].upper() + z[4][1:]}" + (f"; MVRV {mv}." if mv else "."),
                 "ratio": vn(f"{w:.2f}"),
                 "stat": f"Ở vùng giá này từ 2014: {round(float((zf > 0).mean() * 100))}% số lần giá cao hơn sau 1 năm." if len(zf) > 60 else ""},
    }
    signals = [
        {"key": "macro", "name": f"Vĩ mô vượt {SIG_MACRO}", "now": f"hiện {sc['macro']['score']}", "ok": sc["macro"]["score"] > SIG_MACRO},
        {"key": "whale", "name": f"Cá mập vượt {SIG_WHALE} (tích luỹ)", "now": f"hiện {sc['whale']['score']}", "ok": sc["whale"]["score"] > SIG_WHALE},
        {"key": "phase", "name": "Tâm lý chuyển sang pha Chán nản", "now": f"hiện đang {PHASES[ph][0]}", "ok": ph in ("apa", "rec")},
    ]

    ex = exits(S, P, X, px)
    rot = rotation(px)

    # Chuỗi lịch sử cho phần "Xem chi tiết"
    H = S[S.index >= "2021-01-01"].join(px.rename("px"))
    hist = {"t": [d.strftime("%Y-%m-%d") for d in H.index], "px": [round(float(v)) if np.isfinite(v) else None for v in H.px]}
    for g in GROUPS:
        hist[g] = [round(float(v), 1) if np.isfinite(v) else None for v in H[g]]
    phist = {"t": [d.strftime("%Y-%m-%d") for d in P.index], "ph": list(P.ph), "px": [round(float(v)) for v in P.px.ffill()]}

    out = {"v": V, "updated": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "asof": str(last.date()),
           "price": round(float(px.iloc[-1])), "price_date": str(px.index[-1].date()), "base90": base90,
           "scores": sc, "phase": phase, "horizons": horizons, "signals": signals, "n_ok": sum(s["ok"] for s in signals), "exit": ex, "rot": rot, "usd": (ub := usd_block(X, px)),
           "hist": hist, "phase_hist": phist, "runtime_sec": round(time.time() - t0, 1)}

    import levels
    import usmkt
    for k, fn in (("levels", lambda: levels.cost_levels(X, px)), ("hash", lambda: levels.hash_ribbons(px)), ("us", lambda: usmkt.run(px)),
                  ("track", lambda: levels.track(out, px, P, LOG, bucket))):
        try:
            out[k] = fn()
        except Exception as e:  # noqa: BLE001
            out[k] = {"err": str(e)[:160]}
    try:
        out["changes"] = changes(S, R, P, ub, out, X)
    except Exception as e:  # noqa: BLE001
        out["changes"] = {"err": str(e)[:120]}

    def clean(o):
        if isinstance(o, dict):
            return {k: clean(v) for k, v in o.items()}
        if isinstance(o, list):
            return [clean(v) for v in o]
        if isinstance(o, (np.floating, np.integer)):
            o = float(o)
        if isinstance(o, float) and not np.isfinite(o):
            return None
        if isinstance(o, np.bool_):
            return bool(o)
        return o
    out = clean(out)
    json.dump(out, open(OUT, "w", encoding="utf-8"), ensure_ascii=False, separators=(",", ":"))
    log_day(out)
    return out


def log_day(o: dict) -> None:
    """Ghi một dòng cho mỗi ngày số liệu (ghi đè nếu tính lại trong ngày): giữ lại đúng điều trang đã nói lúc đó."""
    cols = ["asof", "updated", "price", "macro", "whale", "value", "phase", "short", "long", "n_up", "exit_k", "exit_active"]
    row = [o["asof"], o["updated"], o["price"], o["scores"]["macro"]["score"], o["scores"]["whale"]["score"], o["scores"]["value"]["score"],
           o["phase"]["key"], o["horizons"]["short"]["label"], o["horizons"]["long"]["label"], o["n_ok"],
           (o.get("exit") or {}).get("k"), (o.get("exit") or {}).get("active")]
    try:
        old = pd.read_csv(LOG, dtype=str) if os.path.exists(LOG) else pd.DataFrame(columns=cols)
    except Exception:  # noqa: BLE001
        old = pd.DataFrame(columns=cols)
    old = old[old["asof"] != o["asof"]]
    new = pd.concat([old, pd.DataFrame([[str(x) for x in row]], columns=cols)], ignore_index=True).sort_values("asof")
    new.to_csv(LOG, index=False)


if __name__ == "__main__":
    try:
        r = run()
        print(json.dumps({k: r[k] for k in ("asof", "horizons", "signals")}, ensure_ascii=False)[:1500])
        print({g: r["scores"][g]["score"] for g in r["scores"]}, r["phase"]["name"], r["phase"]["since"], r["runtime_sec"])
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    sys.exit(0)
