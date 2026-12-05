"""Chứng khoán Mỹ và crypto (gọi từ context.py mỗi ngày): 3 lớp để theo dõi ý "cổ phiếu Mỹ lên chuỗi, crypto sẽ chạy theo chứng khoán Mỹ".

Lớp 1. Quy mô cổ phiếu Mỹ trên chuỗi: vốn hoá nhóm "Tokenized Stock" trên CoinGecko so với tổng vốn hoá crypto.
       Nguồn chỉ cho số hiện tại, nên hệ thống tự lưu lịch sử từ ngày bắt đầu theo dõi (data/usmkt.json).
Lớp 2. Mức gắn kết: tương quan 90 ngày giữa biến động hằng ngày của BTC và Nasdaq (các ngày cùng có giá).
Lớp 3. Trạng thái chứng khoán Mỹ: Nasdaq so với đỉnh (FRED NASDAQCOM), VIX (FRED VIXCLS),
       chênh lệch lợi suất trái phiếu rủi ro cao (FRED BAMLH0A0HYM2) để tách điều chỉnh với khủng hoảng tín dụng.
Mốc của lớp 1 và lớp 2 do hệ thống đặt (hiện tượng mới, chưa có lịch sử để kiểm chứng); mốc lớp 3 là mốc phổ biến,
kèm đỉnh lịch sử tính từ chính dữ liệu FRED.
Nhật ký: mỗi lần Nasdaq giảm từ 10% trong lúc lớp 1 và 2 đã đạt, ghi lại ngày và giá BTC để chấm sau 30/90/180 ngày.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "usmkt.json")
UA = "sentiment-dashboard (github.com/RinTue/sentiment)"
L1_SHARE = 1.0      # % vốn hoá crypto
L2_CORR = 0.5       # tương quan 90 ngày, giữ từ 30 ngày
DD_EV = -10.0       # Nasdaq giảm từ đỉnh, %


def _fred(sid: str, start: str = "2010-01-01") -> pd.Series:
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        raise RuntimeError("chưa có FRED_API_KEY")
    r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                     params={"series_id": sid, "api_key": key, "file_type": "json", "observation_start": start}, timeout=60)
    r.raise_for_status()
    s = pd.Series({pd.Timestamp(o["date"]): float(o["value"]) for o in r.json().get("observations", []) if o.get("value") not in (".", "", None)})
    if len(s) < 50:
        raise RuntimeError(f"{sid}: thiếu dữ liệu")
    return s.sort_index()


def _tokenized() -> dict:
    h = {"User-Agent": UA, "Accept": "application/json"}
    cats = requests.get("https://api.coingecko.com/api/v3/coins/categories", headers=h, timeout=40).json()
    pick = [c for c in cats if isinstance(c, dict) and "tokenized stock" in (c.get("name") or "").lower()]
    if not pick:
        raise RuntimeError("CoinGecko: không thấy nhóm Tokenized Stock")
    c = max(pick, key=lambda x: x.get("market_cap") or 0)
    g = requests.get("https://api.coingecko.com/api/v3/global", headers=h, timeout=40).json().get("data") or {}
    tot = (g.get("total_market_cap") or {}).get("usd")
    mc = c.get("market_cap")
    return {"name": c.get("name"), "id": c.get("id"), "mcap": mc, "total": tot, "share": round(mc / tot * 100, 3) if mc and tot else None}


def run(px: pd.Series) -> dict:
    try:
        old = json.load(open(OUT, encoding="utf-8"))
    except (OSError, ValueError):
        old = {}
    out = {"errs": {}}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    # Lớp 1
    hist = [h for h in old.get("tok_hist") or [] if h[0] != today]
    try:
        t = _tokenized()
        out["tok"] = t
        hist.append([today, t["mcap"], t["share"]])
    except Exception as ex:  # noqa: BLE001
        out["errs"]["tok"] = str(ex)[:150]
        out["tok"] = old.get("tok")
    out["tok_hist"] = hist[-1500:]
    t = out.get("tok") or {}
    h30 = [h for h in hist if (pd.Timestamp(today) - pd.Timestamp(h[0])).days >= 28]
    if t.get("mcap") and h30:
        out["tok"]["ch30"] = round((t["mcap"] / h30[-1][1] - 1) * 100, 1)
    # Lớp 2 + 3
    try:
        ndx = _fred("NASDAQCOM", "2014-01-01")
        b = px.reindex(ndx.index).dropna()
        n = ndx.reindex(b.index)
        rb, rn = np.log(b).diff(), np.log(n).diff()
        d = pd.concat([rb, rn], axis=1).dropna()
        d.columns = ["b", "n"]
        roll = d["b"].rolling(63, min_periods=50).corr(d["n"])   # 63 phiên ≈ 90 ngày lịch
        rc = roll.dropna()
        above = 0
        for v in rc[::-1]:
            if v >= L2_CORR:
                above += 1
            else:
                break
        out["corr"] = {"now": round(float(rc.iloc[-1]), 2), "days_above": int(round(above * 365 / 252)),
                       "y": {str(y): round(float(g.mean()), 2) for y, g in rc.groupby(rc.index.year) if y >= 2018},
                       "hist": {"t": [x.strftime("%Y-%m-%d") for x in rc.index[-800:][::3]], "v": [round(float(x), 2) for x in rc.values[-800:][::3]]},
                       "asof": str(rc.index[-1].date())}
        hi = ndx.cummax()
        dd = (ndx / hi - 1) * 100
        out["ndx"] = {"v": round(float(ndx.iloc[-1]), 1), "dd": round(float(dd.iloc[-1]), 1), "hi": round(float(hi.iloc[-1]), 1),
                      "ma200": round(float((ndx.iloc[-1] / ndx.rolling(200).mean().iloc[-1] - 1) * 100), 1), "asof": str(ndx.index[-1].date())}
    except Exception as ex:  # noqa: BLE001
        out["errs"]["ndx"] = str(ex)[:150]
    try:
        vix = _fred("VIXCLS", "2010-01-01")
        pk = lambda y: round(float(vix[y].max()), 1) if len(vix[y]) else None  # noqa: E731
        out["vix"] = {"v": round(float(vix.iloc[-1]), 1), "asof": str(vix.index[-1].date()), "pct1y": round(float((vix[-252:] < vix.iloc[-1]).mean() * 100)),
                      "p2020": pk("2020"), "p2022": pk("2022")}
    except Exception as ex:  # noqa: BLE001
        out["errs"]["vix"] = str(ex)[:150]
    try:
        hy = _fred("BAMLH0A0HYM2", "2010-01-01")
        ago = hy[hy.index <= hy.index[-1] - pd.Timedelta(days=30)]
        out["hy"] = {"v": round(float(hy.iloc[-1]), 2), "asof": str(hy.index[-1].date()), "ch30": round(float(hy.iloc[-1] - ago.iloc[-1]), 2) if len(ago) else None,
                     "max": round(float(hy.max()), 2), "max_d": str(hy.idxmax().date()), "min": round(float(hy.min()), 2), "since": str(hy.index[0].date())}
    except Exception as ex:  # noqa: BLE001
        out["errs"]["hy"] = str(ex)[:150]
    # trạng thái từng lớp
    c = out.get("corr") or {}
    out["l1"] = bool(t.get("share") is not None and t["share"] >= L1_SHARE)
    out["l2"] = bool(c.get("now") is not None and c["now"] >= L2_CORR and c.get("days_above", 0) >= 30)
    N, H = out.get("ndx") or {}, out.get("hy") or {}
    stress = "khủng hoảng tín dụng" if H.get("v", 0) >= 7 else "căng thẳng tín dụng" if H.get("v", 0) >= 5 else None
    dd = N.get("dd")
    out["state"] = (None if dd is None else
                    ("thị trường giá xuống" if dd <= -20 else "điều chỉnh" if dd <= -10 else "bình thường") + (f", {stress}" if stress else ""))
    out["th"] = {"l1": L1_SHARE, "l2": L2_CORR, "dd": DD_EV}
    # nhật ký sự kiện (chỉ ghi khi luật chơi mới đã có hiệu lực: lớp 1 và lớp 2 cùng đạt)
    log = old.get("log") or []
    if out["l1"] and out["l2"] and dd is not None and dd <= DD_EV and (not log or (pd.Timestamp(today) - pd.Timestamp(log[-1]["d"])).days > 60):
        log.append({"d": today, "btc": round(float(px.iloc[-1])), "ndx_dd": dd, "vix": (out.get("vix") or {}).get("v"), "hy": H.get("v")})
    for e in log:
        for k in (30, 90, 180):
            t2 = pd.Timestamp(e["d"]) + pd.Timedelta(days=k)
            if f"f{k}" not in e and t2 in px.index:
                e[f"f{k}"] = round((float(px[t2]) / e["btc"] - 1) * 100, 1)
    out["log"] = log
    out["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
    return {k: out.get(k) for k in ("tok", "corr", "ndx", "vix", "hy", "l1", "l2", "state", "th", "errs")} | {"corr": {k: v for k, v in (out.get("corr") or {}).items() if k != "hist"}, "n_log": len(log)}
