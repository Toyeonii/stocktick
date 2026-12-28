# -*- coding: utf-8 -*-
"""데모 모드 (STOCKTICK_MOCK=1): 한국투자증권(KIS)에 접속하지 않고 화면이 쓰는 시세를 가짜로 만들어 줌.

- 회사처럼 KIS에 접속할 수 없는 곳에서 화면(UI)을 고치고 확인하려는 용도예요.
- 모든 값은 가상입니다. 실제 시세가 아니므로 투자 판단에 쓰면 안 돼요.
- 같은 종목은 항상 같은 과거 차트가 나오고(종목코드로 시드 고정), 오늘 시세만 조금씩 움직여요.
- install(kis_client)가 kis_client의 함수를 이 파일의 함수로 바꿔 끼우고, 외부로 나가는 접속(토큰·웹소켓)을 막아요.
"""
import hashlib
import math
import random
import threading
import time
from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))
_lock = threading.RLock()

# 데모에서 처음 보여줄 관심종목 (watchlists_demo.json이 없을 때만 사용)
DEFAULT_WATCHLISTS = {
    "groups": [
        {"name": "보유종목", "items": [
            {"code": "005930", "name": "삼성전자", "market": "KOSPI", "qty": 44, "avg": 175000},
            {"code": "005935", "name": "삼성전자우", "market": "KOSPI", "qty": 103, "avg": 98000},
            {"code": "009150", "name": "삼성전기", "market": "KOSPI", "qty": 25, "avg": 110000},
            {"code": "353200", "name": "대덕전자", "market": "KOSPI", "qty": 254, "avg": 103000},
            {"code": "326030", "name": "SK바이오팜", "market": "KOSPI", "qty": 60, "avg": 172000},
            {"code": "329180", "name": "HD현대중공업", "market": "KOSPI", "qty": 24, "avg": 226000},
            {"code": "005380", "name": "현대차", "market": "KOSPI", "qty": 18, "avg": 640000},
            {"code": "004020", "name": "현대제철", "market": "KOSPI", "qty": 101, "avg": 71000},
        ]},
        {"name": "반도체", "items": [
            {"code": "000660", "name": "SK하이닉스", "market": "KOSPI"},
            {"code": "042700", "name": "한미반도체", "market": "KOSPI"},
            {"code": "032500", "name": "케이엠더블유", "market": "KOSDAQ"},
        ]},
    ],
    "active": 0,
}

# 알려진 종목의 대략적인 전일 종가 (그 밖의 종목은 코드로 만든 값)
KNOWN_PRICE = {
    "005930": 184800, "005935": 150200, "009150": 870000, "353200": 72900, "326030": 97500,
    "329180": 250500, "005380": 275000, "004020": 27250, "007310": 291000, "000660": 520000,
    "042700": 95000, "032500": 26150,
}
# 상장주식수·평균 일 거래량 (대략값, 데모 화면이 현실감 있게 보이게 하려는 용도)
KNOWN_SHARES = {
    "005930": 5.92e9, "005935": 8.2e8, "009150": 7.47e7, "353200": 4.94e7, "326030": 7.83e7, "329180": 8.88e7,
    "005380": 2.09e8, "004020": 1.334e8, "007310": 4.4e7, "000660": 7.28e8, "042700": 9.7e7, "032500": 3.1e7,
}
KNOWN_VOL = {
    "005930": 1.5e7, "005935": 1.5e6, "009150": 4e5, "353200": 6e5, "326030": 3e5, "329180": 3e5,
    "005380": 7e5, "004020": 7e5, "007310": 2e4, "000660": 3e6, "042700": 8e5, "032500": 5e5,
}
# 데모에서 종목 상태 배지가 어떻게 보이는지 확인하려고 일부 종목에 가상의 상태를 붙임 (실제 종목 상태와 무관)
DEMO_STATUS = {"326030": ["투자주의"], "004020": ["단기과열", "VI"]}
DEMO_NO_SHORT = {"004020", "326030"}   # 공매도 불가로 표시할 종목
KNOWN_SECTOR = {
    "005930": "전기·전자", "005935": "전기·전자", "009150": "전기·전자", "353200": "전기·전자", "000660": "전기·전자",
    "326030": "제약", "329180": "운송장비·부품", "005380": "운송장비·부품", "004020": "금속", "007310": "음식료·담배",
    "042700": "기계·장비", "032500": "통신장비",
}
SECTORS = ["전기·전자", "화학", "운송장비·부품", "제약", "금속", "음식료·담배", "기계·장비", "통신장비", "건설", "유통"]

# 지수: (이름은 kis_client 쪽 것을 씀) 전일 종가 기준값
KR_INDEX_BASE = {"kospi": 4915.68, "kosdaq": 708.99}
US_INDEX_BASE = {"dji": 50182.95, "spx": 7182.78, "comp": 23585.80, "sox": 8774.86}
KR_INDEX_VOL = {"kospi": 0.011, "kosdaq": 0.014}
US_INDEX_VOL = {"dji": 0.009, "spx": 0.010, "comp": 0.013, "sox": 0.020}


# ---------- 공통 도구 ----------
def _now():
    return datetime.now(KST)


def today_date():
    return _now().date()


def _compact(d):
    return d.strftime("%Y%m%d")


def _dash(d):
    return d.strftime("%Y-%m-%d")


def _rng(*parts):
    """같은 인자면 항상 같은 난수열 (과거 차트가 매번 같게)"""
    h = hashlib.sha256("|".join(str(p) for p in parts).encode("utf-8")).digest()
    return random.Random(int.from_bytes(h[:8], "big"))


def _tick(price):
    """코스피 호가 단위"""
    if price < 2000:
        return 1
    if price < 5000:
        return 5
    if price < 20000:
        return 10
    if price < 50000:
        return 50
    if price < 200000:
        return 100
    if price < 500000:
        return 500
    return 1000


def _round_px(price):
    t = _tick(price)
    return float(max(t, int(round(price / t)) * t))


def _progress():
    """오늘 장이 얼마나 진행됐는지(거래량 누적용): 장 시작 전 ~0.03, 마감 후·주말 1.0"""
    n = _now()
    m = n.hour * 60 + n.minute + n.second / 60
    if n.weekday() >= 5 or m >= 930:
        return 1.0
    if m < 540:
        return 0.03
    return 0.03 + 0.97 * ((m - 540) / 390) ** 0.75


def _prev_weekdays(n, before):
    """before(날짜) 이전의 평일 n개 (최신 -> 오래된 순). 공휴일은 고려하지 않아요"""
    out, d = [], before
    while len(out) < n:
        d -= timedelta(days=1)
        if d.weekday() < 5:
            out.append(d)
    return out


def _series(key, last_close, vol, n, tick_fn, vol_base=0.0, end_excl=None):
    """마지막 종가가 last_close로 끝나는 일봉 n개를 거꾸로 만들어 오래된 순으로 반환"""
    r = _rng("series", key)
    dates = list(reversed(_prev_weekdays(n, end_excl or today_date())))
    closes = [0.0] * n
    closes[-1] = last_close
    for i in range(n - 2, -1, -1):
        ret = max(-0.2, min(0.2, r.gauss(0.0004, vol)))
        closes[i] = max(tick_fn(1), closes[i + 1] / (1 + ret))

    def rnd(v):
        t = tick_fn(v)
        return round(round(v / t) * t, 2)

    bars = []
    for i, d in enumerate(dates):
        c = last_close if i == n - 1 else rnd(closes[i])
        o = rnd((closes[i - 1] if i else closes[i]) * (1 + r.gauss(0, vol * 0.5)))
        hi = rnd(max(o, c) * (1 + abs(r.gauss(0, vol * 0.5))))
        lo = rnd(min(o, c) * (1 - abs(r.gauss(0, vol * 0.5))))
        hi, lo = max(hi, o, c), min(lo, o, c)
        ret_abs = abs(c / closes[i - 1] - 1) if i else 0.0
        v = int(vol_base * math.exp(r.gauss(0, 0.45)) * (1 + 4 * ret_abs)) if vol_base else 0
        bars.append({"time": _dash(d), "open": o, "high": hi, "low": lo, "close": c, "volume": v})
    return bars


def _agg(bars, period):
    """일봉 -> 주·월·년봉 (기간의 마지막 거래일 날짜를 씀)"""
    if period == "D":
        return bars
    groups, order = {}, []
    for b in bars:
        d = datetime.strptime(b["time"], "%Y-%m-%d").date()
        k = (d.isocalendar()[0], d.isocalendar()[1]) if period == "W" else (d.year, d.month) if period == "M" else (d.year,)
        if k not in groups:
            groups[k] = []
            order.append(k)
        groups[k].append(b)
    out = []
    for k in order:
        g = groups[k]
        out.append({"time": g[-1]["time"], "open": g[0]["open"], "high": max(x["high"] for x in g),
                    "low": min(x["low"] for x in g), "close": g[-1]["close"], "volume": sum(x["volume"] for x in g)})
    return out


# ---------- 오늘 시세를 조금씩 움직이는 랜덤워크 ----------
class _Walk:
    def __init__(self, key, base, tick_fn, anchor_rng=0.03, sigma=0.0003, clamp=0.30):
        today = today_date()
        r = _rng("walk", key, today)
        self.date, self.base, self.tick_fn, self.clamp = today, base, tick_fn, clamp
        self.anchor = base * (1 + r.uniform(-anchor_rng, anchor_rng * 1.3))   # 오늘 하루 향하는 방향
        self.sigma = sigma * r.uniform(0.7, 1.4)
        self.fp = base * (1 + r.gauss(0, anchor_rng / 4))
        self.rnd = random.Random(r.random())
        self.t = time.time()
        self.open = self.price = self._r(self.fp)
        self.high = self.low = self.open

    def _r(self, v):
        t = self.tick_fn(v)
        return round(round(v / t) * t, 2)

    def step(self):
        now = time.time()
        dt = now - self.t
        n = int(min(dt, 30))
        if n < 1:
            return
        self.t = now - (dt - n)
        for _ in range(n):
            self.fp += (self.anchor - self.fp) * 0.003
            self.fp *= 1 + self.rnd.gauss(0, self.sigma)
        self.fp = min(max(self.fp, self.base * (1 - self.clamp)), self.base * (1 + self.clamp))
        self.price = self._r(self.fp)
        self.high, self.low = max(self.high, self.price), min(self.low, self.price)


class _Stock(_Walk):
    def __init__(self, code):
        super().__init__("S" + code, _prev_close(code), _tick, anchor_rng=0.04, sigma=0.00035)
        recent = _hist(code)[-20:]
        self.avgv = sum(b["volume"] for b in recent) / len(recent)
        self.vmult = _rng("vm", code, self.date).uniform(0.6, 1.6)
        self.volume = int(self.avgv * self.vmult * _progress())
        self.amount = self.volume * (self.open + self.price) / 2

    def step(self):
        super().step()
        v = int(self.avgv * self.vmult * _progress())
        if v > self.volume:
            self.amount += (v - self.volume) * self.price
            self.volume = v


_WALKS = {}


def _walk(key, factory):
    with _lock:
        w = _WALKS.get(key)
        if w is None or w.date != today_date():
            w = _WALKS[key] = factory()
        w.step()
        return w


def _stock(code):
    return _walk("S" + code, lambda: _Stock(code))


# ---------- 종목 과거 데이터 ----------
_HIST = {}


def _base_price(code):
    if code in KNOWN_PRICE:
        return float(KNOWN_PRICE[code])
    r = _rng("base", code)
    return _round_px(math.exp(r.uniform(math.log(3000), math.log(400000))))


def _hist(code):
    """오늘 이전 일봉 약 4년치(오래된 순). 마지막 종가가 전일 종가"""
    today = today_date()
    with _lock:
        h = _HIST.get(code)
        if h and h[0] == today:
            return h[1]
        r = _rng("hv", code)
        bars = _series("H" + code, _base_price(code), r.uniform(0.014, 0.03), 1000, _tick,
                       vol_base=KNOWN_VOL.get(code) or 10 ** r.uniform(5.0, 6.8))
        _HIST[code] = (today, bars)
        return bars


def _prev_close(code):
    return _hist(code)[-1]["close"]


def _shares(code):
    return int(KNOWN_SHARES.get(code) or 10 ** _rng("sh", code).uniform(7.3, 9.0))


def _today_bar(code):
    w = _stock(code)
    return {"time": _dash(today_date()), "open": w.open, "high": w.high, "low": w.low,
            "close": w.price, "volume": w.volume}


# ---------- kis_client 대체 함수: 종목 ----------
def get_quote(code):
    with _lock:
        w = _stock(code)
        change = w.price - w.base
        return {"code": code, "price": w.price, "change": change, "rate": round(change / w.base * 100, 2),
                "open": w.open, "high": w.high, "low": w.low, "volume": float(w.volume), "amount": float(w.amount),
                "sign": "2" if change > 0 else "5" if change < 0 else "3", "ts": _now().strftime("%H%M%S"), "live": True}


def get_rest_quotes(codes):
    out = {}
    for c in codes:
        q = get_quote(c)
        q["live"], q["ts"] = False, None
        out[c] = q
    return out


def get_history(code, start, end, period="D", adj="0"):
    bars = list(_hist(code))
    if end >= _compact(today_date()):
        bars.append(_today_bar(code))
    bars = [b for b in bars if start <= b["time"].replace("-", "") <= end]
    return {"name": None, "bars": _agg(bars, period), "pages": 1}


def get_sparks(codes):
    return {c: [{"time": b["time"], "close": b["close"]} for b in _hist(c)[-21:]] for c in codes}


def get_stock_info(code):
    r = _rng("info", code)
    w = _stock(code)
    last = _hist(code)[-250:]
    hi_b = max(last, key=lambda b: b["high"])
    lo_b = min(last, key=lambda b: b["low"])
    hi, lo = max(hi_b["high"], w.high), min(lo_b["low"], w.low)
    shares = _shares(code)
    eps = round(w.base / r.uniform(6, 45))
    bps = round(w.base / r.uniform(0.4, 6))
    return {
        "sector": KNOWN_SECTOR.get(code) or SECTORS[int(r.random() * len(SECTORS))],
        "base": w.base,
        "w52_high": hi, "w52_high_date": _compact(datetime.strptime(hi_b["time"], "%Y-%m-%d")) if hi > w.high else _compact(today_date()),
        "w52_low": lo, "w52_low_date": _compact(datetime.strptime(lo_b["time"], "%Y-%m-%d")) if lo < w.low else _compact(today_date()),
        "amount": float(w.amount),
        "market_cap_eok": float(round(w.price * shares / 1e8)),
        "foreign_ratio": round(r.uniform(5, 45), 2),
        "per": round(w.price / eps, 2), "pbr": round(w.price / bps, 2), "eps": float(eps), "bps": float(bps),
        "listed_shares": float(shares),
        "upper_limit": _round_px(w.base * 1.3), "lower_limit": _round_px(w.base * 0.7),
        "turnover": round(w.volume / shares * 100, 2),
        "vol_vs_prev": round(w.volume / max(1, _hist(code)[-1]["volume"]) * 100, 1),
        "frgn_net_qty": float(int(w.volume * _rng("fn", code, int(time.time() // 60)).uniform(-0.08, 0.08))),
        "pgm_net_qty": float(int(w.volume * _rng("pn", code, int(time.time() // 60)).uniform(-0.05, 0.05))),
        "short_ok": code not in DEMO_NO_SHORT, "credit_ok": code != "326030",
        "status": DEMO_STATUS.get(code, []),
    }


_INV = {}


def _inv(code):
    """일봉과 나란히 만든 투자자별 순매수(주)와 외국인 보유율 (최근 30거래일만 보유율 있음)"""
    bars = _hist(code)
    key = (code, bars[-1]["time"])
    with _lock:
        if key in _INV:
            return _INV[key]
        r = _rng("inv", code)
        shares = _shares(code)
        foreign, inst, indiv = [], [], []
        for b in bars:
            v = b["volume"]
            f, o = int(v * r.uniform(-0.12, 0.12)), int(v * r.uniform(-0.10, 0.10))
            foreign.append(f)
            inst.append(o)
            indiv.append(-(f + o) + int(v * r.gauss(0, 0.015)))
        ratios = [None] * len(bars)
        cur = r.uniform(8, 40)
        for i in range(len(bars) - 1, len(bars) - 31, -1):
            ratios[i] = round(min(max(cur, 0.1), 99.9), 2)
            cur -= foreign[i] / shares * 100     # 하루 전 보유율 = 오늘 보유율 - 오늘 외국인 순매수 / 상장주식수
        _INV[key] = (foreign, inst, indiv, ratios)
        return _INV[key]


def get_investor_daily(code, date):
    bars = _hist(code)
    foreign, inst, indiv, ratios = _inv(code)
    idx = [i for i, b in enumerate(bars) if b["time"].replace("-", "") <= date]
    rows = [{"date": bars[i]["time"], "close": bars[i]["close"], "individual": float(indiv[i]),
             "foreign": float(foreign[i]), "institution": float(inst[i]), "foreign_ratio": ratios[i]}
            for i in reversed(idx[-30:])]
    return {"rows": rows, "market": "UN"}


def get_orderbook(code, market="J"):
    """가상 호가 10단: 현재가 위로 매도, 아래로 매수. 2초마다 잔량만 바뀜"""
    w = _stock(code)
    t = _tick(w.price)
    r = _rng("book", code, int(time.time() // 2))
    unit = max(20, int(w.avgv * 0.004))
    chg = lambda: float(r.choice((0, 0, 0, -1, 1)) * int(unit * r.uniform(0.01, 0.15)))   # 직전 대비 증감 (가끔만 0이 아님)
    asks = [{"price": w.price + n * t, "qty": float(int(unit * r.uniform(0.3, 2.6))), "chg": chg()} for n in range(10, 0, -1)]
    bids = [{"price": max(t, w.price - (n - 1) * t), "qty": float(int(unit * r.uniform(0.3, 2.6))), "chg": chg()} for n in range(1, 11)]
    return {"available": True, "asks": asks, "bids": bids,
            "total_ask": float(int(sum(x["qty"] for x in asks) * r.uniform(1.6, 2.4))),
            "total_bid": float(int(sum(x["qty"] for x in bids) * r.uniform(1.6, 2.4))),
            "time": _now().strftime("%H%M%S")}


def get_ticks(code, market="J"):
    """가상 최근 체결 10건: 현재가 근처 가격, 2초마다 새로 만들어짐"""
    w = _stock(code)
    t = _tick(w.price)
    r = _rng("ticks", code, int(time.time() // 2))
    rows = [{"time": _now().strftime("%H%M%S"), "price": w.price + r.choice((-1, 0, 0, 1)) * t,
             "qty": float(int(max(1, w.avgv * 0.0006 * r.uniform(0.1, 3)))), "side": r.choice(("buy", "sell"))} for _ in range(10)]
    return {"available": True, "rows": rows, "strength": {"buy": 35 + int(_rng("str", code, int(time.time() // 20)).random() * 40), "n": 100}}


def get_members(code, market="J"):
    """가상 거래원: 회원사 이름은 실제 증권사 이름, 수량은 거래량 기준으로 2초마다 조금씩 흔들림"""
    w = _stock(code)
    r = _rng("mem", code, int(time.time() // 3))
    names = ["키움증권", "NH투자증권", "신한투자증권", "한국투자증권", "미래에셋증권", "삼성증권", "KB증권", "대신증권"]
    base = max(1000, int(w.volume * 0.12))
    def side(tag):
        rr = _rng("mem" + tag, code, 1)
        order = names[:]; rr.shuffle(order)
        qs = sorted((int(base * rr.uniform(0.35, 1.0) * r.uniform(0.97, 1.03)) for _ in range(5)), reverse=True)
        return [{"name": order[i], "qty": float(qs[i]), "ratio": round(qs[i] / max(1, w.volume) * 100, 2), "chg": float(r.choice((0, 0, 1, -1)) * int(base * 0.01))} for i in range(5)]
    return {"available": True, "sell": side("s"), "buy": side("b"),
            "glob": {"sell": float(int(base * 0.1)), "buy": float(int(base * 0.3))}}


def get_nxt_quote(code):
    w = _stock(code)
    r = _rng("nxt", code, int(time.time() // 30))
    p = _round_px(w.price * (1 + r.gauss(0, 0.002)))
    return {"available": True, "price": p, "volume": float(int(w.volume * 0.03)),
            "open": p, "high": max(p, _round_px(p * 1.003)), "low": min(p, _round_px(p * 0.997)),
            "base": w.base, "change": p - w.base, "rate": round((p - w.base) / w.base * 100, 2)}


def get_regular_close(code, debug=False):
    """데모: 16:00 이후·개장 전에 정규장 종가를 현재가 근처 가상값으로"""
    w = _stock(code)
    c = _round_px(w.price * (1 + _rng("reg", code, today_date()).gauss(0, 0.008)))
    return {"available": True, "date": _compact(today_date()), "close": c, "prev_close": w.base,
            "change": c - w.base, "rate": round((c - w.base) / w.base * 100, 2)}


def get_expected(code):
    n = _now()
    m = n.hour * 60 + n.minute
    if n.weekday() >= 5 or not (510 <= m < 540 or 920 <= m < 930):   # 08:30~09:00, 15:20~15:30
        return {"available": False, "msg": "데모: 동시호가 시간(08:30~09:00, 15:20~15:30)에만 나와요"}
    w = _stock(code)
    p = _round_px(w.price * (1 + _rng("exp", code, int(time.time() // 5)).gauss(0, 0.003)))
    return {"available": True, "price": p, "change": p - w.base, "rate": round((p - w.base) / w.base * 100, 2),
            "volume": float(int(w.avgv * 0.02)), "vi": False}


def get_stock_name(code):
    return f"데모종목{code}"


# ---------- kis_client 대체 함수: 지수·환율·시장 ----------
_ISER = {}


def _idx_series(key, last_close, vol, end_excl=None):
    ck = (key, last_close, end_excl, today_date())
    with _lock:
        if ck not in _ISER:
            if len(_ISER) > 50:
                _ISER.clear()
            _ISER[ck] = _series("I" + key, last_close, vol, 400, lambda v: 0.01, 0.0, end_excl)
        return _ISER[ck]


def _kr_walk(key):
    return _walk("K" + key, lambda: _Walk("K" + key, KR_INDEX_BASE[key], lambda v: 0.01, anchor_rng=0.015, sigma=0.00006, clamp=0.1))


def get_kr_indices(names=None):
    names = names or {"kospi": "코스피", "kosdaq": "코스닥"}
    out = []
    for key in ("kospi", "kosdaq"):
        w = _kr_walk(key)
        hist = _idx_series(key, KR_INDEX_BASE[key], KR_INDEX_VOL[key])
        change = round(w.price - w.base, 2)
        rate = round(change / w.base * 100, 2)
        r = _rng("breadth", key, today_date())
        total = 960 if key == "kospi" else 1750
        up_share = min(max(0.5 + rate / 6 + r.uniform(-0.06, 0.06), 0.08), 0.92)
        up, down = int(total * up_share * 0.9), int(total * (1 - up_share) * 0.9)
        year = hist[-250:]
        yh, yl = max(year, key=lambda b: b["high"]), min(year, key=lambda b: b["low"])
        out.append({
            "key": key, "name": names[key], "price": w.price, "change": change, "rate": rate,
            "closes": [b["close"] for b in hist[-17:]],
            "detail": {"open": w.open, "high": w.high, "low": w.low, "up": float(up), "down": float(down),
                       "flat": float(total - up - down), "upper": float(r.randint(0, 6)), "lower": float(r.randint(0, 3)),
                       "amount_mil": float(int((12_000_000 if key == "kospi" else 8_000_000) * _progress())),
                       "volume_k": float(int((200_000 if key == "kospi" else 900_000) * _progress())),
                       "year_high": yh["high"], "year_high_date": _compact(datetime.strptime(yh["time"], "%Y-%m-%d")),
                       "year_low": yl["low"], "year_low_date": _compact(datetime.strptime(yl["time"], "%Y-%m-%d"))},
        })
    return out


US_BETA = {"dji": 0.8, "spx": 1.0, "comp": 1.3, "sox": 2.0}   # 같은 날 시장 방향에 대한 민감도


def _us_bars(key):
    """미국 지수 일봉(오래된 순). 직전 거래일 종가를 날짜로 고정하고, 지수끼리 같은 방향으로 움직이게 (장이 끝난 뒤 값처럼)"""
    last_day = _prev_weekdays(1, today_date())[0]
    market = _rng("us-market", last_day).uniform(-0.014, 0.016)           # 그날 미국 증시 전체 방향
    r = _rng("us", key, last_day)
    prev = US_INDEX_BASE[key]
    last = round(prev * (1 + market * US_BETA[key] + r.gauss(0, 0.003)), 2)
    bars = list(_idx_series(key, prev, US_INDEX_VOL[key], end_excl=last_day))   # 직전 거래일 전날까지, 마지막 종가 = prev
    o = round(prev * (1 + r.gauss(0, 0.003)), 2)
    bars.append({"time": _dash(last_day), "open": o, "high": round(max(o, last) * (1 + abs(r.gauss(0, 0.003))), 2),
                 "low": round(min(o, last) * (1 - abs(r.gauss(0, 0.003))), 2), "close": last, "volume": 0})
    return last_day, bars


def get_us_indices(items=None):
    names = {"dji": "다우", "spx": "S&P500", "comp": "나스닥", "sox": "필라델피아 반도체"}
    out = []
    for key in ("dji", "spx", "comp", "sox"):
        last_day, bars = _us_bars(key)
        last, prev = bars[-1]["close"], bars[-2]["close"]
        out.append({"key": key, "name": names[key], "price": last, "change": round(last - prev, 2),
                    "rate": round((last - prev) / prev * 100, 2), "date": _compact(last_day),
                    "closes": [b["close"] for b in bars[-17:]],
                    "detail": {"open": bars[-1]["open"], "high": bars[-1]["high"], "low": bars[-1]["low"]}})
    return out


def get_index_history(key, start, end, period="D"):
    kr_names = {"kospi": "코스피", "kosdaq": "코스닥"}
    us_names = {"dji": "다우", "spx": "S&P500", "comp": "나스닥", "sox": "필라델피아 반도체"}
    if key in KR_INDEX_BASE:
        bars = _idx_series(key, KR_INDEX_BASE[key], KR_INDEX_VOL[key])
        w = _kr_walk(key)
        if end >= _compact(today_date()):
            bars = bars + [{"time": _dash(today_date()), "open": w.open, "high": w.high, "low": w.low, "close": w.price, "volume": 0}]
        name = kr_names[key]
    elif key in US_INDEX_BASE:
        _, bars = _us_bars(key)
        name = us_names[key]
    else:
        raise ValueError("지원하지 않는 지수예요.")
    bars = [b for b in bars if start <= b["time"].replace("-", "") <= end]
    return {"name": name, "bars": _agg(bars, period)}


def get_fx_history(key, start, end, period="D"):
    """데모 환율 차트: 오늘 값에서 거꾸로 이어지는 가상 일별 종가 (같은 키면 항상 같은 모양)"""
    if key not in ("usd", "jpy"):
        raise ValueError("지원하지 않는 환율이에요.")
    r = _rng("fxh", key)
    v = get_fx()["price"] if key == "usd" else get_fx_jpy()["price"]
    d, rev = today_date(), []
    while len(rev) < 1100:
        if d.weekday() < 5:
            rev.append({"time": _dash(d), "open": round(v, 2), "high": round(v, 2), "low": round(v, 2), "close": round(v, 2), "volume": 0})
            v *= 1 + r.gauss(0, 0.004)
        d -= timedelta(days=1)
    bars = [b for b in reversed(rev) if start <= b["time"].replace("-", "") <= end]
    return {"name": "원/달러" if key == "usd" else "원/100엔", "bars": _agg(bars, period)}


def get_qqq():
    """나스닥100 ETF: 같은 날 나스닥 지수 등락률을 따라가고, 거기에 아주 조금만 흔들림"""
    _, bars = _us_bars("comp")
    comp_rate = bars[-1]["close"] / bars[-2]["close"] - 1
    base = 633.93
    price = round(base * (1 + comp_rate * 1.03 + 0.0003 * math.sin(time.time() / 15)), 2)
    change = round(price - base, 2)
    return {"price": price, "change": change, "rate": round(change / base * 100, 2), "base": base,
            "session": "데모", "market": "BAQ"}


def get_us_quote(symb, hint=None):
    """데모: 티커마다 고정된 기준가에서 천천히 흔들리는 가상 시세 (모르는 티커도 가상 값으로 나옴)"""
    r = _rng("usq", symb)
    base = round(r.uniform(20, 900), 2)
    t = time.time()
    rate = round(r.uniform(-3, 3) + 0.15 * math.sin(t / 20 + base), 2)
    price = round(base * (1 + rate / 100), 2)
    hi, lo = round(price * 1.012, 2), round(price * 0.988, 2)
    return {"price": price, "change": round(price - base, 2), "rate": rate, "open": round(base * 1.002, 2), "high": hi, "low": lo,
            "volume": int(r.uniform(2e6, 8e7)), "sign": "2" if rate >= 0 else "5", "market": "NAS", "session": "데모"}


def get_us_info(symb):
    r = _rng("usinfo", symb)
    q = get_us_quote(symb)
    p = q["price"]
    return {"w52_high": round(p * r.uniform(1.15, 1.8), 2), "w52_low": round(p * r.uniform(0.45, 0.85), 2),
            "w52_high_date": "20260312", "w52_low_date": "20250421", "per": round(r.uniform(8, 60), 2), "pbr": round(r.uniform(1, 14), 2),
            "eps": round(p / r.uniform(10, 50), 2), "bps": round(p / r.uniform(2, 12), 2), "cap": round(p * r.uniform(5e8, 3e9)),
            "shares": round(r.uniform(5e8, 3e9)), "amount": round(q["volume"] * p), "prev_volume": int(q["volume"] * 0.9), "prev_close": round(p - q["change"], 2)}


def get_us_history(symb, start, end, period="D"):
    """데모: 티커마다 고정된 시드의 가상 일봉 (최근 3년)을 만들어 기간·주기에 맞춰 돌려줌"""
    r = _rng("ush", symb)
    price = r.uniform(30, 600)
    bars, d = [], today_date() - timedelta(days=1100)
    while d <= today_date():
        if d.weekday() < 5:
            o = price
            price = max(5.0, price * (1 + r.gauss(0.0004, 0.018)))
            hi, lo = max(o, price) * (1 + abs(r.gauss(0, 0.006))), min(o, price) * (1 - abs(r.gauss(0, 0.006)))
            bars.append({"time": _dash(d), "open": round(o, 2), "high": round(hi, 2), "low": round(lo, 2),
                         "close": round(price, 2), "volume": int(r.uniform(2e6, 6e7))})
        d += timedelta(days=1)
    f = get_us_quote(symb)["price"] / bars[-1]["close"]   # 마지막 종가가 목록의 현재가 근처가 되게 맞춤
    for b in bars:
        for k in ("open", "high", "low", "close"):
            b[k] = round(b[k] * f, 2)
    bars = [b for b in bars if start <= b["time"].replace("-", "") <= end]
    return {"bars": _agg(bars, period)}


def get_fx():
    w = _walk("FX", lambda: _Walk("FX", 1334.5, lambda v: 0.1, anchor_rng=0.004, sigma=0.00002, clamp=0.05))
    change = round(w.price - w.base, 2)
    return {"price": w.price, "change": change, "rate": round(change / w.base * 100, 2), "date": _compact(today_date())}


def get_fx_jpy():
    krw = get_fx()
    w = _walk("JPY", lambda: _Walk("JPY", 157.0, lambda v: 0.05, anchor_rng=0.004, sigma=0.00002, clamp=0.05))
    price = krw["price"] / w.price * 100
    prev = (krw["price"] - krw["change"]) / w.base * 100
    return {"price": round(price, 2), "change": round(price - prev, 2), "rate": round((price - prev) / prev * 100, 2), "jpy": w.price, "date": krw["date"]}


def get_nq_futures():
    w = _walk("NQF", lambda: _Walk("NQF", 26400.0, lambda v: 1.0, anchor_rng=0.01, sigma=0.0003, clamp=0.03))
    change = round(w.price - w.base, 2)
    return {"price": round(w.price, 2), "change": change, "rate": round(change / w.base * 100, 2), "prev": round(w.base, 2),
            "time": int(time.time()) - 600, "delay": 600, "source": "mock"}


def get_vix():
    w = _walk("VIX", lambda: _Walk("VIX", 16.8, lambda v: 0.01, anchor_rng=0.08, sigma=0.0003, clamp=0.3))
    change = round(w.price - w.base, 2)
    return {"price": w.price, "change": change, "rate": round(change / w.base * 100, 2), "date": _compact(today_date()), "code": "VIX"}


_FLOW = {}


def _flow(key, scale):
    """투자자 순매수·프로그램매매처럼 시간이 지나며 천천히 쌓이는 값"""
    with _lock:
        today = today_date()
        st = _FLOW.get(key)
        if st is None or st["date"] != today:
            r = _rng("flow", key, today)
            st = _FLOW[key] = {"date": today, "v": r.gauss(0, scale), "t": time.time(), "rnd": random.Random(r.random())}
        n = int(min(time.time() - st["t"], 60))
        if n >= 1:
            st["t"] += n
            for _ in range(n):
                st["v"] += st["rnd"].gauss(0, scale * 0.01)
        return st["v"]


def get_market_investor():
    out = {"time": _now().strftime("%H:%M")}
    for key, scale in (("kospi", 1800.0), ("kosdaq", 600.0)):
        f, i = _flow(key + "f", scale), _flow(key + "i", scale * 0.6)
        out[key] = {"foreign": round(f), "inst": round(i), "person": round(-(f + i) * 0.97 + _flow(key + "p", scale * 0.1))}
    return out


def get_program_trade():
    t = (_now() - timedelta(minutes=1)).strftime("%H:%M")
    out = {}
    for key, scale in (("kospi", 1500.0), ("kosdaq", 500.0)):
        arb, non = _flow(key + "a", scale * 0.1), _flow(key + "n", scale)
        out[key] = {"total": round(arb + non), "arb": round(arb), "nonarb": round(non), "time": t}
    return out


# ---------- 연결·상태 (실제 접속은 하지 않음) ----------
def get_status():
    return {"phase": "mock", "mock": True, "ws_ready": True, "subscribed_codes": [], "sub_cap": None,
            "priority_code": None, "blocked": [], "rest_speed": {}}


def ensure_subscribed(code):
    pass


def set_priority(code):
    pass


def set_background(flag):
    pass


def _blocked(*args, **kwargs):
    raise RuntimeError("데모 모드라서 KIS에 접속하지 않아요")


# 데모 모드에서 브라우저가 쓸 로컬 파일 (평소에는 cdn.jsdelivr.net에서 받는 것들)
CDN_PRETENDARD = "https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.css"
CDN_CHARTS = "https://cdn.jsdelivr.net/npm/lightweight-charts@4.2.0/dist/lightweight-charts.standalone.production.js"
LOCAL_PRETENDARD = "/static/vendor/pretendard/pretendardvariable.css"
LOCAL_CHARTS = "/static/vendor/lightweight-charts.standalone.production.js"
VENDOR_FILES = ["static/vendor/lightweight-charts.standalone.production.js",
                "static/vendor/pretendard/pretendardvariable.css",
                "static/vendor/pretendard/woff2/PretendardVariable.woff2"]


def localize_html(html):
    """화면 파일이 부르는 외부 주소(CDN)를 로컬 파일 주소로 바꿈 -> 브라우저도 외부에 접속하지 않음"""
    return html.replace(CDN_PRETENDARD, LOCAL_PRETENDARD).replace(CDN_CHARTS, LOCAL_CHARTS)


def block_outbound():
    """이 서버 프로세스의 외부 접속을 소켓 수준에서 막음 (127.0.0.1·localhost만 허용).
    어떤 코드 경로(진단용 주소 포함)든 DNS 조회와 연결 시도 자체가 실패해요."""
    import errno
    import socket

    def allowed(host):
        h = (host.decode() if isinstance(host, bytes) else str(host or "")).lower()
        return h in ("", "localhost", "::1", "0.0.0.0", "::") or h.startswith("127.")

    def host_of(addr):
        return addr[0] if isinstance(addr, tuple) else addr

    orig_connect, orig_connect_ex, orig_gai = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def connect(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not allowed(host_of(address)):
            raise OSError(errno.ECONNREFUSED, f"데모 모드: 외부 접속 차단 ({host_of(address)})")
        return orig_connect(self, address)

    def connect_ex(self, address):
        if self.family in (socket.AF_INET, socket.AF_INET6) and not allowed(host_of(address)):
            return errno.ECONNREFUSED
        return orig_connect_ex(self, address)

    def getaddrinfo(host, *args, **kwargs):
        if not allowed(host):
            raise socket.gaierror(socket.EAI_NONAME, f"데모 모드: 외부 이름 조회 차단 ({host})")
        return orig_gai(host, *args, **kwargs)

    socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo = connect, connect_ex, getaddrinfo


def get_kb_orders(date=None, ccls="0"):
    """데모: KB 체결/미체결 모양의 가상 주문 (보기 전용)"""
    base = {"acc": "KB 주계좌", "accId": "1", "orgNo": "", "kind": "현금매수", "type": "지정가", "route": "스마트(K)", "amend": "", "reject": "", "fillPrice": 0.0}
    rows = [
        dict(base, no="0060000714", code="005930", name="삼성전자", side="buy", sideNm="매수", price=220000.0, qty=1.0, filled=0.0, remain=1.0, time="153015"),
        dict(base, no="0060000713", code="005380", name="현대차", side="sell", sideNm="매도", price=260000.0, qty=3.0, filled=1.0, remain=2.0, fillPrice=260000.0, time="141200"),
        dict(base, no="0060000712", code="000660", name="SK하이닉스", side="buy", sideNm="매수", price=180000.0, qty=2.0, filled=2.0, remain=0.0, fillPrice=179500.0, time="093010"),
        dict(base, no="0060000711", code="005930", name="삼성전자", side="buy", sideNm="매수", price=210000.0, qty=1.0, filled=0.0, remain=0.0, amend="취소", time="091500"),
    ]
    if ccls == "1": rows = [r for r in rows if r["filled"] > 0]
    elif ccls == "2": rows = [r for r in rows if r["remain"] > 0]
    import kb_client
    return {"date": date or kb_client._kst_today(), "orders": rows, "errors": [], "cancelEnabled": True, "amendMaxPct": 10, "newEnabled": True,
            "orderLimits": {"maxAmt": 3000000, "dayMaxAmt": 10000000, "maxPct": 10, "pinRequired": False},
            "accounts": [{"id": "1", "name": "KB 주계좌"}, {"id": "2", "name": "KB 가족계좌"}]}


def cancel_kb_order(acc_id, order_no, code, qty=None):
    """데모: 실제로 취소하지 않고 성공 응답만"""
    return {"ok": True, "message": "정상적으로 취소주문 완료되었습니다. (데모)", "name": code}


def amend_kb_order(acc_id, order_no, code, price, qty=None, mode="all", limits=None):
    """데모: 실제로 정정하지 않고 성공 응답만"""
    return {"ok": True, "message": "정상적으로 정정주문 완료되었습니다. (데모)", "name": code}


def kb_order_capacity(acc_id, code, side):
    """데모: 가상 주문가능 (매수 현금 5,000,000원, 매도 보유 10주)"""
    return {"side": side, "cash": 5_000_000} if side == "buy" else {"side": "sell", "qty": 10}


def place_kb_order(acc_id, side, code, price, qty, nonce, ref_price=None, limits=None, trading_ok=True, pin=None, name=None):
    """데모: 실제로 주문하지 않고 성공 응답만 (한도·PIN 검사는 실제 코드와 같게 확인하려면 kb_client 를 쓰세요)"""
    p, q = int(price), int(qty)
    if p * q > 3_000_000:
        raise RuntimeError("1회 주문금액 한도(3,000,000원)를 넘어요 (데모)")
    return {"ok": True, "message": f"정상적으로 {'매수' if side == 'buy' else '매도'}주문 완료되었습니다. (데모, 실제 주문 아님)", "name": name or code}


def get_kb_balance(force=False):
    """데모: KB 잔고 모양의 가상 값 (계좌 2개를 합침: 삼성전자는 두 계좌에 나뉘어 있고, 목록에 없는 종목도 하나 넣음)"""
    import kb_client

    def acct(rows, cash):
        hs, cost, val = [], 0, 0
        for code, name, qty, avg, price in rows:
            c, v = qty * avg, qty * price
            cost += c; val += v
            hs.append({"code": code, "name": name, "kind": "현금", "qty": qty, "avg": float(avg), "price": float(price),
                       "val": float(v), "pnl": float(v - c), "rate": round((v / c - 1) * 100, 2)})
        return {"total": float(val + cash), "stock_val": float(val), "cost": float(cost), "pnl": float(val - cost), "rate": round((val / cost - 1) * 100, 2) if cost else 0.0,
                "cash": float(cash), "cash_d2": float(cash), "withdrawable": float(cash), "holdings": hs, "others": 0}

    a = acct([("005930", "삼성전자", 30, 175000, 182500), ("005935", "삼성전자우", 103, 98000, 101500),
              ("009150", "삼성전기", 25, 110000, 128000)], 850_000)
    b = acct([("005930", "삼성전자", 16, 179000, 182500), ("000660", "SK하이닉스", 7, 905000, 868000)], 400_000)
    data = kb_client.merge_accounts([("위탁", a), ("연금", b)])
    data["fetched_at"] = int(time.time())
    return data


def get_index_minutes(key):
    """데모: 국내 지수 당일 5분 간격 가짜 분 데이터 (09:00~15:30, 장중이면 지금까지)"""
    if key not in KR_INDEX_BASE:
        raise ValueError("국내 지수만 지원해요.")
    now = datetime.now(KST)
    day = now
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    live = now.weekday() < 5 and 9 * 60 <= now.hour * 60 + now.minute < 15 * 60 + 30
    if now.weekday() < 5 and now.hour < 9:
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    rnd = random.Random(f"imin-{key}-{day:%Y%m%d}")
    prev = KR_INDEX_BASE[key]
    p, bars = prev * (1 + rnd.uniform(-0.004, 0.004)), []
    for i in range(0, 391, 5):
        m = 9 * 60 + i
        if live and m > now.hour * 60 + now.minute:
            break
        o = p
        p *= 1 + rnd.gauss(0, 0.0012)
        hi, lo = max(o, p) * (1 + abs(rnd.gauss(0, 0.0004))), min(o, p) * (1 - abs(rnd.gauss(0, 0.0004)))
        bars.append({"t": f"{m // 60:02d}:{m % 60:02d}", "d": f"{day:%Y-%m-%d}", "open": round(o, 2), "high": round(hi, 2),
                     "low": round(lo, 2), "close": round(p, 2), "volume": rnd.randint(2000, 90000)})
    # 전 거래일 12:30~15:30 (차트 왼쪽에 어둡게 붙는 부분): 마지막 종가가 전일 종가(prev)와 같게 만듦
    pday = day - timedelta(days=1)
    while pday.weekday() >= 5:
        pday -= timedelta(days=1)
    prnd = random.Random(f"itail-{key}-{pday:%Y%m%d}")
    q, tail = prev * (1 + prnd.uniform(-0.004, 0.004)), []
    for i in range(0, 181, 5):
        m = 12 * 60 + 30 + i
        o = q
        q *= 1 + prnd.gauss(0, 0.0012)
        tail.append({"t": f"{m // 60:02d}:{m % 60:02d}", "d": f"{pday:%Y-%m-%d}", "open": o, "high": max(o, q) * 1.0003, "low": min(o, q) * 0.9997, "close": q, "volume": prnd.randint(2000, 90000)})
    off = prev - tail[-1]["close"]
    for b in tail:
        for k in ("open", "high", "low", "close"):
            b[k] = round(b[k] + off, 2)
    return {"name": "코스피" if key == "kospi" else "코스닥", "date": f"{day:%Y-%m-%d}", "prev": prev, "step": 5, "bars": bars,
            "prev_tail": {"date": f"{pday:%Y-%m-%d}", "bars": tail}}


# ---------- 휴장일 · 공매도 · 신용잔고 · 시간외 일별 · 순위 · 업종 (데모) ----------
def get_holidays():
    y = today_date().year
    return {"fetched": _compact(today_date()), "days": [f"{y}1225", f"{y}1231", f"{y + 1}0101"]}


def _trading_days(n):
    d, out = today_date(), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= timedelta(days=1)
    return out


def get_short_sale(code):
    r = _rng("short", code)
    base = _prev_close(code)
    rows = []
    for d in _trading_days(30):
        vol = r.randint(20000, 400000)
        sq = int(vol * r.uniform(0.01, 0.12))
        rows.append({"date": _compact(d), "close": round(base * r.uniform(0.96, 1.04)), "qty": sq,
                     "ratio": round(sq / vol * 100, 2), "amount": sq * base})
    return {"rows": rows}


def get_credit_balance(code):
    r = _rng("credit", code)
    qty = r.randint(500000, 9000000)
    base = _prev_close(code)
    rows = []
    for d in _trading_days(30):
        rows.append({"date": _compact(d), "close": round(base * r.uniform(0.96, 1.04)), "loan_qty": qty,
                     "loan_rate": round(qty / r.randint(40000000, 90000000) * 100, 2), "stln_qty": r.randint(1000, 90000)})
        qty = max(100000, qty + r.randint(-150000, 150000))
    return {"rows": rows}


_DEMO_FIN = ("005930", "009150", "005380", "000660", "035420", "329180")       # 실적·추정이 나오는 종목 (실제 KIS도 일부 대형주만 줌)
_DEMO_FIN_NONE = ("032500", "069500")                                         # 실적도 의견도 없는 종목


def get_fin_opinion(code):
    r = _rng("fin", code)
    price, y = _prev_close(code), today_date().year
    est = None
    if code in _DEMO_FIN:
        sales, m, rows = r.uniform(8e4, 2e6), r.uniform(0.03, 0.12), {k: [] for k in ("sales", "op", "net", "eps", "per", "roe", "debt")}
        shares = _shares(code)
        for i in range(5):
            op = sales * (m if not (code == "329180" and i == 0) else -0.02)       # 적자 해가 있는 종목도 하나
            net = op * 0.8
            eps = net * 1e8 / shares
            for k, v in (("sales", round(sales)), ("op", round(op)), ("net", round(net)), ("eps", round(eps)),
                         ("per", round(price / eps, 1) if eps > 0 else None), ("roe", round(m * 110 if op > 0 else -4.1, 1)), ("debt", round(r.uniform(25, 90), 1))):
                rows[k].append(v)
            sales *= r.uniform(1.02, 1.3)
            m *= r.uniform(0.9, 1.5)
        if code == "000660":
            rows = {k: rows[k] for k in ("sales", "op", "net", "eps")}             # 지표를 덜 주는 종목
        est = {"years": [{"y": str(y - 3 + i), "m": "12", "est": i >= 3} for i in range(5)], "rows": rows, "date": _compact(today_date() - timedelta(days=39))}
    ops = []
    if code not in _DEMO_FIN_NONE:
        firms = ["가온증권", "나래증권", "다온증권", "라온증권", "마루증권", "바른증권", "새봄증권", "아람증권", "한빛투자증권", "해오름증권", "큰나무증권"]
        day = today_date()
        for f in firms[:1 if code == "042700" else r.randint(4, 11)]:
            day -= timedelta(days=r.randint(2, 13))
            goal = _round_px(price * r.uniform(1.0, 1.7))
            kind = r.choices(("buy", "hold", "none"), (8, 2, 1))[0]
            ops.append({"firm": f, "date": _compact(day), "kind": kind, "text": {"buy": "매수", "hold": "중립", "none": "NotRated"}[kind],
                        "goal": None if kind == "none" else goal, "prev": r.choice((None, goal, _round_px(goal * 0.9), _round_px(goal * 1.1)))})
    return {"est": est, "opinions": ops, "days": 180, "partial": []}


def get_overtime_daily(code):
    r = _rng("ovtm", code)
    base = _prev_close(code)
    rows = []
    for d in _trading_days(30):
        price = round(base * r.uniform(0.97, 1.03))
        chg = round(price - base * r.uniform(0.98, 1.02))
        rows.append({"date": _compact(d), "price": price, "change": chg, "rate": round(chg / max(price - chg, 1) * 100, 2),
                     "volume": r.randint(2000, 600000)})
    return {"rows": rows}


_RANK_NAMES = [("005930", "삼성전자"), ("000660", "SK하이닉스"), ("042700", "한미반도체"), ("032500", "케이엠더블유"), ("005380", "현대차"),
               ("329180", "HD현대중공업"), ("009150", "삼성전기"), ("353200", "대덕전자"), ("326030", "SK바이오팜"), ("004020", "현대제철"),
               ("035420", "NAVER"), ("035720", "카카오"), ("051910", "LG화학"), ("006400", "삼성SDI"), ("207940", "삼성바이오로직스"),
               ("068270", "셀트리온"), ("105560", "KB금융"), ("055550", "신한지주"), ("012330", "현대모비스"), ("066570", "LG전자")]


def get_rank(kind, market="all"):
    r = _rng("rank", kind, market, str(int(time.time() // 20)))
    rows = []
    for i, (code, name) in enumerate(_RANK_NAMES):
        price = _prev_close(code)
        rate = round(r.uniform(0.5, 18) * (1 if kind != "down" else -1) if kind != "amount" else r.uniform(-6, 9), 2)
        vol = r.randint(300000, 40000000)
        rows.append({"code": code, "name": name, "price": price, "change": round(price * rate / 100), "rate": rate, "volume": vol,
                     "amount": vol * price, "rank": str(i + 1)})
    if kind == "up":
        rows.sort(key=lambda x: -x["rate"])
    elif kind == "down":
        rows.sort(key=lambda x: x["rate"])
    else:
        rows.sort(key=lambda x: -x["amount"])
    for i, x in enumerate(rows):
        x["rank"] = str(i + 1)
    return {"rows": rows}


_SECTORS = ["전기·전자", "화학", "금융", "운수장비", "의약품", "서비스업", "철강·금속", "기계", "유통업", "건설업", "통신업", "음식료품", "전기가스업", "보험", "증권"]


def get_sectors(market="kospi"):
    r = _rng("sector", market, str(int(time.time() // 30)))
    rows = []
    for i, n in enumerate(_SECTORS):
        price = round(r.uniform(500, 9000), 2)
        rate = round(r.uniform(-2.5, 3.2), 2)
        rows.append({"code": f"{i + 5:04d}", "name": n, "price": price, "change": round(price * rate / 100, 2), "rate": rate,
                     "volume": r.randint(2000, 90000), "amount": r.randint(50000, 9000000)})
    rows.sort(key=lambda x: -x["rate"])
    return {"rows": rows}


def get_feature_rank(kind, market="all"):
    r = _rng("feat", kind, market, str(int(time.time() // 20)))
    rows = []
    for code, name in _RANK_NAMES:
        price = _prev_close(code)
        rate = round(r.uniform(-4, 9) if kind in ("high", "power", "frgn", "orgn") else (r.uniform(0.5, 12) if kind == "expup" else -r.uniform(0.5, 12)), 2)
        if kind == "low": rate = round(-r.uniform(0.5, 9), 2)
        x = {"code": code, "name": name, "price": price, "change": round(price * rate / 100), "rate": rate, "volume": r.randint(300000, 40000000), "m1": 0, "m2": None}
        if kind == "high": x["m1"], x["m2"] = round(price * r.uniform(1.0, 1.03)), round(r.uniform(97, 100), 2)
        elif kind == "low": x["m1"], x["m2"] = round(price * r.uniform(0.97, 1.0)), round(r.uniform(100, 103), 2)
        elif kind in ("frgn", "orgn"):
            x["m1"] = r.randint(5000, 900000); x["m2"] = round(x["m1"] * price / 1e6)
        elif kind == "power": x["m1"] = round(r.uniform(110, 480), 2)
        else: x["m1"] = r.randint(1000, 300000); x["m2"] = x["m1"] * price
        rows.append(x)
    if kind in ("frgn", "orgn"): rows.sort(key=lambda x: -x["m2"])
    elif kind == "power": rows.sort(key=lambda x: -x["m1"])
    elif kind == "expdown" or kind == "low": rows.sort(key=lambda x: x["rate"])
    else: rows.sort(key=lambda x: -x["rate"])
    for i, x in enumerate(rows): x["rank"] = str(i + 1)
    return {"rows": rows}


def get_kb_realized(start, end):
    """데모: 실현손익 (기간 안의 가상 매도 내역)"""
    import kb_client
    items = [
        {"date": "20261203", "accId": "1", "acc": "KB 주계좌", "code": "005380", "name": "현대차", "qty": 3.0, "sellPrice": 281000.0, "buyPrice": 262500.0, "buyAmt": 787500.0, "sellAmt": 843000.0, "fee": 1250.0, "tax": 1686.0, "pl": 52564.0, "yld": 6.67},
        {"date": "20261117", "accId": "1", "acc": "KB 주계좌", "code": "005930", "name": "삼성전자", "qty": 5.0, "sellPrice": 196000.0, "buyPrice": 205000.0, "buyAmt": 1025000.0, "sellAmt": 980000.0, "fee": 1450.0, "tax": 1960.0, "pl": -48410.0, "yld": -4.72},
        {"date": "20261105", "accId": "2", "acc": "KB 가족계좌", "code": "000660", "name": "SK하이닉스", "qty": 2.0, "sellPrice": 190000.0, "buyPrice": 172000.0, "buyAmt": 344000.0, "sellAmt": 380000.0, "fee": 560.0, "tax": 760.0, "pl": 34680.0, "yld": 10.08},
        {"date": "20261028", "accId": "1", "acc": "KB 주계좌", "code": "005930", "name": "삼성전자", "qty": 10.0, "sellPrice": 210000.0, "buyPrice": 190000.0, "buyAmt": 1900000.0, "sellAmt": 2100000.0, "fee": 3100.0, "tax": 4200.0, "pl": 192700.0, "yld": 10.14},
        {"date": "20260921", "accId": "1", "acc": "KB 주계좌", "code": "035420", "name": "NAVER", "qty": 4.0, "sellPrice": 240000.0, "buyPrice": 251000.0, "buyAmt": 1004000.0, "sellAmt": 960000.0, "fee": 1480.0, "tax": 1920.0, "pl": -47400.0, "yld": -4.72},
    ]
    items = [x for x in items if start <= x["date"] <= end]
    return {"start": start, "end": end, "items": items, "errors": [], "accounts": [{"id": "1", "name": "KB 주계좌"}, {"id": "2", "name": "KB 가족계좌"}], "partial": False}


def get_stock_minutes(code):
    """데모: 국내 종목 당일 5분 가짜 분 데이터 (09:00~15:30, 장중이면 지금까지). 마지막 종가는 현재가에 맞춤"""
    import re
    if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
        raise ValueError("국내 종목 코드가 아니에요.")
    with _lock:
        w = _stock(code)
        base, price, vol = w.base, w.price, w.volume
    now = datetime.now(KST)
    day = now
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    if now.weekday() < 5 and now.hour < 9:
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
    live = now.weekday() < 5 and 9 * 60 <= now.hour * 60 + now.minute < 15 * 60 + 30
    rnd = random.Random(f"smin-{code}-{day:%Y%m%d}")
    n = 79
    walk, p = [], base
    for i in range(n):
        p *= 1 + rnd.gauss(0, 0.0016)
        walk.append(p)
    k = (price - walk[-1]) / n          # 마지막 값이 현재가가 되도록 기울기 보정
    walk = [x + k * (i + 1) for i, x in enumerate(walk)]
    bars, o = [], base
    for i in range(n):
        m = 9 * 60 + i * 5
        if live and m > now.hour * 60 + now.minute:
            break
        c = walk[i]
        hi, lo = max(o, c) * (1 + abs(rnd.gauss(0, 0.0007))), min(o, c) * (1 - abs(rnd.gauss(0, 0.0007)))
        bars.append({"t": f"{m // 60:02d}:{m % 60:02d}", "d": f"{day:%Y-%m-%d}", "open": _round_px(o), "high": _round_px(hi),
                     "low": _round_px(lo), "close": _round_px(c), "volume": int(vol / n * rnd.uniform(0.3, 1.8))})
        o = c
    return {"date": f"{day:%Y-%m-%d}", "prev": base, "step": 5, "bars": bars}


def get_us_minutes(symb):
    """데모: 미국 종목 5분 가짜 분 데이터 (정규장 현지 09:30~16:00 = 한국 23:30~06:00 겨울 기준) + 전 거래일 마지막 3시간 꼬리"""
    import re
    if not re.fullmatch(r"[A-Z]{1,5}", symb or ""):
        raise ValueError("미국 종목 코드가 아니에요.")
    q = get_us_quote(symb)
    price, base = q["price"], round(q["price"] - (q.get("change") or 0), 2)
    day = today_date()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    pday = day - timedelta(days=1)
    while pday.weekday() >= 5:
        pday -= timedelta(days=1)

    def walk(d, n, start, end, seed):
        rnd = random.Random(f"usmin-{symb}-{d:%Y%m%d}-{seed}")
        w, p = [], start
        for _ in range(n):
            p *= 1 + rnd.gauss(0, 0.0012)
            w.append(p)
        k = (end - w[-1]) / n
        w = [x + k * (i + 1) for i, x in enumerate(w)]
        out, o = [], start
        for i, c in enumerate(w):
            hi, lo = max(o, c) * (1 + abs(rnd.gauss(0, 0.0006))), min(o, c) * (1 - abs(rnd.gauss(0, 0.0006)))
            out.append((i, round(o, 2), round(hi, 2), round(lo, 2), round(c, 2), int(rnd.uniform(2e4, 2e5))))
            o = c
        return out

    def kst_bar(d, i, row, base_min):
        m = base_min + i * 5            # 한국시간 분(자정부터, 다음 날로 넘어갈 수 있음)
        dd = d + timedelta(days=m // 1440)
        mm = m % 1440
        return {"t": f"{mm // 60:02d}:{mm % 60:02d}", "d": f"{dd:%Y-%m-%d}", "open": row[1], "high": row[2], "low": row[3], "close": row[4], "volume": row[5]}

    open_min = 23 * 60 + 30
    prev_close = base
    pw = walk(pday, 78, base * 0.99, base, "p")
    tail = [kst_bar(pday, i, r, open_min) for i, r in enumerate(pw)][-36:]
    cw = walk(day, 78, base, price, "c")
    bars = [kst_bar(day, i, r, open_min) for i, r in enumerate(cw)]
    return {"date": f"{day:%Y-%m-%d}", "prev": prev_close, "step": 5, "bars": bars, "live": False,
            "sess": {"d": f"{day:%Y-%m-%d}", "t": "23:30", "len": 385},
            "prev_tail": {"date": f"{pday:%Y-%m-%d}", "bars": tail}}


def get_us_index_minutes(key):
    """데모: 미국 지수 5분 가짜 분 데이터 (get_us_minutes와 같은 모양)"""
    if key not in ("dji", "spx", "comp", "sox"):
        raise ValueError("지원하지 않는 미국 지수예요.")
    r = get_us_minutes("IDX" + key.upper()[:2])
    base = {"dji": 50000.0, "spx": 7200.0, "comp": 24000.0, "sox": 8800.0}[key]
    f = base / (r["prev"] or base)
    for b in r["bars"] + r["prev_tail"]["bars"]:
        for k in ("open", "high", "low", "close"):
            b[k] = round(b[k] * f, 2)
    r["prev"] = round(r["prev"] * f, 2)
    return r


def get_div_info(code):
    """데모: 배당수익률 가짜 값 (종목마다 고정, 일부는 배당 없음)"""
    r = _rng("div", code)
    if r.random() < 0.25:
        return {"yield": None, "settle_month": 12}
    return {"yield": round(r.uniform(0.3, 6.5), 2), "settle_month": 12}


def install(kc):
    """kis_client의 시세 함수를 데모 함수로 교체하고, KIS로 나가는 접속(토큰 발급·웹소켓)을 막음"""
    for name in ("get_quote", "get_rest_quotes", "get_history", "get_sparks", "get_stock_info", "get_investor_daily",
                 "get_nxt_quote", "get_regular_close", "get_expected", "get_orderbook", "get_ticks", "get_members", "get_stock_name", "get_kr_indices", "get_us_indices",
                 "get_index_history", "get_index_minutes", "get_stock_minutes", "get_us_minutes", "get_us_index_minutes", "get_qqq", "get_us_quote", "get_us_history", "get_fx", "get_fx_jpy", "get_vix", "get_fx_history", "get_market_investor", "get_program_trade", "get_us_info", "get_holidays", "get_short_sale", "get_credit_balance", "get_overtime_daily", "get_fin_opinion", "get_rank", "get_sectors", "get_feature_rank",
                 "get_status", "ensure_subscribed", "set_priority", "set_background"):
        setattr(kc, name, globals()[name])
    kc.start_background = lambda: print("[데모] 데모 모드: KIS 웹소켓에 접속하지 않아요", flush=True)
    kc.restart = lambda: print("[데모] 데모 모드라서 KIS 연결을 다시 시작하지 않아요", flush=True)
    kc._get_access_token = _blocked
    kc._get_approval_key = _blocked
