"""미국 지수(다우·S&P500·나스닥·필라델피아 반도체) 당일 5분 분 차트 — 야후 파이낸스 공개 차트 주소(키 불필요, 읽기 전용).
KIS 해외지수 분봉은 최근 약 100분(1분봉)만 줘서(2026-12-25 집 PC 실측) 하루 전체를 못 그림 → 야후 ^GSPC 등 5분봉 5일치를 씀
(같은 날 실측: 거래일 78봉(현지 09:30~15:55), 조기 폐장일 43봉(09:30~13:00 마감 값 포함), 시각은 UTC 초, 정규장만, close null 0).
비공식 주소라 막히거나 형식이 바뀔 수 있음 → 호출하는 쪽(kis_client.get_us_index_minutes)이 KIS 최근 100분으로 대체함."""
import threading
import time
from datetime import datetime, timedelta, timezone

import requests

SYMBOLS = {"dji": "^DJI", "spx": "^GSPC", "comp": "^IXIC", "sox": "^SOX"}
TTL_LIVE = 30
TTL_CLOSED = 300
FAIL_TTL = 300
_lock = threading.Lock()
_cache = {}      # key -> {"at", "data"}
_fail = {}       # key -> (시각, 메시지)


def parse_chart(j, now=None):
    """야후 차트 응답(5분, 5일, 정규장만) -> {"date", "prev", "step": 5, "bars", "live", "sess", "prev_tail"} (시각은 한국시간). 값이 없으면 ValueError"""
    res = j["chart"]["result"][0]
    m = res.get("meta") or {}
    ts = res.get("timestamp") or []
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    o, h, l, c, v = (q.get(k) or [] for k in ("open", "high", "low", "close", "volume"))
    off = m.get("gmtoffset") or 0
    days = {}
    for i, t in enumerate(ts):
        if i >= len(c) or c[i] is None:
            continue
        loc = datetime.fromtimestamp(t + off, timezone.utc)
        kst = datetime.fromtimestamp(t + 9 * 3600, timezone.utc)
        px = c[i]
        days.setdefault(loc.strftime("%Y-%m-%d"), []).append({
            "t": kst.strftime("%H:%M"), "d": kst.strftime("%Y-%m-%d"), "_loc": loc.hour * 60 + loc.minute, "_kst": kst.replace(tzinfo=None),
            "open": round(o[i] if i < len(o) and o[i] is not None else px, 2), "high": round(h[i] if i < len(h) and h[i] is not None else px, 2),
            "low": round(l[i] if i < len(l) and l[i] is not None else px, 2), "close": round(px, 2), "volume": int((v[i] if i < len(v) and v[i] else 0))})
    if not days:
        raise ValueError("분 데이터가 비어 있어요")
    keys = sorted(days)
    day = keys[-1]
    bars = days[day]
    early = bars[-1]["_loc"] == 13 * 60      # 조기 폐장일: 마지막 봉이 현지 13:00(마감 값, 5분을 채우는 봉이 아니라 마감 한 점)
    if early and len(bars) >= 2:             # 종목 차트(12:55 봉까지)와 오른쪽 끝이 같도록 마감 값을 앞 봉에 합침
        cl, last = bars[-1], bars[-2]
        last["close"], last["high"], last["low"] = cl["close"], max(last["high"], cl["high"]), min(last["low"], cl["low"])
        last["volume"] += cl["volume"]
        bars = bars[:-1]
    length = 205 if early else 385
    open_k = bars[0]["_kst"] - timedelta(minutes=bars[0]["_loc"] - (9 * 60 + 30))
    now_k = datetime.fromtimestamp((now or time.time()) + 9 * 3600, timezone.utc).replace(tzinfo=None)
    strip = lambda bs: [{k: x[k] for k in ("t", "d", "open", "high", "low", "close", "volume")} for x in bs]
    prev = m.get("previousClose")
    data = {"date": day, "prev": round(prev, 2) if prev else None, "step": 5, "bars": strip(bars), "source": "yahoo",
            "live": open_k <= now_k <= open_k + timedelta(minutes=length + 5),
            "sess": {"d": open_k.strftime("%Y-%m-%d"), "t": open_k.strftime("%H:%M"), "len": length}}
    if len(keys) >= 2:
        pb = days[keys[-2]]
        if not data["prev"] and pb:
            data["prev"] = pb[-1]["close"]
        if len(pb) >= 6:
            data["prev_tail"] = {"date": keys[-2], "bars": strip(pb[-36:])}
    return data


def get_minutes(key):
    sym = SYMBOLS.get(key)
    if not sym:
        raise ValueError("지원하지 않는 미국 지수예요.")
    now = time.time()
    with _lock:
        c = _cache.get(key)
        if c and now - c["at"] < (TTL_LIVE if c["data"]["live"] else TTL_CLOSED):
            return c["data"]
        f = _fail.get(key)
        if f and now - f[0] < FAIL_TTL:
            raise RuntimeError(f[1])
    try:
        r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/" + requests.utils.quote(sym, safe=""),
                         params={"interval": "5m", "range": "5d", "includePrePost": "false"}, headers={"User-Agent": "Mozilla/5.0"}, timeout=8)
        r.raise_for_status()
        data = parse_chart(r.json(), now)
    except Exception as e:
        msg = f"야후 지수 분봉 실패: {type(e).__name__}: {e}"
        with _lock:
            _fail[key] = (now, msg)
        raise RuntimeError(msg)
    with _lock:
        _cache[key] = {"at": now, "data": data}
        _fail.pop(key, None)
    return data
