"""Cảnh báo qua Telegram: bản tin buổi sáng, vùng tâm lý cực đoan, funding bất thường, sự kiện vĩ mô cấp 1, lỗi bộ thu thập.

Cần hai secret trên GitHub: TELEGRAM_BOT_TOKEN và TELEGRAM_CHAT_ID. Thiếu thì bỏ qua, không lỗi.
"""
from __future__ import annotations

import csv
import html
import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
STATE_FILE = os.path.join(DATA, "alerts_state.json")
CAL_CACHE = os.path.join(DATA, "calendar_week.json")
VN = timezone(timedelta(hours=7))
MAX_MARKET_PER_DAY = 3
ORDER = ["xf", "f", "n", "g", "xg"]
BAND_NAME = {"xf": "Sợ hãi cực độ", "f": "gần Sợ hãi cực độ", "n": "Trung tính", "g": "gần Tham lam cực độ", "xg": "Tham lam cực độ"}
TIER1 = [
    (r"^Core CPI", "CPI lõi"), (r"^CPI", "CPI (lạm phát)"), (r"Non-Farm Employment", "Bảng lương phi nông nghiệp (NFP)"),
    (r"Unemployment Rate", "Tỷ lệ thất nghiệp"), (r"Federal Funds Rate", "Fed công bố lãi suất"), (r"FOMC Statement", "Tuyên bố của Fed"),
    (r"FOMC Press Conference", "Họp báo của Fed"), (r"Core PCE", "PCE lõi"), (r"Fed Chair .*Speaks|Powell", "Chủ tịch Fed phát biểu"),
    (r"Advance GDP", "GDP sơ bộ"),
]


def vn(x: float | None, d: int = 0, sign: bool = False) -> str:
    if x is None:
        return "–"
    s = f"{x:+,.{d}f}" if sign else f"{x:,.{d}f}"
    return s.replace(",", "§").replace(".", ",").replace("§", ".")


def page_url() -> str:
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner.lower()}.github.io/{name}/"
    return ""


def classify(v: float) -> str:
    return "xf" if v < 20 else "f" if v <= 25 else "xg" if v >= 80 else "g" if v >= 75 else "n"


def ci_band(v: float, prev: str | None) -> str:
    """Có độ trễ 3 điểm khi quay về trung tính, để không báo đi báo lại khi chỉ số dao động quanh ngưỡng."""
    b = classify(v)
    if prev is None or prev == b:
        return b
    pi, bi = ORDER.index(prev), ORDER.index(b)
    if pi < 2 and bi > pi:                     # phía sợ hãi, đang dịu đi
        nb = classify(v - 3)
        return nb if ORDER.index(nb) > pi else prev
    if pi > 2 and bi < pi:                     # phía tham lam, đang nguội đi
        nb = classify(v + 3)
        return nb if ORDER.index(nb) < pi else prev
    return b


def fund_band(p: float, prev: str | None) -> str:
    if p >= 95 or (prev == "hi" and p >= 90):
        return "hi"
    if p <= 5 or (prev == "lo" and p <= 10):
        return "lo"
    return "n"


def calendar() -> list:
    """Sự kiện Mỹ mức cao tuần này (ForexFactory), lưu bản gần nhất phòng khi nguồn lỗi."""
    try:
        r = requests.get("https://nfs.faireconomy.media/ff_calendar_thisweek.json", headers={"User-Agent": "Mozilla/5.0"}, timeout=15)
        r.raise_for_status()
        ev = r.json()
        with open(CAL_CACHE, "w", encoding="utf-8") as f:
            json.dump(ev, f)
    except Exception:  # noqa: BLE001
        try:
            with open(CAL_CACHE, encoding="utf-8") as f:
                ev = json.load(f)
        except (OSError, json.JSONDecodeError):
            return []
    out = []
    for e in ev:
        if e.get("country") != "USD" or e.get("impact") != "High":
            continue
        vi = next((v for p, v in TIER1 if re.search(p, e.get("title", ""), re.I)), None)
        if not vi:
            continue
        try:
            t = datetime.fromisoformat(e["date"]).astimezone(timezone.utc)
        except (KeyError, ValueError):
            continue
        out.append({"t": t, "vi": vi, "en": e.get("title", ""), "forecast": e.get("forecast") or "", "previous": e.get("previous") or ""})
    return sorted(out, key=lambda x: x["t"])


def send(token: str, chat: str, text: str) -> None:
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}, timeout=20)
    if r.status_code != 200:
        # Không in phản hồi: nhật ký của kho công khai ai cũng đọc được.
        raise RuntimeError(f"Telegram trả lỗi {r.status_code}")


def load_state() -> dict:
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError):
        return {}


def composite_rows() -> list:
    p = os.path.join(DATA, "composite.csv")
    if not os.path.exists(p):
        return []
    with open(p, encoding="utf-8") as f:
        rows = []
        for r in csv.DictReader(f):
            try:
                rows.append((datetime.fromisoformat(r["time_utc"].replace("Z", "+00:00")).timestamp(), float(r["value"])))
            except (ValueError, KeyError, TypeError):
                continue
        return rows


def musd(v: float) -> str:
    return f"{vn(v / 1e9, 2)} tỷ $" if v >= 1e9 else f"{vn(v / 1e6, 1)} triệu $"


def whale_line(M: dict) -> str | None:
    """Một dòng về cá voi Hyperliquid: tổng long/short và cụm giá thanh lý gần nhất (trong ±10%)."""
    W = (M.get("hl_whales") or {}).get("BTC")
    if not W:
        return None
    t = f"Cá voi Hyperliquid (BTC, {W['n_acc']} ví lớn): long {musd(W['long_usd'])}, short {musd(W['short_usd'])}"
    parts = []
    if W.get("near_long") and W["near_long"]["usd"] >= 5e6:
        c = W["near_long"]
        parts.append(f"{musd(c['usd'])} long bị thanh lý nếu giá xuống {vn(c['from'])}–{vn(c['to'])}")
    if W.get("near_short") and W["near_short"]["usd"] >= 5e6:
        c = W["near_short"]
        parts.append(f"{musd(c['usd'])} short bị thanh lý nếu giá lên {vn(c['from'])}–{vn(c['to'])}")
    return t + (". Cụm gần nhất: " + "; ".join(parts) if parts else "")


def mflow(m: float) -> str:
    """Tiền ròng (đơn vị triệu $) có dấu: +25,3 triệu $ / −1,07 tỷ $."""
    t = f"{vn(abs(m) / 1e3, 2)} tỷ $" if abs(m) >= 1e3 else f"{vn(abs(m), 0 if abs(m) >= 100 else 1)} triệu $"
    return ("+" if m > 0 else "−" if m < 0 else "") + t


def etf_line(latest: dict) -> str | None:
    E = (latest.get("etf") or {}).get("summary")
    if not E:
        return None
    d = datetime.strptime(E["date"], "%Y-%m-%d")
    st = E["streak"]
    t = f"ETF BTC phiên {d:%d/%m}: {mflow(E['flow'])}"
    if E["date"] in ((latest.get("etf") or {}).get("soso") or []):
        t += " (số tạm, SoSoValue)"
    if st["n"] >= 2:
        t += f", {'rút' if st['sign'] < 0 else 'vào'} {st['n']} phiên liền (tổng {mflow(st['sum'])})"
    return t + f"; 7 ngày {mflow(E['d7'])}, 30 ngày {mflow(E['d30'])}"


def fed_line(latest: dict) -> str | None:
    n = (latest.get("soso") or {}).get("fed_next")
    if not n or n.get("hike") is None:
        return None
    d = datetime.strptime(n["d"], "%Y-%m-%d")
    side = "tăng" if n["hike"] >= 60 else "giảm" if n["cut"] >= 60 else None
    p = n["hike"] if side == "tăng" else n["cut"] if side == "giảm" else None
    return (f"Fed họp {d:%d/%m}: thị trường đặt {vn(p)}% khả năng {side} lãi suất" if side
            else f"Fed họp {d:%d/%m}: chưa rõ (tăng {vn(n['hike'])}%, giữ {vn(n['hold'])}%, giảm {vn(n['cut'])}%)")


def fed_band(n: dict) -> str:
    """Nhóm kỳ vọng cho cuộc họp tới: gần chắc tăng / nghiêng tăng / chưa rõ / nghiêng giảm / gần chắc giảm."""
    h, c = n.get("hike") or 0, n.get("cut") or 0
    if h >= 85:
        return "h2"
    if h >= 60:
        return "h1"
    if c >= 85:
        return "c2"
    if c >= 60:
        return "c1"
    return "mid"


FED_BAND = {"h2": "gần như chắc chắn tăng", "h1": "nghiêng về tăng", "mid": "chưa rõ hướng", "c1": "nghiêng về giảm", "c2": "gần như chắc chắn giảm"}
FED_ORD = ["c2", "c1", "mid", "h1", "h2"]


def compass_line(latest: dict) -> str | None:
    C = (latest.get("history_test") or {}).get("compass") or {}
    hd = C.get("head")
    if not hd:
        return None
    d = hd.get("d7")
    t = f"La bàn thị trường: {hd['band']} {hd['score']}/100" + (f" ({'▲' if d > 0 else '▼'}{abs(d)} so với 7 ngày trước)" if d else "")
    main = sorted((x for x in C.get("lenses", []) if x.get("main") and x.get("score") is not None), key=lambda x: x["score"])
    if main:
        lo, hi = main[0], main[-1]
        t += f"; yếu nhất {lo['name'].lower()} {lo['score']} ({lo['band'].lower()}), khá nhất {hi['name'].lower()} {hi['score']}"
    return t


def summary_lines(latest: dict) -> list:
    M = latest.get("market") or {}
    a, nw, so = latest.get("all") or {}, latest.get("news") or {}, latest.get("social") or {}
    L = []
    if a.get("index") is not None:
        L.append(f"• Văn bản: {a['index']}/100 (tin tức {nw.get('index', '–')}, mạng xã hội {so.get('index', '–')})")
    if M.get("fng"):
        L.append(f"• Fear &amp; Greed: {M['fng']['value']} ({html.escape(M['fng']['cls'])})")
    if M.get("funding"):
        L.append(f"• Funding BTC: phân vị {vn(M['funding']['pct'])}% trong 90 ngày ({M['funding']['src']})")
    if M.get("ls"):
        L.append(f"• Tài khoản đang long: {vn(M['ls']['buy'] * 100)}% ({M['ls']['src']})")
    if M.get("premium"):
        L.append(f"• Coinbase Premium 24h: {vn(M['premium']['avg24'], 3, True)}%")
    if M.get("stable") and M["stable"].get("ch30") is not None:
        L.append(f"• Stablecoin 30 ngày: {vn(M['stable']['ch30'], 1, True)}% ({vn(M['stable']['total'])} tỷ $)")
    dv = ((M.get("drivers") or {}).get("windows") or {}).get("24")
    if dv:
        an = dv.get("analysis")
        L.append(f"• Đà giá 24h: {an['title']}. {an['assess']}" if an else f"• Đà giá 24h: {dv['label']} (giá {vn(dv['dp'], 1, True)}%, open interest {vn(dv['doi'], 1, True)}%)")
    wl = whale_line(M)
    if wl:
        L.append("• " + wl)
    el = etf_line(latest)
    if el:
        L.append("• " + el)
    fl = fed_line(latest)
    if fl:
        L.append("• " + fl)
    cl = compass_line(latest)
    if cl:
        L.append("• " + cl)
    mac = latest.get("macro") or {}
    if mac.get("label") and mac.get("have", 1):
        L.append(f"• Vĩ mô: {mac['label']} (điểm {mac.get('score', 0):+d})")
    if M.get("btc"):
        L.append(f"• BTC: {vn(M['btc']['price'])} $" + (f" (24h {vn(M['btc']['ch24'], 1, True)}%)" if M["btc"].get("ch24") is not None else ""))
    return L


def load_ctx() -> dict:
    """Bối cảnh thị trường do collector/context.py tính mỗi sáng (data/context.json)."""
    try:
        C = json.load(open(os.path.join(os.path.dirname(STATE_FILE), "context.json"), encoding="utf-8"))
        return C if C.get("scores") else {}
    except (OSError, ValueError):
        return {}


def manual_events() -> list:
    """Sự kiện crypto / luật lệ nhập tay (không có nguồn miễn phí tự cập nhật)."""
    try:
        E = json.load(open(os.path.join(os.path.dirname(STATE_FILE), "events_manual.json"), encoding="utf-8"))
        return [e for e in (E.get("events") or []) if e.get("date") and e.get("title")]
    except (OSError, ValueError):
        return []


def load_mw() -> dict:
    try:
        return json.load(open(os.path.join(os.path.dirname(STATE_FILE), "marketwide.json"), encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def expiry_text(e: dict) -> str:
    b = e.get("btc") or {}
    q = e.get("kind") == "quarter"
    return (f"đáo hạn quyền chọn {'quý' if q else 'tháng'} {e['date'][8:10]}/{e['date'][5:7]} (15:00 giờ VN)"
            + (f": BTC khoảng {vn(b['usd'] / 1e9, 1)} tỷ $, max pain {vn(b['max_pain'])} $" if b.get("usd") else ""))


CTX_STATE = {
    "macro": ["rất thắt chặt", "thắt chặt", "trung tính", "nới lỏng", "rất nới lỏng"],
    "whale": ["phân phối mạnh", "phân phối", "trung tính", "tích luỹ", "tích luỹ mạnh"],
    "value": ["định giá thấp", "hơi thấp", "hợp lý", "hơi cao", "định giá cao"],
}


def _ss(v, d=0):
    return ("+" if v > 0 else "−" if v < 0 else "") + vn(abs(v), d)


def brief_groups(latest: dict, C: dict) -> list:
    """Bản tin theo cùng khung 6 nhóm lực với trang Tổng quan: mỗi nhóm một dòng, nhãn Cản / Đỡ / Trung tính."""
    M = latest.get("market") or {}
    SO = latest.get("soso") or {}
    MW = load_mw()
    G = {k: [] for k in ("inst", "macro", "liq", "lev", "mood", "cycle")}
    add = lambda g, t, txt: G[g].append((t, txt))  # noqa: E731
    E = (latest.get("etf") or {}).get("summary")
    if E:
        add("inst", "bad" if E["d30"] < 0 else "good", f"ETF {mflow(E['d30'])}/30 ngày")
    T = (SO.get("treas") or {}).get("d30")
    if T:
        add("inst", "mid", f"công ty mua {_ss(T['btc'])} BTC/30 ngày")
    P = M.get("premium") or {}
    pv = P.get("avg7d", P.get("last"))
    if pv is not None:
        add("inst", "bad" if pv < -0.03 else "good" if pv > 0.03 else "mid", f"Coinbase Premium {vn(pv, 2, True)}%")
    CO = MW.get("cot") or {}
    if CO.get("am_ch") is not None:
        c = CO["am_ch"]
        add("inst", "good" if c > 10 else "bad" if c < -10 else "mid", f"quỹ lớn CME {'tăng mua' if c > 10 else 'giảm mua' if c < -10 else 'giữ nguyên'}")
    F = SO.get("fed_next") or {}
    if F.get("hike") is not None:
        side = "tăng" if F["hike"] >= 60 else "giảm" if F["cut"] >= 60 else None
        add("macro", "bad" if side == "tăng" else "good" if side == "giảm" else "mid",
            f"Fed {F['d'][8:10]}/{F['d'][5:7]}: " + (f"{vn(F['hike'] if side == 'tăng' else F['cut'])}% khả năng {side} lãi suất" if side else "chưa rõ hướng"))
    if C:
        v = C["scores"]["macro"]["score"]
        add("macro", "bad" if v < 40 else "good" if v >= 60 else "mid", f"điểm vĩ mô {v}/100")
        U = C.get("usd")
        if U:
            add("macro", "bad" if U["c3m"] > 1 else "good" if U["c3m"] < -1 else "mid", f"USD {vn(U['c3m'], 1, True)}%/3 tháng")
    ST = M.get("stable") or {}
    if ST.get("ch30") is not None:
        add("liq", "bad" if ST["ch30"] < -1 else "good" if ST["ch30"] > 1 else "mid", f"stablecoin {vn(ST['ch30'], 1, True)}%/30 ngày")
    PH = latest.get("phases") or {}
    on = [p for p in PH.get("ph") or [] if p.get("on")]
    if PH.get("ph"):
        last = on[-1] if on else None
        add("liq", "mid" if not last else "bad" if last["k"] == 5 else "warn" if last["k"] == 4 else "good",
            f"pha {last['k']} {html.escape(last['name'])}" if last else "chưa pha dòng tiền nào bật")
    FU = M.get("funding") or {}
    if FU.get("pct") is not None:
        add("lev", "warn" if FU["pct"] >= 85 else "bad" if FU["pct"] <= 15 else "mid", f"funding hạng {vn(FU['pct'])}/100")
    LS = M.get("ls") or {}
    if LS.get("buy") is not None:
        add("lev", "warn" if LS["buy"] >= 0.65 else "mid", f"tài khoản long {vn(LS['buy'] * 100)}%")
    FG = M.get("fng") or {}
    if FG.get("value") is not None:
        add("mood", "bad" if FG["value"] < 45 else "good" if FG["value"] > 55 else "mid", f"Fear &amp; Greed {FG['value']}")
    if C:
        Pp = C["phase"]
        s = Pp["stats"].get(Pp["key"]) or {}
        add("mood", "bad" if Pp["key"] in ("pan", "wk") else "good" if Pp["key"] in ("eu", "rec") else "mid", f"pha Dow {html.escape(Pp['name'])}")
        v = C["scores"]["value"]["score"]
        add("cycle", "mid", f"định giá {v}/100")
        w = C["scores"]["whale"]["score"]
        add("cycle", "bad" if w < 40 else "good" if w >= 60 else "mid", f"cá mập {w}/100")
        cp = next((x for x in (((latest.get("history_test") or {}).get("compass") or {}).get("lenses") or []) if x.get("key") == "cycle"), None)
        if cp and cp.get("score") is not None:
            add("cycle", "bad" if cp["score"] < 20 else "mid", f"vị trí chu kỳ {html.escape(cp['band'])} ({cp['score']}/100)")
        Lv = (C.get("levels") or {}).get("items") or {}
        if Lv.get("sth"):
            px = (M.get("btc") or {}).get("price") or C["price"]
            add("cycle", "bad" if px < Lv["sth"]["v"] else "good", f"giá vốn 155 ngày {vn(Lv['sth']['v'])} $ (giá {'thấp' if px < Lv['sth']['v'] else 'cao'} hơn {vn(abs(px / Lv['sth']['v'] - 1) * 100)}%)")
        Hh = C.get("hash") or {}
        if Hh.get("m30") is not None:
            add("cycle", "bad" if Hh.get("cap") else "mid", "thợ đào đang đầu hàng" + (f" từ {Hh['since'][8:10]}/{Hh['since'][5:7]}" if Hh.get("since") else "") if Hh.get("cap") else "thợ đào bình thường")
    names = {"inst": "Tiền tổ chức", "macro": "Vĩ mô", "liq": "Thanh khoản crypto", "lev": "Đòn bẩy", "mood": "Tâm lý", "cycle": "Chu kỳ, định giá"}
    ico = {"bad": "🔴", "good": "🟢", "mid": "⚪", "warn": "🟡"}
    out, nb, ng = [], 0, 0
    for k, its in G.items():
        if not its:
            continue
        b, g = sum(t == "bad" for t, _ in its), sum(t == "good" for t, _ in its)
        b += 0.5 * sum(t == "warn" for t, _ in its)
        tone = "bad" if b >= 2 and b > g else "good" if g >= 2 and g > b else "mid"
        nb += tone == "bad"
        ng += tone == "good"
        lab = {"bad": "tiêu cực", "good": "tích cực", "mid": "trung lập"}[tone]
        out.append(f"{ico[tone]} <b>{names[k]}</b> ({lab}): " + "; ".join(t for _, t in its))
    return [f"<b>Hiện trạng 6 nhóm</b>: {nb} tiêu cực, {ng} tích cực"] + out


def ctx_lines(C: dict) -> list:
    if not C:
        return []
    b = lambda v: min(4, max(0, int(v // 20)))  # noqa: E731
    H, S, P = C["horizons"], C["scores"], C["phase"]
    L = [f"• 1–3 tháng tới: <b>{html.escape(H['short']['label'])}</b> ({html.escape(H['short']['why'].rstrip('.').lower())})",
         f"• 1–2 năm tới: <b>{html.escape(H['long']['label'])}</b>",
         f"• Vĩ mô {S['macro']['score']}/100 ({CTX_STATE['macro'][b(S['macro']['score'])]}) · Cá mập {S['whale']['score']} ({CTX_STATE['whale'][b(S['whale']['score'])]})"
         f" · Định giá {S['value']['score']} ({CTX_STATE['value'][b(S['value']['score'])]})",
         f"• Tâm lý đám đông (Dow): <b>đang ở pha {html.escape(P['name'])}</b>" + (f" từ {P['since'][8:10]}/{P['since'][5:7]}" if P.get("since") else "")
         + (f"\n   Để sang pha {html.escape(P['names'][P['to']['next']][0])} cần: " + "; ".join(f"{html.escape(c['name'])} {html.escape(c['val'])} {'✅' if c['ok'] else '▫️'}" for c in P["to"]["conds"]) if P.get("to") else ""),
         f"• Dấu hiệu xu hướng đổi chiều đi lên: <b>{C['n_ok']}/3</b>" + "".join(f"\n   {'✅ đã đạt' if x['ok'] else '▫️ chưa đạt'}: {html.escape(x['name'])} ({html.escape(str(x.get('now', '')))})" for x in C["signals"])]
    EX = C.get("exit") or {}
    if EX.get("active"):
        L.append(f"• Dấu hiệu thoát hàng: <b>{EX['k']}/4 · {html.escape(EX['level'])}</b>")
    return L


ZONES = [(20, "Sợ hãi cực độ"), (40, "Sợ hãi"), (60, "Trung tính"), (80, "Tham lam"), (101, "Tham lam cực độ")]


def zone(v: float) -> str:
    return next(n for lim, n in ZONES if v < lim)


def run(latest: dict) -> dict:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip(), os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    st = load_state()
    now = datetime.now(timezone.utc)
    vnow = now.astimezone(VN)
    vday = vnow.strftime("%Y-%m-%d")
    if st.get("day") != vday:
        st["day"], st["market_count"] = vday, 0
    st.setdefault("sent", {})
    st.setdefault("events", [])
    msgs: list[tuple[str, str]] = []     # (loại, nội dung)
    M = latest.get("market") or {}
    ci = (M.get("composite") or {}).get("value")
    url = page_url()
    rows = composite_rows()
    st.setdefault("bands", {})

    def recently(key: str, hours: float) -> bool:
        return time.time() - st["sent"].get(key, 0) < hours * 3600

    # 1) vùng cực đoan của chỉ số tâm lý tổng hợp cũ: đã tắt (trang Tổng quan nay dùng Bối cảnh thị trường)
    if False and ci is not None:
        prev = st["bands"].get("ci")
        b = ci_band(ci, prev)
        st["bands"]["ci"] = b
        if prev and b != prev:
            pi, bi = ORDER.index(prev), ORDER.index(b)
            if abs(bi - 2) > abs(pi - 2):
                head = f"⚠️ Tâm lý vào vùng <b>{BAND_NAME[b]}</b>: {ci}/100"
                tip = ("Vùng này thường gần các đáy ngắn hạn. Trader tâm lý chờ giá ngừng giảm rồi mới tính, không bắt dao rơi."
                       if b in ("xf", "f") else "Vùng này thường gần các đỉnh ngắn hạn. Trader tâm lý thường giảm đòn bẩy và chốt bớt.")
            else:
                head = f"ℹ️ Tâm lý rời vùng {BAND_NAME[prev]}, nay {ci}/100 ({zone(ci)})"
                tip = "Mức cực đoan đã dịu. Theo dõi xem giá có xác nhận hướng mới không."
            msgs.append(("market", f"{head}\n\n" + "\n".join(summary_lines(latest)) + f"\n\n{tip}"))

    # 2) thay đổi mạnh trong 24 giờ
    if False and ci is not None and rows:      # đã tắt cùng chỉ số tổng hợp cũ
        ref = [v for t, v in rows if t <= time.time() - 23 * 3600]
        if ref and abs(ci - ref[-1]) >= 15 and not recently("move", 12):
            d = ci - ref[-1]
            msgs.append(("market:move", f"{'📈' if d > 0 else '📉'} Tâm lý {'tăng' if d > 0 else 'giảm'} mạnh: {ref[-1]:.0f} → {ci} trong 24 giờ\n\n" + "\n".join(summary_lines(latest))))

    # 2b) giá BTC chạy mạnh: nói rõ đà đến từ đâu
    dv = ((M.get("drivers") or {}).get("windows") or {}).get("24")
    if dv and abs(dv["dp"]) >= 5 and not recently("drivers", 12):
        liq = (M.get("drivers") or {}).get("liq") or {}
        extra = f"\nThanh lý trên OKX ({liq.get('hours', 24):.0f} giờ): short {vn(liq.get('short', 0) / 1e6, 1)} triệu $, long {vn(liq.get('long', 0) / 1e6, 1)} triệu $." if liq else ""
        an = dv.get("analysis")
        if an:
            body = (f"{'🚀' if dv['dp'] > 0 else '🔻'} <b>{html.escape(an['title'])}</b> (24 giờ)\n\n{html.escape(an['verdict'])}\n\n<b>Kết luận:</b> {html.escape(an['assess'])}"
                    + ("\n\n<b>Theo dõi:</b>\n" + "\n".join("• " + html.escape(x) for x in an["watch"]) if an.get("watch") else ""))
            msgs.append(("market:drivers", body))
        else:
            msgs.append(("market:drivers", f"{'🚀' if dv['dp'] > 0 else '🔻'} BTC {vn(dv['dp'], 1, True)}% trong 24 giờ: <b>{html.escape(dv['label'])}</b>\n\n{html.escape(dv['why'])}\n"
                         f"Open interest {vn(dv['doi'], 1, True)}% · mua spot ròng {vn(dv['spot_btc'], 0, True) if dv.get('spot_btc') is not None else '–'} BTC (OKX) · Coinbase Premium {vn(dv['prem'], 3, True) if dv.get('prem') is not None else '–'}%{extra}"))

    # 2c) thanh lý dây chuyền: một giờ có tổng thanh lý BTC (7 sàn) vượt phân vị 99% của 30 ngày
    LA = M.get("liq_agg") or {}
    thr = max(LA["hour_p99"], 20e6) if LA.get("hour_p99") else 40e6
    cand = [x for x in (LA.get("series") or []) if x[0] / 1000 >= time.time() - 3 * 3600 and x[1] + x[2] >= thr]
    if cand and not recently("liq", 4):
        b = max(cand, key=lambda x: x[1] + x[2])
        if st.get("liq_bucket") != b[0]:
            side = "long" if b[1] >= b[2] else "short"
            v, other = (b[1], b[2]) if side == "long" else (b[2], b[1])
            t0 = datetime.fromtimestamp(b[0] / 1000, VN)
            pr = {p[0]: p[1] for p in ((M.get("drivers") or {}).get("series") or {}).get("price", [])}
            p0, p1 = pr.get(b[0]), pr.get(b[0] + 3600000) or (list(pr.values())[-1] if pr else None)
            mv = f" Giá BTC trong giờ đó: {vn((p1 / p0 - 1) * 100, 1, True)}% ({vn(p0)} → {vn(p1)})." if p0 and p1 else ""
            body = (f"💥 <b>Thanh lý dây chuyền BTC</b>: {side} bị thanh lý {musd(v)} trong giờ {t0:%H}:00–{(t0 + timedelta(hours=1)):%H}:00"
                    f" (phe kia {musd(other)}), gấp {vn((b[1] + b[2]) / LA['hour_p95'], 1) if LA.get('hour_p95') else '–'} lần một giờ sôi động thường gặp.{mv}\n\n"
                    + ("Long bị thanh lý dồn dập: giá bị đạp xuống bằng lệnh bán cưỡng bức. " if side == "long" else "Short bị thanh lý dồn dập: giá bị đẩy lên bằng lệnh mua cưỡng bức (short squeeze). "))
            hx = ((latest.get("history_test") or {}).get("liq_ext") or {}).get(side)
            if hx:
                body += (f"Lịch sử từ 2022 ({hx['n']} ngày {side} bị thanh lý cực lớn): BTC 7 ngày sau tăng ở {hx['up7']}% số lần, trung vị {vn(hx['med7'], 1, True)}%"
                         f" (mọi ngày khoảng 52%).")
            W = (M.get("hl_whales") or {}).get("BTC") or {}
            c = W.get("near_long" if side == "long" else "near_short")
            if c and c["usd"] >= 5e6:
                body += f"\nCá voi Hyperliquid: còn {musd(c['usd'])} {side} sẽ bị thanh lý nếu giá {'xuống' if side == 'long' else 'lên'} {vn(c['from'])}–{vn(c['to'])}."
            msgs.append(("market:liq", body))
            st["liq_bucket"] = b[0]

    # 2d) dòng tiền ETF BTC: phiên mới có rút/vào rất mạnh, hoặc chuỗi cùng chiều đạt 5 phiên
    EF = latest.get("etf") or {}
    E, EH = EF.get("summary"), EF.get("hist") or {}
    if E and st.get("etf_day") != E["date"]:
        first = "etf_day" not in st
        st["etf_day"] = E["date"]
        big = EH.get("big_thr") is not None and E["flow"] <= EH["big_thr"]
        streak5 = E["streak"]["n"] == 5
        if not first and (big or streak5):
            out = E["flow"] < 0 if big else E["streak"]["sign"] < 0
            body = f"{'🏦🔻' if out else '🏦🟢'} <b>Dòng tiền ETF BTC</b>: {etf_line(latest)}."
            if E.get("top"):
                body += "\nĐóng góp lớn nhất: " + ", ".join(f"{k} {mflow(v)}" for k, v in E["top"]) + "."
            hx = EH.get("big_out" if big else ("out" if out else "in"))
            if hx and hx.get("d7"):
                what = f"phiên rút từ {mflow(EH['big_thr'])}" if big else f"chuỗi {EH.get('streak_n', 4)} phiên {'rút' if out else 'vào'} liền"
                body += (f"\n\nLịch sử từ 2024 ({hx['d7']['n']} lần có {what}): BTC 7 ngày sau tăng ở {hx['d7']['up']}% số lần, trung vị {vn(hx['d7']['med'], 1, True)}%"
                         + (f"; 30 ngày sau tăng {hx['d30']['up']}%, trung vị {vn(hx['d30']['med'], 1, True)}%" if hx.get("d30") else "")
                         + (f" (mọi ngày: 7 ngày tăng {EH['base']['d7']['up']}%)." if EH.get("base") else "."))
            msgs.append(("market:etf", body))

    # 3) funding bất thường
    fd = M.get("funding")
    if False and fd:                           # đã tắt: cảnh báo lẻ, funding nằm trong tab Cá mập & phái sinh
        prev = st["bands"].get("funding")
        b = fund_band(fd["pct"], prev)
        st["bands"]["funding"] = b
        if prev and b != prev and b != "n":
            txt = ("Phe long đang rất đông và trả phí cao. Nếu giá giảm, các lệnh long dễ bị thanh lý dây chuyền."
                   if b == "hi" else "Phe short đang rất đông. Nếu giá tăng, short có thể bị ép mua lại (short squeeze).")
            msgs.append(("market:funding", f"⚠️ Funding BTC ở phân vị <b>{vn(fd['pct'])}%</b> của 90 ngày ({vn(fd['last'] * 100, 4, True)}% mỗi 8 giờ, {fd['src']})\n\n{txt}"))

    # 3b) Bối cảnh thị trường: một dấu hiệu đổi chiều bật/tắt, hoặc chuyển pha tâm lý (số tính mỗi sáng)
    C = load_ctx()
    if C:
        old = st.get("ctx") or {}
        now_sig = {x["key"]: bool(x["ok"]) for x in C["signals"]}
        now_ph = C["phase"]["key"]
        if old and old.get("asof") != C["asof"]:
            ch = []
            for x in C["signals"]:
                if x["key"] in old.get("sig", {}) and old["sig"][x["key"]] != now_sig[x["key"]]:
                    ch.append(f"{'✅ Bật' if now_sig[x['key']] else '↩️ Tắt'}: <b>{html.escape(x['name'])}</b> ({html.escape(x['now'])})")
            if old.get("phase") and old["phase"] != now_ph:
                pn = C["phase"]["names"]
                ch.append(f"🔄 Tâm lý đám đông chuyển pha: {html.escape(pn[old['phase']][0])} → <b>{html.escape(pn[now_ph][0])}</b>. {html.escape(pn[now_ph][1])}")
            EX = C.get("exit") or {}
            ok_, k_ = int(old.get("exk", 0)), int(EX.get("k", 0))
            if EX.get("active") and min(k_, 2) > min(ok_, 2) and k_ >= 1:
                on = [c["name"] for c in EX.get("cond", []) if c.get("ok")]
                lv = (EX.get("levels") or {}).get("2" if k_ >= 2 else "1") or {}
                ch.append(f"{'🔴' if k_ >= 2 else '🟠'} Dấu hiệu thoát hàng: <b>{k_}/4 · {html.escape(EX.get('level', ''))}</b> ({html.escape(', '.join(on).lower())})."
                          + (f" Lịch sử ở mức này: {lv['up90']}% số lần giá cao hơn sau 3 tháng, trung vị {vn(lv['med90'], 0, True)}%." if lv.get("up90") is not None else "")
                          + " Chốt dần khi phân tích kỹ thuật cũng báo bán.")
            if ch:
                msgs.append(("ctx", "🧭 <b>Bối cảnh thị trường thay đổi</b>\n" + "\n".join(ch) + "\n\n" + "\n".join(ctx_lines(C))))
        U = C.get("usd") or {}
        if U.get("key") and old.get("usd") and old.get("usd") != U["key"] and old.get("asof") != C["asof"]:
            r = next((x for x in U["rows"] if x["key"] == U["key"]), {})
            stat = f" Lịch sử từ 2015: {r['up_all']}% số lần BTC cao hơn sau 90 ngày (từ 2022: {r['up_b']}%)." if r.get("up_all") is not None else ""
            head = {"dn3": "💵 <b>Gió thuận từ đô la</b>: USD giảm mạnh", "up3": "💵 <b>Đô la siết thanh khoản</b>: USD tăng mạnh",
                    }.get(U["key"], "💵 Đô la Mỹ chuyển nhóm")
            msgs.append(("ctx:usd", f"{head} ({vn(U['c3m'], 1, True)}% trong 3 tháng, nhóm “{html.escape(r.get('name', ''))}”).{stat}"
                         + (" Bằng chứng mạnh nhất trong các nhóm USD." if U["key"] == "dn3" else " Bằng chứng yếu hơn chiều USD giảm." if U["key"] == "up3" else "")))
        st["ctx"] = {"usd": U.get("key"), "asof": C["asof"], "sig": now_sig, "phase": now_ph, "exk": int((C.get("exit") or {}).get("k", 0)) if (C.get("exit") or {}).get("active") else 0}

    # 3b2) kỳ vọng lãi suất Fed (SoSoValue): đổi nhóm cho cùng cuộc họp tới, hoặc lãi suất kỳ vọng sau 1 năm lệch từ 0,25 điểm %
    try:
        SJ = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "soso.json"), encoding="utf-8")).get("fed") or {}
    except (OSError, ValueError):
        SJ = {}
    ms = SJ.get("meetings") or []
    if ms and ms[0].get("hike") is not None:
        n, old = ms[0], st.get("fed") or {}
        b = fed_band(n)
        end = (SJ.get("hist") or [[None] * 6])[-1]
        exp_end, end_d = end[4], end[5]
        lines = []
        if old.get("d") == n["d"] and old.get("band") and old["band"] != b:
            up = FED_ORD.index(b) > FED_ORD.index(old["band"])
            lines.append(f"Họp {n['d'][8:10]}/{n['d'][5:7]}: từ “{FED_BAND[old['band']]}” sang <b>“{FED_BAND[b]}”</b> "
                         f"(tăng {vn(n['hike'])}%, giữ {vn(n['hold'])}%, giảm {vn(n['cut'])}%).")
        ref = old.get("exp_end")
        if ref is not None and exp_end is not None and abs(exp_end - ref) >= 25:
            lines.append(f"Lãi suất kỳ vọng đến {end_d[8:10]}/{end_d[5:7]}/{end_d[:4]}: {vn(ref / 100, 2)}% → <b>{vn(exp_end / 100, 2)}%</b> "
                         f"({'thêm' if exp_end > ref else 'bớt'} khoảng {vn(abs(exp_end - ref) / 25, 1)} lần thay đổi 0,25%).")
            up = exp_end > ref
        if lines:
            msgs.append(("ctx:fed", ("🏦 <b>Kỳ vọng lãi suất Fed nghiêng về thắt chặt hơn</b>" if up else "🏦 <b>Kỳ vọng lãi suất Fed dịu đi</b>") + "\n"
                         + "\n".join(lines) + ("\nLãi suất kỳ vọng cao hơn thường bất lợi cho BTC." if up
                                                else "\nKỳ vọng thắt chặt giảm thường là tin tốt cho BTC, kể cả khi Fed vẫn tăng lãi suất.")))
        if ref is not None and exp_end is not None and abs(exp_end - ref) >= 25:
            ref = exp_end
        st["fed"] = {"d": n["d"], "band": b, "exp_end": exp_end if ref is None else ref}

    # 3b3) pha dòng tiền (BTC → ETH → altcoin → meme): báo khi một pha bật lại sau ít nhất 30 ngày tắt
    PHS = (latest.get("phases") or {}).get("ph") or []
    if PHS:
        old = st.get("phases") or {}
        on_now = [p["name"] for p in PHS if p["on"]]
        for p in PHS:
            k = str(p["k"])
            prev = old.get(k)
            if p["on"] and prev is not None and (not prev or (datetime.strptime(latest["phases"]["asof"], "%Y-%m-%d") - datetime.strptime(prev, "%Y-%m-%d")).days > 30):
                tip = {1: "Thường là bước đầu của một đợt tăng; altcoin hay theo sau, nhưng không phải lần nào cũng vậy.",
                       2: "Tiền bắt đầu lan sang ETH.",
                       3: "Tiền lan rộng sang altcoin lớn và vừa.",
                       4: ("⚠️ Giai đoạn cuối: meme bùng nổ khi BTC còn gần đỉnh 1 năm. Từ 2020, cả 6 lần như vậy BTC lập đỉnh trong 12–149 ngày sau "
                           "rồi giảm 19–48% từ đỉnh đó. Cần rất cẩn thận với đòn bẩy và cân nhắc chốt bớt khi có dấu hiệu thoát hàng."
                           if latest["phases"].get("late") else "Meme bùng nổ khi BTC còn xa đỉnh: các lần như vậy (2020, 2022) không phải đỉnh chu kỳ."),
                       5: ("Giá giảm mạnh, altcoin giảm theo. 9 đợt trước (từ 2021): 6 lần giá 90 ngày sau cao hơn; 3 lần còn giảm tiếp, "
                           "nặng nhất 12/2021 và 11/2025 (thêm 37–42%) vì đó là đầu thị trường giá xuống.")}.get(p["k"], "")
                rel = (f", altcoin 30 ngày {vn(p['rel'], 0, True)}%" if p["k"] == 5 else f", hơn BTC {vn(p['rel'], 0, True)} điểm %") if p["k"] > 1 and p.get("rel") is not None else f", hơn altcoin {vn(p['rel'], 0, True)} điểm %" if p.get("rel") is not None else ""
                msgs.append(("ctx:phase", f"🌊 <b>Pha {p['k']}: {html.escape(p['name'])}</b> vừa bật ({'BTC so với đỉnh 90 ngày' if p['k'] == 5 else '30 ngày'} {vn(p['v'], 0, True)}%{rel}).\n{tip}"
                             + (f"\nĐang bật: {', '.join(html.escape(x) for x in on_now)}." if len(on_now) > 1 else "")))
        st["phases"] = {str(p["k"]): (latest["phases"]["asof"] if p["on"] else (old.get(str(p["k"])) or p.get("last_on") or "")) for p in PHS}

    # 3b4) Chứng khoán Mỹ và crypto: luật chơi mới đạt điều kiện; Nasdaq vào vùng giảm sâu; chênh lệch trái phiếu rủi ro cao vượt mốc
    try:
        UC = json.load(open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "context.json"), encoding="utf-8")).get("us") or {}
    except (OSError, ValueError):
        UC = {}
    if UC.get("ndx") or UC.get("tok"):
        o = st.get("us") or {}
        N, Hy = UC.get("ndx") or {}, UC.get("hy") or {}
        zone = lambda dd: 2 if dd is not None and dd <= -20 else 1 if dd is not None and dd <= -10 else 0  # noqa: E731
        hz = lambda v: 2 if v is not None and v >= 7 else 1 if v is not None and v >= 5 else 0  # noqa: E731
        cur = {"l1": bool(UC.get("l1")), "l2": bool(UC.get("l2")), "dz": zone(N.get("dd")), "hz": hz(Hy.get("v"))}
        if o:
            L_ = []
            if cur["l1"] and not o.get("l1"):
                L_.append(f"• Cổ phiếu Mỹ trên chuỗi đã vượt {vn(UC['th']['l1'])}% vốn hoá crypto ({vn((UC.get('tok') or {}).get('share'), 2)}%).")
            if cur["l2"] and not o.get("l2"):
                L_.append(f"• BTC đã gắn chặt với Nasdaq: tương quan 90 ngày {vn((UC.get('corr') or {}).get('now'), 2)}, giữ từ 30 ngày.")
            if cur["dz"] > o.get("dz", 0):
                L_.append(f"• Nasdaq {vn(N['dd'], 1, True)}% từ đỉnh: {'thị trường giá xuống' if cur['dz'] == 2 else 'điều chỉnh'}.")
            if cur["hz"] > o.get("hz", 0):
                L_.append(f"• Chênh lệch trái phiếu rủi ro cao {vn(Hy['v'], 2)}%: {'khủng hoảng tín dụng' if cur['hz'] == 2 else 'căng thẳng tín dụng'}; BTC thường bị bán mạnh trong giai đoạn này.")
            elif cur["hz"] < o.get("hz", 0):
                L_.append(f"• Chênh lệch trái phiếu rủi ro cao giảm về {vn(Hy['v'], 2)}%: căng thẳng tín dụng dịu đi.")
            if L_:
                msgs.append(("ctx:us", "🇺🇸 <b>Chứng khoán Mỹ và crypto</b>\n" + "\n".join(L_) + (f"\nTrạng thái: {html.escape(UC.get('state') or '')}." if UC.get("state") else "")))
        st["us"] = cur

    # 3c) sự kiện crypto / luật lệ nhập tay (data/events_manual.json): nhắc trước 3 ngày, mỗi sự kiện một lần
    for e in manual_events():
        dd = (datetime.strptime(e["date"], "%Y-%m-%d").date() - vnow.date()).days
        key = f"evm|{e['date']}|{e['title']}"
        if 0 <= dd <= 3 and key not in st["events"]:
            st["events"].append(key)
            msgs.append(("event", f"📌 <b>{html.escape(e['title'])}</b> · {e['date'][8:10]}/{e['date'][5:7]}" + (f" ({html.escape(e['time'])})" if e.get("time") else "")
                         + (f", còn {dd} ngày" if dd else ", hôm nay") + (f"\n{html.escape(e['note'])}" if e.get("note") else "")))

    # 3e) đáo hạn quyền chọn lớn: đáo hạn quý nhắc trước 2 ngày, đáo hạn tháng từ 3 tỷ $ nhắc trước 1 ngày
    MW = load_mw()
    for e in (MW.get("cal") or {}).get("expiries", []):
        dd = (datetime.strptime(e["date"], "%Y-%m-%d").date() - vnow.date()).days
        big = e.get("kind") == "quarter" or ((e.get("btc") or {}).get("usd") or 0) >= 3e9
        key = f"exp|{e['date']}"
        if big and 0 <= dd <= (2 if e.get("kind") == "quarter" else 1) and key not in st["events"]:
            st["events"].append(key)
            msgs.append(("event", f"📅 <b>Sắp {html.escape(expiry_text(e))}</b>" + (f", còn {dd} ngày" if dd else ", hôm nay")
                         + ". Quanh kỳ đáo hạn lớn giá thường biến động mạnh hơn."))

    # 3d) tin thử khi bấm chạy tay với tuỳ chọn "Gửi tin Telegram thử"
    if os.environ.get("TELEGRAM_TEST", "").lower() == "true" and C:
        msgs.append(("test", "🧪 <b>Tin thử</b> (bấm chạy tay). Khi bối cảnh đổi, tin sẽ trông như sau:\n\n🧭 <b>Bối cảnh thị trường thay đổi</b>\n"
                     "✅ Bật: <b>Vĩ mô vượt 40</b> (ví dụ)\n🔄 Tâm lý đám đông chuyển pha: Hoảng loạn → <b>Chán nản</b> (ví dụ)\n\nSố thật hôm nay:\n" + "\n".join(ctx_lines(C))))

    # 4) sự kiện vĩ mô cấp 1 trong 3 giờ tới
    try:
        cal = calendar()
    except Exception:  # noqa: BLE001
        cal = []
    soon = [e for e in cal if timedelta(0) < e["t"] - now <= timedelta(hours=3)]
    new_ev = [e for e in soon if f"{e['en']}|{e['t'].isoformat()}" not in st["events"]]
    if new_ev:
        lines = []
        for e in new_ev:
            st["events"].append(f"{e['en']}|{e['t'].isoformat()}")
            mins = int((e["t"] - now).total_seconds() // 60)
            extra = " · ".join(x for x in (f"dự báo {e['forecast']}" if e["forecast"] else "", f"kỳ trước {e['previous']}" if e["previous"] else "") if x)
            lines.append(f"• <b>{e['vi']}</b> lúc {e['t'].astimezone(VN):%H:%M} (còn {" ".join(x for x in (f"{mins // 60} giờ" if mins >= 60 else "", f"{mins % 60} phút" if mins % 60 or mins < 60 else "") if x)})" + (f"\n   {html.escape(extra)}" if extra else ""))
        msgs.append(("event", "🗓 Sắp có số liệu vĩ mô quan trọng của Mỹ:\n" + "\n".join(lines) + "\n\nBiến động BTC thường tăng mạnh vài phút quanh giờ công bố; cẩn thận với đòn bẩy và lệnh dừng lỗ quá sát."))
    st["events"] = st["events"][-60:]

    # 5) bộ thu thập thiếu dữ liệu
    issues = []
    if (latest.get("kept_count") or 0) < 40:
        issues.append(f"chỉ giữ được {latest.get('kept_count', 0)} bài")
    Cx = load_ctx()
    if Cx and Cx.get("asof"):
        age = (now.date() - datetime.strptime(Cx["asof"], "%Y-%m-%d").date()).days
        if age >= 3:
            issues.append(f"phần Bối cảnh thị trường chưa tính lại {age} ngày")
        miss = [x for g in Cx.get("scores", {}).values() for x in (g.get("stale") or [])]
        if miss:
            issues.append("thiếu số liệu mới: " + ", ".join(miss))
    mac = latest.get("macro") or {}
    if mac.get("error") or (mac.get("have") is not None and mac["have"] < 6):
        issues.append("thiếu nhiều số liệu vĩ mô")
    if issues and not recently("health", 24):
        msgs.append(("health", "🔧 Bộ thu thập đang thiếu dữ liệu: " + "; ".join(issues) + ". Trang vẫn chạy nhưng kém đầy đủ. Nhắn Claude kèm ảnh chụp trang nếu kéo dài."))

    # 6) bản tin buổi sáng
    if vnow.hour >= 7 and st.get("brief_day") != vday:
        L = [f"☀️ <b>Bản tin thị trường {vnow:%d/%m}</b>"]
        PHs = latest.get("phases") or {}
        if M.get("btc"):
            L.append(f"BTC {vn(M['btc']['price'])} $" + (f" (24h {vn(M['btc']['ch24'], 1, True)}%)" if M["btc"].get("ch24") is not None else "")
                     + (f" · thấp hơn đỉnh 1 năm {vn(abs(PHs['btc_off_hi']))}%" if PHs.get("btc_off_hi") is not None and PHs["btc_off_hi"] < 0 else ""))
        if C:
            H = C["horizons"]
            L.append(f"\n<b>Kết luận</b> (số liệu đến {C['asof'][8:10]}/{C['asof'][5:7]})")
            L.append(f"• 1–3 tháng tới: <b>{html.escape(H['short']['label'])}</b>" + (f". {html.escape(H['short']['stat'])}" if H["short"].get("stat") else ""))
            L.append(f"• 1–2 năm tới: <b>{html.escape(H['long']['label'])}</b>" + (f". {html.escape(H['long']['stat'])}" if H["long"].get("stat") else ""))
            L.append("")
            L += brief_groups(latest, C)
            P = C["phase"]
            L.append("\n<b>Điều kiện để thị trường đổi trạng thái</b>")
            if P.get("to"):
                L.append(f"• Tâm lý sang pha {html.escape(P['names'][P['to']['next']][0])}: " + "; ".join(f"{html.escape(c['name'])} {html.escape(c['val'])} {'✅' if c['ok'] else '▫️'}" for c in P["to"]["conds"]))
            L.append(f"• Dấu hiệu đảo chiều lên: <b>{C['n_ok']}/3</b>" + "".join(f"\n   {'✅' if x['ok'] else '▫️'} {html.escape(x['name'])} ({html.escape(str(x.get('now', '')))})" for x in C["signals"]))
            late = any(p.get("k") == 4 and p.get("on") for p in PHs.get("ph") or []) and PHs.get("late")
            L.append("• Cảnh báo đỉnh (meme bùng nổ khi BTC gần đỉnh): " + ("<b>⚠️ đang bật</b>" if late else "chưa bật"))
            EX = C.get("exit") or {}
            if EX.get("active"):
                L.append(f"• Dấu hiệu chốt lời: <b>{EX['k']}/4 · {html.escape(EX['level'])}</b>")
        L.append("")
        for e in (load_mw().get("cal") or {}).get("expiries", []):
            if 0 <= (datetime.strptime(e["date"], "%Y-%m-%d").date() - vnow.date()).days <= 3:
                L.append("• Sắp " + html.escape(expiry_text(e)))
        soon_m = [e for e in manual_events() if 0 <= (datetime.strptime(e["date"], "%Y-%m-%d").date() - vnow.date()).days <= 7]
        if soon_m:
            L.append("• Sự kiện crypto sắp tới: " + "; ".join(f"{html.escape(e['title'])} ({e['date'][8:10]}/{e['date'][5:7]})" for e in soon_m))
        today = [e for e in cal if e["t"].astimezone(VN).strftime("%Y-%m-%d") == vday and e["t"] > now]
        if today:
            L.append("\nSự kiện cấp 1 hôm nay: " + "; ".join(f"{e['vi']} lúc {e['t'].astimezone(VN):%H:%M}" for e in today))
        msgs.append(("brief", "\n".join(L)))

    if token and chat and not st.get("welcomed"):
        msgs.insert(0, ("welcome", "✅ Đã kết nối cảnh báo của Sentiment Analysis.\nBạn sẽ nhận: bản tin mỗi sáng (khoảng 7–8 giờ), báo khi bối cảnh thị trường đổi (dấu hiệu đổi chiều bật/tắt, chuyển pha tâm lý), thanh lý dây chuyền, dòng tiền ETF bất thường, và nhắc trước các số liệu vĩ mô lớn của Mỹ."))

    status = {"configured": bool(token and chat), "sent": [], "skipped": []}
    for kind, text in msgs:
        key = kind.split(":")[-1]
        if kind.startswith("market"):
            if st["market_count"] >= MAX_MARKET_PER_DAY:
                status["skipped"].append(key)
                continue
        if url and kind != "welcome":
            text += f"\n\n<a href=\"{url}\">Mở trang</a>"
        if not (token and chat):
            status["skipped"].append(key)
            continue
        try:
            send(token, chat, text)
            status["sent"].append(key)
            st["sent"][key] = time.time()
            if kind.startswith("market"):
                st["market_count"] += 1
            if kind == "brief":
                st["brief_day"] = vday
            if kind == "welcome":
                st["welcomed"] = True
            time.sleep(1)
        except Exception as ex:  # noqa: BLE001
            status["error"] = str(ex)[:100]
    if not (token and chat) and any(k == "brief" for k, _ in msgs):
        st["brief_day"] = vday   # chưa cài Telegram thì thôi, không dồn bản tin
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(st, f, ensure_ascii=False, indent=1)
    print("Cảnh báo:", status)
    return status
