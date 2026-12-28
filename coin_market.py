"""코인 상세 '시장' 탭 정보 (2026-12-29, 읽기 전용·참고용).

한 코인에 대해 아래를 모아서 돌려줌. 각 부분은 서로 독립이라 하나가 실패해도 나머지는 나가고, 실패한 부분은 None.
- 업비트 유의 표시: /v1/market/all?is_details=true 의 market_event (투자유의 warning, 주의 caution 5종). 30분 캐시
- 시가총액·순위·유통량·최고가 대비: CoinGecko 공개 API(coins/markets, 원화 기준 상위 500). 15분 캐시. 심볼로 찾음(같은 심볼이면 순위가 높은 쪽)
- 파생시장: 바이낸스 선물 공개 API(펀딩비·미결제약정·계정 롱숏 비율). 바이낸스에 선물이 없는 코인은 None. 60초 캐시
- 시장 심리: 공포탐욕지수(alternative.me)·비트코인 도미넌스(CoinGecko global). 15분 캐시
키가 필요 없는 공개 API만 씀. 약관·접속 사정으로 막히면 해당 부분만 비고 앱은 그대로 동작함. 데모는 가짜 값(외부 접속 없음).
"""
import threading
import time

import requests

import upbit_client

MOCK = upbit_client.MOCK
_UA = {"User-Agent": "StockTick/1.0 (personal dashboard)"}
_lock = threading.Lock()
_cache = {}                 # key -> (저장시각, 값, 성공여부)

WARN_TTL, CAP_TTL, DERIV_TTL, MOOD_TTL = 1800, 900, 60, 900
FAIL_TTL = 300              # 실패는 5분 동안 다시 묻지 않음 (바이낸스는 60초)
CAUTION = {"PRICE_FLUCTUATIONS": "가격 급등락", "TRADING_VOLUME_SOARING": "거래량 급증", "DEPOSIT_AMOUNT_SOARING": "입금량 급증",
           "GLOBAL_PRICE_DIFFERENCES": "해외 가격 차이", "CONCENTRATION_OF_SMALL_ACCOUNTS": "소수 계정 집중"}


def _cached(key, ttl, fn, fail_ttl=FAIL_TTL):
    """성공은 ttl, 실패(예외)는 fail_ttl 동안 그대로 돌려줌. 실패했어도 이전 성공 값이 있으면 그걸 계속 씀"""
    now = time.time()
    with _lock:
        c = _cache.get(key)
    if c and now - c[0] < (ttl if c[2] else fail_ttl):
        return c[1]
    try:
        v = fn()
        with _lock:
            _cache[key] = (now, v, True)
        return v
    except Exception as e:
        print(f"[코인시장] {key} 조회 실패: {type(e).__name__}: {e}", flush=True)
        with _lock:
            _cache[key] = (now, c[1] if c else None, False)
        return c[1] if c else None


def _get(url, params=None, timeout=6):
    r = requests.get(url, params=params, headers=_UA, timeout=timeout)
    r.raise_for_status()
    return r.json()


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# ---------- 업비트 유의·주의 ----------
def _warnings():
    def go():
        out = {}
        for m in upbit_client._get("/market/all", {"is_details": "true"}):
            ev = m.get("market_event") or {}
            out[m.get("market")] = {"warning": bool(ev.get("warning")),
                                    "caution": [CAUTION.get(k, k) for k, v in (ev.get("caution") or {}).items() if v]}
        return out
    return _cached("warn", WARN_TTL, go)


# ---------- CoinGecko 시가총액 ----------
def _gecko_rows():
    def go():
        rows = []
        for page in (1, 2):
            rows += _get("https://api.coingecko.com/api/v3/coins/markets",
                         {"vs_currency": "krw", "order": "market_cap_desc", "per_page": 250, "page": page, "sparkline": "false"}, timeout=10)
        by = {}
        for r in rows:       # 순위가 높은 것부터 오므로 같은 심볼은 첫 번째가 큰 코인
            by.setdefault(str(r.get("symbol") or "").upper(), r)
        return by
    return _cached("gecko", CAP_TTL, go)


def _cap(sym):
    r = (_gecko_rows() or {}).get(sym)
    if not r or not _num(r.get("market_cap")):
        return None
    return {"krw": _num(r.get("market_cap")), "rank": r.get("market_cap_rank"), "circ": _num(r.get("circulating_supply")),
            "max": _num(r.get("max_supply")), "ath": _num(r.get("ath")), "ath_pct": _num(r.get("ath_change_percentage")),
            "ath_date": str(r.get("ath_date") or "")[:10]}


# ---------- 바이낸스 선물 ----------
def _deriv(sym):
    def go():
        base = "https://fapi.binance.com"
        p = _get(f"{base}/fapi/v1/premiumIndex", {"symbol": f"{sym}USDT"})      # 선물이 없는 코인이면 400 -> 예외 -> None
        out = {"funding": (_num(p.get("lastFundingRate")) or 0) * 100, "next": p.get("nextFundingTime"), "mark": _num(p.get("markPrice")),
               "oi_usd": None, "long_pct": None, "ls": None}
        try:
            oi = _num(_get(f"{base}/fapi/v1/openInterest", {"symbol": f"{sym}USDT"}).get("openInterest"))
            if oi is not None and out["mark"]:
                out["oi_usd"] = oi * out["mark"]
        except Exception:
            pass
        try:
            ls = _get(f"{base}/futures/data/globalLongShortAccountRatio", {"symbol": f"{sym}USDT", "period": "1h", "limit": 1})
            if ls:
                out["ls"] = _num(ls[-1].get("longShortRatio"))
                out["long_pct"] = (_num(ls[-1].get("longAccount")) or 0) * 100
        except Exception:
            pass
        return out
    return _cached("deriv|" + sym, DERIV_TTL, go, fail_ttl=DERIV_TTL)


# ---------- 시장 심리 ----------
def _mood():
    def go():
        out = {"fng": None, "fng_label": None, "btc_dom": None, "cap_chg": None}
        try:
            d = (_get("https://api.alternative.me/fng/", {"limit": 1}).get("data") or [{}])[0]
            out["fng"], out["fng_label"] = int(d.get("value")), d.get("value_classification")
        except Exception:
            pass
        try:
            g = _get("https://api.coingecko.com/api/v3/global").get("data") or {}
            out["btc_dom"] = _num((g.get("market_cap_percentage") or {}).get("btc"))
            out["cap_chg"] = _num(g.get("market_cap_change_percentage_24h_usd"))
        except Exception:
            pass
        if out["fng"] is None and out["btc_dom"] is None:
            raise RuntimeError("심리 지표를 하나도 못 받았어요.")
        return out
    return _cached("mood", MOOD_TTL, go)


# ---------- 데모 ----------
def _mock(code):
    sym = upbit_client.market_of(code).split("-", 1)[-1]
    h = sum(map(ord, sym))
    warn = h % 11 == 0
    return {"warning": warn, "caution": [] if h % 5 else ["거래량 급증"],
            "cap": {"krw": (h % 90 + 10) * 1e12 / (h % 7 + 1), "rank": h % 60 + 1, "circ": 1.2e7 * (h % 9 + 1), "max": 1.2e7 * (h % 9 + 1) * 1.5 if h % 2 else None,
                    "ath": 1.5e8, "ath_pct": -((h % 70) + 5.0), "ath_date": "2025-10-06"},
            "deriv": None if h % 4 == 0 else {"funding": round(((h % 21) - 8) / 1000, 4), "next": None, "mark": None,
                                              "oi_usd": (h % 40 + 2) * 1e8, "long_pct": 40 + h % 25, "ls": round((40 + h % 25) / (60 - h % 25), 2)},
            "market": {"fng": 13 + h % 70, "fng_label": "Fear", "btc_dom": 56.4, "cap_chg": -1.3}}


def get_info(code):
    """{warning, caution[], cap{}|None, deriv{}|None, market{}|None}. 코인 코드가 아니면 ValueError"""
    if not upbit_client.is_coin(code):
        raise ValueError("코인 코드가 아니에요.")
    if MOCK:
        return _mock(code)
    market = upbit_client.market_of(code)
    sym = market.split("-", 1)[-1]
    w = (_warnings() or {}).get(market) or {}
    return {"warning": bool(w.get("warning")), "caution": w.get("caution") or [],
            "cap": _cap(sym), "deriv": _deriv(sym), "market": _mood()}
