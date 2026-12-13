"""나스닥100 선물(NQ) 참고 시세 — 야후 파이낸스 공개 차트 주소(NQ=F, 키 불필요, 읽기 전용).
KIS 해외선물은 CME 시세 신청이 없으면 거절돼서(2026-12-14 실측 EGW00550) 대신 씀. 야후 값은 약 10분 지연(2026-12-14 실측 611초).
비공식 주소라 막히거나 형식이 바뀔 수 있음 → 실패하면 화면이 칸을 숨김. 60초 캐시(실패는 5분)라 서버가 많이 두드리지 않음."""
import threading
import time

import requests

URL = "https://query1.finance.yahoo.com/v8/finance/chart/NQ=F"
TTL = 60
FAIL_TTL = 300
_lock = threading.Lock()
_cache = {"at": 0.0, "data": None, "err": None, "err_at": 0.0}


def parse_chart(j, now):
    """야후 차트 응답 -> {price, change, rate, delay, prev, time}. 값이 없으면 ValueError"""
    res = j["chart"]["result"][0]
    m = res["meta"]
    price = m.get("regularMarketPrice")
    prev = m.get("chartPreviousClose") or m.get("previousClose")
    t = m.get("regularMarketTime")
    if not price or not prev or not t:
        raise ValueError("시세 값이 비어 있어요")
    change = price - prev
    return {"price": round(price, 2), "change": round(change, 2), "rate": round(change / prev * 100, 2),
            "prev": round(prev, 2), "time": int(t), "delay": max(0, int(now - t)), "source": "yahoo"}


def get_nq():
    now = time.time()
    with _lock:
        if _cache["data"] and now - _cache["at"] < TTL:
            return _cache["data"]
        if _cache["err"] and now - _cache["err_at"] < FAIL_TTL:
            raise RuntimeError(_cache["err"])
    try:
        r = requests.get(URL, params={"interval": "1m", "range": "1d"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        r.raise_for_status()
        data = parse_chart(r.json(), now)
    except Exception as e:
        with _lock:
            _cache.update(err=f"{type(e).__name__}: {e}", err_at=now)
            # 최근 성공 값이 있으면(30분 안) 그걸 계속 보여 줌
            if _cache["data"] and now - _cache["at"] < 1800:
                return _cache["data"]
        raise RuntimeError(f"선물 시세 조회 실패: {type(e).__name__}: {e}")
    with _lock:
        _cache.update(at=now, data=data, err=None)
    return data
