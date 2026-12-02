"""Phần bổ sung cho Bối cảnh thị trường (gọi từ context.py, mỗi ngày):

1. Giá vốn của người nắm giữ: giá vốn toàn thị trường (giá ÷ MVRV, Coin Metrics), giá vốn người mua dưới 155 ngày
   (giá ÷ MVRV người mới mua, BGeometrics), trung bình 200 tuần (tính từ giá).
2. Thợ đào đầu hàng (Hash Ribbons, Charles Edwards 2019): hashrate TB 30 ngày dưới TB 60 ngày là thợ đào đang đầu hàng;
   TB 30 cắt lên lại trên TB 60 là tín hiệu "phục hồi". Hashrate từ blockchain.com, lưu đệm data/hashrate.json.
3. Bảng "hệ thống đã đúng bao nhiêu lần": mỗi kết luận đang hiện kèm tỷ lệ lịch sử và tỷ lệ bình thường CÙNG giai đoạn;
   và tự chấm các kết luận đã lưu trong data/context_log.csv khi đủ 90 ngày.
"""
from __future__ import annotations

import json
import os
import time

import numpy as np
import pandas as pd
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
HR = os.path.join(DATA, "hashrate.json")
UA = "sentiment-dashboard (github.com/RinTue/sentiment)"


def fwd(px: pd.Series, h: int) -> pd.Series:
    return px.shift(-h) / px - 1


def _pct(x) -> int | None:
    x = pd.Series(x).dropna()
    return round(float((x > 0).mean() * 100)) if len(x) else None


# ---------- 1. Giá vốn ----------
def cost_levels(X: pd.DataFrame, px: pd.Series) -> dict:
    out = {}

    def one(key, col, name, desc):
        s = X[col].dropna() if col in X else pd.Series(dtype=float)
        if s.empty:
            return
        d = s.index[-1]
        p = px.get(d)
        if p is None or not np.isfinite(p):
            return
        v = float(p / np.exp(s.iloc[-1]))
        d30 = s.index[s.index <= d - pd.Timedelta(days=30)]
        v30 = float(px[d30[-1]] / np.exp(s[d30[-1]])) if len(d30) and d30[-1] in px.index else None
        out[key] = {"name": name, "desc": desc, "v": round(v), "asof": str(d.date()), "ch30": round((v / v30 - 1) * 100, 1) if v30 else None}

    one("realized", "mvrv", "Giá vốn toàn thị trường", "giá trung bình mọi BTC được chuyển lần cuối (giá ÷ MVRV, Coin Metrics)")
    one("sth", "sthmvrv", "Giá vốn người mua 155 ngày", "giá vốn trung bình của người mua trong khoảng 5 tháng gần đây (BGeometrics)")
    wk = px.resample("W-SUN").last().dropna()
    wma = wk.rolling(200).mean().dropna()
    if len(wma):
        prev = wma[wma.index <= wma.index[-1] - pd.Timedelta(days=28)]
        out["w200"] = {"name": "Trung bình 200 tuần", "desc": "trung bình giá đóng cửa tuần của gần 4 năm", "v": round(float(wma.iloc[-1])),
                       "asof": str(px.index[-1].date()), "ch30": round((float(wma.iloc[-1]) / float(prev.iloc[-1]) - 1) * 100, 1) if len(prev) else None}
    # Kiểm chứng: giá dưới giá vốn toàn thị trường / dưới giá vốn người mới mua → 1 năm sau
    stats = {}
    for key, col in (("realized", "mvrv"), ("sth", "sthmvrv")):
        if col in X:
            m = X[col].dropna()
            m = m[m.index >= "2014-01-01"]
            below = m[m < 0].index
            f = fwd(px, 365).reindex(below)
            fa = fwd(px, 365).reindex(m.index)
            stats[key] = {"n": int(len(below)), "up365": _pct(f), "base": _pct(fa), "since": str(m.index[0].date()) if len(m) else None}
    return {"items": out, "price": round(float(px.iloc[-1])), "stats": stats}


# ---------- 2. Hash Ribbons ----------
def _hashrate() -> pd.Series:
    try:
        cache = json.load(open(HR, encoding="utf-8"))
    except (OSError, ValueError):
        cache = {}
    if time.time() - cache.get("t", 0) > 20 * 3600 or not cache.get("v"):
        try:
            r = requests.get("https://api.blockchain.info/charts/hash-rate", params={"timespan": "all", "format": "json", "sampled": "false"},
                             headers={"User-Agent": UA}, timeout=60)
            r.raise_for_status()
            v = {str(int(p["x"])): p["y"] for p in r.json().get("values", []) if p.get("y")}
            if len(v) > 1000:
                cache = {"t": time.time(), "v": v}
                json.dump(cache, open(HR, "w"), separators=(",", ":"))
        except Exception as ex:  # noqa: BLE001
            cache["err"] = str(ex)[:120]
    v = cache.get("v") or {}
    if not v:
        return pd.Series(dtype=float)
    s = pd.Series({pd.Timestamp(int(k), unit="s").normalize(): float(x) for k, x in v.items()}).sort_index()
    return s[~s.index.duplicated()].asfreq("D").interpolate(limit=5)


def hash_ribbons(px: pd.Series) -> dict | None:
    h = _hashrate()
    if len(h) < 400:
        return None
    m30, m60 = h.rolling(30).mean(), h.rolling(60).mean()
    cap = (m30 < m60).dropna()
    st = cap.astype(int).diff()
    starts = st[st == 1].index
    recov = st[st == -1].index           # TB 30 cắt lên lại trên TB 60: hết đầu hàng
    recov = recov[recov >= "2014-01-01"]
    # chỉ tính lần phục hồi sau một đợt đầu hàng kéo dài từ 10 ngày (bỏ các lần cắt qua lại do nhiễu)
    recov = pd.DatetimeIndex([t for t in recov if len(starts[starts < t]) and (t - starts[starts < t][-1]).days >= 10])
    cur = bool(cap.iloc[-1])
    since = None
    if cur:
        ss = starts[starts <= cap.index[-1]]
        since = str(ss[-1].date()) if len(ss) else None
    ev = []
    for t in recov:
        if t not in px.index:
            continue
        f = {k: fwd(px, k).get(t) for k in (90, 180, 365)}
        ev.append({"d": str(t.date()), "px": round(float(px[t])), **{f"f{k}": (round(float(v * 100)) if v is not None and np.isfinite(v) else None) for k, v in f.items()}})
    fx = {k: [e[f"f{k}"] for e in ev if e[f"f{k}"] is not None] for k in (90, 180, 365)}
    base = {k: _pct(fwd(px, k)[(px.index >= "2014-01-01")]) for k in (90, 180, 365)}
    # các đợt đầu hàng dài từ 2014 (loại đợt dưới 10 ngày)
    eps = []
    for s0 in starts[starts >= "2014-01-01"]:
        e = recov[recov > s0]
        e0 = e[0] if len(e) else None
        if e0 is None or (e0 - s0).days >= 10:
            eps.append({"from": str(s0.date()), "to": str(e0.date()) if e0 is not None else None})
    return {"cap": cur, "since": since, "m30": round(float(m30.iloc[-1]) / 1e6, 1), "m60": round(float(m60.iloc[-1]) / 1e6, 1),
            "asof": str(h.index[-1].date()), "unit": "EH/s",
            "recov": {k: {"n": len(v), "up": round(100 * sum(x > 0 for x in v) / len(v)) if v else None,
                          "med": round(float(np.median(v))) if v else None, "base": base[k]} for k, v in fx.items()},
            "events": ev[-12:], "episodes": eps[-10:],
            "hist": {"t": [d.strftime("%Y-%m-%d") for d in h.index[-730:]], "m30": [round(float(x) / 1e6, 1) if np.isfinite(x) else None for x in m30[-730:]],
                     "m60": [round(float(x) / 1e6, 1) if np.isfinite(x) else None for x in m60[-730:]]}}


# ---------- 3. Bảng chấm điểm ----------
def track(out: dict, px: pd.Series, P: pd.DataFrame, log_csv: str, bucket) -> dict:
    rows = []
    H = out["horizons"]
    sc = out["scores"]
    m = sc["macro"]["score"]
    vb = sc["macro"]["verify"][bucket(m)]
    if vb.get("up90") is not None:
        rows.append({"say": f"1–3 tháng: {H['short']['label']}", "cond": f"vĩ mô {vb['lo']}–{vb['hi']}", "hit": f"{vb['up90']}% số lần BTC cao hơn sau 3 tháng",
                     "v": vb["up90"], "base": out["base90"], "since": "2015", "dir": "up"})
    L = H["long"]
    try:
        w = float(L["ratio"].replace(",", "."))
    except (KeyError, ValueError):
        w = None
    if L.get("stat") and w is not None:
        import re
        mm = re.search(r"(\d+)% số lần", L["stat"])
        if mm:
            rows.append({"say": f"1–2 năm: {L['label']}", "cond": f"giá ÷ TB 200 tuần {L['ratio']}", "hit": f"{mm.group(1)}% số lần BTC cao hơn sau 1 năm",
                         "v": int(mm.group(1)), "base": _pct(fwd(px, 365)[px.index >= "2014-01-01"]), "since": "2014", "dir": "up"})
    ph = out["phase"]
    s = ph["stats"].get(ph["key"]) or {}
    if s.get("up90") is not None:
        pi = P.index
        rows.append({"say": f"Tâm lý: pha {ph['name']}", "cond": "lý thuyết Dow", "hit": f"{s['up90']}% cao hơn sau 90 ngày, {s.get('up180')}% sau 180 ngày",
                     "v": s["up90"], "base": _pct(fwd(px, 90).reindex(pi)), "since": str(pi[0].year), "dir": "up"})
    # tự chấm các ngày đã lưu
    graded = {"n": 0}
    try:
        lg = pd.read_csv(log_csv)
        lg["asof"] = pd.to_datetime(lg["asof"])
        lg = lg[lg["asof"] <= px.index[-1] - pd.Timedelta(days=90)]
        if len(lg):
            f = [fwd(px, 90).get(d) for d in lg["asof"]]
            good = lg["short"].str.contains("tăng|Thuận", na=False)
            bad = lg["short"].str.contains("giảm|xấu", na=False)
            hits = [(fv > 0 and g) or (fv <= 0 and b) or (not g and not b) for fv, g, b in zip(f, good, bad) if fv is not None and np.isfinite(fv)]
            graded = {"n": len(hits), "hit": round(100 * sum(hits) / len(hits)) if hits else None}
    except Exception:  # noqa: BLE001
        pass
    try:
        first = pd.read_csv(log_csv)["asof"].min()
    except Exception:  # noqa: BLE001
        first = None
    return {"rows": rows, "graded": graded, "log_from": first}
