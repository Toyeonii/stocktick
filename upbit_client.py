"""업비트 코인 시세 (공개 시세 API만 사용: 키 필요 없음, 읽기 전용).
코드는 앱 안에서 "CR.KRW-BTC" 형식 (미국 종목의 "US.NVDA"처럼 앞에 CR.). 원화(KRW) 마켓만 지원.
데모 모드(STOCKTICK_MOCK=1)는 외부에 접속하지 않고 가짜 시세를 만듦."""
import base64
import calendar
import hashlib
import hmac
import json
import math
import os
import random
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from paths import app_path

MOCK = os.environ.get("STOCKTICK_MOCK", "").strip() == "1"
BASE = "https://api.upbit.com/v1"
KST = timezone(timedelta(hours=9))

QUOTE_TTL = 2.0       # 시세 캐시 (초). 화면이 2초마다 요청해도 업비트에는 마켓 묶음으로 한 번만
MARKET_TTL = 6 * 3600  # 마켓 목록 캐시
_lock = threading.Lock()
_quote_cache = {}      # market -> (fetched_at, data)
_market_cache = {"at": 0, "list": []}
_session = None

# 데모/조회 실패 때 쓰는 내장 목록 (마켓, 한글 이름, 영문 이름)
FALLBACK = [
    ("KRW-BTC", "비트코인", "Bitcoin"), ("KRW-ETH", "이더리움", "Ethereum"), ("KRW-XRP", "리플", "XRP"),
    ("KRW-SOL", "솔라나", "Solana"), ("KRW-DOGE", "도지코인", "Dogecoin"), ("KRW-ADA", "에이다", "Cardano"),
    ("KRW-USDT", "테더", "Tether"), ("KRW-TRX", "트론", "TRON"), ("KRW-LINK", "체인링크", "Chainlink"),
    ("KRW-AVAX", "아발란체", "Avalanche"), ("KRW-SUI", "수이", "Sui"), ("KRW-SHIB", "시바이누", "Shiba Inu"),
]
_MOCK_BASE = {"KRW-BTC": 59972000, "KRW-ETH": 4100000, "KRW-XRP": 3150, "KRW-SOL": 215000, "KRW-DOGE": 380,
              "KRW-ADA": 1120, "KRW-USDT": 1465, "KRW-TRX": 410, "KRW-LINK": 32000, "KRW-AVAX": 58000,
              "KRW-SUI": 4300, "KRW-SHIB": 0.0312}


def is_coin(code):
    return isinstance(code, str) and code.startswith("CR.")


def market_of(code):
    return code[3:]


def _http():
    global _session
    if _session is None:
        import requests
        _session = requests.Session()
        _session.headers.update({"Accept": "application/json", "User-Agent": "StockTick/1.0"})
    return _session


def _get(path, params=None):
    r = _http().get(BASE + path, params=params, timeout=6)
    if r.status_code == 429:
        raise RuntimeError("업비트가 요청이 많다고 잠시 막았어요 (429). 잠시 후 다시 시도해 주세요.")
    r.raise_for_status()
    return r.json()


# ---------- 마켓 목록 · 검색 ----------
def markets():
    """원화 마켓 목록 [{market, name, en}]. 6시간 캐시, 실패하면 내장 목록"""
    now = time.time()
    with _lock:
        if _market_cache["list"] and now - _market_cache["at"] < MARKET_TTL:
            return _market_cache["list"]
    out = []
    if not MOCK:
        try:
            for m in _get("/market/all", {"is_details": "false"}):
                if str(m.get("market", "")).startswith("KRW-"):
                    out.append({"market": m["market"], "name": m.get("korean_name") or m["market"][4:], "en": m.get("english_name") or ""})
        except Exception as e:
            print(f"[업비트] 마켓 목록 조회 실패: {type(e).__name__}: {e}", flush=True)
    if not out:
        out = [{"market": m, "name": n, "en": e} for m, n, e in FALLBACK]
    with _lock:
        _market_cache.update(at=now if len(out) > len(FALLBACK) or MOCK else now - MARKET_TTL + 60, list=out)   # 내장 목록이면 1분 뒤 다시 시도
    return out


def name_of(market):
    for m in markets():
        if m["market"] == market:
            return m["name"]
    return market[4:]


def search(q, limit=6):
    """이름(한글·영문)이나 심볼로 검색 -> [{name, code, market}]"""
    nq = q.replace(" ", "").upper()
    if not nq:
        return []
    ranked = []
    for m in markets():
        sym = m["market"][4:].upper()
        nm, en = m["name"].replace(" ", "").upper(), m["en"].replace(" ", "").upper()
        if nq in (sym, nm, en) or q.upper() == m["market"]:
            r = 0
        elif nm.startswith(nq) or en.startswith(nq) or sym.startswith(nq):
            r = 1
        elif nq in nm or nq in en:
            r = 2
        else:
            continue
        ranked.append((r, len(nm), {"name": m["name"], "code": "CR." + m["market"], "market": "코인"}))
    ranked.sort(key=lambda x: (x[0], x[1]))
    return [x[2] for x in ranked[:limit]]


# ---------- 현재가 ----------
def _mock_price(market, t=None):
    t = time.time() if t is None else t
    base = _MOCK_BASE.get(market, 1000)
    seed = int(hashlib.md5(market.encode()).hexdigest()[:6], 16)
    wob = math.sin(t / 37 + seed) * 0.004 + math.sin(t / 311 + seed * 3) * 0.012
    return _round_tick(base * (1 + wob))


_TICKS = ((2e6, 1000), (1e6, 500), (5e5, 100), (1e5, 50), (1e4, 10), (1e3, 1), (100, 0.1), (10, 0.01), (1, 0.001), (0.1, 0.0001))


def _tick_size(p):
    for lim, step in _TICKS:
        if p >= lim:
            return step
    return 0.00001


def _round_tick(p):
    """업비트 호가 단위에 가깝게 반올림 (표시용)"""
    step = _tick_size(p)
    return round(round(p / step) * step, 6)


def _mock_quote(market):
    p = _mock_price(market)
    prev = _mock_price(market, time.time() - 86400 * 0.37)
    base = _MOCK_BASE.get(market, 1000)
    lo, hi = min(p, prev, base) * 0.995, max(p, prev, base) * 1.006
    ch = p - prev
    return {"price": p, "change": ch, "rate": ch / prev * 100 if prev else 0, "open": prev, "high": hi, "low": lo,
            "volume": round(abs(math.sin(base)) * 5000 + 300, 3), "amount": round(p * 4000), "high52": max(p, base) * 1.4, "low52": min(p, base) * 0.45, "high52_date": "2025-03-14", "low52_date": "2026-01-09", "sign": "2" if ch > 0 else "5" if ch < 0 else "3"}


def _conv(d):
    """업비트 ticker 1건 -> 앱 시세 형식"""
    chg = float(d.get("signed_change_price") or 0)
    return {"price": float(d["trade_price"]), "change": chg, "rate": float(d.get("signed_change_rate") or 0) * 100,
            "open": float(d.get("opening_price") or 0), "high": float(d.get("high_price") or 0), "low": float(d.get("low_price") or 0),
            "volume": float(d.get("acc_trade_volume_24h") or 0), "amount": float(d.get("acc_trade_price_24h") or 0),
            "sign": "2" if chg > 0 else "5" if chg < 0 else "3",
            "high52": float(d.get("highest_52_week_price") or 0), "low52": float(d.get("lowest_52_week_price") or 0),
            "high52_date": str(d.get("highest_52_week_date") or ""), "low52_date": str(d.get("lowest_52_week_date") or "")}


def get_quotes(codes):
    """["CR.KRW-BTC", ...] -> {code: 시세 dict}. 못 받은 코인은 빠짐 (실패하면 직전 값을 유지)"""
    mk = [market_of(c) for c in codes if is_coin(c)]
    now = time.time()
    out, need = {}, []
    with _lock:
        for m in mk:
            c = _quote_cache.get(m)
            if c and now - c[0] < QUOTE_TTL:
                out["CR." + m] = c[1]
            else:
                need.append(m)
    if need:
        got = {}
        if MOCK:
            got = {m: _mock_quote(m) for m in need}
        else:
            try:
                for i in range(0, len(need), 100):   # 한 번에 여러 마켓 (넉넉히 100개씩)
                    for d in _get("/ticker", {"markets": ",".join(need[i:i + 100])}):
                        got[d["market"]] = _conv(d)
            except Exception as e:
                print(f"[업비트] 시세 조회 실패: {type(e).__name__}: {e}", flush=True)
        with _lock:
            for m in need:
                if m in got:
                    _quote_cache[m] = (now, got[m])
                    out["CR." + m] = got[m]
                elif m in _quote_cache:
                    out["CR." + m] = _quote_cache[m][1]   # 이번에 실패하면 직전 값
    return out


# ---------- 기간별 시세 (캔들) ----------
_PATH = {"D": "/candles/days", "W": "/candles/weeks", "M": "/candles/months", "Y": "/candles/months"}


def _day(s):   # "2026-12-06T09:00:00" -> "2026-12-06"
    return str(s)[:10]


def _mock_bars(market, start, end, period):
    """가짜 캔들: 마켓마다 고정된 난수열 (같은 마켓은 항상 같은 모양)"""
    d0 = datetime.strptime(start, "%Y%m%d"); d1 = datetime.strptime(end, "%Y%m%d")
    rnd = random.Random(int(hashlib.md5(market.encode()).hexdigest()[:8], 16))
    base = _MOCK_BASE.get(market, 1000)
    first = datetime(2018, 1, 1)
    days = (datetime.now() - first).days
    p, series = base * 0.15, []
    for i in range(days + 1):
        p *= 1 + rnd.gauss(0.0008, 0.035)
        series.append(p)
    scale = base / series[-1]
    bars = []
    for i, c in enumerate(series):
        d = first + timedelta(days=i)
        c *= scale; o = (series[i - 1] * scale) if i else c
        hi = max(o, c) * (1 + abs(rnd.gauss(0, 0.012))); lo = min(o, c) * (1 - abs(rnd.gauss(0, 0.012)))
        bars.append({"time": d.strftime("%Y-%m-%d"), "open": _round_tick(o), "high": _round_tick(hi), "low": _round_tick(lo),
                     "close": _round_tick(c), "volume": round(rnd.uniform(500, 9000), 3)})
    if period != "D":
        bars = _agg(bars, period)
    return [b for b in bars if start <= b["time"].replace("-", "") <= end]


def _agg(bars, period):
    """일봉 -> 주(월요일 시작)·월·연봉으로 묶음 (오래된 순)"""
    out, key = {}, None
    for b in bars:
        d = datetime.strptime(b["time"], "%Y-%m-%d")
        k = (d - timedelta(days=d.weekday())).strftime("%Y-%m-%d") if period == "W" else d.strftime("%Y-%m-01") if period == "M" else d.strftime("%Y-01-01")
        a = out.get(k)
        if not a:
            out[k] = {**b, "time": k}
        else:
            a["high"] = max(a["high"], b["high"]); a["low"] = min(a["low"], b["low"]); a["close"] = b["close"]; a["volume"] += b["volume"]
    return [out[k] for k in sorted(out)]


def _year_from_months(bars):
    years = {}
    for b in bars:
        y = b["time"][:4]
        a = years.get(y)
        if not a:
            years[y] = {**b, "time": y + "-01-01"}
        else:
            a["high"] = max(a["high"], b["high"]); a["low"] = min(a["low"], b["low"]); a["close"] = b["close"]; a["volume"] += b["volume"]
    return [years[k] for k in sorted(years)]


def get_history(code, start, end, period="D"):
    """기간별 시세 {"bars": [{time(YYYY-MM-DD), open, high, low, close, volume}, ...]} (오래된 순). start·end는 YYYYMMDD"""
    market = market_of(code)
    if MOCK:
        return {"bars": _mock_bars(market, start, end, "M" if period == "Y" else period) if period != "Y" else _year_from_months(_mock_bars(market, "20000101", end, "M"))}
    start_d = f"{start[:4]}-{start[4:6]}-{start[6:]}"
    if period == "Y":
        start_d = "2000-01-01"   # 연봉은 월봉을 묶어서 만들므로 처음부터
    to = datetime.strptime(end, "%Y%m%d") + timedelta(days=1)
    to_s = to.strftime("%Y-%m-%dT00:00:00+09:00")
    rows, pages = [], 0
    while pages < 40:   # 200개씩 거슬러 올라감 (일봉 8000개 ≈ 22년이면 충분)
        pages += 1
        part = _get(_PATH[period], {"market": market, "count": 200, "to": to_s})
        if not part:
            break
        rows += part
        oldest = part[-1]["candle_date_time_kst"]
        if len(part) < 200 or _day(oldest) <= start_d:
            break
        to_s = oldest + "+09:00"   # 가장 오래된 캔들의 시작 시각 (그 캔들은 포함하지 않고 그 이전부터)
    bars = [{"time": _day(r["candle_date_time_kst"]), "open": r["opening_price"], "high": r["high_price"], "low": r["low_price"],
             "close": r["trade_price"], "volume": r["candle_acc_trade_volume"]} for r in rows]
    bars = sorted({b["time"]: b for b in bars}.values(), key=lambda b: b["time"])
    if period == "Y":
        bars = _year_from_months(bars)
        return {"bars": [b for b in bars if b["time"][:4] >= start[:4]] or bars[-1:]}
    return {"bars": [b for b in bars if b["time"] >= start_d]}


# 분·시간봉: period 코드 -> (업비트 분 단위, 가져올 봉 수). 업비트는 체결이 있었던 시간대만 봉을 만듦(없는 시간은 빠짐)
INTRA = {"m1": (1, 600), "m5": (5, 1000), "m15": (15, 1000), "h1": (60, 1000), "h4": (240, 1000),
         "today": (15, 100)}   # 가격 옆 오늘 차트용: 24시간 + 여유, 업비트 조회 1번


def _kst_epoch(s):
    """"2026-12-06T14:30:00"(한국시간) -> 한국시간을 UTC처럼 읽은 초 (차트가 UTC로 그려서 눈금이 한국시간으로 보이게)"""
    return calendar.timegm(time.strptime(str(s)[:19], "%Y-%m-%dT%H:%M:%S"))


def _fill_gaps(bars, unit):
    """체결이 없던 분은 업비트가 봉을 안 줘서 빈칸이 생김(저가 코인 1·5·15분봉) → 직전 종가로 채운 평평한 봉(거래량 0)을 넣음.
    1시간 이상 봉은 그대로 둠. 처음~마지막 봉 사이만 채우고, 마지막 봉 뒤는 건드리지 않음."""
    if unit > 15 or len(bars) < 2:
        return bars
    step, out = unit * 60, [bars[0]]
    for b in bars[1:]:
        prev = out[-1]
        t = prev["time"] + step
        while t < b["time"]:
            c = prev["close"]
            out.append({"time": t, "d": time.strftime("%Y-%m-%d", time.gmtime(t)), "open": c, "high": c, "low": c, "close": c, "volume": 0})
            t += step
        out.append(b)
    return out


def get_intraday(code, period):
    """분·시간봉 {"bars": [{time(초), d(YYYY-MM-DD), open, high, low, close, volume}]} 오래된 순. 기간 대신 '최근 N개'"""
    unit, total = INTRA[period]
    market = market_of(code)
    if MOCK:
        rnd = random.Random(int(hashlib.md5((market + period).encode()).hexdigest()[:8], 16))
        now_real = int(time.time())
        step = unit * 60
        last_b = now_real // step * step
        end_p = _mock_price(market)
        p, series = end_p, []
        for i in range(total):
            c = p
            p = c / (1 + rnd.gauss(0.0, 0.003 * (unit ** 0.5)))
            series.append((c, p))
        series.reverse()
        bars = []
        for i, (c, o) in enumerate(series):
            t = last_b - (total - 1 - i) * step
            hi = max(o, c) * (1 + abs(rnd.gauss(0, 0.002))); lo = min(o, c) * (1 - abs(rnd.gauss(0, 0.002)))
            kst = datetime.fromtimestamp(t, KST)
            bars.append({"time": t + 9 * 3600, "d": kst.strftime("%Y-%m-%d"), "open": _round_tick(o), "high": _round_tick(hi), "low": _round_tick(lo),
                         "close": _round_tick(c), "volume": round(rnd.uniform(0.2, 40), 4)})
        return {"bars": bars}
    rows, to_s = [], None
    while len(rows) < total:
        params = {"market": market, "count": min(200, total - len(rows))}
        if to_s:
            params["to"] = to_s
        part = _get(f"/candles/minutes/{unit}", params)
        if not part:
            break
        rows += part
        if len(part) < params["count"]:
            break
        to_s = part[-1]["candle_date_time_kst"] + "+09:00"   # 가장 오래된 봉의 시작 시각 (그 봉은 빼고 그 이전부터)
    bars = [{"time": _kst_epoch(r["candle_date_time_kst"]), "d": _day(r["candle_date_time_kst"]), "open": r["opening_price"], "high": r["high_price"],
             "low": r["low_price"], "close": r["trade_price"], "volume": r["candle_acc_trade_volume"]} for r in rows]
    return {"bars": _fill_gaps(sorted({b["time"]: b for b in bars}.values(), key=lambda b: b["time"]), unit)}


def get_sparks(codes):
    """목록 스파크라인용 최근 1개월 일봉 종가 {code: [{time, close}]} (코인마다 순서대로 조회, 5분 캐시)"""
    out = {}
    now = time.time()
    for c in codes:
        if not is_coin(c):
            continue
        hit = _spark_cache.get(c)
        if hit and now - hit[0] < 300:
            out[c] = hit[1]
            continue
        try:
            end = datetime.now(KST).strftime("%Y%m%d")
            start = (datetime.now(KST) - timedelta(days=32)).strftime("%Y%m%d")
            bars = get_history(c, start, end, "D")["bars"]
            data = [{"time": b["time"], "close": b["close"]} for b in bars]
            _spark_cache[c] = (now, data)
            out[c] = data
        except Exception as e:
            print(f"[업비트] 스파크라인 조회 실패 ({c}): {type(e).__name__}: {e}", flush=True)
    return out


_spark_cache = {}


# ---------- 호가 · 체결 (호가 탭) ----------
OB_TTL, TK_TTL = 1.0, 1.5
_ob_cache, _tk_cache = {}, {}
LEVELS = 10   # 화면은 매도·매수 10단 (업비트는 15단을 줌)


def get_orderbook(code):
    """매도·매수 10단 호가 -> kis_client.get_orderbook 과 같은 모양 {available, asks[ask10..ask1], bids[bid1..bid10], total_ask, total_bid, time(ms)}
    asks/bids 항목은 {price, qty, chg}. qty는 코인 개수 (소수). chg는 없음(None): 화면이 직전 조회와 비교해서 계산"""
    market = market_of(code)
    now = time.time()
    c = _ob_cache.get(market)
    if c and now - c[0] < OB_TTL:
        return c[1]
    if MOCK:
        p = _mock_price(market); st = _tick_size(p); rnd = random.Random(int(now // 2) + len(market))
        units = [{"ask_price": round(p + st * (i + 1), 6), "bid_price": round(p - st * i, 6),
                  "ask_size": round(rnd.uniform(0.01, 3) * (1e6 / max(p, 1)) ** 0.5, 4), "bid_size": round(rnd.uniform(0.01, 3) * (1e6 / max(p, 1)) ** 0.5, 4)} for i in range(15)]
        body = {"orderbook_units": units, "total_ask_size": sum(u["ask_size"] for u in units), "total_bid_size": sum(u["bid_size"] for u in units), "timestamp": int(now * 1000)}
    else:
        arr = _get("/orderbook", {"markets": market})
        if not arr:
            return {"available": False, "msg": "호가 정보가 없어요."}
        body = arr[0]
    u = (body.get("orderbook_units") or [])[:LEVELS]
    if not u:
        return {"available": False, "msg": "호가가 비어 있어요."}
    asks = [{"price": x["ask_price"], "qty": x["ask_size"], "chg": None} for x in reversed(u)]
    bids = [{"price": x["bid_price"], "qty": x["bid_size"], "chg": None} for x in u]
    data = {"available": True, "asks": asks, "bids": bids, "total_ask": body.get("total_ask_size"), "total_bid": body.get("total_bid_size"),
            "time": body.get("timestamp")}
    _ob_cache[market] = (now, data)
    return data


def get_ticks(code):
    """최근 체결 10건 -> {available, rows: [{time, price, qty, side(buy|sell)}] 최신이 앞, strength: {buy(%), n}}
    side: 업비트 ask_bid가 BID면 사는 쪽이 먼저 걸어 체결(매수 체결), ASK면 매도 체결"""
    market = market_of(code)
    now = time.time()
    c = _tk_cache.get(market)
    if c and now - c[0] < TK_TTL:
        return c[1]
    if MOCK:
        p = _mock_price(market); st = _tick_size(p); rnd = random.Random(int(now // 2) + 7 * len(market))
        raw = [{"timestamp": int((now - i * 3) * 1000), "trade_price": round(p + st * rnd.choice((-1, 0, 1)), 6),
                "trade_volume": round(rnd.uniform(0.001, 0.4) * (1e6 / max(p, 1)) ** 0.5, 5), "ask_bid": rnd.choice(("ASK", "BID"))} for i in range(10)]
    else:
        raw = _get("/trades/ticks", {"market": market, "count": 10})
    rows = []
    for r in raw:
        t = datetime.fromtimestamp(r["timestamp"] / 1000, KST).strftime("%H%M%S")
        rows.append({"time": t, "price": float(r["trade_price"]), "qty": float(r["trade_volume"]), "side": "buy" if r.get("ask_bid") == "BID" else "sell"})
    data = {"available": bool(rows), "rows": rows}
    tot = sum(r["qty"] for r in rows)
    if tot > 0:
        buy = sum(r["qty"] for r in rows if r["side"] == "buy")
        data["strength"] = {"buy": int(round(buy / tot * 100)), "n": len(rows)}
    _tk_cache[market] = (now, data)
    return data


# ---------- 내 자산 조회 (읽기 전용: 자산조회 권한만 있는 키 사용) ----------
# .env 의 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY. 키는 서버에서만 쓰고 화면에는 내려보내지 않음. 주문·출금 요청은 코드에 없음
BAL_TTL = 10.0
_bal_cache = {"at": 0, "data": None}


def configured():
    return MOCK or bool(os.environ.get("UPBIT_ACCESS_KEY", "").strip() and os.environ.get("UPBIT_SECRET_KEY", "").strip())


def _b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _jwt(query=None):
    """업비트 인증 토큰 (HS256 JWT). 쿼리 없는 GET은 query_hash 없음, 쿼리가 있으면 쿼리 문자열(디코딩한 형태)의 SHA512를 넣음"""
    head = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = {"access_key": os.environ["UPBIT_ACCESS_KEY"].strip(), "nonce": str(uuid.uuid4())}
    if query:
        claims["query_hash"] = hashlib.sha512(query.encode("utf-8")).hexdigest()
        claims["query_hash_alg"] = "SHA512"
    body = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(os.environ["UPBIT_SECRET_KEY"].strip().encode(), f"{head}.{body}".encode(), hashlib.sha256).digest()
    return f"{head}.{body}.{_b64(sig)}"


def _accounts():
    if MOCK:
        return [{"currency": "KRW", "balance": "1520340", "locked": "0", "avg_buy_price": "0", "unit_currency": "KRW"},
                {"currency": "BTC", "balance": "0.0152", "locked": "0", "avg_buy_price": "52000000", "unit_currency": "KRW"},
                {"currency": "ETH", "balance": "0.85", "locked": "0.1", "avg_buy_price": "4300000", "unit_currency": "KRW"},
                {"currency": "XRP", "balance": "420", "locked": "0", "avg_buy_price": "2650", "unit_currency": "KRW"},
                {"currency": "DOGE", "balance": "1500", "locked": "0", "avg_buy_price": "0", "unit_currency": "KRW"}]
    r = _http().get(BASE + "/accounts", headers={"Authorization": "Bearer " + _jwt()}, timeout=8)
    if r.status_code != 200:
        _fail(r, "자산 조회", "자산조회")
    return r.json()


def _fail(r, what, perm):
    """인증이 필요한 요청이 실패했을 때: 업비트 error.name 을 한글 안내로 바꿔서 예외로 던짐"""
    try:
        e = (r.json().get("error") or {})
        msg, name = e.get("message") or "", e.get("name") or ""
    except Exception:
        msg = name = ""
    hint = {"no_authorization_ip": "이 PC의 공인 IP가 업비트 Open API 허용 IP에 등록돼 있지 않아요 (업비트 Open API 관리에서 등록).",
            "invalid_access_key": "업비트 Access Key가 올바르지 않아요.", "jwt_verification": "업비트 Secret Key가 올바르지 않아요.",
            "out_of_scope": f"이 키에 '{perm}' 권한이 없어요. 업비트 Open API 관리에서 '{perm}'를 켠 키를 새로 발급해 .env 를 바꿔 주세요.",
            "expired_access_key": "업비트 키가 만료됐어요."}.get(name)
    raise RuntimeError(hint or f"업비트 {what} 실패 (HTTP {r.status_code}{', ' + name if name else ''}{': ' + msg if msg else ''})")


def get_open_orders():
    """미체결 주문 (읽기 전용, 주문조회 권한 키). 쿼리 없이 기본값(state=wait, 최대 100건, 최신순)만 써서 query_hash 가 필요 없음
    -> [{uuid, code, name, sym, side: bid(매수)|ask(매도), type: limit|price|market|best, price, qty, remain, executed, locked, created, cur}]"""
    if MOCK:
        p = _mock_price("KRW-BTC"); e = _mock_price("KRW-ETH"); x = _mock_price("KRW-XRP")
        rows = [{"uuid": "m1", "market": "KRW-BTC", "side": "bid", "ord_type": "limit", "price": str(int(p * 0.97 // 1000 * 1000)), "volume": "0.005", "remaining_volume": "0.003", "executed_volume": "0.002", "locked": "9000000", "created_at": "2026-12-06T20:41:10+09:00"},
                {"uuid": "m2", "market": "KRW-ETH", "side": "ask", "ord_type": "limit", "price": str(int(e * 1.06 // 1000 * 1000)), "volume": "0.1", "remaining_volume": "0.1", "executed_volume": "0", "locked": "0.1", "created_at": "2026-12-06T19:05:44+09:00"},
                {"uuid": "m3", "market": "KRW-XRP", "side": "bid", "ord_type": "price", "price": "100000", "volume": None, "remaining_volume": None, "executed_volume": "0", "locked": "100000", "created_at": "2026-12-05T10:12:00+09:00"}]
    else:
        r = _http().get(BASE + "/orders/open", headers={"Authorization": "Bearer " + _jwt()}, timeout=8)
        if r.status_code != 200:
            _fail(r, "미체결 주문 조회", "주문조회")
        rows = r.json()
    if not isinstance(rows, list):
        rows = []
    listed = {m["market"] for m in markets()}
    rows = [o for o in rows if str(o.get("market", "")) in listed]
    quotes = get_quotes(["CR." + o["market"] for o in rows]) if rows else {}
    f = lambda v: float(v) if v not in (None, "") else 0.0
    out = []
    for o in rows:
        mk = o["market"]; q = quotes.get("CR." + mk)
        out.append({"uuid": str(o.get("uuid", "")), "code": "CR." + mk, "name": name_of(mk), "sym": mk[4:], "side": o.get("side"), "type": o.get("ord_type"),
                    "price": f(o.get("price")), "qty": f(o.get("volume")), "remain": f(o.get("remaining_volume")), "executed": f(o.get("executed_volume")),
                    "locked": f(o.get("locked")), "created": str(o.get("created_at") or ""), "cur": q["price"] if q else 0})
    out.sort(key=lambda x: x["created"], reverse=True)
    return out


# ---------- 체결 내역 (읽기 전용, 주문조회 권한 키) ----------
TRADE_TTL = 60
_trade_cache = {}


def _mock_trades(days):
    now = datetime.now(timezone(timedelta(hours=9)))
    rows = []
    plan = [("KRW-BTC", "bid", 0.004, 0.96, 1), ("KRW-BTC", "ask", 0.002, 1.04, 5), ("KRW-ETH", "bid", 0.3, 0.93, 3),
            ("KRW-XRP", "bid", 300, 0.9, 8), ("KRW-XRP", "ask", 300, 1.12, 20), ("KRW-ETH", "ask", 0.1, 1.05, 12), ("KRW-BTC", "bid", 0.003, 0.9, 40)]
    for mk, side, qty, k, ago in plan:
        if ago > days:
            continue
        price = _mock_price(mk) * k
        t = now - timedelta(days=ago, hours=ago % 5)
        funds = price * qty
        rows.append({"uuid": f"t{len(rows)}", "market": mk, "side": side, "ord_type": "limit", "state": "done", "created_at": t.isoformat(timespec="seconds"),
                     "executed_volume": str(qty), "executed_funds": str(funds), "paid_fee": str(funds * 0.0005)})
    return rows


def _closed_orders(days):
    """종료된 주문 중 체결된 것(state=done)을 최근 days일치 모음. 업비트는 한 번에 7일까지만 줘서 7일씩 끊어서 받음"""
    if MOCK:
        return _mock_trades(days)
    from urllib.parse import quote
    kst = timezone(timedelta(hours=9))
    end = datetime.now(kst)
    out, seen = [], set()
    for i in range(0, days, 7):
        e = end - timedelta(days=i)
        b = max(end - timedelta(days=days), e - timedelta(days=7))
        q = {"state": "done", "start_time": b.isoformat(timespec="seconds"), "end_time": e.isoformat(timespec="seconds"), "limit": "1000", "order_by": "desc"}
        plain = "&".join(f"{k}={v}" for k, v in q.items())
        sent = "&".join(f"{k}={quote(v, safe='')}" for k, v in q.items())
        r = _http().get(BASE + "/orders/closed?" + sent, headers={"Authorization": "Bearer " + _jwt(plain)}, timeout=10)
        if r.status_code != 200:
            _fail(r, "체결 내역 조회", "주문조회")
        for o in r.json() or []:
            if o.get("uuid") not in seen:
                seen.add(o.get("uuid"))
                out.append(o)
    return out


def get_trades(days=30):
    """내 체결 내역 -> {"days", "trades": [{time, code, name, sym, side, price(평균체결가), qty, amount, fee}], "summary": [코인별 합계], "total": {...}}
    조회 기간은 최대 365일. 시장가 매수·지정가 모두 '체결된 수량·금액' 기준(executed_*)이고, 수수료는 paid_fee"""
    days = max(1, min(int(days), 365))
    now = time.time()
    c = _trade_cache.get(days)
    if c and now - c[0] < TRADE_TTL:
        return c[1]
    f = lambda v: float(v) if v not in (None, "") else 0.0
    trades = []
    for o in _closed_orders(days):
        qty, amt = f(o.get("executed_volume")), f(o.get("executed_funds"))
        mk = str(o.get("market", ""))
        if qty <= 0 or amt <= 0 or not mk.startswith("KRW-"):
            continue
        trades.append({"time": str(o.get("created_at") or ""), "code": "CR." + mk, "name": name_of(mk), "sym": mk[4:], "side": o.get("side"),
                       "price": amt / qty, "qty": qty, "amount": amt, "fee": f(o.get("paid_fee"))})
    trades.sort(key=lambda x: x["time"], reverse=True)
    by = {}
    for t in trades:
        s_ = by.setdefault(t["sym"], {"sym": t["sym"], "code": t["code"], "name": t["name"], "buy": 0.0, "sell": 0.0, "buy_qty": 0.0, "sell_qty": 0.0, "fee": 0.0, "n": 0})
        k = "buy" if t["side"] == "bid" else "sell"
        s_[k] += t["amount"]; s_[k + "_qty"] += t["qty"]; s_["fee"] += t["fee"]; s_["n"] += 1
    summary = sorted(by.values(), key=lambda x: x["buy"] + x["sell"], reverse=True)
    total = {"buy": sum(x["buy"] for x in summary), "sell": sum(x["sell"] for x in summary), "fee": sum(x["fee"] for x in summary), "n": len(trades)}
    data = {"days": days, "trades": trades, "summary": summary, "total": total}
    _trade_cache[days] = (now, data)
    return data


# ---------- 미체결 주문 취소·정정 (주문하기 권한 키, 기본 꺼짐) ----------
# 신규 주문 코드는 없음. .env 에 UPBIT_ORDER_ENABLED=1 이 있어야 켜지고, 서버가 화면 값을 믿지 않고 업비트에서 그 주문이 아직 미체결인지 다시 조회한 뒤에만 보냄.
# 정정은 업비트 '취소 후 재주문'(cancel_and_new): 가격만 바꾸고 남은 수량으로 다시 냄(새 주문번호가 생김), 현재가 대비 ±UPBIT_AMEND_MAX_PCT%(기본 10) 안에서만
ORDER_LOG = app_path("order_log.jsonl")
_order_lock = threading.Lock()


def order_enabled():
    return os.environ.get("UPBIT_ORDER_ENABLED", "").strip() == "1"


def amend_max_pct():
    try:
        return max(1.0, float(os.environ.get("UPBIT_AMEND_MAX_PCT", "10")))
    except ValueError:
        return 10.0


def _order_log(rec):
    rec["ex"] = "upbit"
    rec["at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 9 * 3600))
    try:
        with open(ORDER_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[업비트] 주문 로그 쓰기 실패: {e}", flush=True)


def _live_order(uuid_):
    """업비트에 지금 미체결로 남아 있는 주문 하나 (없으면 오류)"""
    uuid_ = str(uuid_ or "").strip()
    if not uuid_ or len(uuid_) > 64:
        raise RuntimeError("주문 정보가 올바르지 않아요.")
    o = next((x for x in get_open_orders() if x["uuid"] == uuid_), None)
    if not o:
        raise RuntimeError("이미 체결·취소됐거나 없는 주문이에요. 목록을 새로고침해 주세요.")
    return o


def _order_call(method, path, q):
    """주문하기 권한이 필요한 요청 (DELETE는 쿼리, POST는 JSON 본문, 둘 다 query_hash 서명)"""
    from urllib.parse import quote
    plain = "&".join(f"{k}={v}" for k, v in q.items())
    hdr = {"Authorization": "Bearer " + _jwt(plain)}
    if method == "DELETE":
        sent = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in q.items())
        r = _http().delete(BASE + path + "?" + sent, headers=hdr, timeout=10)
    else:
        r = _http().post(BASE + path, headers=hdr, json=q, timeout=10)
    if r.status_code not in (200, 201):
        _fail(r, "주문 취소·정정", "주문하기")
    return r.json()


def cancel_order(uuid_):
    """미체결 주문 전부 취소 -> {"ok", "uuid", "msg"}"""
    if not order_enabled() and not MOCK:
        raise RuntimeError("주문 기능이 꺼져 있어요 (.env 에 UPBIT_ORDER_ENABLED=1 이 있어야 해요)")
    with _order_lock:
        o = _live_order(uuid_)
        rec = {"act": "cancel", "uuid": o["uuid"], "code": o["code"], "side": o["side"], "price": o["price"], "remain": o["remain"]}
        if MOCK:
            _order_log(dict(rec, ok=True, mock=True))
            return {"ok": True, "uuid": o["uuid"], "msg": "취소했어요 (데모)"}
        try:
            body = _order_call("DELETE", "/order", {"uuid": o["uuid"]})
        except Exception as e:
            _order_log(dict(rec, ok=False, error=str(e)))
            raise
        _order_log(dict(rec, ok=True, state=body.get("state")))
        return {"ok": True, "uuid": o["uuid"], "msg": "취소했어요"}


def amend_order(uuid_, price):
    """미체결 지정가 주문의 가격 정정(취소 후 재주문, 남은 수량) -> {"ok", "uuid"(새 주문), "msg"}"""
    if not order_enabled() and not MOCK:
        raise RuntimeError("주문 기능이 꺼져 있어요 (.env 에 UPBIT_ORDER_ENABLED=1 이 있어야 해요)")
    try:
        price = float(price)
    except (TypeError, ValueError):
        raise RuntimeError("가격이 올바르지 않아요.")
    if not (price > 0) or price != price or price == float("inf"):
        raise RuntimeError("가격이 올바르지 않아요.")
    with _order_lock:
        o = _live_order(uuid_)
        if o["type"] != "limit":
            raise RuntimeError("지정가 주문만 정정할 수 있어요. 시장가 주문은 취소만 가능해요.")
        if o["remain"] <= 0:
            raise RuntimeError("남은 수량이 없는 주문이에요.")
        cur, mx = o.get("cur") or 0, amend_max_pct()
        if not cur > 0:   # 현재가가 없으면 ±한도를 검사할 수 없으므로 보내지 않음
            raise RuntimeError("현재가를 못 받아와 가격을 검사할 수 없어요. 잠시 뒤 새로고침하고 다시 해 주세요.")
        if abs(price / cur - 1) * 100 > mx:
            raise RuntimeError(f"현재가 {cur:,.0f}원에서 ±{mx:g}% 넘게 벗어난 가격은 정정할 수 없어요.")
        if price == o["price"]:
            raise RuntimeError("지금 주문가와 같아요.")
        rec = {"act": "amend", "uuid": o["uuid"], "code": o["code"], "side": o["side"], "price": o["price"], "newPrice": price, "remain": o["remain"]}
        if MOCK:
            _order_log(dict(rec, ok=True, mock=True))
            return {"ok": True, "uuid": "mock-new", "msg": "정정했어요 (데모)"}
        pf = ("%.8f" % price).rstrip("0").rstrip(".")
        try:
            body = _order_call("POST", "/orders/cancel_and_new",
                               {"prev_order_uuid": o["uuid"], "new_ord_type": "limit", "new_price": pf, "new_volume": "remain_only"})
        except Exception as e:
            _order_log(dict(rec, ok=False, error=str(e)))
            raise
        new_uuid = str(body.get("new_order_uuid") or body.get("uuid") or "")
        _order_log(dict(rec, ok=True, newUuid=new_uuid))
        return {"ok": True, "uuid": new_uuid, "msg": "정정했어요 (취소 후 재주문이라 새 주문이 생겨요)"}


# ---------- 입출금 내역 (읽기 전용, 입출금조회 권한 키) ----------
_transfer_cache = {}


def _signed_get(path, q):
    """쿼리가 있는 인증 GET: query_hash는 디코딩한 쿼리 문자열, 실제 요청은 URL 인코딩"""
    from urllib.parse import quote
    plain = "&".join(f"{k}={v}" for k, v in q.items())
    sent = "&".join(f"{k}={quote(str(v), safe='')}" for k, v in q.items())
    return _http().get(BASE + path + "?" + sent, headers={"Authorization": "Bearer " + _jwt(plain)}, timeout=10)


def _mock_transfers(days):
    now = datetime.now(timezone(timedelta(hours=9)))
    plan = [("deposit", "KRW", 500000, 2), ("deposit", "IOST", 1.03493412, 6), ("withdraw", "AERGO", 1092.4, 20), ("deposit", "HPP", 1092.4, 20), ("deposit", "IOST", 1.03493412, 36)]
    out = []
    for i, (kind, cur, amt, ago) in enumerate(plan):
        if ago > days:
            continue
        t = (now - timedelta(days=ago)).isoformat(timespec="seconds")
        out.append({"type": kind, "uuid": f"x{i}", "currency": cur, "state": "ACCEPTED" if kind == "deposit" else "DONE", "created_at": t, "done_at": t,
                    "amount": str(amt), "fee": "0", "transaction_type": "default"})
    return out


def _transfers(days):
    if MOCK:
        return _mock_transfers(days)
    kst = timezone(timedelta(hours=9))
    cutoff = datetime.now(kst) - timedelta(days=days)
    out = []
    for kind, path in (("deposit", "/deposits"), ("withdraw", "/withdraws")):
        for page in range(1, 11):
            r = _signed_get(path, {"limit": "100", "page": str(page), "order_by": "desc"})
            if r.status_code != 200:
                _fail(r, "입출금 내역 조회", "입출금조회")
            rows = r.json() or []
            for o in rows:
                o["type"] = kind
                out.append(o)
            if len(rows) < 100:
                break
            try:
                if datetime.fromisoformat(str(rows[-1].get("created_at"))) < cutoff:
                    break
            except ValueError:
                break
    return out


def get_transfers(days=30):
    """내 입출금 내역(완료된 것만) -> {"days", "rows": [{time, kind: deposit|withdraw, sym, name, amount, fee, state}], "total": {"deposit": n, "withdraw": n}}
    입금은 ACCEPTED, 출금은 DONE만 보여 줌. 원화(KRW) 입출금도 포함"""
    days = max(1, min(int(days), 365))
    now = time.time()
    c = _transfer_cache.get(days)
    if c and now - c[0] < TRADE_TTL:
        return c[1]
    f = lambda v: float(v) if v not in (None, "") else 0.0
    kst = timezone(timedelta(hours=9))
    cutoff = datetime.now(kst) - timedelta(days=days)
    rows = []
    for o in _transfers(days):
        st = str(o.get("state") or "").upper()
        if st not in ("ACCEPTED", "DONE"):
            continue
        t = str(o.get("done_at") or o.get("created_at") or "")
        try:
            if datetime.fromisoformat(t) < cutoff:
                continue
        except ValueError:
            continue
        cur = str(o.get("currency") or "")
        rows.append({"time": t, "kind": o.get("type"), "sym": cur, "name": cur if cur == "KRW" else (name_of("KRW-" + cur) if ("KRW-" + cur) in {m["market"] for m in markets()} else cur),
                     "amount": f(o.get("amount")), "fee": f(o.get("fee")), "state": st})
    rows.sort(key=lambda x: x["time"], reverse=True)
    data = {"days": days, "rows": rows, "total": {"deposit": sum(1 for x in rows if x["kind"] == "deposit"), "withdraw": sum(1 for x in rows if x["kind"] == "withdraw")}}
    _transfer_cache[days] = (now, data)
    return data


# ---------- 스테이킹 수량 (직접 입력) ----------
# 업비트 Open API에는 스테이킹 조회가 없고(2026-12-27 문서 목록 확인), 스테이킹한 코인은 /accounts 잔고에서도 빠짐(사용자 확인)
# -> 화면에서 입력한 수량을 파일에 두고 get_balance에서 합침. 그래서 내 코인·전체 자산·포트폴리오·일일 리포트·자산 기록에 모두 들어감
STAKING_FILE = app_path("staking_demo.json" if MOCK else "staking.json")
_stake_lock = threading.Lock()


def get_staking():
    """-> {심볼: {"qty": 수량, "avg": 평단(원, 모르면 0)}}. 파일이 없거나 깨졌으면 빈 값"""
    try:
        with open(STAKING_FILE, encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return {}
    out = {}
    for sym, v in (d.items() if isinstance(d, dict) else []):
        try:
            q, a = float(v["qty"]), float(v.get("avg") or 0)
        except (TypeError, KeyError, ValueError, AttributeError):
            continue
        if math.isfinite(q) and math.isfinite(a) and q > 0 and a >= 0:
            out[str(sym)] = {"qty": q, "avg": a}
    return out


def set_staking(items):
    """[{sym, qty, avg}] 전체를 새로 저장 (빈 목록이면 모두 지움). 값이 이상하면 ValueError"""
    if not isinstance(items, list) or len(items) > 50:
        raise ValueError("스테이킹 형식이 올바르지 않아요.")
    listed, out = {m["market"] for m in markets()}, {}
    for it in items:
        if not isinstance(it, dict):
            raise ValueError("스테이킹 형식이 올바르지 않아요.")
        sym = str(it.get("sym") or "").strip().upper()
        if f"KRW-{sym}" not in listed:
            raise ValueError(f"업비트 원화 마켓에 없는 코인이에요: {sym or '(빈칸)'}")
        if sym in out:
            raise ValueError(f"{sym}이(가) 두 번 들어 있어요. 한 줄로 합쳐 주세요.")
        q, a = it.get("qty"), it.get("avg") or 0
        for v in (q, a):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 or v > 1e13:
                raise ValueError(f"{sym} 숫자가 올바르지 않아요.")
        if q <= 0:
            raise ValueError(f"{sym} 수량을 넣어 주세요.")
        out[sym] = {"qty": float(q), "avg": float(a)}
    with _stake_lock:
        tmp = STAKING_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
        os.replace(tmp, STAKING_FILE)
    _bal_cache["data"] = None   # 다음 조회부터 바로 반영
    return out


def _merge_staking(hold, staking, listed):
    """잔고 목록에 스테이킹 수량을 더함. 평단: 둘 다 알면 가중평균, 한쪽만 알면 아는 쪽"""
    by = {h["market"]: h for h in hold}
    for sym, v in staking.items():
        mk = f"KRW-{sym}"
        if mk not in listed:
            continue
        h = by.get(mk)
        if not h:
            hold.append({"market": mk, "qty": v["qty"], "locked": 0.0, "avg": v["avg"], "staked": v["qty"]})
            continue
        avg = (h["qty"] * h["avg"] + v["qty"] * v["avg"]) / (h["qty"] + v["qty"]) if h["avg"] > 0 and v["avg"] > 0 else (h["avg"] or v["avg"])
        h.update(qty=h["qty"] + v["qty"], avg=avg, staked=v["qty"])


def get_balance(force=False):
    """-> {total, cash, coin_val, cost, pnl, rate, holdings: [{code, name, sym, qty, locked, avg, price, val, pnl, rate, day_rate, staked}], others}
    total = 코인 평가금액 + 원화. 원화 마켓(KRW-)이 없는 코인은 평가에서 빠지고 others 개수로만 알림"""
    now = time.time()
    if not force and _bal_cache["data"] and now - _bal_cache["at"] < BAL_TTL:
        return _bal_cache["data"]
    rows = _accounts()
    cash, hold, others = 0.0, [], 0
    listed = {m["market"] for m in markets()}
    for a in rows:
        cur = str(a.get("currency", ""))
        qty, lk = float(a.get("balance") or 0), float(a.get("locked") or 0)
        if cur == "KRW":
            cash += qty + lk
            continue
        if qty + lk <= 0:
            continue
        mk = f"KRW-{cur}"
        if mk not in listed or a.get("unit_currency", "KRW") != "KRW":
            others += 1
            continue
        hold.append({"market": mk, "qty": qty + lk, "locked": lk, "avg": float(a.get("avg_buy_price") or 0)})
    _merge_staking(hold, get_staking(), listed)
    quotes = get_quotes(["CR." + h["market"] for h in hold]) if hold else {}
    out, coin_val, cost = [], 0.0, 0.0
    for h in hold:
        q = quotes.get("CR." + h["market"])
        if not q:
            others += 1
            continue
        val, c = h["qty"] * q["price"], h["qty"] * h["avg"]
        out.append({"code": "CR." + h["market"], "name": name_of(h["market"]), "sym": h["market"][4:], "qty": h["qty"], "locked": h["locked"], "avg": h["avg"],
                    "price": q["price"], "val": val, "pnl": val - c if c > 0 else 0, "rate": (val / c - 1) * 100 if c > 0 else 0, "day_rate": q["rate"], "staked": h.get("staked", 0)})
        coin_val += val
        cost += c
    out.sort(key=lambda x: -x["val"])
    priced = sum(x["val"] for x in out if x["avg"] > 0)   # 매입가를 아는 코인만으로 손익 계산 (에어드랍 등 평단 0은 제외)
    pnl = priced - sum(x["qty"] * x["avg"] for x in out if x["avg"] > 0)
    base = sum(x["qty"] * x["avg"] for x in out if x["avg"] > 0)
    data = {"total": cash + coin_val, "cash": cash, "coin_val": coin_val, "cost": cost, "pnl": pnl, "rate": pnl / base * 100 if base > 0 else 0, "holdings": out, "others": others}
    _bal_cache.update(at=now, data=data)
    return data


# ---------- 김치프리미엄 ----------
# 김프(%) = 업비트 원화 가격 / (바이낸스 USDT 가격 x 원/달러) - 1. 바이낸스 공개 시세(키 없음)만 씀. 바이낸스에 없는 코인은 None
_BN_CACHE = {}   # 심볼 -> (fetched_at, 가격 또는 None)
BN_TTL, BN_FAIL_TTL = 5.0, 60.0


def _binance_usdt(sym):
    now = time.time()
    c = _BN_CACHE.get(sym)
    if c and now - c[0] < (BN_TTL if c[1] else BN_FAIL_TTL):
        return c[1]
    price = None
    try:
        r = _http().get("https://api.binance.com/api/v3/ticker/price", params={"symbol": f"{sym}USDT"}, timeout=5)
        if r.status_code == 200:
            price = float(r.json().get("price") or 0) or None
    except Exception as e:
        print(f"[바이낸스] {sym}USDT 조회 실패: {type(e).__name__}: {e}", flush=True)
    _BN_CACHE[sym] = (now, price)
    return price


def get_kimchi(code, krw_price, usd_krw):
    """{"premium": %, "usd": 해외 달러 가격, "rate": 원/달러} 또는 None(해외 가격을 못 구함)"""
    sym = market_of(code).split("-", 1)[-1]
    if not krw_price or not usd_krw:
        return None
    if MOCK:   # 데모: 바이낸스에 접속하지 않고 코인마다 고정된 가짜 프리미엄(약 -1~+3%)
        prem = round(((sum(map(ord, sym)) % 40) - 10) / 10, 2)
        return {"premium": prem, "usd": round(krw_price / (usd_krw * (1 + prem / 100)), 4), "rate": usd_krw}
    usd = 1.0 if sym == "USDT" else _binance_usdt(sym)
    if not usd:
        return None
    return {"premium": round((krw_price / (usd * usd_krw) - 1) * 100, 2), "usd": usd, "rate": usd_krw}


# ---------- 코인 순위 (원화 마켓 전체) ----------
MIN_RANK_AMOUNT = 1e8   # 상승률·하락률 순위에서 24시간 거래대금이 1억 원도 안 되는 코인은 뺌(거래가 거의 없어 등락률이 튀는 코인)


def get_rank(kind):
    """kind: up(상승률) / down(하락률) / amount(거래대금) -> {"rows": [{code, name, price, change, rate, volume, amount, rank}]} 30개"""
    ms = [m["market"] for m in markets()]
    q = get_quotes(["CR." + m for m in ms])
    rows = []
    for code, d in q.items():
        if kind != "amount" and d["amount"] < MIN_RANK_AMOUNT:
            continue
        rows.append({"code": code, "name": name_of(code[3:]), "price": d["price"], "change": d["change"], "rate": d["rate"],
                     "volume": d["volume"], "amount": d["amount"]})
    rows.sort(key=lambda x: -x["rate"] if kind == "up" else x["rate"] if kind == "down" else -x["amount"])
    rows = rows[:30]
    for i, x in enumerate(rows):
        x["rank"] = str(i + 1)
    return {"rows": rows}
