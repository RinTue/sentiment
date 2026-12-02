"""Số liệu bổ sung từ SoSoValue OpenAPI (cần SOSOVALUE_API_KEY trong GitHub Secrets; thiếu mã thì bỏ qua).

1. Xác suất lãi suất của Fed theo giá thị trường (/macro/fomc-probabilities), 3 giờ tải một lần.
2. Công ty mua BTC (/btc-treasuries + /purchase-history): mỗi lần chạy đọc vài công ty lớn nhất và xoay vòng các công ty còn lại.
3. Dòng tiền ETF ETH và SOL giao ngay ở Mỹ (/etfs/summary-history), cộng dồn vào lịch sử riêng vì API chỉ trả 1 tháng gần nhất.

Giới hạn của mã: 20 lần/phút, 100.000 lần/tháng. Mỗi lần chạy gọi tối đa khoảng 15 lần, cách nhau 3,2 giây.
Lưu data/soso.json; trả bản tóm tắt cho latest.json. Lỗi phần nào ghi lỗi phần đó, giữ bản đã lưu.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "data", "soso.json")
BASE = "https://openapi.sosovalue.com/openapi/v1"
UA = "sentiment-dashboard (github.com/RinTue/sentiment)"
GAP = 3.2                     # giây giữa hai lần gọi (giới hạn 20 lần/phút)
FOMC_EVERY = 3 * 3600
ALT_EVERY = 2 * 3600
TOP_N, RR_N = 3, 7            # mỗi lần: 3 công ty giữ nhiều BTC nhất + 7 công ty xoay vòng
_last = [0.0]


def _get(path: str, params: dict | None = None):
    key = os.environ.get("SOSOVALUE_API_KEY", "").strip()
    w = _last[0] + GAP - time.time()
    if w > 0:
        time.sleep(w)
    r = requests.get(BASE + path, params=params or {}, headers={"x-soso-api-key": key, "User-Agent": UA, "Accept": "application/json"}, timeout=30)
    _last[0] = time.time()
    if r.status_code != 200:
        raise RuntimeError(f"{path}: HTTP {r.status_code}")
    J = r.json()
    if isinstance(J, dict) and "code" in J:
        if J.get("code") not in (0, "0"):
            raise RuntimeError(f"{path}: code {J.get('code')} {str(J.get('message'))[:80]}")
        J = J.get("data")
    return J


def _f(x):
    try:
        return None if x in (None, "") else float(x)
    except (TypeError, ValueError):
        return None


# ---------- 1. Fed ----------
def _fed_target() -> list | None:
    """Khung lãi suất mục tiêu hiện tại (điểm cơ bản) từ FRED: [dưới, trên]."""
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return None
    out = []
    for sid in ("DFEDTARL", "DFEDTARU"):
        r = requests.get("https://api.stlouisfed.org/fred/series/observations",
                         params={"series_id": sid, "api_key": key, "file_type": "json", "sort_order": "desc", "limit": 5}, timeout=30)
        r.raise_for_status()
        v = next((_f(o["value"]) for o in r.json().get("observations", []) if _f(o["value"]) is not None), None)
        if v is None:
            return None
        out.append(round(v * 100))
    return out


def fomc(old: dict) -> dict:
    J = _get("/macro/fomc-probabilities")
    rr = J.get("rate_ranges") or []
    rng = []
    for s in rr:
        a, b = str(s).split("-")
        rng.append((int(a), int(b)))
    cur = None
    try:
        cur = _fed_target()
    except Exception:  # noqa: BLE001
        cur = None
    cur = cur or old.get("cur")
    ms = []
    for m in J.get("meetings") or []:
        p = [_f(x) for x in m.get("probabilities") or []]
        tot = sum(x for x in p if x)
        if not tot:
            continue
        exp = sum((rng[i][0] + rng[i][1]) / 2 * (x or 0) for i, x in enumerate(p) if i < len(rng)) / tot
        row = {"d": m.get("meeting_date"), "exp": round(exp, 1), "p": [round(x, 1) if x is not None else None for x in p]}
        if cur:
            mid = (cur[0] + cur[1]) / 2
            row["cut"] = round(sum(x or 0 for i, x in enumerate(p) if i < len(rng) and (rng[i][0] + rng[i][1]) / 2 < mid - 1) / tot * 100, 1)
            row["hike"] = round(sum(x or 0 for i, x in enumerate(p) if i < len(rng) and (rng[i][0] + rng[i][1]) / 2 > mid + 1) / tot * 100, 1)
            row["hold"] = round(100 - row["cut"] - row["hike"], 1)
            row["n_cuts"] = round((mid - exp) / 25, 2)
        ms.append(row)
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    ms = [m for m in ms if (m["d"] or "") >= today]
    hist = [h for h in old.get("hist") or [] if h[0] != today]
    if ms:
        end = next((m for m in ms if m["d"] >= (datetime.now(timezone.utc) + timedelta(days=330)).strftime("%Y-%m-%d")), ms[-1])
        hist.append([today, ms[0].get("cut"), ms[0].get("hike"), ms[0]["exp"], end["exp"], end["d"]])
    return {"as_of": J.get("as_of"), "ranges": rr, "cur": cur, "meetings": ms, "hist": hist[-400:], "t": time.time()}


# ---------- 2. Công ty mua BTC ----------
def treasuries(old: dict, now: float) -> dict:
    T = dict(old)
    comp = T.get("companies") or {}
    if not comp or now - T.get("list_t", 0) > 86400:
        L = _get("/btc-treasuries") or []
        for c in L:
            t = c.get("ticker")
            if t and t not in comp:
                comp[t] = {"name": c.get("name"), "loc": c.get("list_location"), "hold": None, "buys": [], "t": 0}
            elif t:
                comp[t]["name"] = c.get("name") or comp[t].get("name")
        T["list_t"] = now
    ticks = sorted(comp, key=lambda k: -(comp[k].get("hold") or 0))
    top = ticks[:TOP_N]
    rest = sorted((k for k in ticks if k not in top), key=lambda k: comp[k].get("t", 0))[:RR_N]
    errs = []
    since = (datetime.now(timezone.utc) - timedelta(days=400)).strftime("%Y-%m-%d")
    for k in top + rest:
        try:
            rows = _get(f"/btc-treasuries/{k}/purchase-history", {"limit": "30"}) or []
        except Exception as ex:  # noqa: BLE001
            errs.append(f"{k}: {str(ex)[:60]}")
            comp[k]["t"] = now
            continue
        buys = {b[0]: b for b in comp[k].get("buys") or []}
        hold_d, hold = "", comp[k].get("hold")
        for r in rows:
            d = str(r.get("date") or "")[:10]
            if not d:
                continue
            h = _f(r.get("btc_holding"))
            if h is not None and d >= hold_d:
                hold_d, hold = d, h
            q = _f(r.get("btc_acq"))
            if q and d >= since:
                buys[d] = [d, q, _f(r.get("acq_cost")), _f(r.get("avg_btc_cost"))]
        comp[k].update({"hold": hold, "hold_d": hold_d or comp[k].get("hold_d"), "buys": sorted(buys.values())[-60:], "t": now})
    T["companies"] = comp
    T["errs"] = errs[:10]
    T["sum"] = treas_sum(comp)
    return T


def treas_sum(comp: dict) -> dict:
    today = datetime.now(timezone.utc)

    def win(n):
        lo = (today - timedelta(days=n)).strftime("%Y-%m-%d")
        q = c = 0.0
        who = {}
        for k, v in comp.items():
            for b in v.get("buys") or []:
                if b[0] >= lo:
                    q += b[1]
                    c += b[2] or 0
                    who[k] = who.get(k, 0) + b[1]
        top = sorted(who.items(), key=lambda kv: -abs(kv[1]))[:5]
        return {"btc": round(q, 1), "usd": round(c), "n": sum(1 for x in who.values() if x > 0), "n_sell": sum(1 for x in who.values() if x < 0),
                "top": [[k, comp[k].get("name"), round(x, 1)] for k, x in top]}
    recent = []
    for k, v in comp.items():
        for b in (v.get("buys") or [])[-3:]:
            recent.append([b[0], k, v.get("name"), b[1], b[2], v.get("hold")])
    recent.sort(key=lambda r: r[0], reverse=True)
    hold = sum(v.get("hold") or 0 for v in comp.values())
    return {"d7": win(7), "d30": win(30), "d90": win(90), "hold": round(hold), "n_comp": len(comp),
            "n_known": sum(1 for v in comp.values() if v.get("t")), "recent": recent[:12]}


# ---------- 3. ETF ETH, SOL ----------
def alt_etf(old: dict) -> dict:
    import etf
    out = dict(old)
    for sym in ("ETH", "SOL"):
        try:
            rows = _get("/etfs/summary-history", {"symbol": sym, "country_code": "US", "limit": 40}) or []
        except Exception as ex:  # noqa: BLE001
            out[sym + "_err"] = str(ex)[:120]
            continue
        cur = {r[0]: r for r in (old.get(sym) or {}).get("days") or []}
        for x in rows if isinstance(rows, list) else []:
            d, f = str(x.get("date") or "")[:10], _f(x.get("total_net_inflow"))
            if d and f is not None:
                a = _f(x.get("total_net_assets"))
                cur[d] = [d, round(f / 1e6, 1), round(a / 1e9, 2) if a else None]
        days = [cur[k] for k in sorted(cur)][-500:]
        s = etf.summarize([r + [None] for r in days], {}) if days else {}
        for k in ("top", "top5", "rank", "cum"):
            s.pop(k, None)
        s["n_days"] = len(days)
        out[sym] = {"days": days, "summary": s}
        out.pop(sym + "_err", None)
    out["t"] = time.time()
    return out


def run() -> dict:
    try:
        old = json.load(open(OUT, encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        old = {}
    if not os.environ.get("SOSOVALUE_API_KEY", "").strip():
        return {"error": "chưa có SOSOVALUE_API_KEY"}
    now = time.time()
    data = dict(old)
    errs = {}
    if now - (old.get("fed") or {}).get("t", 0) >= FOMC_EVERY:
        try:
            data["fed"] = fomc(old.get("fed") or {})
        except Exception as ex:  # noqa: BLE001
            errs["fed"] = str(ex)[:200]
    if now - (old.get("alt") or {}).get("t", 0) >= ALT_EVERY:
        try:
            data["alt"] = alt_etf(old.get("alt") or {})
        except Exception as ex:  # noqa: BLE001
            errs["alt"] = str(ex)[:200]
    try:
        data["treas"] = treasuries(old.get("treas") or {}, now)
    except Exception as ex:  # noqa: BLE001
        errs["treas"] = str(ex)[:200]
    data["errs"] = errs
    data["updated"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    data["source"] = "SoSoValue OpenAPI (sosovalue.com)"
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    F = data.get("fed") or {}
    A = data.get("alt") or {}
    return {"fed_next": (F.get("meetings") or [None])[0], "fed_cur": F.get("cur"),
            "treas": {k: (data.get("treas") or {}).get("sum", {}).get(k) for k in ("d7", "d30", "hold")},
            "eth": (A.get("ETH") or {}).get("summary"), "sol": (A.get("SOL") or {}).get("summary"),
            "errs": errs, "updated": data["updated"]}
