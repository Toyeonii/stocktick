"""
한국투자증권(KIS) 실시간 체결가 웹소켓 클라이언트.

- 서버 시작 시 백그라운드 스레드로 웹소켓 세션을 하나 열어두고 계속 유지.
- 프론트에서 관심종목이 추가되면 ensure_subscribed(code)를 호출해 구독 등록.
- 들어오는 체결가는 QUOTE_CACHE(dict)에 저장, /api/quotes 는 이 캐시를 그대로 읽음.

실전투자 기준 세션 당 구독 가능 종목 수는 최대 40개 내외로 제한되어 있음(정책 변동 가능).
"""

import json
import os
import queue
import re
import threading
import time

import requests
import websocket

APP_KEY = os.environ.get("KIS_APP_KEY", "")
APP_SECRET = os.environ.get("KIS_APP_SECRET", "")
IS_VIRTUAL = os.environ.get("KIS_VIRTUAL", "0") == "1"  # 모의투자 계좌면 1

REST_BASE = "https://openapivts.koreainvestment.com:29443" if IS_VIRTUAL \
    else "https://openapi.koreainvestment.com:9443"
WS_URL = "ws://ops.koreainvestment.com:31000" if IS_VIRTUAL \
    else "ws://ops.koreainvestment.com:21000"

MAX_SUBSCRIPTIONS = 38  # 안전 마진 (정책상 40 내외)

# 종목코드 -> 최신 시세 dict
QUOTE_CACHE = {}
_cache_lock = threading.Lock()

_subscribed_codes = set()
_pending_queue = queue.Queue()     # 구독할 종목코드, 또는 ("unsub", 종목코드)

# 실시간 구독 개수 한도 처리 (KIS가 OPSP0008 MAX SUBSCRIBE OVER로 거절하면 그 개수를 한도로 기억)
_sub_lock = threading.Lock()
_sub_ok = []                # 구독 성공한 종목 (오래된 순)
_sub_cap = None             # 알아낸 구독 한도 (모르면 None)
_blocked_until = {}         # 한도 초과로 거절된 종목 -> 다시 신청해 볼 시각
_priority_code = None       # 상세 화면에서 보고 있는 종목 (한도가 차도 이 종목은 구독)
BLOCK_SEC = 300
_ws_ready = threading.Event()
_approval_key = None

# 진단용 상태 - /api/kis-status 에서 그대로 노출
_status = {
    "phase": "not_started",       # not_started -> requesting_approval -> connected -> looping -> error
    "last_error": None,
    "last_error_at": None,
    "connected_at": None,
    "loop_count": 0,              # recv 루프가 몇 번 돌았는지 (스레드 생존 확인용)
    "last_loop_at": None,
    "sub_results": {},            # 종목별 마지막 구독 응답 (KIS가 보낸 메시지)
}


def _handle_control(msg):
    """웹소켓 제어 메시지 처리. 구독 응답이면 결과를 기록하고,
    실패한 종목은 구독 목록에서 빼서 다음 시세 조회 때 다시 신청되게 함.
    반환: 처리한 종목코드(구독 응답이 아니면 None)"""
    header = msg.get("header") or {}
    if header.get("tr_id") != "H0STCNT0":
        return None
    code = header.get("tr_key")
    body = msg.get("body") or {}
    rt_cd, msg1 = body.get("rt_cd"), (body.get("msg1") or "").strip()
    if not code or rt_cd is None:
        return None
    global _sub_cap
    _status["sub_results"][code] = f"{msg1} ({_now()[11:]})"
    upper = msg1.upper()
    if "UNSUB" in upper:
        return code                       # 해지 응답
    if rt_cd == "0":
        with _sub_lock:
            if code not in _sub_ok:
                _sub_ok.append(code)
        return code
    if "ALREADY" in upper:
        return code
    _subscribed_codes.discard(code)
    if body.get("msg_cd") == "OPSP0008" or "MAX SUBSCRIBE" in upper:
        # 구독 개수 한도: 그 개수를 기억하고, 이 종목은 한동안 다시 신청하지 않음 (REST 조회로 대체)
        with _sub_lock:
            first = _sub_cap is None
            _sub_cap = max(1, len(_sub_ok))
            _blocked_until[code] = time.monotonic() + BLOCK_SEC
        _status["sub_cap"] = _sub_cap
        if first:
            print(f"[KIS WS] 실시간 구독은 {_sub_cap}개까지만 허용돼요 (OPSP0008 MAX SUBSCRIBE OVER). "
                  f"나머지 종목은 5초마다 조회로 갱신하고, 상세 화면에서 보는 종목은 우선 구독해요.", flush=True)
        return code
    print(f"[KIS WS] 구독 실패 {code}: [{body.get('msg_cd')}] {msg1} -> 잠시 뒤 다시 신청해요", flush=True)
    return code


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")


def get_status():
    return {**_status, "ws_ready": _ws_ready.is_set(), "subscribed_codes": list(_subscribed_codes),
            "sub_cap": _sub_cap, "priority_code": _priority_code,
            "blocked": sorted(c for c, t in _blocked_until.items() if t > time.monotonic()),
            "rest_speed": _rest_session.stats()}


_http_session = requests.Session()
_http_session.trust_env = False  # 환경변수의 프록시 설정을 무시 (설정된 프록시가 응답 없으면 무한 대기하는 문제 방지)


def _get_approval_key():
    """웹소켓 접속키(approval_key) 발급"""
    url = f"{REST_BASE}/oauth2/Approval"
    body = {
        "grant_type": "client_credentials",
        "appkey": APP_KEY,
        "secretkey": APP_SECRET,
    }
    resp = _http_session.post(url, json=body, timeout=10)
    if resp.status_code != 200:
        print(f"[KIS WS] approval 요청 실패 {resp.status_code}: {resp.text[:300]}", flush=True)
    resp.raise_for_status()
    return resp.json()["approval_key"]


def _subscribe_frame(approval_key, code, tr_type="1"):
    return json.dumps({
        "header": {
            "approval_key": approval_key,
            "custtype": "P",
            "tr_type": tr_type,  # 1=등록, 2=해지
            "content-type": "utf-8",
        },
        "body": {
            "input": {
                "tr_id": "H0STCNT0",  # 실시간 국내주식 체결가 (KRX, 16:00~20:00 애프터마켓 체결도 이 채널로 옴 - 2026-12-01 실측)
                "tr_key": code,
            }
        },
    })


LAST_RAW_TICK = {}  # code -> raw fields 리스트 (디버그용, 부호 규칙 검증용)
LAST_TICK_RECV = {}  # code -> 서버가 H0STCNT0 틱을 마지막으로 받은 시각 (/api/after-debug 표시용)


import collections as _collections
TICK_SIDES = {}   # code -> deque[(체결시각, 가격, 수량, "buy"|"sell")]. 웹소켓으로 받은 틱의 매수/매도 체결 구분 (REST 체결 내역에는 이 구분이 없어서 맞춰 붙임)


def _record_tick_side(code, f, price):
    """H0STCNT0 틱 하나의 매수/매도 구분을 기록. 21번 필드(체결구분: 1 매수, 5 매도)를 먼저 보고,
    값이 이상하면 체결가를 매도1·매수1호가(10·11번)와 비교해서 추정. 둘 다 안 되면 기록 안 함"""
    try:
        qty = float(f[12])
        side = {"1": "buy", "5": "sell"}.get(str(f[21]).strip()) if len(f) > 21 else None
        if side is None:
            ask1, bid1 = float(f[10]), float(f[11])
            side = "buy" if ask1 > 0 and price >= ask1 else "sell" if bid1 > 0 and price <= bid1 else None
        if side:
            TICK_SIDES.setdefault(code, _collections.deque(maxlen=300)).append((str(f[1]), price, qty, side))
    except (ValueError, IndexError):
        pass


def _parse_tick(raw_fields):
    """H0STCNT0 필드 배열 -> 우리 앱에서 쓰는 dict"""
    # 0:종목코드 1:체결시간 2:현재가 3:전일대비부호 4:전일대비 5:전일대비율
    # 6:가중평균가 7:시가 8:고가 9:저가 10:매도호가1 11:매수호가1
    # 12:체결거래량 13:누적거래량 14:누적거래대금 ...
    code = raw_fields[0]
    LAST_RAW_TICK[code] = raw_fields  # 디버그용 원본 저장
    LAST_TICK_RECV[code] = _now()
    sign = raw_fields[3]  # 1상한 2상승 3보합 4하한 5하락
    # 주의: raw_fields[4](전일대비), raw_fields[5](전일대비율)는 이미 부호(-)가 포함된 값.
    # sign으로 다시 곱하면 부호가 두 번 적용돼 뒤집힘 (REST와 동일한 실수였음).
    try:
        price = float(raw_fields[2])
        change = float(raw_fields[4])
        rate = float(raw_fields[5])
        open_ = float(raw_fields[7])
        high = float(raw_fields[8])
        low = float(raw_fields[9])
        volume = float(raw_fields[13])
        amount = float(raw_fields[14])  # 누적거래대금(원)
    except (ValueError, IndexError):
        return None

    _record_tick_side(code, raw_fields, price)
    return {
        "code": code,
        "price": price,
        "change": change,
        "rate": rate,
        "open": open_,
        "high": high,
        "low": low,
        "volume": volume,
        "amount": amount,
        "sign": sign,
        "ts": raw_fields[1],
        "recv": time.time(),   # 서버가 받은 시각 (오래된 틱을 거르는 데 씀, _tick_usable)
        "live": True,
    }


def ensure_subscribed(code):
    """아직 구독 안 한 종목코드면 구독 큐에 넣음 (백그라운드 스레드가 실제 전송).
    구독 한도에 걸린 상태면 신청하지 않음 (그 종목은 REST 조회로 갱신됨)"""
    if code in _subscribed_codes:
        return
    if _blocked_until.get(code, 0) > time.monotonic():
        return
    cap = _sub_cap or MAX_SUBSCRIPTIONS
    if len(_subscribed_codes) >= cap:
        return
    _pending_queue.put(code)


def set_priority(code):
    """상세 화면에서 보는 종목은 구독 한도가 차 있어도 실시간으로 받도록,
    가장 오래된 다른 구독 하나를 해지하고 이 종목을 구독함"""
    global _priority_code
    _priority_code = code
    if code in _subscribed_codes:
        return
    _blocked_until.pop(code, None)
    cap = _sub_cap or MAX_SUBSCRIPTIONS
    with _sub_lock:
        victims = [c for c in _sub_ok if c != code]
        full = len(_subscribed_codes) >= cap
    if full and victims:
        _pending_queue.put(("unsub", victims[0]))
    _pending_queue.put(("prio", code))


# 백그라운드 갱신(관심종목 시세·지수)에서 나가는 요청이면 True. 화면에서 누른 요청보다 뒤로 미룸
_bg = threading.local()


def set_background(flag):
    _bg.on = bool(flag)


class _ThrottledSession(requests.Session):
    """KIS REST 호출 속도 조절 + 한도 초과 시 재시도.
    KIS는 초당 호출 수를 넘으면 HTTP 500 + "초당 거래건수를 초과하였습니다"(EGW00201)로 응답함.
    - 모든 요청을 일정 간격으로 보냄. 화면에서 누른 요청(차트·종목 정보 등)이 백그라운드 갱신보다 먼저
    - 한도 초과를 받으면 간격을 1.25배로 늘리고(최대 KIS_RPS 간격의 2배, 1초 이하), 3번 연속 성공하면 15%씩 줄임
      -> 한도 초과가 줄면서도 몇 초 안에 원래 속도로 돌아옴
      (첫 수정본은 최대 1초·10번 연속 성공 조건이라 시작할 때 몇 번 걸리면 1분 넘게 초당 1건으로 느려졌음)"""

    SLOW_FACTOR = 1.25
    RECOVER_AFTER = 3       # 이만큼 연속 성공하면
    RECOVER_FACTOR = 0.85   # 간격을 이만큼 줄임

    def __init__(self, rps):
        super().__init__()
        self.trust_env = False
        self._base = 1.0 / max(1.0, rps)
        self._interval = self._base
        self.MAX_INTERVAL = min(1.0, self._base * 2)
        self._cond = threading.Condition()
        self._next = 0.0
        self._fg_waiting = 0      # 차례를 기다리는 화면 요청 수
        self._slow_logged = False
        self._last_log = 0.0       # 속도 변경 기록은 1분에 한 번만
        self._ok_streak = 0
        self.limited_count = 0     # 확인용: 서버 시작 후 한도 초과 횟수
        self.failed_count = 0      # 확인용: 재시도를 다 써도 한도 초과로 끝난 요청 수 (화면에 빈칸이 생김)

    def _wait_turn(self):
        fg = not getattr(_bg, "on", False)
        with self._cond:
            if fg:
                self._fg_waiting += 1
            else:
                # 화면 요청이 기다리는 중이면 양보
                while self._fg_waiting > 0:
                    self._cond.wait(timeout=0.2)
            now = time.monotonic()
            wait = self._next - now
            self._next = max(now, self._next) + self._interval
        if wait > 0:
            time.sleep(wait)
        if fg:
            with self._cond:
                self._fg_waiting -= 1
                self._cond.notify_all()

    def _on_limited(self):
        with self._cond:
            self.limited_count += 1
            self._ok_streak = 0
            self._interval = min(self.MAX_INTERVAL, self._interval * self.SLOW_FACTOR)
            self._next = max(self._next, time.monotonic() + self._interval)
            if not self._slow_logged and time.monotonic() - self._last_log > 60:
                self._slow_logged = True
                self._last_log = time.monotonic()
                print(f"[KIS REST] 초당 호출 한도 초과 -> 잠시 호출 간격을 늘려요 ({self._interval:.2f}초)", flush=True)

    def _on_ok(self):
        with self._cond:
            self._ok_streak += 1
            if self._ok_streak >= self.RECOVER_AFTER and self._interval > self._base:
                self._ok_streak = 0
                self._interval = max(self._base, self._interval * self.RECOVER_FACTOR)
            if self._slow_logged and self._interval <= self._base:
                self._slow_logged = False   # 되돌린 건 따로 기록하지 않음 (기록이 너무 잦아서)

    def stats(self):
        with self._cond:
            return {"초당_현재": round(1 / self._interval, 2), "초당_상한(KIS_RPS)": round(1 / self._base, 2),
                    "한도초과_누적": self.limited_count, "최종실패_누적": self.failed_count}

    @staticmethod
    def _rate_limited(resp):
        if resp.status_code not in (200, 500):
            return False
        t = resp.text[:300]
        return "EGW00201" in t or "초당 거래건수" in t

    def request(self, method, url, *args, **kwargs):
        for attempt in range(8):   # 처음 한도에 걸렸을 때 속도를 낮추는 동안 포기하지 않도록 넉넉히
            self._wait_turn()
            resp = super().request(method, url, *args, **kwargs)
            if not self._rate_limited(resp):
                self._on_ok()
                break
            self._on_limited()
        else:
            with self._cond:
                self.failed_count += 1
        if resp.status_code >= 400 and not self._rate_limited(resp):
            # raise_for_status()는 URL만 남기므로 KIS가 보낸 실제 메시지를 함께 기록
            # (한도 초과는 위에서 따로 한 줄로 알리므로 제외)
            path = url.split("?")[0].rsplit("/", 1)[-1]
            print(f"[KIS REST] HTTP {resp.status_code} ({path}): {resp.text[:160]}", flush=True)
        return resp


# 초당 호출 수 (KIS 실전 한도보다 넉넉히 낮게). .env의 KIS_RPS로 조정 가능
try:
    KIS_RPS = float(os.environ.get("KIS_RPS", "10"))
except ValueError:
    KIS_RPS = 10.0
_rest_session = _ThrottledSession(KIS_RPS)

_access_token_lock = threading.Lock()
_access_token = {"token": None, "expires_at": 0}

REST_QUOTE_CACHE = {}          # code -> {"data": {...}, "fetched_at": ts}
REST_QUOTE_TTL_AFTER = 2       # 초. 평일 16:00~20:00(KRX 애프터마켓) 조회 주기. 화면이 2초마다 물어서 실제로는 2~4초
REST_QUOTE_TTL = 5             # 초. 멀티종목 시세로 여러 종목을 한 번에 받으므로 짧게 (실시간 구독 못 한 종목의 갱신 주기)
REST_TIMEOUT = 5               # 초 (KIS 장애/점검 시 요청 스레드가 오래 안 묶이도록 짧게)


# 토큰을 파일에 보관해서 서버를 재시작해도 재사용 (KIS는 토큰 발급 횟수를 제한함, 대략 1분 1회)
from paths import app_path
TOKEN_FILE = app_path(".kis_token.json")
TOKEN_RETRY_SEC = 65          # 발급 실패 후 이 시간 동안은 다시 요청하지 않음 (제한이 계속 연장되지 않도록)
_token_fail = {"at": 0.0, "msg": None}
_token_file_checked = False


def _load_token_file():
    """저장된 토큰이 같은 앱키로 발급됐고 아직 유효하면 사용"""
    try:
        with open(TOKEN_FILE, encoding="utf-8") as f:
            d = json.load(f)
        if d.get("app_key_prefix") == APP_KEY[:8] and d.get("virtual") == IS_VIRTUAL \
                and time.time() < d.get("expires_at", 0) - 60:
            _access_token["token"] = d["token"]
            _access_token["expires_at"] = d["expires_at"]
            left = (d["expires_at"] - time.time()) / 3600
            print(f"[KIS REST] 저장된 access token 재사용 (남은 시간 약 {left:.1f}시간)", flush=True)
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"[KIS REST] 저장된 토큰 읽기 실패(무시하고 새로 발급): {type(e).__name__}: {e}", flush=True)


def _save_token_file():
    try:
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump({"token": _access_token["token"], "expires_at": _access_token["expires_at"],
                       "app_key_prefix": APP_KEY[:8], "virtual": IS_VIRTUAL}, f)
    except Exception as e:
        print(f"[KIS REST] 토큰 파일 저장 실패(동작에는 지장 없음): {type(e).__name__}: {e}", flush=True)


def _get_access_token():
    """일반 REST 조회용 access token (approval_key와는 별개, 유효기간 24시간)"""
    global _token_file_checked
    with _access_token_lock:
        now = time.time()
        if _access_token["token"] and now < _access_token["expires_at"] - 60:
            return _access_token["token"]

        if not _token_file_checked:
            _token_file_checked = True
            _load_token_file()
            if _access_token["token"] and now < _access_token["expires_at"] - 60:
                return _access_token["token"]

        wait = TOKEN_RETRY_SEC - (now - _token_fail["at"])
        if wait > 0:
            raise RuntimeError(f"접근 토큰 발급 제한으로 {int(wait)}초 후 다시 시도해요 (직전 오류: {_token_fail['msg']})")

        url = f"{REST_BASE}/oauth2/tokenP"
        body = {"grant_type": "client_credentials", "appkey": APP_KEY, "appsecret": APP_SECRET}
        resp = _rest_session.post(url, json=body, timeout=REST_TIMEOUT)
        if resp.status_code != 200:
            _token_fail["at"] = now
            _token_fail["msg"] = f"HTTP {resp.status_code} {resp.text[:200]}"
            print(f"[KIS REST] access token 발급 실패: {_token_fail['msg']}", flush=True)
            raise RuntimeError(f"접근 토큰 발급 실패 ({_token_fail['msg']})")
        data = resp.json()
        _access_token["token"] = data["access_token"]
        _access_token["expires_at"] = now + int(data.get("expires_in", 86400))
        _token_fail["msg"] = None
        _save_token_file()
        print("[KIS REST] access token 발급/갱신 완료 (파일에 저장)", flush=True)
        return _access_token["token"]


_multi_lock = threading.Lock()


def _rest_ttl():
    """평일 16:00~20:00(KRX 애프터마켓)이면 REST_QUOTE_TTL_AFTER, 아니면 REST_QUOTE_TTL"""
    now = datetime.now(KST)
    m = now.hour * 60 + now.minute
    return REST_QUOTE_TTL_AFTER if now.weekday() < 5 and 960 <= m < 1200 else REST_QUOTE_TTL


def _quote_from_multi_row(r):
    """멀티종목 시세 한 줄 -> 앱 시세 dict. 전일대비·등락률은 단일 시세처럼 이미 부호(-) 포함 (실측 확인: 오뚜기 -2000, -0.68)"""
    price = _num(r.get("inter2_prpr"))
    if not price:
        return None
    return {
        "code": r.get("inter_shrn_iscd"),
        "price": price,
        "change": _num(r.get("inter2_prdy_vrss")) or 0.0,
        "rate": _num(r.get("prdy_ctrt")) or 0.0,
        "open": _num(r.get("inter2_oprc")) or 0.0,
        "high": _num(r.get("inter2_hgpr")) or 0.0,
        "low": _num(r.get("inter2_lwpr")) or 0.0,
        "volume": _num(r.get("acml_vol")) or 0.0,
        "amount": _num(r.get("acml_tr_pbmn")) or 0.0,
        "sign": r.get("prdy_vrss_sign", "3"),
        "ts": None,
        "live": False,
    }


def get_rest_quotes(codes):
    """여러 종목 REST 시세를 한 번에 -> {code: 시세 dict}. 멀티종목 시세(FHKST11300006, 30종목씩)로 받고,
    거기서 빠진 종목이나 멀티 조회가 실패했을 때만 종목별 조회(get_rest_quote)로 대신함"""
    out, need = {}, []
    now = time.time()
    for c in codes:
        frozen = closed_cache_get("quotes", c)
        cached = REST_QUOTE_CACHE.get(c)
        if frozen:
            out[c] = frozen
        elif cached and now - cached["fetched_at"] < _rest_ttl():
            if cached["data"]:
                out[c] = cached["data"]
        else:
            need.append(c)
    if not need:
        return out
    with _multi_lock:   # 동시에 온 요청이 같은 종목을 또 조회하지 않게
        now = time.time()
        todo = [c for c in need if not (REST_QUOTE_CACHE.get(c) and now - REST_QUOTE_CACHE[c]["fetched_at"] < _rest_ttl())]
        got = {}
        for i in range(0, len(todo), 30):
            chunk = todo[i:i + 30]
            try:
                status, body = _fetch_multi_price_raw(chunk)
                if status != 200 or body.get("rt_cd") != "0":
                    print(f"[KIS REST] 멀티종목 시세 실패: HTTP {status} [{body.get('msg_cd')}] {body.get('msg1')} -> 종목별 조회로 대신해요", flush=True)
                    continue
                for r in body.get("output") or []:
                    q = _quote_from_multi_row(r)
                    if q and q["code"] in chunk:
                        got[q["code"]] = q
            except Exception as e:
                print(f"[KIS REST] 멀티종목 시세 실패: {type(e).__name__}: {e} -> 종목별 조회로 대신해요", flush=True)
        t = time.time()
        for c, q in got.items():
            REST_QUOTE_CACHE[c] = {"data": q, "fetched_at": t}
        if got:
            closed_cache_put_many("quotes", got)
    for c in need:
        q = got.get(c) or (REST_QUOTE_CACHE.get(c) or {}).get("data")
        if not q:
            q = get_rest_quote(c)   # 멀티 응답에 없던 종목만
        if q:
            out[c] = q
    return out


def get_rest_quote(code):
    """웹소켓 실시간 틱이 없을 때(장마감 등) 쓰는 REST 시세 조회 - 종가/마지막 체결가를 반환"""
    frozen = closed_cache_get("quotes", code)   # 장 마감 후에는 파일에 저장해 둔 종가
    if frozen:
        return frozen
    now = time.time()
    cached = REST_QUOTE_CACHE.get(code)
    if cached and now - cached["fetched_at"] < _rest_ttl():
        return cached["data"]
    # 같은 종목을 다른 요청이 조회 중이면 끝날 때까지 기다렸다가 그 결과를 씀 (중복 호출 방지)
    with _rest_quote_locks_guard:
        lock = _rest_quote_locks.setdefault(code, threading.Lock())
    with lock:
        cached = REST_QUOTE_CACHE.get(code)
        if cached and time.time() - cached["fetched_at"] < _rest_ttl():
            return cached["data"]
        return _fetch_rest_quote(code)


_rest_quote_locks = {}
_rest_quote_locks_guard = threading.Lock()


def _fetch_rest_quote(code):
    now = time.time()

    try:
        token = _get_access_token()
        headers = {
            "authorization": f"Bearer {token}",
            "appkey": APP_KEY,
            "appsecret": APP_SECRET,
            "tr_id": "FHKST01010100",
            "custtype": "P",
        }
        params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}
        resp = _rest_session.get(
            f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-price",
            headers=headers, params=params, timeout=REST_TIMEOUT,
        )
        resp.raise_for_status()
        out = resp.json().get("output", {})
        if not out:
            return None

        # 주의: REST 응답의 prdy_vrss/prdy_ctrt는 이미 부호(-)가 포함된 값이라
        # sign 필드로 다시 곱하면 안 됨 (그러면 부호가 두 번 적용돼 뒤집힘).
        # sign은 표시용(상한/하한 등)으로만 참고.
        sign = out.get("prdy_vrss_sign", "3")  # 1상한 2상승 3보합 4하한 5하락

        result = {
            "code": code,
            "price": float(out.get("stck_prpr") or 0),
            "change": float(out.get("prdy_vrss") or 0),
            "rate": float(out.get("prdy_ctrt") or 0),
            "open": float(out.get("stck_oprc") or 0),
            "high": float(out.get("stck_hgpr") or 0),
            "low": float(out.get("stck_lwpr") or 0),
            "volume": float(out.get("acml_vol") or 0),
            "amount": float(out.get("acml_tr_pbmn") or 0),
            "sign": sign,
            "ts": None,
            "live": False,   # 실시간 체결이 아니라 REST 조회(종가 등)임을 표시
        }
        REST_QUOTE_CACHE[code] = {"data": result, "fetched_at": now}
        if result["price"]:
            closed_cache_put("quotes", code, result)
        return result
    except Exception as e:
        print(f"[KIS REST] 시세 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        REST_QUOTE_CACHE[code] = {"data": None, "fetched_at": now}  # 실패도 잠깐 캐싱(연속 실패로 인한 지연 누적 방지)
        return None


# ---------- 종목 정보 (52주 최고/최저, 시총, PER 등) ----------
# 현재가 조회(FHKST01010100) 응답에 함께 들어있는 값들. 장중에도 자주 바뀌지 않아 1분 캐싱.
STOCK_INFO_CACHE = {}
STOCK_INFO_TTL = 60


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


def get_stock_info(code):
    now = time.time()
    cached = STOCK_INFO_CACHE.get(code)
    if cached and now - cached["fetched_at"] < STOCK_INFO_TTL:
        return cached["data"]

    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010100",
        "custtype": "P",
    }
    params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code}
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-price",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    resp.raise_for_status()
    body = resp.json()
    out = body.get("output") or {}
    if not out:
        raise RuntimeError(body.get("msg1") or "빈 응답")

    data = {
        "sector": (out.get("bstp_kor_isnm") or "").strip() or None,  # 업종명
        "base": _num(out.get("stck_sdpr")),                         # 기준가(전일 종가)
        "w52_high": _num(out.get("w52_hgpr")),
        "w52_high_date": out.get("w52_hgpr_date") or None,
        "w52_low": _num(out.get("w52_lwpr")),
        "w52_low_date": out.get("w52_lwpr_date") or None,
        "amount": _num(out.get("acml_tr_pbmn")),                    # 누적 거래대금(원)
        "market_cap_eok": _num(out.get("hts_avls")),                # 시가총액(억원)
        "foreign_ratio": _num(out.get("hts_frgn_ehrt")),            # 외국인 소진율(%)
        "per": _num(out.get("per")),
        "pbr": _num(out.get("pbr")),
        "eps": _num(out.get("eps")),
        "bps": _num(out.get("bps")),
        "listed_shares": _num(out.get("lstn_stcn")),                # 상장주식수 (보유율 추정용)
        # 아래는 같은 응답에서 더 읽는 값. KIS 문서의 필드명 기준이라 응답에 없으면 None -> 화면에서 그 항목을 숨김
        "upper_limit": _num(out.get("stck_mxpr")),                  # 상한가
        "lower_limit": _num(out.get("stck_llam")),                  # 하한가
        "turnover": _num(out.get("vol_tnrt")),                      # 거래량 회전율(%)
        "vol_vs_prev": _num(out.get("prdy_vrss_vol_rate")),         # 전일 대비 거래량 비율(%)
        "frgn_net_qty": _num(out.get("frgn_ntby_qty")),             # 외국인 당일 순매수 수량(주)
        "pgm_net_qty": _num(out.get("pgtr_ntby_qty")),              # 프로그램매매 당일 순매수 수량(주)
        "short_ok": _flag(out.get("ssts_yn")),                      # 공매도 가능 여부
        "credit_ok": _flag(out.get("crdt_able_yn")),                # 신용 가능 여부
        "status": _status_tags(out),                                # 거래정지·투자경고·단기과열 등
    }
    STOCK_INFO_CACHE[code] = {"data": data, "fetched_at": now}
    return data


# ---------- 투자자별 매매동향 (일별 순매수) ----------
INVESTOR_CACHE = {}
INVESTOR_TTL = 300  # 장 마감 후 집계되는 값이라 5분 캐싱


def _fetch_investor_raw(code, market="J"):
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010900",
        "custtype": "P",
    }
    params = {"FID_COND_MRKT_DIV_CODE": market, "FID_INPUT_ISCD": code}
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-investor",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _fetch_daily_price_raw(code):
    """주식현재가 일자별(FHKST01010400): 최근 30거래일, 일별 외국인 소진율(보유율) 포함"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010400",
        "custtype": "P",
    }
    params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
              "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"}
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-daily-price",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()


def _foreign_ratio_by_date(code):
    """날짜 -> 외국인 소진율(%). 실패해도 매매동향 자체는 보여줘야 하므로 빈 dict 반환"""
    try:
        body = _fetch_daily_price_raw(code)
        return {r["stck_bsop_date"]: _num(r.get("hts_frgn_ehrt"))
                for r in (body.get("output") or []) if r.get("stck_bsop_date")}
    except Exception as e:
        print(f"[KIS REST] 일자별 외국인 보유율 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return {}


def _fetch_investor_daily_raw(code, date, market="J"):
    """종목별 투자자매매동향(일별, FHPTJ04160001): date부터 과거로 30거래일 (최신순)"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHPTJ04160001",
        "custtype": "P",
    }
    params = {
        "FID_COND_MRKT_DIV_CODE": market,   # J: KRX, NX: NXT, UN: 통합 (지원 여부 확인용)
        "FID_INPUT_ISCD": code,
        "FID_INPUT_DATE_1": date,   # 기준일 YYYYMMDD
        "FID_ORG_ADJ_PRC": "",
        "FID_ETC_CLS_CODE": "",
    }
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/investor-trade-by-stock-daily",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    return resp.status_code, resp.json()


INVESTOR_DAILY_CACHE = {}
# 날짜 지정 매매동향 API는 00:00~15:40에 [OPSQ2001] TIME LIMIT 으로 막힘
TIME_LIMIT_CODE = "OPSQ2001"
TIME_LIMIT_MSG = "이전 매매동향은 KIS 제한으로 15:40 이후에 불러올 수 있어요."


def _time_limited(code, date):
    """제한 시간대: 최근 구간 요청이면 시간 제한 없는 30거래일 API로 대체, 과거 구간 요청이면 안내"""
    if date >= today_kst():
        data = dict(get_investor(code))
        data["limited"] = True   # 프론트: 과거 이어 불러오기를 15:40 이후로 미룸
        return data
    raise RuntimeError(TIME_LIMIT_MSG)


def get_investor_daily(code, date):
    """date(YYYYMMDD) 이전 30거래일의 개인/외국인/기관 순매수 -> [{date, close, individual, foreign, institution, foreign_ratio}] (최신순)
    스크롤로 더 불러올 때는 date를 '가장 오래된 날짜의 전날'로 넘기면 이어짐."""
    today = today_kst()
    key = (code, date)
    ttl = INVESTOR_TTL if date >= today else 3600   # 과거 구간은 바뀌지 않으므로 길게
    now = time.time()
    cached = INVESTOR_DAILY_CACHE.get(key)
    if cached and now - cached["fetched_at"] < ttl:
        return cached["data"]

    # 네이버 등과 같은 KRX+NXT 통합(UN) 기준으로 조회. NXT 미거래 종목 등에서 실패하거나 비면 KRX(J)로 다시 조회
    market = "UN"
    status, body = _fetch_investor_daily_raw(code, date, "UN")
    if body.get("msg_cd") == TIME_LIMIT_CODE:
        return _time_limited(code, date)
    if status != 200 or body.get("rt_cd") != "0" or not body.get("output2"):
        print(f"[KIS REST] 통합(UN) 매매동향 조회 실패/빈 응답 ({code}, {date}) -> KRX(J)로 재조회: "
              f"HTTP {status} [{body.get('msg_cd')}] {body.get('msg1')}", flush=True)
        market = "J"
        status, body = _fetch_investor_daily_raw(code, date, "J")
        if body.get("msg_cd") == TIME_LIMIT_CODE:
            return _time_limited(code, date)
    if status != 200 or body.get("rt_cd") != "0":
        raise RuntimeError(f"KIS 응답 오류 HTTP {status} [{body.get('msg_cd')}] {body.get('msg1')}")

    # 보유율은 일자별 시세 API(최근 30거래일)에서만 나오므로, 최근 구간을 요청할 때만 조회
    recent = (datetime.strptime(date, "%Y%m%d") >= datetime.now(KST).replace(tzinfo=None) - timedelta(days=50))
    ratio = _foreign_ratio_by_date(code) if recent else {}

    rows = []
    for r in body.get("output2") or []:
        d = r.get("stck_bsop_date")
        ind, frg, org = _num(r.get("prsn_ntby_qty")), _num(r.get("frgn_ntby_qty")), _num(r.get("orgn_ntby_qty"))
        if not d or (not ind and not frg and not org):
            continue  # 아직 집계 전인 날(주로 장중의 당일)
        rows.append({
            "date": f"{d[:4]}-{d[4:6]}-{d[6:]}",
            "close": _num(r.get("stck_clpr")),
            "individual": ind, "foreign": frg, "institution": org,
            "foreign_ratio": ratio.get(d),
        })
    rows.sort(key=lambda x: x["date"], reverse=True)
    data = {"rows": rows, "market": market}
    INVESTOR_DAILY_CACHE[key] = {"data": data, "fetched_at": now}
    return data


def get_investor(code):
    """[시간 제한 없는 대체용] 최근 30거래일 개인/외국인/기관 순매수 (FHKST01010900)
    -> {"rows": [...최신순], "market": "UN" 또는 "J"}. 통합(UN)을 먼저 시도하고 안 되면 KRX(J)."""
    now = time.time()
    cached = INVESTOR_CACHE.get(code)
    if cached and now - cached["fetched_at"] < INVESTOR_TTL:
        return cached["data"]

    market = "UN"
    try:
        body = _fetch_investor_raw(code, "UN")
        ok = body.get("rt_cd") == "0" and body.get("output")
    except Exception:
        ok = False
    if not ok:
        market = "J"
        body = _fetch_investor_raw(code, "J")
    if body.get("rt_cd") != "0":
        raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
    ratio = _foreign_ratio_by_date(code)
    rows = []
    for r in body.get("output") or []:
        d = r.get("stck_bsop_date")
        ind, frg, org = _num(r.get("prsn_ntby_qty")), _num(r.get("frgn_ntby_qty")), _num(r.get("orgn_ntby_qty"))
        if not d or (not ind and not frg and not org):
            continue  # 아직 집계 전인 날(주로 장중의 당일)은 모두 0이라 제외
        rows.append({
            "date": f"{d[:4]}-{d[4:6]}-{d[6:]}",
            "close": _num(r.get("stck_clpr")),
            "individual": ind, "foreign": frg, "institution": org,
            "foreign_ratio": ratio.get(d),
        })
    rows.sort(key=lambda x: x["date"], reverse=True)
    data = {"rows": rows, "market": market}
    INVESTOR_CACHE[code] = {"data": data, "fetched_at": now}
    return data


# ---------- NXT(넥스트레이드) 시세 ----------
# KRX가 닫혀 있는 시간(프리마켓 08:00~08:50, 애프터마켓 15:30~20:00)에 실제로 거래되는 가격
NXT_CACHE = {}
NXT_TTL = 5


def _fetch_price_raw(code, market):
    """주식현재가 시세(FHKST01010100)를 시장 구분(J/NX/UN)을 바꿔 조회 -> (HTTP 상태, 응답)"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010100",
        "custtype": "P",
    }
    params = {"FID_COND_MRKT_DIV_CODE": market, "FID_INPUT_ISCD": code}
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-price",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    return resp.status_code, resp.json()


def get_nxt_quote(code):
    """NXT 현재가 -> {"available": True, "price", "volume", "high", "low", "base", "change", "rate"} 또는 {"available": False, "msg"}"""
    frozen = closed_cache_get("nxt", code)
    if frozen:
        return frozen
    now = time.time()
    cached = NXT_CACHE.get(code)
    if cached and now - cached["fetched_at"] < NXT_TTL:
        return cached["data"]
    status, body = _fetch_price_raw(code, "NX")
    out = body.get("output") or {}
    price = _num(out.get("stck_prpr"))
    if status != 200 or body.get("rt_cd") != "0" or not price:
        data = {"available": False, "msg": body.get("msg1")}   # NXT 미거래 종목 등
    else:
        # base·change·rate: KIS가 계산한 기준가(전일 정규장 종가)와 그 대비 등락. 부호 포함
        # (11/30 08:11 실측: 기준가 821000, 전일대비 17000, 등락률 2.07 -> 날짜가 바뀐 직후에도 KIS 값이 정확)
        data = {"available": True, "price": price, "volume": _num(out.get("acml_vol")),
                "open": _num(out.get("stck_oprc")), "high": _num(out.get("stck_hgpr")), "low": _num(out.get("stck_lwpr")),
                "base": _num(out.get("stck_sdpr")), "change": _num(out.get("prdy_vrss")),
                "rate": _num(out.get("prdy_ctrt"))}
    NXT_CACHE[code] = {"data": data, "fetched_at": now}
    if status == 200 and body.get("rt_cd") == "0":   # NXT 미거래 종목(available False)도 저장, 일시 오류는 저장 안 함
        closed_cache_put("nxt", code, data)
    return data


def _fetch_expected_raw(code, market="J"):
    """주식현재가 호가/예상체결(FHKST01010200) 원본. output2에 동시호가 예상체결 정보"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST01010200",
        "custtype": "P",
    }
    params = {"FID_COND_MRKT_DIV_CODE": market, "FID_INPUT_ISCD": code}
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-asking-price-exp-ccn",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    return resp.status_code, resp.json()


EXPECTED_CACHE = {}
EXPECTED_TTL = 2


def get_expected(code):
    """동시호가 예상체결 -> {"available", "price", "change", "rate", "volume", "vi"}
    change/rate는 기준가 대비이고 부호 포함 (방향은 antc_cntg_vrss_sign: 1상한 2상승 3보합 4하한 5하락)"""
    now = time.time()
    cached = EXPECTED_CACHE.get(code)
    if cached and now - cached["fetched_at"] < EXPECTED_TTL:
        return cached["data"]
    status, body = _asking_raw_cached(code)
    o = body.get("output2") or {}
    price = _num(o.get("antc_cnpr"))
    if status != 200 or body.get("rt_cd") != "0" or not price:
        data = {"available": False, "msg": body.get("msg1")}
    else:
        neg = o.get("antc_cntg_vrss_sign") in ("4", "5")
        change = abs(_num(o.get("antc_cntg_vrss")) or 0) * (-1 if neg else 1)
        rate = abs(_num(o.get("antc_cntg_prdy_ctrt")) or 0) * (-1 if neg else 1)
        data = {"available": True, "price": price, "change": change, "rate": rate,
                "volume": _num(o.get("antc_vol")),
                "vi": (o.get("vi_cls_code") or "N") not in ("N", "", "0")}
    EXPECTED_CACHE[code] = {"data": data, "fetched_at": now}
    return data


# ---------- 호가 (매도·매수 10단) ----------
# 호가/예상체결 API(FHKST01010200) 한 번의 응답에 output1=호가 10단, output2=동시호가 예상체결이 같이 옴.
# 호가창과 예상체결이 같은 종목을 동시에 조회해도 KIS를 한 번만 부르도록 짧게 공유함
ASKING_RAW_CACHE = {}   # code -> (fetched_at, http_status, body)
ASKING_RAW_TTL = 1.5


def _asking_raw_cached(code, market="J"):
    now, key = time.time(), (code, market)
    c = ASKING_RAW_CACHE.get(key)
    if c and now - c[0] < ASKING_RAW_TTL:
        return c[1], c[2]
    status, body = _fetch_expected_raw(code, market)
    ASKING_RAW_CACHE[key] = (now, status, body)
    if len(ASKING_RAW_CACHE) > 40:   # 오래된 것부터 정리
        for k in sorted(ASKING_RAW_CACHE, key=lambda x: ASKING_RAW_CACHE[x][0])[:10]:
            ASKING_RAW_CACHE.pop(k, None)
    return status, body


def get_orderbook(code, market="J"):
    """매도·매수 10단 호가 (market: J=KRX, NX=NXT) -> {"available", "asks": [ask10..ask1], "bids": [bid1..bid10], "total_ask", "total_bid", "time"}
    asks/bids 항목은 {"price", "qty"}. 호가가 비어 있으면(장 시작 전·마감 후 등) available=False"""
    status, body = _asking_raw_cached(code, market)
    o = body.get("output1")
    if status != 200 or body.get("rt_cd") != "0" or not isinstance(o, dict) or not o:
        return {"available": False, "msg": body.get("msg1") or "호가 정보가 없어요."}
    # chg: 직전 대비 잔량 증감 (askp_rsqn_icdc·bidp_rsqn_icdc). 응답에 이 필드가 없으면 None -> 화면이 직전 조회와 비교해서 계산
    asks = [{"price": _num(o.get(f"askp{n}")), "qty": _num(o.get(f"askp_rsqn{n}")), "chg": _num(o.get(f"askp_rsqn_icdc{n}"))} for n in range(10, 0, -1)]
    bids = [{"price": _num(o.get(f"bidp{n}")), "qty": _num(o.get(f"bidp_rsqn{n}")), "chg": _num(o.get(f"bidp_rsqn_icdc{n}"))} for n in range(1, 11)]
    if not any(r["price"] for r in asks + bids):
        return {"available": False, "msg": "호가가 비어 있어요. 장이 열려 있지 않을 수 있어요."}
    return {"available": True, "asks": asks, "bids": bids,
            "total_ask": _num(o.get("total_askp_rsqn")), "total_bid": _num(o.get("total_bidp_rsqn")),
            "time": (o.get("aspr_acpt_hour") or "").strip() or None}


# ---------- 최근 체결 내역 (호가 탭 왼쪽 아래) ----------
TICKS_CACHE = {}
TICKS_TTL = 1.5


def get_ticks(code, market="J"):
    """주식현재가 체결(FHKST01010300, market: J=KRX, NX=NXT) -> {"available", "rows": [{"time", "price", "qty"}]} 최신 체결이 맨 앞, 최대 10건"""
    now = time.time()
    key = (code, market)
    sided = (lambda d: _with_sides(code, d)) if market == "J" else (lambda d: d)   # 매수·매도 구분은 KRX 웹소켓 기록이라 NXT 체결에는 붙이지 않음
    c = TICKS_CACHE.get(key)
    if c and now - c[0] < TICKS_TTL:
        return sided(c[1])
    token = _get_access_token()
    headers = {"authorization": f"Bearer {token}", "appkey": APP_KEY, "appsecret": APP_SECRET,
               "tr_id": "FHKST01010300", "custtype": "P"}
    resp = _rest_session.get(f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-ccnl",
                             headers=headers, params={"FID_COND_MRKT_DIV_CODE": market, "FID_INPUT_ISCD": code},
                             timeout=REST_TIMEOUT)
    body = resp.json()
    out = body.get("output")
    if resp.status_code != 200 or body.get("rt_cd") != "0" or not isinstance(out, list):
        data = {"available": False, "msg": body.get("msg1") or "체결 내역이 없어요."}
    else:
        rows = [{"time": (r.get("stck_cntg_hour") or "").strip(), "price": _num(r.get("stck_prpr")), "qty": _num(r.get("cntg_vol"))}
                for r in out[:10] if _num(r.get("stck_prpr"))]
        data = {"available": bool(rows), "rows": rows}
    TICKS_CACHE[key] = (now, data)
    if len(TICKS_CACHE) > 40:
        for k in sorted(TICKS_CACHE, key=lambda x: TICKS_CACHE[x][0])[:10]:
            TICKS_CACHE.pop(k, None)
    return sided(data)


def _with_sides(code, data):
    """REST 체결 내역의 각 줄에 웹소켓에서 기록해 둔 매수/매도 구분을 (시각·가격·수량이 같은 것끼리) 붙임. 못 찾으면 side=None"""
    if not data.get("available"):
        return data
    recs = list(TICK_SIDES.get(code, ()))
    known = {(t, p, q): sd for t, p, q, sd in recs}
    out = {**data, "rows": [{**r, "side": known.get((r["time"], r["price"], r["qty"]))} for r in data["rows"]]}
    last = recs[-100:]   # 최근 체결 100건의 매수 비율(수량 가중). 5건 미만이면 의미가 없어서 안 보냄
    buy = sum(q for _, _, q, sd in last if sd == "buy"); tot = sum(q for _, _, q, _ in last)
    if len(last) >= 5 and tot > 0:
        out["strength"] = {"buy": int(round(buy / tot * 100)), "n": len(last)}
    return out


# ---------- 거래원 (회원사별 매도·매수 상위 5) ----------
MEMBERS_CACHE = {}
MEMBERS_TTL = 2


def _fetch_members_raw(code, market="J"):
    token = _get_access_token()
    headers = {"authorization": f"Bearer {token}", "appkey": APP_KEY, "appsecret": APP_SECRET,
               "tr_id": "FHKST01010600", "custtype": "P"}
    resp = _rest_session.get(f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-member",
                             headers=headers, params={"FID_COND_MRKT_DIV_CODE": market, "FID_INPUT_ISCD": code},
                             timeout=REST_TIMEOUT)
    return resp.status_code, resp.json()


def _member_output(body):
    """응답의 output(딕셔너리 또는 한 줄짜리 리스트)을 딕셔너리로. 거래원 필드가 output이 아닌 다른 키에 있어도 찾아봄"""
    for key in ("output", "output1", "output2"):
        o = body.get(key)
        if isinstance(o, list) and o and isinstance(o[0], dict):
            o = o[0]
        if isinstance(o, dict) and any(k.startswith(("seln_mbcr", "shnu_mbcr")) for k in o):
            return o
    return None


def get_members(code, market="J"):
    """주식현재가 회원사(FHKST01010600, market: J=KRX, NX=NXT) -> {"available", "sell": [{name, qty, ratio, chg}], "buy": [...], "glob": {"sell", "buy"}}
    sell·buy는 거래량 많은 순 최대 5개 회원사. glob은 외국계 증권사 합계(없으면 None)"""
    now = time.time()
    key = (code, market)
    c = MEMBERS_CACHE.get(key)
    if c and now - c[0] < MEMBERS_TTL:
        return c[1]
    status, body = _fetch_members_raw(code, market)
    o = _member_output(body)
    if status != 200 or body.get("rt_cd") != "0":
        data = {"available": False, "msg": body.get("msg1") or "거래원 정보가 없어요."}
    elif o is None:
        keys = {k: (list(v.keys())[:6] if isinstance(v, dict) else type(v).__name__) for k, v in body.items() if k.startswith("output")}
        print(f"[KIS REST] 거래원 응답에서 회원사 필드를 못 찾음 ({code}): {keys}", flush=True)
        data = {"available": False, "msg": "거래원 응답 형식을 읽지 못했어요. /api/members-debug?code=" + code + " 의 결과를 알려주세요."}
    else:
        def side(prefix, qty_key):
            rows = []
            for n in range(1, 6):
                name = (o.get(f"{prefix}_mbcr_name{n}") or "").strip()
                qty = _num(o.get(f"{qty_key}{n}"))
                if name and qty:
                    rows.append({"name": name, "qty": qty, "ratio": _num(o.get(f"{prefix}_mbcr_rlim{n}")),
                                 "chg": _num(o.get(f"{prefix}_qty_icdc{n}"))})
            return rows
        sell, buy = side("seln", "total_seln_qty"), side("shnu", "total_shnu_qty")
        gs, gb = _num(o.get("glob_total_seln_qty")), _num(o.get("glob_total_shnu_qty"))
        if not sell and not buy:
            print(f"[KIS REST] 거래원 필드는 있으나 값이 비어 있음 ({code}): {list(o.items())[:8]}", flush=True)
            data = {"available": False, "msg": "거래원 정보가 아직 없어요. 장이 열려 있지 않거나 필드 이름이 달라서일 수 있어요. /api/members-debug?code=" + code + " 확인"}
        else:
            data = {"available": True, "sell": sell, "buy": buy, "glob": {"sell": gs, "buy": gb} if gs is not None or gb is not None else None}
    MEMBERS_CACHE[key] = (now, data)
    if len(MEMBERS_CACHE) > 40:
        for k in sorted(MEMBERS_CACHE, key=lambda x: MEMBERS_CACHE[x][0])[:10]:
            MEMBERS_CACHE.pop(k, None)
    return data


# 종목 상태 표시 (KIS 문서의 종목상태구분코드 등. 필드가 없거나 값이 낯설면 그 항목은 그냥 무시함)
_STATUS_CODE_LABELS = {"51": "관리종목", "52": "투자위험", "53": "투자경고", "54": "투자주의", "58": "거래정지", "59": "단기과열"}
_MARKET_WARN_LABELS = {"01": "투자주의", "02": "투자경고", "03": "투자위험"}
_STATUS_ORDER = ["거래정지", "정리매매", "관리종목", "투자위험", "투자경고", "단기과열", "투자주의", "투자유의", "VI"]


def _flag(v):
    """'Y'/'N' 값 -> True/False, 비어 있거나 낯설면 None (모르면 화면에 안 보이게)"""
    v = str(v or "").strip().upper()
    return True if v == "Y" else False if v == "N" else None


def _status_tags(o):
    tags = set()
    if _flag(o.get("temp_stop_yn")):
        tags.add("거래정지")
    for key, table in (("iscd_stat_cls_code", _STATUS_CODE_LABELS), ("mrkt_warn_cls_code", _MARKET_WARN_LABELS)):
        label = table.get(str(o.get(key) or "").strip())
        if label:
            tags.add(label)
    if _flag(o.get("invt_caful_yn")):
        tags.add("투자유의")
    if _flag(o.get("short_over_yn")):
        tags.add("단기과열")
    if _flag(o.get("sltr_yn")):
        tags.add("정리매매")
    if _flag(o.get("mang_issu_cls_code")):
        tags.add("관리종목")
    if any(str(o.get(f) or "N").strip().upper() not in ("N", "", "0") for f in ("vi_cls_code", "ovtm_vi_cls_code")):
        tags.add("VI")
    return sorted(tags, key=_STATUS_ORDER.index)


# ---------- 국내 지수 (코스피 0001, 코스닥 1001) ----------
KR_INDICES = [("kospi", "코스피", "0001"), ("kosdaq", "코스닥", "1001")]
KR_INDEX_CACHE = {"data": None, "fetched_at": 0.0}
KR_INDEX_TTL = 8
KR_CLOSES_CACHE = {}     # code -> {"closes": [...], "fetched_at"}  일별 종가는 자주 안 바뀌므로 1시간


def _kis_get(tr_id, path, params):
    token = _get_access_token()
    headers = {"authorization": f"Bearer {token}", "appkey": APP_KEY, "appsecret": APP_SECRET,
               "tr_id": tr_id, "custtype": "P"}
    resp = _rest_session.get(f"{REST_BASE}{path}", headers=headers, params=params, timeout=REST_TIMEOUT)
    return resp.status_code, resp.json()


def _fetch_multi_price_raw(codes, market="J"):
    """관심종목(멀티종목) 시세조회(FHKST11300006): 종목코드 최대 30개를 한 번에 -> (HTTP 상태, 응답)"""
    params = {}
    for i, c in enumerate(codes[:30], 1):
        params[f"FID_COND_MRKT_DIV_CODE_{i}"] = market
        params[f"FID_INPUT_ISCD_{i}"] = c
    return _kis_get("FHKST11300006", "/uapi/domestic-stock/v1/quotations/intstock-multprice", params)


def _fetch_kr_index_raw(code):
    """국내업종 현재지수(FHPUP02100000)"""
    return _kis_get("FHPUP02100000", "/uapi/domestic-stock/v1/quotations/inquire-index-price",
                    {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code})


def _fetch_market_investor_raw(market, sector):
    """시장별 투자자매매동향(시세)(FHPTJ04030000): 외국인·개인·기관 순매수 수량/대금
    KIS 공식 예제(examples_llm/domestic_stock/inquire_investor_time_by_market) 기준. 예제 값: 999 / S001"""
    return _kis_get("FHPTJ04030000", "/uapi/domestic-stock/v1/quotations/inquire-investor-time-by-market",
                    {"FID_INPUT_ISCD": market, "FID_INPUT_ISCD_2": sector})


def _fetch_kr_index_daily_raw(code, start, end):
    """국내주식업종기간별시세(FHKUP03500100)"""
    return _kis_get("FHKUP03500100", "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice",
                    {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code,
                     "FID_INPUT_DATE_1": start, "FID_INPUT_DATE_2": end, "FID_PERIOD_DIV_CODE": "D"})


# --- 지수 당일 분 데이터 후보 (확인용: 되는지 집 PC에서 /api/index-min-debug 로 확인한 뒤 화면에 연결) ---
def _fetch_kr_index_min_a_raw(code, sec="60"):
    """국내업종 시간별지수(분)(FHPUP02110200): FID_INPUT_HOUR_1 은 초 단위(60=1분, 300=5분)"""
    return _kis_get("FHPUP02110200", "/uapi/domestic-stock/v1/quotations/inquire-index-timeprice",
                    {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code, "FID_INPUT_HOUR_1": sec})


def _fetch_kr_index_min_b_raw(code, sec="60"):
    """업종 분봉조회(FHKUP03500200): 시·고·저·종가가 있는 분봉 후보"""
    return _kis_get("FHKUP03500200", "/uapi/domestic-stock/v1/quotations/inquire-time-indexchartprice",
                    {"FID_COND_MRKT_DIV_CODE": "U", "FID_ETC_CLS_CODE": "0", "FID_INPUT_ISCD": code,
                     "FID_INPUT_HOUR_1": sec, "FID_PW_DATA_INCU_YN": "Y"})


def _fetch_us_index_min_raw(symb):
    """해외지수 분봉조회(FHKST03030200): SPX·COMP·.DJI·SOX 등"""
    return _kis_get("FHKST03030200", "/uapi/overseas-price/v1/quotations/inquire-time-indexchartprice",
                    {"FID_COND_MRKT_DIV_CODE": "N", "FID_INPUT_ISCD": symb, "FID_HOUR_CLS_CODE": "0", "FID_PW_DATA_INCU_YN": "Y"})


def _signed(value, sign):
    """KIS 부호 코드(1상한 2상승 3보합 4하한 5하락)를 적용. 값에 이미 부호가 있어도 안전하게"""
    v = _num(value)
    if v is None:
        return None
    return -abs(v) if str(sign) in ("4", "5") else abs(v)


def _kr_closes(code):
    now = time.time()
    c = KR_CLOSES_CACHE.get(code)
    if c and now - c["fetched_at"] < 3600:
        return c["closes"]
    closes = []
    try:
        end = today_kst()
        start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=25)).strftime("%Y%m%d")
        status, body = _fetch_kr_index_daily_raw(code, start, end)
        rows = body.get("output2") if isinstance(body.get("output2"), list) else []
        rows = [r for r in rows if r.get("stck_bsop_date") and _num(r.get("bstp_nmix_prpr"))]
        rows.sort(key=lambda r: r["stck_bsop_date"])
        closes = [_num(r["bstp_nmix_prpr"]) for r in rows]
    except Exception as e:
        print(f"[KIS REST] 국내 지수 일별 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
    KR_CLOSES_CACHE[code] = {"closes": closes, "fetched_at": now}
    return closes


KR_52W_CACHE = {}


def _kr_52w(key):
    """52주 최고·최저 -> (최고, 최고일 YYYYMMDD, 최저, 최저일) 또는 None. 현재지수 응답의 dryy_* 는 '올해(연초부터)' 값이라
    52주가 아님(2026-12-07 코스피: KIS 최저 4216.68(1/2) vs 네이버 52주 최저 3975.50) -> 최근 1년 일봉의 고가·저가로 직접 계산, 1시간 캐시"""
    now = time.time()
    c = KR_52W_CACHE.get(key)
    if c and now - c["fetched_at"] < 3600:
        return c["v"]
    v = None
    try:
        end = today_kst()
        start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=365)).strftime("%Y%m%d")
        bars = get_index_history(key, start, end, "D")["bars"]
        if bars:
            hi, lo = max(bars, key=lambda b: b["high"]), min(bars, key=lambda b: b["low"])
            v = (hi["high"], hi["time"].replace("-", ""), lo["low"], lo["time"].replace("-", ""))
    except Exception as e:
        print(f"[KIS REST] 52주 계산 실패 ({key}): {type(e).__name__}: {e}", flush=True)
    KR_52W_CACHE[key] = {"v": v, "fetched_at": now if v else now - 3300}   # 실패하면 5분 뒤 다시 시도
    return v


def get_kr_indices():
    """[{key, name, price, change, rate, closes}]"""
    frozen = closed_cache_get("kr_indices2", until=IDX_CLOSED_UNTIL)  # 이름을 바꾸면 이전 형식으로 저장된 장 마감 값은 무시됨 (volume_k·52주 추가, 2026-12-07)
    pre = pre_open_now()
    if frozen and not pre:
        return frozen
    now = time.time()
    if KR_INDEX_CACHE["data"] and now - KR_INDEX_CACHE["fetched_at"] < KR_INDEX_TTL:
        return KR_INDEX_CACHE["data"]
    result = []
    for key, name, code in KR_INDICES:
        item = {"key": key, "name": name, "price": None, "change": None, "rate": None, "closes": []}
        try:
            status, body = _fetch_kr_index_raw(code)
            o = body.get("output") or {}
            if isinstance(o, list):
                o = o[0] if o else {}
            sign = o.get("prdy_vrss_sign")
            item["price"] = _num(o.get("bstp_nmix_prpr"))
            item["change"] = _signed(o.get("bstp_nmix_prdy_vrss"), sign)
            item["rate"] = _signed(o.get("bstp_nmix_prdy_ctrt"), sign)
            item["detail"] = {
                "open": _num(o.get("bstp_nmix_oprc")), "high": _num(o.get("bstp_nmix_hgpr")), "low": _num(o.get("bstp_nmix_lwpr")),
                "up": _num(o.get("ascn_issu_cnt")), "down": _num(o.get("down_issu_cnt")), "flat": _num(o.get("stnr_issu_cnt")),
                "upper": _num(o.get("uplm_issu_cnt")), "lower": _num(o.get("lslm_issu_cnt")),
                "amount_mil": _num(o.get("acml_tr_pbmn")),            # 거래대금(백만원)
                "volume_k": _num(o.get("acml_vol")),                  # 거래량(천주): 코스피 198678 -> 198,678,000주 (2026-12-07 네이버와 비교)
                "year_high": _num(o.get("dryy_bstp_nmix_hgpr")), "year_high_date": o.get("dryy_bstp_nmix_hgpr_date"),
                "year_low": _num(o.get("dryy_bstp_nmix_lwpr")), "year_low_date": o.get("dryy_bstp_nmix_lwpr_date"),
            }
            w = _kr_52w(key)
            if w:
                item["detail"].update(year_high=w[0], year_high_date=w[1], year_low=w[2], year_low_date=w[3])
            if not item["price"]:
                print(f"[KIS REST] 국내 지수 응답에 현재가 없음 ({name}): rt_cd={body.get('rt_cd')} {body.get('msg1')}", flush=True)
        except Exception as e:
            print(f"[KIS REST] 국내 지수 조회 실패 ({name}): {type(e).__name__}: {e}", flush=True)
        item["closes"] = _kr_closes(code)
        result.append(item)
        time.sleep(0.06)
    if pre and frozen:   # 개장 전: 상승·하락 종목 수 등이 비어 오면 그 지수는 전 거래일 마감 값으로 채움
        old = {i["key"]: i for i in frozen}
        for n, i in enumerate(result):
            d = i.get("detail") or {}
            if i["key"] in old and not ((d.get("up") or 0) + (d.get("down") or 0) + (d.get("flat") or 0)):
                result[n] = old[i["key"]]
    if any(i["price"] for i in result):
        KR_INDEX_CACHE.update(data=result, fetched_at=now)
        if not pre and all(i["price"] and i["closes"] for i in result):
            closed_cache_put("kr_indices2", None, result, until=IDX_CLOSED_UNTIL)
    return result


# ---------- 시장별 투자자 순매수 (시장 현황) ----------
# 시장/업종 코드는 11/30 실측으로 확정: KSP/0001 = 코스피, KSQ/1001 = 코스닥 (0001/0001 등은 오류 없이 0만 옴)
# 금액 단위 백만원 (11/30 09:07 네이버 증권과 비교: 외국인 240429 -> +2,404억 vs 네이버 +2,348억)
MARKET_INVESTOR_CODES = [("kospi", "KSP", "0001"), ("kosdaq", "KSQ", "1001")]
MARKET_INV_CACHE = {"data": None, "fetched_at": 0.0}
MARKET_INV_TTL = 50


def get_market_investor():
    """{"kospi": {"foreign", "inst", "person"}, "kosdaq": {...}, "time": "HH:MM"} 금액은 억원. 실패한 시장은 None"""
    frozen = closed_cache_get("market_inv", until=IDX_CLOSED_UNTIL)
    pre = pre_open_now()
    if frozen and not pre:
        return frozen
    now = time.time()
    if MARKET_INV_CACHE["data"] and now - MARKET_INV_CACHE["fetched_at"] < MARKET_INV_TTL:
        return MARKET_INV_CACHE["data"]
    result = {"time": datetime.now(KST).strftime("%H:%M")}
    ok = True
    for key, market, sector in MARKET_INVESTOR_CODES:
        try:
            status, body = _fetch_market_investor_raw(market, sector)
            o = body.get("output")
            o = (o[0] if isinstance(o, list) and o else o) or {}
            if status != 200 or body.get("rt_cd") != "0":
                raise RuntimeError(f"HTTP {status} [{body.get('msg_cd')}] {body.get('msg1')}")
            to_eok = lambda f: round((_num(o.get(f)) or 0.0) / 100)   # 백만원 -> 억원
            result[key] = {"foreign": to_eok("frgn_ntby_tr_pbmn"), "inst": to_eok("orgn_ntby_tr_pbmn"),
                           "person": to_eok("prsn_ntby_tr_pbmn")}
        except Exception as e:
            print(f"[KIS REST] 시장 투자자 동향 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
            result[key] = None
            ok = False
    live = ok and any(any(v for v in result[k].values()) for k, _, _ in MARKET_INVESTOR_CODES)
    if pre and frozen and not live:   # 개장 전에 값이 비어 오면 전 거래일 마감 값
        return frozen
    MARKET_INV_CACHE.update(data=result, fetched_at=now)
    if live and not pre:
        closed_cache_put("market_inv", None, result, until=IDX_CLOSED_UNTIL)
    return result


# ---------- 프로그램매매 (시장 현황) ----------
# 11/30 실측: 프로그램매매 종합현황(시간) FHPPG04600101, 시장 J(거래소)/분류 K 코스피, Q 코스닥. 1분 단위 30행이 오고 금액은 백만원.
# whol_ 전체, arbt_ 차익, nabt_ 비차익 순매수대금(_smtn_ntby_tr_pbmn). 응답 행 순서는 믿지 않고 bsop_hour가 가장 늦은 행을 씀
PROGRAM_CODES = [("kospi", "K"), ("kosdaq", "Q")]
PROGRAM_CACHE = {"data": None, "fetched_at": 0.0}
PROGRAM_TTL = 50


def _fetch_program_trade_raw(mrkt_cls):
    return _kis_get("FHPPG04600101", "/uapi/domestic-stock/v1/quotations/comp-program-trade-today",
                    {"FID_COND_MRKT_DIV_CODE": "J", "FID_MRKT_CLS_CODE": mrkt_cls, "FID_SCTN_CLS_CODE": "",
                     "FID_INPUT_ISCD": "", "FID_COND_MRKT_DIV_CODE1": "", "FID_INPUT_HOUR_1": ""})


def get_program_trade():
    """{"kospi": {"total", "arb", "nonarb", "time"}, "kosdaq": {...}} 금액은 억원(순매수). 실패한 시장은 None"""
    frozen = closed_cache_get("program", until=IDX_CLOSED_UNTIL)
    pre = pre_open_now()
    if frozen and not pre:
        return frozen
    now = time.time()
    if PROGRAM_CACHE["data"] and now - PROGRAM_CACHE["fetched_at"] < PROGRAM_TTL:
        return PROGRAM_CACHE["data"]
    result = {}
    ok = True
    for key, cls in PROGRAM_CODES:
        try:
            status, body = _fetch_program_trade_raw(cls)
            if status != 200 or body.get("rt_cd") != "0":
                raise RuntimeError(f"HTTP {status} [{body.get('msg_cd')}] {body.get('msg1')}")
            rows = body.get("output") if isinstance(body.get("output"), list) else []
            rows = [r for r in rows if r.get("bsop_hour")]
            if not rows:
                raise RuntimeError("응답에 행 없음")
            o = max(rows, key=lambda r: r["bsop_hour"])
            to_eok = lambda f: round((_num(o.get(f)) or 0.0) / 100)   # 백만원 -> 억원
            h = o["bsop_hour"]
            result[key] = {"total": to_eok("whol_smtn_ntby_tr_pbmn"), "arb": to_eok("arbt_smtn_ntby_tr_pbmn"),
                           "nonarb": to_eok("nabt_smtn_ntby_tr_pbmn"), "time": f"{h[:2]}:{h[2:4]}"}
        except Exception as e:
            print(f"[KIS REST] 프로그램매매 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
            result[key] = None
            ok = False
        time.sleep(0.06)
    live = ok and any(result[k][f] for k, _ in PROGRAM_CODES for f in ("total", "arb", "nonarb"))
    if pre and frozen and not live:
        return frozen
    PROGRAM_CACHE.update(data=result, fetched_at=now)
    if live and not pre:
        closed_cache_put("program", None, result, until=IDX_CLOSED_UNTIL)
    return result


# ---------- 지수 차트 (기간별 시세) ----------
INDEX_HISTORY_CACHE = {}


def get_index_history(key, start, end, period="D"):
    """지수 OHLC -> {"name", "bars": [{time, open, high, low, close, volume}]} (오래된 순)
    국내(코스피/코스닥)는 FHKUP03500100, 미국은 FHKST03030100. 한 번에 받는 건수가 제한돼 있어 종료일을 옮겨가며 반복"""
    kr = {k: (n, c) for k, n, c in KR_INDICES}
    us = {k: (n, c) for k, n, c in US_INDICES}
    if key not in kr and key not in us:
        raise ValueError("지원하지 않는 지수예요.")
    ck = (key, start, end, period)
    ttl = 60 if end >= today_kst() else 3600
    now = time.time()
    cached = INDEX_HISTORY_CACHE.get(ck)
    if cached and now - cached["fetched_at"] < ttl:
        return cached["data"]

    name, code = kr.get(key) or us.get(key)
    pre = "bstp_nmix_" if key in kr else "ovrs_nmix_"
    bars, cur_end = {}, end
    # 연봉은 한 번에 다 옴. 종료일을 옮겨 한 번 더 부르면 KIS가 그 해의 월말별 연초 누계 값을 줘서 연봉 사이에 섞임 (실측)
    for _ in range(1 if period == "Y" else 15):
        if key in kr:
            status, body = _kis_get("FHKUP03500100", "/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice",
                                    {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                                     "FID_INPUT_DATE_2": cur_end, "FID_PERIOD_DIV_CODE": period})
        else:
            status, body = _fetch_overseas_index_raw(code, start, cur_end, period)
        if body.get("rt_cd") != "0":
            if bars:
                break
            raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
        rows = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") and _num(r.get(pre + "prpr"))]
        if not rows:
            break
        for r in rows:
            d, close = r["stck_bsop_date"], _num(r[pre + "prpr"])
            bars[d] = {"time": f"{d[:4]}-{d[4:6]}-{d[6:]}",
                       "open": _num(r.get(pre + "oprc")) or close, "high": _num(r.get(pre + "hgpr")) or close,
                       "low": _num(r.get(pre + "lwpr")) or close, "close": close,
                       "volume": _num(r.get("acml_vol")) or 0}
        oldest = min(r["stck_bsop_date"] for r in rows)
        if oldest <= start:
            break
        nxt = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        if nxt >= cur_end:
            break
        cur_end = nxt
        time.sleep(0.06)
    data = {"name": name, "bars": [bars[d] for d in sorted(bars) if d >= start]}
    INDEX_HISTORY_CACHE[ck] = {"data": data, "fetched_at": now}
    return data


# ---------- 국내 지수 당일 분 차트 ('1일') ----------
INDEX_MIN_CACHE = {}
INDEX_MIN_TTL = 20


def _index_day_bars(rows, day):
    """업종분봉 응답 행들에서 한 날짜의 봉(오래된 순). 마지막 999999 행(종가 확정)은 15:30으로 처리"""
    bars = {}
    for r in rows:
        if r["stck_bsop_date"] != day:
            continue
        h = r["stck_cntg_hour"]
        hhmm = "1530" if h == "999999" else h[:4]
        if h != "999999" and hhmm > "1530":
            continue
        close = _num(r["bstp_nmix_prpr"])
        bars[hhmm] = {"t": f"{hhmm[:2]}:{hhmm[2:]}", "d": f"{day[:4]}-{day[4:6]}-{day[6:]}",
                      "open": _num(r.get("bstp_nmix_oprc")) or close, "high": _num(r.get("bstp_nmix_hgpr")) or close,
                      "low": _num(r.get("bstp_nmix_lwpr")) or close, "close": close, "volume": _num(r.get("cntg_vol")) or 0}
    return [bars[k] for k in sorted(bars)]


_INDEX_TAIL_FILE = app_path("index_tail.json")


def _index_prev_tail(key, best):
    """차트 왼쪽에 어둡게 붙일 '전 거래일 12:30~15:30' 봉 {"date", "bars"}. 마감된 날(15:30 봉이 있는 날)의 12:30 이후 봉을
    파일에 저장해 두고 다음 날 씀(장중 응답은 100여 건 제한이라 전 거래일이 거의 안 옴). 응답에 전 거래일이 온전히 있으면 그것도 저장.
    -> 장 마감 후나 개장 전에 서버가 한 번이라도 1일 차트 데이터를 받아 둬야 다음 날 보임"""
    day = best["bars"][0]["d"]
    allv = _load_json(_INDEX_TAIL_FILE, {})
    store = allv.get(key) or {}
    changed = False

    def keep(bars):
        nonlocal changed
        if bars and bars[-1]["t"] == "15:30":
            tail = [b for b in bars if b["t"] >= "12:30"]
            if len(tail) >= 6 and store.get(tail[0]["d"]) != tail:
                store[tail[0]["d"]] = tail
                changed = True
    keep(best["bars"])
    keep(best.get("prev_day_bars") or [])
    if changed:
        for d in sorted(store)[:-4]:
            del store[d]
        allv[key] = store
        _save_json(_INDEX_TAIL_FILE, allv)
    older = [d for d in sorted(store) if d < day]
    return {"date": older[-1], "bars": store[older[-1]]} if older else None


def get_index_minutes(key):
    """국내 지수(코스피·코스닥) 당일 분 데이터 -> {"name", "date", "prev", "step", "bars": [{t:"HH:MM", d, open, high, low, close, volume}]} (오래된 순)
    업종분봉(FHKUP03500200)은 한 번에 100여 건뿐이라 1분 간격이면 최근 100분만 옴(실측) -> 간격(초)을 300, 600, 60 순으로 시도해
    09:00부터 이어지는 첫 결과를 씀. 응답에 지난 거래일이 섞여 있으면 가장 최근 날짜만, 마지막 999999 행(종가 확정)은 15:30으로 처리"""
    kr = {k: (n, c) for k, n, c in KR_INDICES}
    if key not in kr:
        raise ValueError("국내 지수만 지원해요.")
    now = time.time()
    c = INDEX_MIN_CACHE.get(key)
    if c and now - c["fetched_at"] < INDEX_MIN_TTL:
        return c["data"]
    name, code = kr[key]
    best = None
    for sec in ("300", "600", "60"):
        status, body = _fetch_kr_index_min_b_raw(code, sec)
        if body.get("rt_cd") != "0":
            if best:
                break
            raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
        rows = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") and r.get("stck_cntg_hour") and _num(r.get("bstp_nmix_prpr"))]
        if not rows:
            if best:
                break
            continue
        days = sorted({r["stck_bsop_date"] for r in rows})
        day = days[-1]
        ordered = _index_day_bars(rows, day)
        if not ordered:
            continue
        prev_day = days[-2] if len(days) >= 2 else None
        prev_ordered = _index_day_bars(rows, prev_day) if prev_day else []
        first = ordered[0]["t"]
        if best is None or first < best["first"]:
            o1 = body.get("output1") if isinstance(body.get("output1"), dict) else {}
            best = {"first": first, "sec": int(sec), "bars": ordered, "prev": _num(o1.get("prdy_nmix")), "day": day,
                    "prev_day_bars": prev_ordered}
        if first <= "09:10":
            break
        time.sleep(0.06)
    if not best:
        raise RuntimeError("지수 분 데이터가 없어요.")
    data = {"name": name, "date": best["bars"][0]["d"], "prev": best["prev"], "step": best["sec"] // 60, "bars": best["bars"]}
    tail = _index_prev_tail(key, best)
    if tail:
        data["prev_tail"] = tail
    INDEX_MIN_CACHE[key] = {"data": data, "fetched_at": now}
    return data


# ---------- 해외주식 현재가 (QQQ 주간거래 확인용) ----------
def _fetch_overseas_price_raw(excd, symb):
    """해외주식 현재가(HHDFS00000300). EXCD: NAS 나스닥, BAQ 나스닥 주간거래 등"""
    return _kis_get("HHDFS00000300", "/uapi/overseas-price/v1/quotations/price",
                    {"AUTH": "", "EXCD": excd, "SYMB": symb})


def _fetch_overseas_detail_raw(excd, symb):
    """해외주식 현재가상세(HHDFS76200200): 시가·고가·저가·52주 등. 현재체결가에는 시·고·저가 없어서 보충용"""
    return _kis_get("HHDFS76200200", "/uapi/overseas-price/v1/quotations/price-detail",
                    {"AUTH": "", "EXCD": excd, "SYMB": symb})


QQQ_CACHE = {"data": None, "fetched_at": 0.0}
QQQ_TTL = 30


def _us_eastern_now(now_utc=None):
    """미국 동부 시간(뉴욕). 서머타임: 3월 둘째 일요일 02:00 ~ 11월 첫째 일요일 02:00 (현지 시각).
    zoneinfo는 윈도우에서 tzdata 패키지가 없으면 동작하지 않아(exe 포함) 규칙을 직접 계산"""
    from datetime import date
    utc = now_utc or datetime.now(timezone.utc)
    y = utc.year
    mar8, nov1 = date(y, 3, 8), date(y, 11, 1)
    dst_start = datetime(y, 3, 8 + (6 - mar8.weekday()) % 7, 7, tzinfo=timezone.utc)   # 02:00 EST = 07:00 UTC
    dst_end = datetime(y, 11, 1 + (6 - nov1.weekday()) % 7, 6, tzinfo=timezone.utc)    # 02:00 EDT = 06:00 UTC
    offset = -4 if dst_start <= utc < dst_end else -5
    return utc.astimezone(timezone(timedelta(hours=offset)))


def _qqq_session(now_utc=None):
    """어느 시장 가격을 볼지 (주간거래 BAQ / 나스닥 NAS). 미국 동부 시간 기준이라 서머타임이 자동 반영됨.
    주간거래 20:00~04:00 / 프리마켓 04:00~09:30 / 정규장 09:30~16:00 / 애프터마켓 16:00~20:00 / 그 밖(주말)은 마감 (미국 휴장일은 미반영)
    한국 시간으로는 겨울 주간거래 10:00~18:00, 여름 09:00~17:00"""
    et = _us_eastern_now(now_utc)
    m = et.hour * 60 + et.minute
    wd = et.weekday()                     # 0=월 ... 6=일 (미국 날짜 기준)
    if (wd in (6, 0, 1, 2, 3) and m >= 20 * 60) or (wd in (0, 1, 2, 3, 4) and m < 4 * 60):
        return "BAQ", "주간거래"
    if wd < 5 and 4 * 60 <= m < 9 * 60 + 30:
        return "NAS", "프리마켓"
    if wd < 5 and 9 * 60 + 30 <= m < 16 * 60:
        return "NAS", "정규장"
    if wd < 5 and 16 * 60 <= m < 20 * 60:
        return "NAS", "애프터마켓"
    return "NAS", "마감"


def get_qqq():
    """나스닥100 ETF(QQQ) 시세 -> {price, change, rate, session}. 한국 낮에는 주간거래 가격"""
    now = time.time()
    if QQQ_CACHE["data"] and now - QQQ_CACHE["fetched_at"] < QQQ_TTL:
        return QQQ_CACHE["data"]
    excd, session = _qqq_session()
    status, body = _fetch_overseas_price_raw(excd, "QQQ")
    o = body.get("output") or {}
    price = _num(o.get("last"))
    if body.get("rt_cd") != "0" or not price:
        raise RuntimeError(f"QQQ 시세 없음 [{body.get('msg_cd')}] {body.get('msg1')}")
    sign = o.get("sign")
    data = {"price": price, "change": _signed(o.get("diff"), sign), "rate": _signed(o.get("rate"), sign),
            "base": _num(o.get("base")), "session": session, "market": excd}
    QQQ_CACHE.update(data=data, fetched_at=now)
    return data


# ---------- 미국 개별 종목 현재가 (관심종목의 미국 그룹) ----------
US_QUOTE_TTL = 5
US_QUOTE_CACHE = {}      # 티커 -> {"data", "fetched_at"}
US_DETAIL = {}           # 티커 -> 직전 현재가상세의 시·고·저 (호출 절반으로 줄이려고 60초 재사용)
US_DETAIL_TTL = 60
US_EXCD_FOUND = {}       # 티커 -> 시세가 나온 거래소 (NAS/NYS/AMS)
_DAY_EXCD = {"NAS": "BAQ", "NYS": "BAY", "AMS": "BAA"}   # 주간거래(한국 낮) 때의 거래소 코드


def get_us_quote(symb, hint=None):
    """미국 종목 1개 현재가 -> {price, change, rate, open, high, low, volume, sign, market, session}. 못 찾으면 None
    거래소를 모르면 NAS -> NYS -> AMS 순서로 시도하고, 시세가 나온 거래소를 기억함"""
    now = time.time()
    c = US_QUOTE_CACHE.get(symb)
    if c and now - c["fetched_at"] < US_QUOTE_TTL:
        return c["data"]
    _, session = _qqq_session()
    order = [US_EXCD_FOUND[symb]] if symb in US_EXCD_FOUND else [e for e in ([hint] if hint else []) + ["NAS", "NYS", "AMS"]]
    order = list(dict.fromkeys(order))
    for base in order:
        codes = [_DAY_EXCD[base], base] if session == "주간거래" else [base]   # 주간거래 코드가 안 되면 정규 코드로
        for excd in codes:
            try:
                status, body = _fetch_overseas_price_raw(excd, symb)
            except Exception as e:
                print(f"[KIS REST] 미국 시세 조회 실패 ({symb} {excd}): {type(e).__name__}: {e}", flush=True)
                continue
            o = body.get("output") or {}
            price = _num(o.get("last"))
            if body.get("rt_cd") != "0" or not price:
                continue
            sign = o.get("sign")
            data = {"price": price, "change": _signed(o.get("diff"), sign), "rate": _signed(o.get("rate"), sign),
                    "open": _num(o.get("open")), "high": _num(o.get("high")), "low": _num(o.get("low")),
                    "volume": _num(o.get("tvol")), "sign": sign, "market": base, "session": session}
            if not (data["open"] and data["high"] and data["low"]):
                # 현재체결가(HHDFS00000300)는 시·고·저를 안 줘서(2026-12-07 주간거래 실측: null) 현재가상세(HHDFS76200200)에서 보충.
                # 상세 조회는 호출이 하나 더 드니 60초 동안은 직전 시·고·저를 재사용하고 현재가로만 고·저를 갱신 (종목당 호출 절반)
                d0 = US_DETAIL.get(symb)
                if d0 and now - d0["at"] < US_DETAIL_TTL and d0["excd"] == excd:
                    data["open"] = data["open"] or d0["open"]
                    data["high"] = max(data["high"] or 0, d0["high"] or 0, price) or None
                    data["low"] = min(x for x in (data["low"], d0["low"], price) if x)
                else:
                    try:
                        _, db = _fetch_overseas_detail_raw(excd, symb)
                        d = db.get("output") or {}
                        if db.get("rt_cd") == "0":
                            for k in ("open", "high", "low"):
                                data[k] = data[k] or _num(d.get(k))
                            US_DETAIL[symb] = {"open": data["open"], "high": data["high"], "low": data["low"], "at": now, "excd": excd}
                    except Exception as e:
                        print(f"[KIS REST] 미국 시·고·저 보충 실패 ({symb} {excd}): {type(e).__name__}: {e}", flush=True)
            US_EXCD_FOUND[symb] = base
            US_QUOTE_CACHE[symb] = {"data": data, "fetched_at": now}
            return data
    if c:
        return c["data"]   # 이번에 실패하면 직전 값 유지
    return None


US_STALE_MAX = 90        # 이 시간 안의 옛 값은 바로 보여 주고 뒤에서 새로 받음
US_WATCH = {}            # 티커 -> (거래소 힌트, 마지막으로 화면이 요청한 시각)
_us_refreshing = set()
_us_warm_started = False


def _us_refresh_bg(symb, hint):
    _bg.on = True            # 화면 요청이 우선 (호출 순서 양보)
    try:
        get_us_quote(symb, hint)
    except Exception as e:
        print(f"[KIS REST] 미국 시세 갱신 오류 ({symb}): {type(e).__name__}: {e}", flush=True)
    finally:
        _us_refreshing.discard(symb)


def _us_kick(symb, hint):
    if symb in _us_refreshing:
        return
    _us_refreshing.add(symb)
    threading.Thread(target=_us_refresh_bg, args=(symb, hint), daemon=True).start()


def _us_warm_loop():
    """화면이 최근 10분 안에 요청한 미국 종목은 다른 그룹을 보고 있어도 계속 새로 받아 둠 → 그룹을 옮기면 바로 뜸.
    미국장이 닫혀 있을 땐 2분에 한 번만"""
    _bg.on = True
    time.sleep(8)            # 처음 화면 요청과 겹쳐 같은 종목을 두 번 받지 않게
    while True:
        try:
            _, session = _qqq_session()
            gap = 120 if session == "마감" else 8
            now = time.time()
            for symb, (hint, last) in list(US_WATCH.items()):
                if now - last > 600:
                    US_WATCH.pop(symb, None)
                    continue
                c = US_QUOTE_CACHE.get(symb)
                if not c or time.time() - c["fetched_at"] >= gap:
                    get_us_quote(symb, hint)
        except Exception as e:
            print(f"[KIS REST] 미국 시세 미리 받기 오류: {type(e).__name__}: {e}", flush=True)
        time.sleep(2)


def get_us_quote_fast(symb, hint=None):
    """get_us_quote와 같지만, 90초 안의 옛 값이 있으면 기다리지 않고 바로 돌려주고 새 값은 뒤에서 받음 (그룹 이동 속도용)"""
    global _us_warm_started
    now = time.time()
    US_WATCH[symb] = (hint, now)
    if not _us_warm_started:
        _us_warm_started = True
        threading.Thread(target=_us_warm_loop, daemon=True).start()
    c = US_QUOTE_CACHE.get(symb)
    if c:
        age = now - c["fetched_at"]
        if age < US_QUOTE_TTL:
            return c["data"]
        if age < US_STALE_MAX:
            _us_kick(symb, hint)
            return c["data"]
    return get_us_quote(symb, hint)


US_HISTORY_CACHE = {}


def _us_agg_year(bars):
    """월봉들을 연봉으로 묶음 (오래된 순)"""
    years = {}
    for b in bars:
        y = b["time"][:4]
        if y not in years:
            years[y] = dict(b)
        else:
            a = years[y]
            a["high"] = max(a["high"], b["high"]); a["low"] = min(a["low"], b["low"])
            a["close"] = b["close"]; a["volume"] += b["volume"]; a["time"] = b["time"]
    return [years[y] for y in sorted(years)]


def get_us_history(symb, start, end, period="D"):
    """미국 종목 기간별 시세(해외주식 기간별시세 HHDFS76240000, 수정주가) -> {"bars": [{time, open, high, low, close, volume}]} 오래된 순.
    100건씩 끊어 오므로 과거로 이어서 받음 (일봉 약 4년치가 상한). 연봉은 월봉을 묶어서 만듦"""
    key = (symb, start, end, period)
    now = time.time()
    ttl = 60 if end >= today_kst() else 3600
    c = US_HISTORY_CACHE.get(key)
    if c and now - c["fetched_at"] < ttl:
        return c["data"]
    if symb not in US_EXCD_FOUND:
        get_us_quote(symb, None)   # 거래소를 찾아 둠 (없는 티커면 아래에서 NAS/NYS/AMS를 차례로 시도)
    order = [US_EXCD_FOUND[symb]] if symb in US_EXCD_FOUND else ["NAS", "NYS", "AMS"]
    gubn = {"D": "0", "W": "1", "M": "2", "Y": "2"}[period]
    bars = {}
    for excd in order:
        cur_end = end
        for _ in range(HISTORY_MAX_PAGES):
            status, body = _kis_get("HHDFS76240000", "/uapi/overseas-price/v1/quotations/dailyprice",
                                    {"AUTH": "", "EXCD": excd, "SYMB": symb, "GUBN": gubn, "BYMD": cur_end, "MODP": "1"})
            if body.get("rt_cd") != "0":
                if bars:
                    break
                raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
            rows = [r for r in (body.get("output2") or []) if r.get("xymd") and _num(r.get("clos"))]
            if not rows:
                break
            for r in rows:
                d, close = r["xymd"], _num(r["clos"])
                bars[d] = {"time": f"{d[:4]}-{d[4:6]}-{d[6:]}", "open": _num(r.get("open")) or close,
                           "high": _num(r.get("high")) or close, "low": _num(r.get("low")) or close,
                           "close": close, "volume": _num(r.get("tvol")) or 0}
            oldest = min(r["xymd"] for r in rows)
            if oldest <= start:
                break
            nxt = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
            if nxt >= cur_end:
                break
            cur_end = nxt
            time.sleep(0.06)
        if bars:
            US_EXCD_FOUND[symb] = excd
            break
    out = [bars[d] for d in sorted(bars) if d >= start]
    if period == "Y":
        out = _us_agg_year(out)
    data = {"bars": out}
    US_HISTORY_CACHE[key] = {"data": data, "fetched_at": now}
    return data


# ---------- 환율 (원/달러) ----------
# 11/30 실측: 해외 기간별시세 API에 시장구분 X + 코드 FX@KRW(원/달러 KMB)가 응답. FX01, FX@USDKRW는 0만 옴
FX_CACHE = {"data": None, "fetched_at": 0.0}
FX_TTL = 30


def get_fx():
    """원/달러 환율 -> {price, change, rate, date}. 실패하면 직전 값 유지"""
    now = time.time()
    if FX_CACHE["data"] and now - FX_CACHE["fetched_at"] < FX_TTL:
        return FX_CACHE["data"]
    end = today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
    status, body = _fetch_overseas_index_raw("FX@KRW", start, end, "D", "X")
    o = body.get("output1") or {}
    price = _num(o.get("ovrs_nmix_prpr"))
    if body.get("rt_cd") != "0" or not price:
        if FX_CACHE["data"]:
            return FX_CACHE["data"]
        raise RuntimeError(f"환율 없음 [{body.get('msg_cd')}] {body.get('msg1')}")
    sign = o.get("prdy_vrss_sign")
    rows = body.get("output2") if isinstance(body.get("output2"), list) else []
    dates = [r.get("stck_bsop_date") for r in rows if r.get("stck_bsop_date")]
    data = {"price": price, "change": _signed(o.get("ovrs_nmix_prdy_vrss"), sign),
            "rate": _signed(o.get("prdy_ctrt"), sign), "date": max(dates) if dates else None}
    FX_CACHE.update(data=data, fetched_at=now)
    return data


JPY_CACHE = {"data": None, "fetched_at": 0.0}


def get_fx_jpy():
    """원/100엔 -> {price, change, rate, jpy(엔/달러), date}. KIS에는 원/엔 코드가 없어서(2026-12-07 실측: FX@JPY = 엔/달러)
    원/달러 ÷ 엔/달러 × 100 으로 계산. 등락은 두 값의 전일 종가로 같은 식을 계산해 비교. 실패하면 직전 값 유지"""
    now = time.time()
    if JPY_CACHE["data"] and now - JPY_CACHE["fetched_at"] < FX_TTL:
        return JPY_CACHE["data"]
    try:
        krw = get_fx()
        end = today_kst()
        start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
        status, body = _fetch_overseas_index_raw("FX@JPY", start, end, "D", "X")
        o = body.get("output1") or {}
        jpy = _num(o.get("ovrs_nmix_prpr"))
        if body.get("rt_cd") != "0" or not jpy or not krw.get("price"):
            raise RuntimeError(f"엔화 환율 없음 [{body.get('msg_cd')}] {body.get('msg1')}")
        jch = _signed(o.get("ovrs_nmix_prdy_vrss"), o.get("prdy_vrss_sign")) or 0.0
        price = krw["price"] / jpy * 100
        prev_krw, prev_jpy = krw["price"] - (krw.get("change") or 0.0), jpy - jch
        change = rate = 0.0
        if prev_krw > 0 and prev_jpy > 0:
            prev = prev_krw / prev_jpy * 100
            change = price - prev
            rate = change / prev * 100
        data = {"price": round(price, 2), "change": round(change, 2), "rate": round(rate, 2), "jpy": jpy, "date": krw.get("date")}
    except Exception:
        if JPY_CACHE["data"]:
            return JPY_CACHE["data"]
        raise
    JPY_CACHE.update(data=data, fetched_at=now)
    return data


FX_HISTORY_CACHE = {}
FX_NAMES = {"usd": "원/달러", "jpy": "원/100엔"}


def _fx_rows(code, start, end, period):
    """환율 코드의 일·주·월·년 종가 {YYYYMMDD: 종가}. 한 번에 받는 건수가 제한돼서 종료일을 옮겨 가며 반복(지수 차트와 같은 방식)"""
    out, cur_end = {}, end
    for _ in range(1 if period == "Y" else 15):
        status, body = _fetch_overseas_index_raw(code, start, cur_end, period, "X")
        if body.get("rt_cd") != "0":
            if out:
                break
            raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
        rows = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") and _num(r.get("ovrs_nmix_prpr"))]
        if not rows:
            break
        for r in rows:
            out[r["stck_bsop_date"]] = _num(r["ovrs_nmix_prpr"])
        oldest = min(r["stck_bsop_date"] for r in rows)
        if oldest <= start:
            break
        nxt = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        if nxt >= cur_end:
            break
        cur_end = nxt
        time.sleep(0.06)
    return out


def get_fx_history(key, start, end, period="D"):
    """환율 차트 {"name", "bars": [{time, open, high, low, close, volume}]} (오래된 순). key: usd(원/달러) | jpy(원/100엔).
    원/100엔은 날짜별 원/달러 ÷ 엔/달러 × 100 (종가만 정확하므로 시·고·저도 종가로 채움 - 선 그래프용)"""
    if key not in FX_NAMES:
        raise ValueError("지원하지 않는 환율이에요.")
    ck = (key, start, end, period)
    ttl = 60 if end >= today_kst() else 3600
    now = time.time()
    cached = FX_HISTORY_CACHE.get(ck)
    if cached and now - cached["fetched_at"] < ttl:
        return cached["data"]
    krw = _fx_rows("FX@KRW", start, end, period)
    if key == "usd":
        closes = krw
    else:
        jpy = _fx_rows("FX@JPY", start, end, period)
        closes = {d: v / jpy[d] * 100 for d, v in krw.items() if jpy.get(d)}
    bars = [{"time": f"{d[:4]}-{d[4:6]}-{d[6:]}", "open": c, "high": c, "low": c, "close": c, "volume": 0} for d, c in sorted(closes.items())]
    data = {"name": FX_NAMES[key], "bars": bars}
    if bars:
        FX_HISTORY_CACHE[ck] = {"data": data, "fetched_at": now}
    return data


# ---------- 미국 지수 ----------
# 확인 결과: SPX/COMP/SOX는 output1에 현재가 요약이 오고, .DJI는 output1이 0이라 output2(일별)로 계산
US_INDICES = [("dji", "다우", ".DJI"), ("spx", "S&P500", "SPX"), ("comp", "나스닥", "COMP"), ("sox", "필라델피아 반도체", "SOX")]
US_INDEX_CACHE = {"data": None, "fetched_at": 0.0}
US_INDEX_TTL = 60        # 평소
US_INDEX_TTL_LIVE = 20   # 미국 정규장(뉴욕 09:30~16:00) 중: 지수 값이 움직이는 시간이라 더 자주 갱신


def get_us_indices():
    """[{key, name, price, change, rate, date, closes}] - closes는 최근 일별 종가(오래된 순, 스파크라인용)"""
    now = time.time()
    ttl = US_INDEX_TTL_LIVE if _qqq_session()[1] == "정규장" else US_INDEX_TTL
    if US_INDEX_CACHE["data"] and now - US_INDEX_CACHE["fetched_at"] < ttl:
        return US_INDEX_CACHE["data"]
    end = today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=25)).strftime("%Y%m%d")
    prev = {i["key"]: i for i in (US_INDEX_CACHE["data"] or [])}
    result = []
    for key, name, code in US_INDICES:
        item = {"key": key, "name": name, "price": None, "change": None, "rate": None, "date": None, "closes": [], "detail": {}}
        try:
            status, body = _fetch_overseas_index_raw(code, start, end)
            if body.get("rt_cd") != "0":   # 초당 호출 제한 등 일시 실패면 잠깐 뒤 한 번 더
                time.sleep(0.4)
                status, body = _fetch_overseas_index_raw(code, start, end)
            rows = body.get("output2") if isinstance(body.get("output2"), list) else []
            rows = [r for r in rows if _num(r.get("ovrs_nmix_prpr"))]
            rows.sort(key=lambda r: r.get("stck_bsop_date", ""))
            item["closes"] = [_num(r["ovrs_nmix_prpr"]) for r in rows]
            item["date"] = rows[-1]["stck_bsop_date"] if rows else None
            o1 = body.get("output1") or {}
            if _num(o1.get("ovrs_nmix_prpr")):
                item["price"] = _num(o1.get("ovrs_nmix_prpr"))
                item["change"] = _num(o1.get("ovrs_nmix_prdy_vrss"))
                item["rate"] = _num(o1.get("prdy_ctrt"))
            elif len(rows) >= 2:   # 요약이 비어 있으면(다우) 최근 두 날짜 종가로 계산
                cur, before = item["closes"][-1], item["closes"][-2]
                item["price"], item["change"] = cur, round(cur - before, 2)
                item["rate"] = round((cur - before) / before * 100, 2)
            if rows:
                last = rows[-1]
                item["detail"] = {"open": _num(last.get("ovrs_nmix_oprc")), "high": _num(last.get("ovrs_nmix_hgpr")),
                                  "low": _num(last.get("ovrs_nmix_lwpr"))}
        except Exception as e:
            print(f"[KIS REST] 미국 지수 조회 실패 ({name} {code}): {type(e).__name__}: {e}", flush=True)
        if item["price"] is None and prev.get(key, {}).get("price") is not None:
            item = dict(prev[key])   # 이번에 실패하면 직전에 받은 값 유지
        result.append(item)
        time.sleep(0.06)
    _dji_live_by_dia(result)
    if any(i["price"] for i in result):
        US_INDEX_CACHE.update(data=result, fetched_at=now)
    return result


# ---------- VIX(공포지수) ----------
# KIS 해외지수 코드가 확인되지 않아 후보를 차례로 시도하고, 되는 코드를 맨 앞으로 올려 기억 (전부 실패하면 10분간 다시 시도 안 함)
VIX_CODES = ["VIX", ".VIX", "VIX.X"]
VIX_CACHE = {"data": None, "fetched_at": 0.0, "fail_at": 0.0}


def _index_summary(code):
    """해외지수 한 개의 현재값·전일대비·등락률. 값이 없으면 None"""
    end = today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=25)).strftime("%Y%m%d")
    status, body = _fetch_overseas_index_raw(code, start, end)
    rows = body.get("output2") if isinstance(body.get("output2"), list) else []
    rows = [r for r in rows if _num(r.get("ovrs_nmix_prpr"))]
    rows.sort(key=lambda r: r.get("stck_bsop_date", ""))
    o1 = body.get("output1") or {}
    if _num(o1.get("ovrs_nmix_prpr")):
        price, change, rate = _num(o1.get("ovrs_nmix_prpr")), _num(o1.get("ovrs_nmix_prdy_vrss")), _num(o1.get("prdy_ctrt"))
    elif len(rows) >= 2:
        price, before = _num(rows[-1]["ovrs_nmix_prpr"]), _num(rows[-2]["ovrs_nmix_prpr"])
        change, rate = round(price - before, 2), round((price - before) / before * 100, 2)
    else:
        return None
    return {"price": price, "change": change, "rate": rate, "date": rows[-1]["stck_bsop_date"] if rows else None, "code": code}


def get_vix():
    now = time.time()
    if VIX_CACHE["data"] and now - VIX_CACHE["fetched_at"] < 60:
        return VIX_CACHE["data"]
    if not VIX_CACHE["data"] and now - VIX_CACHE["fail_at"] < 600:
        raise ValueError("VIX 코드를 찾지 못했어요 (10분 뒤 다시 시도)")
    for code in list(VIX_CODES):
        try:
            data = _index_summary(code)
        except Exception as e:
            print(f"[KIS REST] VIX 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            data = None
        if data:
            if VIX_CODES[0] != code:
                VIX_CODES.remove(code); VIX_CODES.insert(0, code)
            VIX_CACHE.update(data=data, fetched_at=now)
            return data
        time.sleep(0.2)
    VIX_CACHE["fail_at"] = now
    if VIX_CACHE["data"]:
        return VIX_CACHE["data"]   # 이번에 실패하면 직전 값 유지
    raise ValueError("VIX 코드를 찾지 못했어요")


DIA_EXCD = ["AMS", "NYS"]   # DIA는 NYSE Arca 상장이라 KIS에서 AMS일 가능성이 높음. 되는 쪽을 앞으로 올려 기억


def _dji_live_by_dia(result):
    """다우(.DJI)는 장중에 일별 목록에 오늘 행이 안 들어와 전일 종가에 멈춤 -> 다른 지수보다 날짜가 이전이면
    다우 ETF(DIA) 등락률로 장중 값을 추정(전일 종가 x (1+DIA 등락률)). 마감 후 날짜가 같아지면 원래 지수 값 사용"""
    dji = next((i for i in result if i["key"] == "dji"), None)
    newest = max((i["date"] for i in result if i.get("date")), default=None)
    if not dji or not dji.get("closes") or not newest or not dji.get("date") or dji["date"] >= newest or dji.get("proxy"):
        return
    for excd in list(DIA_EXCD):
        try:
            status, body = _fetch_overseas_price_raw(excd, "DIA")
            o = body.get("output") or {}
            if body.get("rt_cd") != "0" or not _num(o.get("last")):
                continue
            rate = _signed(o.get("rate"), o.get("sign"))
            prev_close = dji["closes"][-1]
            price = round(prev_close * (1 + rate / 100), 2)
            dji.update(price=price, change=round(price - prev_close, 2), rate=round(rate, 2), date=newest, proxy="DIA")
            if DIA_EXCD[0] != excd:
                DIA_EXCD.remove(excd); DIA_EXCD.insert(0, excd)
            return
        except Exception as e:
            print(f"[KIS REST] DIA 조회 실패 ({excd}): {type(e).__name__}: {e}", flush=True)


# ---------- 해외 지수 원본 조회 ----------
def _fetch_overseas_index_raw(code, start, end, period="D", div="N"):
    """해외주식 종목/지수/환율 기간별시세(FHKST03030100). 시장 구분 N = 해외지수"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST03030100",
        "custtype": "P",
    }
    params = {
        "FID_COND_MRKT_DIV_CODE": div,
        "FID_INPUT_ISCD": code,
        "FID_INPUT_DATE_1": start,
        "FID_INPUT_DATE_2": end,
        "FID_PERIOD_DIV_CODE": period,
    }
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/overseas-price/v1/quotations/inquire-daily-chartprice",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    return resp.status_code, resp.json()


STOCK_NAME_CACHE = {}  # code -> name (검증된 종목이라 자주 안 바뀌므로 영구 캐싱)


def get_stock_name(code):
    """내장 리스트에 없는 종목코드의 이름을 KIS 상품기본조회 API로 조회"""
    if code in STOCK_NAME_CACHE:
        return STOCK_NAME_CACHE[code]
    try:
        token = _get_access_token()
        headers = {
            "authorization": f"Bearer {token}",
            "appkey": APP_KEY,
            "appsecret": APP_SECRET,
            "tr_id": "CTPF1002R",
            "custtype": "P",
        }
        params = {"PDNO": code, "PRDT_TYPE_CD": "300"}
        r = _rest_session.get(
            f"{REST_BASE}/uapi/domestic-stock/v1/quotations/search-info",
            headers=headers, params=params, timeout=REST_TIMEOUT,
        )
        r.raise_for_status()
        name = r.json().get("output", {}).get("prdt_abrv_name")
        if name:
            name = name.strip()
            STOCK_NAME_CACHE[code] = name
        return name
    except Exception as e:
        print(f"[KIS REST] 종목명 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return None


# ---------- 기간별 시세 (일/주/월/년봉) ----------
# 국내주식기간별시세 API: 한 번 호출에 최대 100건까지만 내려오므로,
# 요청 구간이 길면 가장 오래된 날짜 전날을 종료일로 바꿔가며 반복 조회함.

from datetime import datetime, timedelta, timezone

KST = timezone(timedelta(hours=9))

HISTORY_CACHE = {}          # (code, start, end, period, adj) -> {"data": {...}, "fetched_at": ts}
HISTORY_TTL_PAST = 3600     # 오늘이 포함 안 된 과거 구간은 바뀌지 않으므로 길게 캐싱
HISTORY_TTL_TODAY = 30      # 오늘이 포함된 구간은 짧게
HISTORY_MAX_PAGES = 10      # 100건 x 10 = 일봉 약 4년치가 상한 (그 이상은 주봉/월봉 권장)


def today_kst():
    return datetime.now(KST).strftime("%Y%m%d")


def _fetch_chart_page(code, start, end, period, adj):
    """기간별시세 1페이지(최대 100건) 원본 응답"""
    token = _get_access_token()
    headers = {
        "authorization": f"Bearer {token}",
        "appkey": APP_KEY,
        "appsecret": APP_SECRET,
        "tr_id": "FHKST03010100",
        "custtype": "P",
    }
    params = {
        "FID_COND_MRKT_DIV_CODE": "J",
        "FID_INPUT_ISCD": code,
        "FID_INPUT_DATE_1": start,      # 조회 시작일 YYYYMMDD
        "FID_INPUT_DATE_2": end,        # 조회 종료일 YYYYMMDD
        "FID_PERIOD_DIV_CODE": period,  # D 일 / W 주 / M 월 / Y 년
        "FID_ORG_ADJ_PRC": adj,         # 0 수정주가 / 1 원주가
    }
    resp = _rest_session.get(
        f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice",
        headers=headers, params=params, timeout=REST_TIMEOUT,
    )
    resp.raise_for_status()
    return resp.json()



# ---------- KRX 정규장 종가 (애프터마켓 시간에 '정규장 종가' 줄로 표시) ----------
# 16:00 이후 KRX 현재가·일봉 종가는 애프터마켓 체결가로 바뀌므로, 정규장 종가는 당일 분봉(FHKST03010200)의 15:30 봉에서 가져옴.
# KIS 분봉은 당일 것만 주므로 한 번 받은 값은 파일에 저장해서 밤·다음 날 아침에도 씀
_REG_FILE = app_path("regular_close.json")
_reg_lock = threading.Lock()
_reg = None                          # code -> {"date", "close", "prev_close", "hour"} (처음 쓸 때 파일에서 읽음)
_reg_tried = {}                      # code -> 마지막 조회 시각 (실패·미확정 시 재시도 간격용)
REG_RETRY = 120                      # 초


def _fetch_regular_close(code):
    """당일 분봉 15:30 기준 조회 -> {"date","close","prev_close","hour"} 또는 None"""
    token = _get_access_token()
    headers = {"authorization": f"Bearer {token}", "appkey": APP_KEY, "appsecret": APP_SECRET,
               "tr_id": "FHKST03010200", "custtype": "P"}
    params = {"FID_ETC_CLS_CODE": "", "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
              "FID_INPUT_HOUR_1": "153000", "FID_PW_DATA_INCU_YN": "N"}
    resp = _rest_session.get(f"{REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
                             headers=headers, params=params, timeout=REST_TIMEOUT)
    body = resp.json()
    if resp.status_code != 200 or body.get("rt_cd") != "0":
        return None, body
    today = today_kst()
    bars = [b for b in (body.get("output2") or [])
            if b.get("stck_bsop_date") == today and (b.get("stck_cntg_hour") or "") <= "153059" and _num(b.get("stck_prpr"))]
    if not bars:
        return None, body
    last = max(bars, key=lambda b: b["stck_cntg_hour"])
    if last["stck_cntg_hour"] < "153000":   # 15:30 종가 봉이 아직 없음 (장중이거나 종가 동시호가 전)
        return None, body
    o1 = body.get("output1") or {}
    return {"date": today, "close": _num(last["stck_prpr"]), "prev_close": _num(o1.get("stck_prdy_clpr")),
            "hour": last["stck_cntg_hour"]}, body


def regular_session_date(now=None):
    """지금 보이는 KRX 가격이 속한 정규장 날짜: 평일 15:30 이후면 오늘, 그 전이면 직전 평일 (공휴일은 고려 안 함)"""
    now = now or datetime.now(KST)
    d = now.date()
    if not (now.weekday() < 5 and now.hour * 60 + now.minute >= 930):
        d -= timedelta(days=1)
        while d.weekday() >= 5:
            d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def get_regular_close(code, debug=False):
    """-> {"available", "date", "close", "prev_close", "change", "rate"}
    정규장 날짜(regular_session_date)의 값이 저장돼 있으면 그대로, 없고 오늘 15:31 이후면 분봉으로 조회"""
    global _reg
    want = regular_session_date()
    raw = None
    with _reg_lock:
        if _reg is None:
            _reg = _load_json(_REG_FILE, {})
        r = _reg.get(code)
    now = time.time()
    if (not r or r.get("date") != want) and want == today_kst() and now - _reg_tried.get(code, 0) > (0 if debug else REG_RETRY):
        _reg_tried[code] = now
        got, raw = _fetch_regular_close(code)
        if got:
            with _reg_lock:
                _reg[code] = r = got
                _save_json(_REG_FILE, _reg)
    if not r or r.get("date") != want or not r.get("close"):
        out = {"available": False, "date": want}
    else:
        out = {"available": True, "date": r["date"], "close": r["close"], "prev_close": r.get("prev_close")}
        if r.get("prev_close"):
            out["change"] = r["close"] - r["prev_close"]
            out["rate"] = round(out["change"] / r["prev_close"] * 100, 2)
    if debug:
        out["저장값"] = r
        out["분봉 응답(앞 3개)"] = raw and {"rt_cd": raw.get("rt_cd"), "msg1": raw.get("msg1"),
                                        "output1": raw.get("output1"), "output2": (raw.get("output2") or [])[:3]}
    return out

def get_history(code, start, end, period="D", adj="0"):
    """기간별 OHLCV를 오래된 순으로 반환 -> {"name", "bars": [{time, open, high, low, close, volume}], "pages"}
    실패 시 예외를 그대로 올림 (호출부에서 에러 메시지로 변환)."""
    key = (code, start, end, period, adj)
    now = time.time()
    ttl = HISTORY_TTL_TODAY if end >= today_kst() else HISTORY_TTL_PAST
    cached = HISTORY_CACHE.get(key)
    if cached and now - cached["fetched_at"] < ttl:
        return cached["data"]

    bars = {}
    name = None
    cur_end = end
    pages = 0
    for _ in range(1 if period == "Y" else HISTORY_MAX_PAGES):   # 연봉은 한 번에 다 옴 (추가 조회는 낭비)
        data = _fetch_chart_page(code, start, cur_end, period, adj)
        pages += 1
        if data.get("rt_cd") != "0":
            raise RuntimeError(f"KIS 응답 오류 [{data.get('msg_cd')}] {data.get('msg1')}")

        name = name or ((data.get("output1") or {}).get("hts_kor_isnm") or "").strip() or None
        # 데이터가 없는 날은 빈 문자열 행으로 오는 경우가 있어 날짜/종가 있는 행만 사용
        rows = [r for r in (data.get("output2") or [])
                if r.get("stck_bsop_date") and r.get("stck_clpr")]
        if not rows:
            break

        for r in rows:
            d = r["stck_bsop_date"]
            close = float(r.get("stck_clpr") or 0)
            if close <= 0:
                continue
            bars[d] = {
                "time": f"{d[:4]}-{d[4:6]}-{d[6:]}",
                "open": float(r.get("stck_oprc") or close),
                "high": float(r.get("stck_hgpr") or close),
                "low": float(r.get("stck_lwpr") or close),
                "close": close,
                "volume": float(r.get("acml_vol") or 0),
                "amount": float(r.get("acml_tr_pbmn") or 0),  # 거래대금(원)
            }

        oldest = min(r["stck_bsop_date"] for r in rows)
        if oldest <= start:
            break
        next_end = (datetime.strptime(oldest, "%Y%m%d") - timedelta(days=1)).strftime("%Y%m%d")
        if next_end >= cur_end:  # 진행이 안 되면 무한루프 방지
            break
        cur_end = next_end
        time.sleep(0.06)  # REST 초당 호출 제한 여유

    result = {
        "name": name,
        "bars": [bars[d] for d in sorted(bars)],
        "pages": pages,
    }
    HISTORY_CACHE[key] = {"data": result, "fetched_at": now}
    return result


def _tick_usable(tick, now=None):
    """웹소켓 틱을 지금 현재가로 써도 되는지.
    - 평일 09:00~16:00: 오늘 받은 틱이면 사용 (정규장, 15:30 종가 체결 포함. 15:30~16:00 KRX는 종가로만 거래)
    - 그 밖(16:00 이후, 개장 전, 주말): 오늘 16:00 이후에 받은 틱(KRX 애프터마켓 체결)만 사용.
      16:00 이후 H0STCNT0 틱이 안 오면 15:30 종가 틱이 남아서 애프터마켓 가격이 멈춰 보이므로,
      이때는 None을 돌려 REST 조회(KRX 현재가)로 넘김"""
    now = now or datetime.now(KST)
    got = datetime.fromtimestamp(tick.get("recv", 0), KST)
    if got.date() != now.date():
        return False
    m = now.hour * 60 + now.minute
    if now.weekday() < 5 and 540 <= m < 960:
        return True
    return got.hour * 60 + got.minute >= 960


def get_quote(code):
    with _cache_lock:
        tick = QUOTE_CACHE.get(code)
    return tick if tick and _tick_usable(tick) else None


def _run_forever():
    global _approval_key

    print("[KIS WS] 백그라운드 스레드 시작", flush=True)
    fails = 0   # 연속 실패 횟수 (연결 성공하면 0으로)

    while True:
        try:
            _status["phase"] = "requesting_approval"
            print("[KIS WS] approval_key 요청 중...", flush=True)
            _approval_key = _get_approval_key()
            print(f"[KIS WS] approval_key 발급 성공: {_approval_key[:8]}...", flush=True)

            _status["phase"] = "connecting"
            ws = websocket.WebSocket()
            ws.settimeout(10)  # 연결 자체가 막혀있을 때 무한 대기 방지
            ws.connect(WS_URL, ping_interval=60)
            print(f"[KIS WS] 웹소켓 연결 성공: {WS_URL}" + (f" (재시도 {fails}번 만에)" if fails else ""), flush=True)
            fails = 0
            ws.settimeout(1.0)
            _subscribed_codes.clear()
            with _sub_lock:
                _sub_ok.clear()
            _blocked_until.clear()
            if _priority_code:
                _pending_queue.put(("prio", _priority_code))   # 재연결하면 보던 종목부터
            last_sub_at = 0.0   # 마지막 구독 신청 시각 (간격 조절용)
            _ws_ready.set()
            _status["phase"] = "looping"
            _status["connected_at"] = _now()

            while True:
                _status["loop_count"] += 1
                _status["last_loop_at"] = _now()
                # 큐에 쌓인 신규 구독 요청 처리.
                # 한꺼번에 보내면 KIS가 일부를 거절하므로 KIS_RPS에 맞춰 한 번에 하나씩 간격을 둠
                sub_gap = max(0.05, 1.0 / max(1.0, KIS_RPS))
                while not _pending_queue.empty() and time.monotonic() - last_sub_at >= sub_gap:
                    item = _pending_queue.get()
                    if isinstance(item, tuple) and item[0] == "unsub":
                        code = item[1]
                        if code not in _subscribed_codes:
                            continue
                        ws.send(_subscribe_frame(_approval_key, code, tr_type="2"))
                        _subscribed_codes.discard(code)
                        with _sub_lock:
                            if code in _sub_ok:
                                _sub_ok.remove(code)
                        _blocked_until[code] = time.monotonic() + BLOCK_SEC
                        with _cache_lock:
                            QUOTE_CACHE.pop(code, None)   # 멈춘 실시간 값 대신 REST 조회로 넘어가게
                        last_sub_at = time.monotonic()
                        print(f"[KIS WS] 구독 해지: {code} (구독 한도 때문에 보고 있는 종목에 자리 양보)", flush=True)
                        continue
                    code = item[1] if isinstance(item, tuple) else item
                    if code in _subscribed_codes:
                        continue
                    if not isinstance(item, tuple) and len(_subscribed_codes) >= (_sub_cap or MAX_SUBSCRIPTIONS):
                        continue   # 큐에 들어간 사이 한도가 찼으면 건너뜀
                    ws.send(_subscribe_frame(_approval_key, code))
                    _subscribed_codes.add(code)
                    last_sub_at = time.monotonic()
                    print(f"[KIS WS] 구독 신청: {code}", flush=True)

                try:
                    data = ws.recv()
                except websocket.WebSocketTimeoutException:
                    continue

                if not data:
                    continue

                if data[0] in ("0", "1"):
                    parts = data.split("|")
                    if len(parts) < 4:
                        continue
                    tr_id = parts[1]
                    if tr_id != "H0STCNT0":
                        continue
                    # 여러 건이 한 번에 올 수 있음 (^로 필드 구분, 종목 단위 반복)
                    body = parts[3]
                    fields = body.split("^")
                    tick = _parse_tick(fields)
                    if tick:
                        with _cache_lock:
                            QUOTE_CACHE[tick["code"]] = tick
                else:
                    # PINGPONG, 구독 응답 등 제어 메시지
                    try:
                        msg = json.loads(data)
                        if msg.get("header", {}).get("tr_id") == "PINGPONG":
                            ws.send(data)  # 그대로 되돌려줘야 연결 유지됨
                        else:
                            _handle_control(msg)
                    except json.JSONDecodeError:
                        pass

        except Exception as e:
            import traceback
            tb = traceback.format_exc()
            fails += 1
            # 재시작 직후 등 일시적인 끊김이 대부분이라 평소엔 한 줄만.
            # 5번 연속 실패하면 원인 확인용으로 상세 내역을 한 번 출력
            print(f"[KIS WS] 연결 실패({fails}번째), 5초 후 재시도: {type(e).__name__}: {e}", flush=True)
            if fails == 5:
                print("[KIS WS] 5번 연속 실패해서 상세 내역을 남겨요:\n" + tb, flush=True)
            _status["last_traceback"] = tb
            _status["phase"] = "error"
            _status["last_error"] = f"{type(e).__name__}: {e}"
            _status["last_error_at"] = _now()
            _ws_ready.clear()
            time.sleep(5)


def restart():
    """재배포 없이 세션/스레드를 강제로 새로 시작 (디버깅용)"""
    global _http_session
    print("[KIS WS] 강제 재시작 요청됨 - 세션 새로 생성", flush=True)
    _http_session = requests.Session()
    _http_session.trust_env = False
    _status["phase"] = "restarting"
    _status["last_error"] = None
    _status["last_error_at"] = None
    t = threading.Thread(target=_run_forever, daemon=True)
    t.start()


def start_background():
    if not APP_KEY or not APP_SECRET:
        _status["phase"] = "disabled_no_key"
        print("[KIS WS] KIS_APP_KEY / KIS_APP_SECRET 환경변수가 설정되지 않았습니다. "
              "실시간 시세가 동작하지 않습니다.", flush=True)
        return
    print(f"[KIS WS] APP_KEY 확인됨 ({APP_KEY[:4]}...), 백그라운드 스레드 생성", flush=True)
    t = threading.Thread(target=_run_forever, daemon=True)
    t.start()


# ---------- 파일 캐시 (서버를 다시 켜도 KIS를 다시 부르지 않도록) ----------
def _load_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _save_json(path, data):
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        print(f"[캐시] 저장 실패 ({os.path.basename(path)}): {e}", flush=True)


# 장 마감 후 캐시: 평일 20:10(KRX·NXT 애프터마켓 종료 후) ~ 다음 평일 08:00(NXT 프리마켓 시작)에는
# 국내 시세·지수가 바뀌지 않으므로 한 번 받은 값을 파일에 두고 계속 씀. 08:00이 되면 자동으로 다시 조회.
# (평일 공휴일은 모르므로 그날 낮에는 평소처럼 조회함)
CLOSED_FROM = 20 * 60 + 10
CLOSED_UNTIL = 8 * 60
_CLOSED_FILE = app_path("closed_cache.json")
_closed_lock = threading.Lock()
_closed = _load_json(_CLOSED_FILE, {})


IDX_CLOSED_UNTIL = 9 * 60   # 지수·시장 현황은 KRX 개장(09:00) 전까지 전 거래일 마감 값을 씀 (08~09시에 KIS를 새로 부르면 값이 비어 "-"로 나옴, 2026-12-08)


def pre_open_now(now=None):
    """평일 08:00~09:00(NXT 프리·KRX 시간외 거래 시간대) 여부. 이때 지수·시장 현황은 새로 조회하되, 값이 비면 전 거래일 마감 값을 씀"""
    now = now or datetime.now(KST)
    return now.weekday() < 5 and CLOSED_UNTIL <= now.hour * 60 + now.minute < IDX_CLOSED_UNTIL


def closed_period(now=None, until=None):
    """장 마감 구간이면 그 구간이 시작된 평일 날짜(YYYYMMDD), 아니면 None. until: 구간이 끝나는 시각(분), 기본 CLOSED_UNTIL"""
    until = CLOSED_UNTIL if until is None else until
    now = now or datetime.now(KST)
    m = now.hour * 60 + now.minute
    wd = now.weekday()
    if wd < 5 and until <= m < CLOSED_FROM:
        return None
    if wd < 5 and m >= CLOSED_FROM:
        start = now.date()
    else:
        start = now.date() - timedelta(days=1)
        while start.weekday() >= 5:
            start -= timedelta(days=1)
    return start.strftime("%Y%m%d")


def closed_cache_get(kind, key=None, until=None):
    p = closed_period(until=until)
    if not p:
        return None
    with _closed_lock:
        if _closed.get("period") != p:
            return None
        box = _closed.get(kind)
        return box if key is None else (box or {}).get(key)


def closed_cache_put_many(kind, mapping):
    """여러 값을 한 번에 저장 (파일 쓰기 1번)"""
    p = closed_period()
    if not p or not mapping:
        return
    with _closed_lock:
        if _closed.get("period") != p:
            _closed.clear()
            _closed["period"] = p
        _closed.setdefault(kind, {}).update(mapping)
        _save_json(_CLOSED_FILE, _closed)


def closed_cache_put(kind, key, value, until=None):
    p = closed_period(until=until)
    if not p or value is None:
        return
    with _closed_lock:
        if _closed.get("period") != p:     # 새 구간: 이전 구간 값은 버림
            _closed.clear()
            _closed["period"] = p
        if key is None:
            _closed[kind] = value
        else:
            _closed.setdefault(kind, {})[key] = value
        _save_json(_CLOSED_FILE, _closed)


# 스파크라인 캐시: 최근 1개월 중 어제까지의 종가. 날짜가 바뀌면 다시 받음 (종목당 하루 1번)
# 오늘 값은 화면이 받은 현재가로 붙임
SPARK_DAYS = 31
_SPARK_FILE = app_path("spark_cache.json")
_spark_lock = threading.Lock()
_spark = _load_json(_SPARK_FILE, {})
_spark_code_locks = {}


def get_sparks(codes):
    """{code: [{time, close}, ...] 또는 None(조회 실패)}"""
    today = today_kst()
    out, missing = {}, []
    with _spark_lock:
        if _spark.get("date") != today:
            _spark.clear()
            _spark.update(date=today, data={})
        for c in codes:
            if c in _spark["data"]:
                out[c] = _spark["data"][c]
            else:
                missing.append(c)
    start = (datetime.now(KST) - timedelta(days=SPARK_DAYS)).strftime("%Y%m%d")
    fetched = {}
    for c in missing:
        with _spark_lock:
            code_lock = _spark_code_locks.setdefault(c, threading.Lock())
        with code_lock:   # 같은 종목을 다른 요청이 받는 중이면 기다렸다가 그 결과를 씀
            with _spark_lock:
                if _spark.get("date") == today and c in _spark["data"]:
                    out[c] = _spark["data"][c]
                    continue
            try:
                h = get_history(c, start, today, "D", "0")
                fetched[c] = out[c] = [{"time": b["time"], "close": b["close"]}
                                       for b in h["bars"] if b["time"].replace("-", "") < today]
                with _spark_lock:
                    if _spark.get("date") == today:
                        _spark["data"][c] = fetched[c]
            except Exception as e:
                print(f"[KIS REST] 스파크라인 조회 실패 ({c}): {type(e).__name__}: {e}", flush=True)
                out[c] = None
    if fetched:
        with _spark_lock:
            if _spark.get("date") == today:
                _save_json(_SPARK_FILE, _spark)
    return out


# ---------- 휴장일 · 공매도 · 신용잔고 · 시간외 일별 · 순위 · 업종 (2026-12-09 추가) ----------
# 집 PC 실서버에서 응답 필드를 확인하기 전 구현이라, 모르는 필드는 .get()으로 비워 두고 실패하면 화면이 그 칸만 숨김.
# 원본 응답 확인: localhost /api/kis-raw-debug?tr=...&path=...&p=KEY=값,KEY=값
_HOLIDAY_FILE = app_path("holidays.json")


def get_holidays():
    """KRX 휴장일(주말 제외한 평일 휴장) 목록 {"days": ["20261225", ...]}. 하루 한 번만 조회해 파일에 저장 (조회 한도가 낮음)"""
    today = today_kst()
    cached = _load_json(_HOLIDAY_FILE, {})
    if cached.get("fetched") == today and isinstance(cached.get("days"), list):
        return cached
    try:
        status, body = _kis_get("CTCA0903R", "/uapi/domestic-stock/v1/quotations/chk-holiday",
                                {"BASS_DT": today, "CTX_AREA_NK": "", "CTX_AREA_FK": ""})
        if status != 200 or str(body.get("rt_cd")) != "0":
            raise RuntimeError(body.get("msg1") or f"HTTP {status}")
        days = set()
        for r in body.get("output") or []:
            d = r.get("bass_dt")
            if d and r.get("opnd_yn") == "N" and datetime.strptime(d, "%Y%m%d").weekday() < 5:
                days.add(d)
        old = (datetime.strptime(today, "%Y%m%d") - timedelta(days=30)).strftime("%Y%m%d")
        days |= {d for d in cached.get("days") or [] if old <= d < today}      # 응답은 오늘 이후만 줌 -> 지난 휴장일도 30일은 남겨야 '직전 거래일'을 맞게 구함
        out = {"fetched": today, "days": sorted(days)}
        _save_json(_HOLIDAY_FILE, out)
        return out
    except Exception as e:
        print(f"[KIS REST] 휴장일 조회 실패: {type(e).__name__}: {e}", flush=True)
        return {"fetched": cached.get("fetched"), "days": cached.get("days") or []}


_EXTRA_CACHE = {}


def _cached(key, ttl, fn):
    now = time.time()
    c = _EXTRA_CACHE.get(key)
    if c and now - c[0] < ttl:
        return c[1]
    v = fn()
    _EXTRA_CACHE[key] = (now, v)
    return v


def _rows_or_raise(status, body, key):
    if status != 200 or str(body.get("rt_cd")) != "0":
        raise RuntimeError(body.get("msg1") or f"HTTP {status}")
    r = body.get(key)
    return r if isinstance(r, list) else ([r] if r else [])


def get_short_sale(code):
    """공매도 일별추이(FHPST04830000): 최근 약 30일 [{date, close, qty, ratio(%), amount}] 최신순"""
    def go():
        end = today_kst()
        start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=45)).strftime("%Y%m%d")
        st, b = _kis_get("FHPST04830000", "/uapi/domestic-stock/v1/quotations/daily-short-sale",
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start, "FID_INPUT_DATE_2": end})
        rows = _rows_or_raise(st, b, "output2")
        return [{"date": r.get("stck_bsop_date"), "close": _num(r.get("stck_clpr")), "qty": _num(r.get("ssts_cntg_qty")),
                 "ratio": _num(r.get("ssts_vol_rlim")), "amount": _num(r.get("ssts_tr_pbmn"))}
                for r in rows if r.get("stck_bsop_date")][:30]
    return {"rows": _cached(("short", code), 600, go)}


def get_credit_balance(code):
    """신용잔고 일별추이(FHPST04760000): [{date, close, loan_qty(융자잔고 주수), loan_rate(융자잔고율 %), stln_qty(대주잔고 주수)}] 최신순"""
    def go():
        st, b = _kis_get("FHPST04760000", "/uapi/domestic-stock/v1/quotations/daily-credit-balance",
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20476", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": today_kst()})
        rows = _rows_or_raise(st, b, "output")
        return [{"date": r.get("deal_date"), "close": _num(r.get("stck_prpr")), "loan_qty": _num(r.get("whol_loan_rmnd_stcn")),
                 "loan_rate": _num(r.get("whol_loan_rmnd_rate")), "stln_qty": _num(r.get("whol_stln_rmnd_stcn"))}
                for r in rows if r.get("deal_date")][:30]
    return {"rows": _cached(("credit", code), 600, go)}


def get_overtime_daily(code):
    """시간외 일자별 주가(FHPST02320000): 시간외 단일가 [{date, price, change, rate, volume}] 최신순"""
    def go():
        st, b = _kis_get("FHPST02320000", "/uapi/domestic-stock/v1/quotations/inquire-daily-overtimeprice",
                         {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})
        rows = _rows_or_raise(st, b, "output2")
        out = []
        for r in rows:
            if not r.get("stck_bsop_date"):
                continue
            sign = r.get("ovtm_untp_prdy_vrss_sign")
            out.append({"date": r["stck_bsop_date"], "price": _num(r.get("ovtm_untp_prpr")),
                        "change": _signed(_num(r.get("ovtm_untp_prdy_vrss")), sign),
                        "rate": _signed(_num(r.get("ovtm_untp_prdy_ctrt")), sign),
                        "volume": _num(r.get("ovtm_untp_vol"))})
        return out[:30]
    return {"rows": _cached(("ovtm", code), 300, go)}


_RANK_MKT = {"all": "0000", "kospi": "0001", "kosdaq": "1001"}


def get_rank(kind, market="all"):
    """순위 [{code, name, price, change, rate, volume, amount, rank}] — kind: up(상승률) / down(하락률) / amount(거래대금)"""
    iscd = _RANK_MKT.get(market, "0000")

    def go():
        if kind in ("up", "down"):
            st, b = _kis_get("FHPST01700000", "/uapi/domestic-stock/v1/ranking/fluctuation", {
                "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20170", "fid_input_iscd": iscd,
                "fid_rank_sort_cls_code": "0" if kind == "up" else "1", "fid_input_cnt_1": "0", "fid_prc_cls_code": "1",   # 0=저가대비(상승률)·고가대비(하락률)라 전일 대비 등락률과 순서가 안 맞았음(2026-12-09 실측) → 1=종가(전일 종가)대비
                "fid_input_price_1": "", "fid_input_price_2": "", "fid_vol_cnt": "", "fid_trgt_cls_code": "0",
                "fid_trgt_exls_cls_code": "0", "fid_div_cls_code": "0", "fid_rsfl_rate1": "", "fid_rsfl_rate2": ""})
        else:
            st, b = _kis_get("FHPST01710000", "/uapi/domestic-stock/v1/quotations/volume-rank", {
                "FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20171", "FID_INPUT_ISCD": iscd, "FID_DIV_CLS_CODE": "0",
                "FID_BLNG_CLS_CODE": "3", "FID_TRGT_CLS_CODE": "111111111", "FID_TRGT_EXLS_CLS_CODE": "0000000000",
                "FID_INPUT_PRICE_1": "", "FID_INPUT_PRICE_2": "", "FID_VOL_CNT": "", "FID_INPUT_DATE_1": ""})
        rows = _rows_or_raise(st, b, "output")
        out = []
        for r in rows[:30]:
            code = r.get("stck_shrn_iscd") or r.get("mksc_shrn_iscd")
            if not code:
                continue
            sign = r.get("prdy_vrss_sign")
            out.append({"code": code, "name": r.get("hts_kor_isnm"), "price": _num(r.get("stck_prpr")),
                        "change": _signed(_num(r.get("prdy_vrss")), sign), "rate": _signed(_num(r.get("prdy_ctrt")), sign),
                        "volume": _num(r.get("acml_vol")), "amount": _num(r.get("acml_tr_pbmn")), "rank": r.get("data_rank")})
        if kind == "up":      # 혹시 순서가 어긋나도 화면에는 전일 대비 등락률 순으로 (상승률 높은 순 / 하락률 큰 순)
            out.sort(key=lambda x: -(x["rate"] if x["rate"] is not None else -999))
        elif kind == "down":
            out.sort(key=lambda x: (x["rate"] if x["rate"] is not None else 999))
        for i, x in enumerate(out, 1):
            x["rank"] = str(i)
        return out
    return {"rows": _cached(("rank", kind, iscd), 20, go)}


# ---------- 특징 순위 (2026-12-23): 신고가·신저가 근접, 외국인·기관 순매수 상위, 체결강도 상위, 예상체결 상승·하락 상위 ----------
# 필드명·파라미터는 KIS 공식 샘플(koreainvestment/open-trading-api) 기준, 집 PC 실서버 확인 전. m1·m2 는 종류별 보조 숫자(화면이 라벨을 붙임)
FEAT_KINDS = ("high", "low", "frgn", "orgn", "power", "expup", "expdown")
# 체결강도 순위는 ETN·채권형 ETF처럼 거래가 거의 없는 상품이 한두 번 매수 체결로 1000%(상한)를 차지해서(2026-12-23 폰 확인) 거래가 적은 것은 뺌:
# 서버 조회에 거래량 하한을 걸고(fid_vol_cnt), 받은 뒤에도 거래대금(현재가×누적거래량)이 모자라면 제외
FEAT_POWER_MIN_VOL = 10000
FEAT_POWER_MIN_AMT = 5e8
FEAT_POWER_EXCL = "0000001100"   # 대상 제외 구분(10자리): 투자위험·관리·정리매매·불성실·우선주·거래정지·ETF·ETN·신용불가·SPAC 중 ETF·ETN


# ETF·ETN은 유동성공급자 호가 때문에 체결강도가 1000%(상한)로 쏠려 순위가 의미 없음(2026-12-23 폰 확인) → 이름으로 판별해 제외
_ETF_RE = re.compile(r"^(KODEX|TIGER|KBSTAR|KIWOOM|HANARO|ARIRANG|KOSEF|TIMEFOLIO|TRUSTON|KOACT|"
                     r"(RISE|SOL|ACE|PLUS|WON|HK|BNK|IBK|ITF|VITA|UNICORN|1Q|마이티|마이다스|히어로즈|에셋플러스)\s)", re.I)   # 브랜드 뒤에 공백이 오는 것만(HK이노엔·대신증권 같은 일반 종목 보호)
_POWER_CAP = 1000.0


def _is_etp(x):
    name = (x.get("name") or "").strip()
    code = (x.get("code") or "").strip()
    if code[:1] in ("Q", "J") and len(code) == 7:   # ETN 코드는 Q·J로 시작
        return True
    return "ETN" in name.upper() or bool(_ETF_RE.match(name))


def _power_filter(rows):
    return [x for x in rows
            if (x.get("price") or 0) * (x.get("volume") or 0) >= FEAT_POWER_MIN_AMT
            and not _is_etp(x)
            and not ((x.get("m1") or 0) >= _POWER_CAP - 0.5)]


def get_feature_rank(kind, market="all"):
    """[{code,name,price,change,rate,volume,m1,m2}] — high/low: m1=신고(저)가 m2=근접비율 / frgn·orgn: m1=순매수수량 m2=순매수대금(백만원 추정)
    / power: m1=체결강도(%) / expup·expdown: m1=예상체결 거래량 m2=예상체결 대금"""
    iscd = _RANK_MKT.get(market, "0000")

    def go():
        if kind in ("high", "low"):
            st, b = _kis_get("FHPST01870000", "/uapi/domestic-stock/v1/ranking/near-new-highlow", {
                "fid_aply_rang_vol": "0", "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20187", "fid_div_cls_code": "0",
                "fid_input_cnt_1": "0", "fid_input_cnt_2": "100", "fid_prc_cls_code": "0" if kind == "high" else "1",
                "fid_input_iscd": iscd, "fid_trgt_cls_code": "0", "fid_trgt_exls_cls_code": "0", "fid_aply_rang_prc_1": "", "fid_aply_rang_prc_2": ""})
        elif kind in ("frgn", "orgn"):
            st, b = _kis_get("FHPTJ04400000", "/uapi/domestic-stock/v1/quotations/foreign-institution-total", {
                "FID_COND_MRKT_DIV_CODE": "V", "FID_COND_SCR_DIV_CODE": "16449", "FID_INPUT_ISCD": iscd, "FID_DIV_CLS_CODE": "1",
                "FID_RANK_SORT_CLS_CODE": "0", "FID_ETC_CLS_CODE": "1" if kind == "frgn" else "2"})
        elif kind == "power":
            def pw(excl):
                return _kis_get("FHPST01680000", "/uapi/domestic-stock/v1/ranking/volume-power", {
                    "fid_trgt_exls_cls_code": excl, "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20168", "fid_input_iscd": iscd,
                    "fid_div_cls_code": "0", "fid_input_price_1": "", "fid_input_price_2": "", "fid_vol_cnt": str(FEAT_POWER_MIN_VOL), "fid_trgt_cls_code": "0"})
            # KIS는 체결강도 상위 30개를 먼저 정해서 주므로, ETF·ETN이 상위를 채우면 걸러낸 뒤 거의 안 남음 → 서버에 ETF·ETN 제외를 먼저 요청(10자리: 7번째 ETF·8번째 ETN).
            # 이 코드 형식이 안 먹으면(오류·빈 결과) 예전 방식("0")으로 다시 요청하고 받은 뒤 이름으로 거름
            try:
                st, b = pw(FEAT_POWER_EXCL)
                if not (b.get("output") if isinstance(b, dict) else None):
                    raise ValueError("empty")
            except Exception:
                st, b = pw("0")
        else:
            st, b = _kis_get("FHPST01820000", "/uapi/domestic-stock/v1/ranking/exp-trans-updown", {
                "fid_rank_sort_cls_code": "0" if kind == "expup" else "3", "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20182",
                "fid_input_iscd": iscd, "fid_div_cls_code": "0", "fid_aply_rang_prc_1": "", "fid_vol_cnt": "", "fid_pbmn": "",
                "fid_blng_cls_code": "0", "fid_mkop_cls_code": "0"})
        rows = _rows_or_raise(st, b, "output")
        out = []
        for r in rows[:30]:
            code = r.get("stck_shrn_iscd") or r.get("mksc_shrn_iscd")
            if not code:
                continue
            sign = r.get("prdy_vrss_sign")
            if kind == "high":
                m1, m2 = _num(r.get("new_hgpr")), _num(r.get("hprc_near_rate"))
            elif kind == "low":
                m1, m2 = _num(r.get("new_lwpr")), _num(r.get("lwpr_near_rate"))
            elif kind in ("frgn", "orgn"):
                p = "frgn" if kind == "frgn" else "orgn"
                m1, m2 = _num(r.get(p + "_ntby_qty")), _num(r.get(p + "_ntby_tr_pbmn"))
            elif kind == "power":
                m1, m2 = _num(r.get("tday_rltv")), None
            else:
                m1, m2 = _num(r.get("cntg_vol")), _num(r.get("antc_tr_pbmn"))
            out.append({"code": code, "name": r.get("hts_kor_isnm"), "price": _num(r.get("stck_prpr")),
                        "change": _signed(_num(r.get("prdy_vrss")), sign), "rate": _signed(_num(r.get("prdy_ctrt")), sign),
                        "volume": _num(r.get("acml_vol")), "m1": m1, "m2": m2})
        if kind in ("frgn", "orgn"):
            out.sort(key=lambda x: -(x["m2"] if x["m2"] is not None else -1e18))   # 순매수 대금 큰 순
        elif kind == "power":
            out = _power_filter(out)
        for i, x in enumerate(out, 1):
            x["rank"] = str(i)
        return out
    return {"rows": _cached(("feat", kind, iscd), 20, go)}


def _sector_rows(iscd, mk, blng):
    st, b = _kis_get("FHPUP02140000", "/uapi/domestic-stock/v1/quotations/inquire-index-category-price", {
        "FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": iscd, "FID_COND_SCR_DIV_CODE": "20214",
        "FID_MRKT_CLS_CODE": mk, "FID_BLNG_CLS_CODE": blng})
    return _rows_or_raise(st, b, "output2")


def get_sectors(market="kospi"):
    """업종별 시세(FHPUP02140000) [{code, name, price, change, rate, volume, amount}] — 등락률 높은 순.
    2026-12-09 실측: 이 조회는 업종 말고 지수(KRX·K200·TR·ESG 등)도 섞어 주고, 시장구분(MRKT)·업종구분(BLNG)에 따라 내용이 다름.
    코스피 = MRKT K / BLNG 0 에서 코드 0005(음식료·담배)~0030(오락·문화)만.
    코스닥 = MRKT Q 에서 BLNG 3(일반서비스·유통·금융·음식료 등)과 BLNG 1(오락·문화 등)을 합쳐 코드 1006~1041만 (1003·1004 대/중/소형주, 1042~1045 우량·벤처 같은 그룹, 3003 KSQ150은 제외)"""
    kosdaq = market == "kosdaq"

    def go():
        if kosdaq:
            rows = _sector_rows("1001", "Q", "3")
            try:
                rows = rows + _sector_rows("1001", "Q", "1")
            except Exception as e:
                print(f"[KIS REST] 코스닥 업종(BLNG=1) 조회 실패: {type(e).__name__}: {e}", flush=True)
            lo, hi = 1006, 1041
        else:
            rows, lo, hi = _sector_rows("0001", "K", "0"), 5, 30
        out, seen = [], set()
        for r in rows:
            sign = r.get("prdy_vrss_sign")
            cd = str(r.get("bstp_cls_code") or "")
            if not r.get("hts_kor_isnm") or cd in seen or not (cd.isdigit() and lo <= int(cd) <= hi):
                continue
            seen.add(cd)
            out.append({"code": cd, "name": r.get("hts_kor_isnm"), "price": _num(r.get("bstp_nmix_prpr")),
                        "change": _signed(_num(r.get("bstp_nmix_prdy_vrss")), sign),
                        "rate": _signed(_num(r.get("bstp_nmix_prdy_ctrt")), sign),
                        "volume": _num(r.get("acml_vol")), "amount": _num(r.get("acml_tr_pbmn"))})
        out.sort(key=lambda x: -(x["rate"] if x["rate"] is not None else -999))
        return out
    return {"rows": _cached(("sector", "Q" if kosdaq else "K"), 30, go)}


# ---------- 미국 종목 시세정보 (52주·PER·시가총액 등, 2026-12-09 추가) ----------
# 현재가상세(HHDFS76200200)의 필드명은 KIS 문서 기억 기준(h52p/l52p 52주, perx/pbrx/epsx/bpsx, tomv 시가총액, shar 상장주식수, tamt 거래대금).
# 집 PC에서 /api/us-info-debug?code=US.NVDA 로 원본을 보고 안 맞으면 고칠 것. 못 구한 값은 None이라 화면이 그 칸만 '-'로 표시
US_INFO_TTL = 300
_us_info_cache = {}


def get_us_info(symb):
    now = time.time()
    c = _us_info_cache.get(symb)
    if c and now - c[0] < US_INFO_TTL:
        return c[1]
    base = US_EXCD_FOUND.get(symb)
    if not base:
        get_us_quote(symb)   # 거래소를 아직 모르면 시세를 한 번 받아 알아냄
        base = US_EXCD_FOUND.get(symb)
    if not base:
        return {}
    status, body = _fetch_overseas_detail_raw(base, symb)
    o = body.get("output") or {}
    if body.get("rt_cd") != "0":
        raise RuntimeError(body.get("msg1") or f"HTTP {status}")
    data = {"w52_high": _num(o.get("h52p")), "w52_low": _num(o.get("l52p")),
            "w52_high_date": o.get("h52d") or "", "w52_low_date": o.get("l52d") or "",
            "per": _num(o.get("perx")), "pbr": _num(o.get("pbrx")), "eps": _num(o.get("epsx")), "bps": _num(o.get("bpsx")),
            "cap": _num(o.get("tomv")), "shares": _num(o.get("shar")), "amount": _num(o.get("tamt")), "volume": _num(o.get("tvol")),   # 거래대금(tamt)과 같은 기준(2026-12-09 NVDA 실측: tvol×현재가≈tamt)
            
            "prev_volume": _num(o.get("pvol")), "prev_close": _num(o.get("base"))}
    _us_info_cache[symb] = (now, data)
    return data


# ---------- 종목 이벤트 알림용 조회 (뉴스·예탁원 일정, 2026-12-23) ----------
# KIS 공식 예제(koreainvestment/open-trading-api examples_llm/domestic_stock) 기준. 필드명·파라미터는 집 PC에서 kis-raw-debug 로 확인 전.
def _only_digits(v):
    return "".join(ch for ch in str(v or "") if ch.isdigit())


def get_news_titles(code, limit=20):
    """종목별 뉴스·공시 제목(FHKST01011800) -> [{key, time('MM/DD HH:MM'), title, source}] (최신순)"""
    status, body = _kis_get("FHKST01011800", "/uapi/domestic-stock/v1/quotations/news-title",
                            {"FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": code, "FID_TITL_CNTT": "",
                             "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "", "FID_RANK_SORT_CLS_CODE": "", "FID_INPUT_SRNO": ""})
    if status != 200 or str(body.get("rt_cd", "0")) != "0":
        raise RuntimeError(f"뉴스 조회 실패 ({status} {body.get('msg1')})")
    out = []
    for r in (body.get("output") or [])[:limit]:
        title = (r.get("hts_pbnt_titl_cntt") or "").strip()
        if not title:
            continue
        d, t = _only_digits(r.get("data_dt")), _only_digits(r.get("data_tm"))
        out.append({"key": f"{code}|{d}|{t}|{(r.get('cntt_usiq_srno') or '').strip()}|{title[:40]}",
                    "time": f"{d[4:6]}/{d[6:8]} {t[:2]}:{t[2:4]}" if len(d) >= 8 and len(t) >= 4 else "",
                    "title": title, "source": (r.get("dorg") or "").strip()})
    return out


# 종류 -> (경로 끝, TR ID, 이름, 추가 파라미터, [(라벨, 응답 필드)...])
KSD_KINDS = {
    "dividend": ("dividend", "HHKDB669102C0", "배당", {"GB1": "0", "HIGH_GB": ""},
                 [("종류", "divi_kind"), ("현금배당", "per_sto_divi_amt"), ("배당률(%)", "divi_rate"), ("지급일", "divi_pay_dt")]),
    "paidin": ("paidin-capin", "HHKDB669100C0", "유상증자", {"GB1": "2"},
               [("발행예정가", "fix_price"), ("할인율(%)", "disc_rate"), ("권리락", "right_dt"), ("청약", "sub_term"), ("상장", "list_date")]),
    "bonus": ("bonus-issue", "HHKDB669101C0", "무상증자", {},
              [("배정율", "fix_rate"), ("권리락", "right_dt"), ("상장", "list_date")]),
    "capdcrs": ("cap-dcrs", "HHKDB669106C0", "감자", {},
                [("구분", "reduce_cap_type"), ("배정율", "reduce_cap_rate"), ("거래정지", "td_stop_dt"), ("상장", "list_dt")]),
    "merger": ("merger-split", "HHKDB669104C0", "합병·분할", {},
               [("사유", "merge_type"), ("상대", "opp_cust_nm"), ("비율", "merge_rate"), ("거래정지", "td_stop_dt"), ("상장", "list_dt")]),
    "revsplit": ("rev-split", "HHKDB669105C0", "액면분할·병합", {"MARKET_GB": "0"},
                 [("변경전", "inter_bf_face_amt"), ("변경후", "inter_af_face_amt"), ("거래정지", "td_stop_dt"), ("상장", "list_dt")]),
    "meeting": ("sharehld-meet", "HHKDB669111C0", "주주총회", {},
                [("사유", "gen_meet_type"), ("의안", "agenda")]),
    "ipo": ("pub-offer", "HHKDB669108C0", "공모주 청약", {},
            [("공모가", "fix_subscr_pri"), ("청약", "subscr_dt"), ("납입", "pay_dt"), ("상장", "list_dt"), ("주간사", "lead_mgr")]),
}


def get_ksd_events(kind, code, start, end):
    """예탁원 일정 한 종류를 종목 하나·기간(YYYYMMDD)으로 조회 -> [{key, kind, label, code, date(YYYYMMDD), detail}]"""
    path, tr, label, extra, fields = KSD_KINDS[kind]
    params = {"CTS": "", "F_DT": start, "T_DT": end, "SHT_CD": code, **extra}
    status, body = _kis_get(tr, f"/uapi/domestic-stock/v1/ksdinfo/{path}", params)
    if status != 200 or str(body.get("rt_cd", "0")) != "0":
        raise RuntimeError(f"{label} 일정 조회 실패 ({status} {body.get('msg1')})")
    out = []
    for r in body.get("output1") or []:
        date = _only_digits(r.get("record_date") or r.get("gen_meet_dt"))[:8]
        parts = []
        for lb, f in fields:
            v = str(r.get(f) or "").strip()
            if v and v not in ("0", "0.0", "0.00"):
                parts.append(f"{lb} {v}")
        out.append({"key": f"{kind}|{code}|{date}|{'|'.join(parts)[:60]}", "kind": kind, "label": label, "code": code,
                    "date": date, "detail": " · ".join(parts)})
    return out


# ---------- 국내 종목 당일 분 차트('1일', 정규장 09:00~15:30만) ----------
# 주식당일분봉(FHKST03010200)은 한 번에 30개(1분 간격)라 하루치는 여러 쪽을 거슬러 받아야 함. 받은 분은 메모리에 두고
# 다음부터는 최신 쪽만 받아 이어 붙임. 화면에는 5분 봉으로 묶어 내려줌(지수 1일 차트와 같은 모양).
STOCK_MIN_CACHE = {}     # code -> {"rows": {(날짜, HHMMSS): 행}, "day", "full", "prev", "fetched_at", "data"}
STOCK_MIN_TTL = 20
STOCK_MIN_PAGES = 14     # 390분 / 30 = 13쪽 + 여유


def _fetch_stock_min_raw(code, hour):
    return _kis_get("FHKST03010200", "/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice",
                    {"FID_ETC_CLS_CODE": "", "FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code,
                     "FID_INPUT_HOUR_1": hour, "FID_PW_DATA_INCU_YN": "N"})


def _hour_minus_minute(h):
    m = int(h[:2]) * 60 + int(h[2:4]) - 1
    return f"{max(m, 0) // 60:02d}{max(m, 0) % 60:02d}00"


def _stock_min_bars(rows, day, step=5):
    """1분 행(해당 날짜) -> step분 봉 [{t,d,open,high,low,close,volume}] (오래된 순, 09:00~15:30)"""
    by = {}
    for (d, h), r in sorted(rows.items()):
        if d != day or not ("090000" <= h <= "153059"):
            continue
        px = _num(r.get("stck_prpr"))
        if not px:
            continue
        m = int(h[:2]) * 60 + int(h[2:4])
        k = m // step * step
        o = _num(r.get("stck_oprc")) or px
        hi = _num(r.get("stck_hgpr")) or px
        lo = _num(r.get("stck_lwpr")) or px
        v = _num(r.get("cntg_vol")) or 0
        b = by.get(k)
        if not b:
            by[k] = {"t": f"{k // 60:02d}:{k % 60:02d}", "d": f"{day[:4]}-{day[4:6]}-{day[6:]}", "open": o, "high": max(hi, px, o),
                     "low": min(lo, px, o), "close": px, "volume": v}
        else:
            b["high"] = max(b["high"], hi, px)
            b["low"] = min(b["low"], lo, px)
            b["close"] = px
            b["volume"] += v
    return [by[k] for k in sorted(by)]


def _stock_min_anchor(now=None):
    """분봉 조회 시작 시각: 장중이면 현재 시각(미래인 15:30을 주면 KIS가 전 거래일 데이터를 줄 수 있음), 마감 후·개장 전이면 15:30"""
    n = now or datetime.now(KST)
    hm = n.strftime("%H%M")
    if n.weekday() >= 5:                       # 주말·휴장일엔 마지막 거래일 데이터를 받아야 하니 15:30 기준(현재 시각으로 자르면 그날 차트가 중간에서 끊김)
        return "153000"
    try:
        if n.strftime("%Y%m%d") in set((_load_json(_HOLIDAY_FILE, {}) or {}).get("days") or []):   # 하루 한 번 받아 둔 휴장일 파일만 읽음(여기서 KIS를 부르지 않음)
            return "153000"
    except Exception:
        pass
    return (hm + "00") if "0900" <= hm < "1530" else "153000"


_STOCK_TAIL_FILE = app_path("stock_tail.json")
_STOCK_TAIL_KEEP_DAYS, _STOCK_TAIL_MAX_CODES = 3, 400


def _drop_future_rows(rows, now=None):
    """아직 오지 않은 시각의 '오늘' 분봉을 뺌. 개장 전에 조회하면 KIS가 오늘 날짜로 전일 종가·거래량 0인 봉을 15:30까지 채워 줌(2026-12-28 07:43 실측)"""
    n = now or datetime.now(KST)
    today, hm = n.strftime("%Y%m%d"), n.strftime("%H%M")
    return [r for r in rows if r["stck_bsop_date"] < today or (r["stck_bsop_date"] == today and hm >= "0900" and r["stck_cntg_hour"][:4] <= hm)]


def _is_preopen(now=None):
    """거래일 09:00 전인지"""
    n = now or datetime.now(KST)
    return n.weekday() < 5 and n.strftime("%H%M") < "0900" and n.strftime("%Y%m%d") not in set((_load_json(_HOLIDAY_FILE, {}) or {}).get("days") or [])


def _last_trade_day(now=None):
    """now(기본 오늘)보다 앞선 가장 최근 거래일 YYYYMMDD (주말과, 받아 둔 휴장일 파일 기준)"""
    off = set((_load_json(_HOLIDAY_FILE, {}) or {}).get("days") or [])
    d = (now or datetime.now(KST)) - timedelta(days=1)
    while d.weekday() >= 5 or d.strftime("%Y%m%d") in off:
        d -= timedelta(days=1)
    return d.strftime("%Y%m%d")


def _fetch_day_min_rows(code, day):
    """지난 거래일 하루치 1분 행 (주식일별분봉 FHKST03010230, 한 번에 120건 -> 4쪽)"""
    rows, hour = {}, "153000"
    for _ in range(5):
        _, body = _kis_get("FHKST03010230", "/uapi/domestic-stock/v1/quotations/inquire-time-dailychartprice",
                           {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_HOUR_1": hour, "FID_INPUT_DATE_1": day,
                            "FID_PW_DATA_INCU_YN": "N", "FID_FAKE_TICK_INCU_YN": ""})
        if body.get("rt_cd") != "0":
            if rows:
                break
            raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
        got = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") == day and r.get("stck_cntg_hour") and _num(r.get("stck_prpr"))]
        new = {(day, r["stck_cntg_hour"]): r for r in got if (day, r["stck_cntg_hour"]) not in rows}
        if not new:
            break
        rows.update(new)
        first = min(h for _, h in new)
        if first <= "090100":
            break
        hour = _hour_minus_minute(first)
        time.sleep(0.06)
    return rows


def _close_before(code, day):
    """day 직전 거래일의 종가 (개장 전에 지난 거래일 차트의 기준선으로 씀). 못 구하면 None"""
    try:
        start = (datetime.strptime(day, "%Y%m%d") - timedelta(days=20)).strftime("%Y%m%d")
        bs = [b for b in get_history(code, start, day, "D")["bars"] if str(b["time"]).replace("-", "")[:8] < day]
        return bs[-1]["close"] if bs else None
    except Exception as e:
        print(f"[KIS REST] 직전 종가 조회 실패 ({code}): {e}", flush=True)
        return None


def _preopen_minutes(code, c):
    """개장 전(오늘 분봉이 아직 없음): 지난 거래일 하루를 줌. 메모리에 있으면 그대로, 없으면 일별분봉으로 받고, 그것도 안 되면 저장해 둔 12:30~15:30"""
    if not c["day"] and time.time() - c.get("tried", 0) > 300:
        c["tried"] = time.time()
        day = _last_trade_day()
        try:
            for _ in range(5):                 # 휴장일 목록에 없는 휴장일이면 빈 응답이 오므로 하루씩 더 앞으로
                rows = _fetch_day_min_rows(code, day)
                if rows:
                    c["rows"], c["day"], c["full"] = rows, day, True
                    break
                print(f"[KIS REST] {day} 분봉이 없어 그 전 거래일을 봄 ({code})", flush=True)
                day = _last_trade_day(datetime.strptime(day, "%Y%m%d"))
        except Exception as e:
            print(f"[KIS REST] 지난 거래일 분봉 조회 실패 ({code}): {e}", flush=True)
    if c["day"]:
        day, bars = c["day"], _stock_min_bars(c["rows"], c["day"])
    else:
        store = {d: b for d, b in (_load_json(_STOCK_TAIL_FILE, {}).get(code) or {}).items() if any(x.get("volume") for x in b)}
        if not store:
            raise RuntimeError("개장 전이라 아직 분 데이터가 없어요.")
        iso = max(store)
        day, bars = iso.replace("-", ""), store[iso]
    if c.get("before", ("",))[0] != day:
        c["before"] = (day, _close_before(code, day))
    return {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "prev": c["before"][1], "step": 5, "bars": bars}


def _stock_prev_tail(code, data):
    """종목 차트 왼쪽에 어둡게 붙일 '전 거래일 12:30~15:30' 봉 {"date", "bars"} (지수의 _index_prev_tail과 같은 방식).
    마감된 날(15:30 봉이 있는 날)의 12:30 이후 봉을 파일에 저장해 두고 다음 거래일에 씀 -> 마감 후·휴장일에 한 번이라도 그 종목 1일 차트를 열어야 다음 거래일에 보임"""
    bars, day = data["bars"], data["date"]
    allv = _load_json(_STOCK_TAIL_FILE, {})
    store = {d: b for d, b in (allv.get(code) or {}).items() if any(x.get("volume") for x in b)}   # 거래량이 전부 0인 날(개장 전 가짜 봉이 저장된 것)은 버림
    if bars and bars[-1]["t"] == "15:30" and any(b.get("volume") for b in bars):
        tail = [b for b in bars if b["t"] >= "12:30"]
        if len(tail) >= 6 and store.get(day) != tail:
            store[day] = tail
            for d in sorted(store)[:-_STOCK_TAIL_KEEP_DAYS]:
                del store[d]
            allv[code] = store
            if len(allv) > _STOCK_TAIL_MAX_CODES:      # 오래 안 본 종목부터 정리 (가장 최근 저장일 기준)
                for k in sorted(allv, key=lambda k: max(allv[k]) if allv[k] else "")[:len(allv) - _STOCK_TAIL_MAX_CODES]:
                    del allv[k]
            _save_json(_STOCK_TAIL_FILE, allv)
    older = [d for d in sorted(store) if d < day]
    return {"date": older[-1], "bars": store[older[-1]]} if older else None


# ---------- 실적·의견 (추정실적 + 증권사 투자의견) ----------
# KIS가 2026-11-11부터 손익계산서·재무비율 API(/finance/*)를 막아서, 추정실적(HHKST668300C0)에 같이 오는 최근 3년 실적을 씀
FIN_CACHE = {}           # 종목코드 -> (KST 날짜, data)  하루 한 번만 조회
FIN_OPINION_DAYS = 180
# 응답에 항목 이름이 없어 줄 순서로 읽음 (삼성전자·삼성전기 값으로 확인): (이름, output, 값 줄, 증가율 줄, 나누는 수). 매출·이익은 억원, 증가율은 0.1% 단위
_FIN_ROWS = [("sales", "output2", 0, 1, 1), ("op", "output2", 2, 3, 1), ("net", "output2", 4, 5, 1), ("eps", "output3", 1, 2, 10),
             ("per", "output3", 3, None, 10), ("roe", "output3", 5, None, 10), ("debt", "output3", 6, None, 10)]


def _fin_growth_ok(vals, growth):
    """값 줄과 증가율 줄이 서로 맞는지. KIS가 줄 순서를 바꾸면 엉뚱한 숫자가 나오므로, 안 맞는 항목은 빼기 위한 확인"""
    for i in range(1, len(vals)):
        a, b, g = vals[i - 1], vals[i], growth[i]
        if not a or not b or a <= 0 or b <= 0 or not g:
            continue                    # 적자가 끼면 증가율 계산 방식이 달라 비교하지 않음
        real = (b / a - 1) * 100
        if abs(real - g / 10) > max(2.0, abs(real) * 0.03):
            return False
    return True


def parse_estimate(body):
    """추정실적 응답 -> {"years": [{"y": "2026", "est": True}], "rows": {이름: [값]}, "date": 추정일} / 자료가 없는 종목은 None"""
    years = []
    for r in body.get("output4") or []:
        m = re.match(r"(\d{4})\.(\d{2})(E?)", str(r.get("dt") or "").strip())
        if m:
            years.append({"y": m.group(1), "m": m.group(2), "est": bool(m.group(3))})
    n = len(years)
    if not n or n > 5:
        return None

    def line(out, i):
        src = body.get(out) or []
        return [_num(src[i].get(f"data{k + 1}")) for k in range(n)] if i < len(src) else None

    rows = {}
    for name, out, vi, gi, div in _FIN_ROWS:
        v = line(out, vi)
        if not v or not any(v):
            continue
        g = line(out, gi) if gi is not None else None
        if g and not _fin_growth_ok(v, g):
            continue
        # PER·ROE·부채비율이 0이면 '값 없음'
        rows[name] = [None if x is None or (x == 0 and name in ("per", "roe", "debt")) else x / div for x in v]
    if "sales" not in rows and "op" not in rows:
        return None
    info = body.get("output1") or {}
    info = (info[0] if info else {}) if isinstance(info, list) else info
    return {"years": years, "rows": rows, "date": (info.get("estdate") or "").strip() or None}


def _opinion_kind(text):
    """증권사마다 다른 투자의견 표기를 buy/hold/sell/none 으로"""
    t = re.sub(r"[\s_\-]", "", str(text or "")).lower()
    if not t or t in ("notrated", "nr", "n/r", "없음", "투자의견없음", "의견없음"):
        return "none"
    if any(w in t for w in ("sell", "reduce", "underperform", "underweight", "매도", "비중축소")):
        return "sell"
    if any(w in t for w in ("hold", "neutral", "marketperform", "중립", "보유", "시장수익률")) and "상회" not in t:
        return "hold"
    if any(w in t for w in ("buy", "매수", "outperform", "overweight", "비중확대", "시장수익률상회")):
        return "buy"
    return "none"


def parse_opinions(rows):
    """투자의견 행 -> 증권사마다 최신 1건 [{"firm","date","kind","text","goal","prev"}] (최신순). prev는 같은 증권사의 직전 목표주가"""
    by = {}
    for r in sorted(rows or [], key=lambda r: str(r.get("stck_bsop_date") or ""), reverse=True):
        firm, day = str(r.get("mbcr_name") or "").strip(), str(r.get("stck_bsop_date") or "")
        if not firm or len(day) != 8:
            continue
        firm = firm if firm.endswith("증권") else firm + "증권"      # '현대차'·'SK'처럼 줄여 와서 종목 이름과 헷갈림
        by.setdefault(firm, []).append((day, str(r.get("invt_opnn") or "").strip(), _num(r.get("hts_goal_prc")) or None))
    out = []
    for firm, xs in by.items():
        day, text, goal = xs[0]
        prev = next((g for d, _, g in xs[1:] if g and d < day), None)
        out.append({"firm": firm, "date": day, "kind": _opinion_kind(text), "text": text, "goal": goal, "prev": prev})
    out.sort(key=lambda x: x["date"], reverse=True)
    return out


def get_fin_opinion(code):
    """실적·의견 {"est": 추정실적 또는 None, "opinions": [...], "days": 180}. 둘 다 정상으로 받은 날만 저장"""
    today = today_kst()
    hit = FIN_CACHE.get(code)
    if hit and hit[0] == today:
        return hit[1]
    since = (datetime.strptime(today, "%Y%m%d") - timedelta(days=FIN_OPINION_DAYS)).strftime("%Y%m%d")
    jobs = (("HHKST668300C0", "estimate-perform", {"SHT_CD": code}),
            ("FHKST663300C0", "invest-opinion", {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "16633", "FID_INPUT_ISCD": code,
                                                "FID_INPUT_DATE_1": since, "FID_INPUT_DATE_2": today}))
    got, errs = [], []
    for tr, path, params in jobs:
        try:
            _, body = _kis_get(tr, f"/uapi/domestic-stock/v1/quotations/{path}", params)
            if body.get("rt_cd") != "0":
                raise RuntimeError(f"[{body.get('msg_cd')}] {(body.get('msg1') or '').strip()}")
            got.append(body)
        except Exception as e:
            print(f"[KIS REST] {path} 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            got.append(None)
            errs.append(path)
    if len(errs) == 2:
        raise RuntimeError("한국투자증권 응답이 없어요")
    data = {"est": parse_estimate(got[0]) if got[0] else None, "opinions": parse_opinions(got[1].get("output")) if got[1] else [],
            "days": FIN_OPINION_DAYS, "partial": errs}
    if not errs:
        FIN_CACHE[code] = (today, data)
    return data


US_MIN_CACHE = {}        # 티커 -> {"at", "data"}
US_MIN_TTL = 20
US_MIN_PAGES = 6         # 5분봉 120건 x 6쪽 = 약 60시간(프리·애프터·주간거래 포함이라 하루 약 288건)


def _us_early_close(ymd):
    """미국장 조기 폐장(현지 13:00) 날: 추수감사절 다음 날, 12/24(월~목), 7/3(월~목)"""
    d = datetime.strptime(ymd, "%Y%m%d")
    if d.month == 11 and d.weekday() == 4 and 23 <= d.day <= 29:
        return True
    return d.weekday() <= 3 and ((d.month == 12 and d.day == 24) or (d.month == 7 and d.day == 3))


def _us_min_page(excd, symb, key):
    params = {"AUTH": "", "EXCD": excd, "SYMB": symb, "NMIN": "5", "PINC": "1", "NEXT": "1" if key else "", "NREC": "120", "FILL": "", "KEYB": key or ""}
    return _kis_get("HHDFS76950200", "/uapi/overseas-price/v1/quotations/inquire-time-itemchartprice", params)


def _us_regular(rows):
    """5분봉 행 {(현지일, 현지시각): 행} -> {현지일: [정규장 행(시각순)]} (현지 09:30~15:55 봉, 조기 폐장일은 12:55까지)"""
    reg = {}
    for (xd, xh), r in sorted(rows.items()):
        if "093000" <= xh <= ("125500" if _us_early_close(xd) else "155500"):
            reg.setdefault(xd, []).append(r)
    return reg


def _us_bars(rs):
    out = []
    for r in rs:
        px = _num(r.get("last"))
        if not px or not r.get("kymd") or not r.get("khms"):
            continue
        k, h = r["kymd"], r["khms"]
        out.append({"t": f"{h[:2]}:{h[2:4]}", "d": f"{k[:4]}-{k[4:6]}-{k[6:]}", "open": _num(r.get("open")) or px, "high": _num(r.get("high")) or px,
                    "low": _num(r.get("low")) or px, "close": px, "volume": _num(r.get("evol")) or 0})
    return out


def get_us_minutes(symb):
    """미국 종목 당일 분 데이터(정규장만) -> {"date": 현지 거래일, "prev", "step": 5, "sess": {"d","t","len"}, "live", "bars", "prev_tail"}
    해외주식 분봉(HHDFS76950200)은 프리·애프터·주간거래까지 24시간치를 120건씩 주므로 쪽을 넘겨 가며 받고, 정규장(현지 09:30~16:00)만 남김.
    시각은 한국시간(KIS가 kymd·khms로 줌)이라 서머타임이 자동 반영됨. 전 거래일 정규장 마지막 3시간(꼬리)과 전일 종가도 같은 응답에서 나옴"""
    if not re.fullmatch(r"[A-Z]{1,5}", symb or ""):
        raise ValueError("미국 종목 코드가 아니에요.")
    now = time.time()
    c = US_MIN_CACHE.get(symb)
    if c and now - c["at"] < US_MIN_TTL:
        return c["data"]
    if symb not in US_EXCD_FOUND:
        get_us_quote(symb, None)   # 거래소를 찾아 둠
    order = [US_EXCD_FOUND[symb]] if symb in US_EXCD_FOUND else ["NAS", "NYS", "AMS"]
    rows, reg = {}, {}
    for excd in order:
        key = ""
        for page in range(US_MIN_PAGES):
            status, body = _us_min_page(excd, symb, key)
            if body.get("rt_cd") != "0":
                if rows:
                    break
                raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
            got = [r for r in (body.get("output2") or []) if r.get("xymd") and r.get("xhms")]
            if not got:
                break
            for r in got:
                rows[(r["xymd"], r["xhms"])] = r
            oldest = min(rows)
            reg = _us_regular(rows)
            days = sorted(reg)
            if len(days) >= 2 and oldest <= (days[-2], "130000"):   # 전 거래일 오후(꼬리)까지 받음
                break
            key = oldest[0] + oldest[1]
            time.sleep(0.06)
        if rows:
            break
    reg = _us_regular(rows)
    days = sorted(reg)
    if not days:
        raise RuntimeError("미국 종목 분 데이터가 없어요.")
    day = days[-1]
    bars = _us_bars(reg[day])
    if not bars:
        raise RuntimeError("미국 종목 분 데이터가 없어요.")
    early = _us_early_close(day)
    first = reg[day][0]    # 한국시간 - 현지시간 차이(서머타임이면 13시간, 아니면 14시간)로 정규장 시작(현지 09:30)을 한국시간으로
    off = datetime.strptime(first["kymd"] + first["khms"], "%Y%m%d%H%M%S") - datetime.strptime(first["xymd"] + first["xhms"], "%Y%m%d%H%M%S")
    open_k = datetime.strptime(day + "093000", "%Y%m%d%H%M%S") + off
    length = 205 if early else 385
    now_k = datetime.now(KST).replace(tzinfo=None)
    live = open_k <= now_k <= open_k + timedelta(minutes=length + 5)
    data = {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "prev": None, "step": 5, "bars": bars, "live": live,
            "sess": {"d": open_k.strftime("%Y-%m-%d"), "t": open_k.strftime("%H:%M"), "len": length}}
    if len(days) >= 2:
        p = days[-2]
        pb = _us_bars(reg[p])
        if pb:
            data["prev"] = pb[-1]["close"]
            if len(pb) >= 6:
                data["prev_tail"] = {"date": f"{p[:4]}-{p[4:6]}-{p[6:]}", "bars": pb[-36:]}
    US_MIN_CACHE[symb] = {"at": now, "data": data}
    return data


def _us_dst(d):
    """미국 서머타임 여부(날짜 기준): 3월 둘째 일요일 ~ 11월 첫째 일요일"""
    def nth_sun(y, mo, n):
        first = datetime(y, mo, 1)
        return first + timedelta(days=(6 - first.weekday()) % 7 + 7 * (n - 1))
    return nth_sun(d.year, 3, 2) <= d < nth_sun(d.year, 11, 1)


def _us_index_min_kis(key):
    """야후가 안 될 때의 대체: KIS 해외지수 분봉(최근 약 100분의 1분봉)을 5분봉으로 묶음 -> 하루 전체가 아니라 끝부분만 나옴"""
    us = {k: c for k, n, c in US_INDICES}
    if key not in us:
        raise ValueError("지원하지 않는 미국 지수예요.")
    status, body = _fetch_us_index_min_raw(us[key])
    if body.get("rt_cd") != "0":
        raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
    rows = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") and r.get("stck_cntg_hour") and _num(r.get("optn_prpr"))]
    if not rows:
        raise RuntimeError("미국 지수 분 데이터가 없어요.")
    day = max(r["stck_bsop_date"] for r in rows)
    last_ok = 12 * 60 + 55 if _us_early_close(day) else 15 * 60 + 55
    d0 = datetime.strptime(day, "%Y%m%d")
    off = timedelta(hours=13 if _us_dst(d0) else 14)
    by = {}
    for r in sorted((r for r in rows if r["stck_bsop_date"] == day), key=lambda r: r["stck_cntg_hour"]):
        m = int(r["stck_cntg_hour"][:2]) * 60 + int(r["stck_cntg_hour"][2:4])
        k = m // 5 * 5
        if not (9 * 60 + 30 <= k <= last_ok):
            continue
        px = _num(r["optn_prpr"])
        b = by.get(k)
        hi, lo = _num(r.get("optn_hgpr")) or px, _num(r.get("optn_lwpr")) or px
        if not b:
            by[k] = {"open": _num(r.get("optn_oprc")) or px, "high": max(hi, px), "low": min(lo, px), "close": px, "volume": _num(r.get("cntg_vol")) or 0}
        else:
            b["high"], b["low"], b["close"] = max(b["high"], hi, px), min(b["low"], lo), px
            b["volume"] += _num(r.get("cntg_vol")) or 0
    if not by:
        raise RuntimeError("미국 지수 분 데이터가 없어요.")
    bars = []
    for k in sorted(by):
        kst = d0 + timedelta(minutes=k) + off
        bars.append({"t": kst.strftime("%H:%M"), "d": kst.strftime("%Y-%m-%d"), **by[k]})
    open_k = d0 + timedelta(hours=9, minutes=30) + off
    length = 205 if _us_early_close(day) else 385
    now_k = datetime.now(KST).replace(tzinfo=None)
    o1 = body.get("output1") or {}
    return {"date": d0.strftime("%Y-%m-%d"), "prev": _num(o1.get("ovrs_nmix_prdy_clpr")), "step": 5, "bars": bars, "source": "kis",
            "live": open_k <= now_k <= open_k + timedelta(minutes=length + 5),
            "sess": {"d": open_k.strftime("%Y-%m-%d"), "t": open_k.strftime("%H:%M"), "len": length}}


def get_us_index_minutes(key):
    """미국 지수 당일 분 데이터(정규장, 한국시간 축) -> get_us_minutes와 같은 모양. 야후 5분봉(하루 전체+전 거래일 꼬리), 안 되면 KIS 최근 100분"""
    import us_index_client
    try:
        return us_index_client.get_minutes(key)
    except ValueError:
        raise
    except Exception as e:
        print(f"[미국 지수 1일] 야후 실패, KIS 최근 100분으로 대체: {e}", flush=True)
        return _us_index_min_kis(key)


def get_stock_minutes(code):
    """국내 종목 당일 분 데이터 -> {"date", "prev", "step", "bars"} (지수 get_index_minutes와 같은 모양)"""
    import re
    if not re.fullmatch(r"[0-9A-Z]{6}", code or ""):
        raise ValueError("국내 종목 코드가 아니에요.")
    now = time.time()
    c = STOCK_MIN_CACHE.get(code)
    if c and c.get("data") and now - c["fetched_at"] < STOCK_MIN_TTL:
        return c["data"]
    if not c:
        c = STOCK_MIN_CACHE[code] = {"rows": {}, "day": None, "full": False, "prev": None, "fetched_at": 0, "data": None}
    have_max = max((h for (d, h) in c["rows"] if d == c["day"]), default="") if c["full"] else ""
    anchor, pages, got_any = _stock_min_anchor(), 0, False
    while pages < STOCK_MIN_PAGES:
        status, body = _fetch_stock_min_raw(code, anchor)
        pages += 1
        if body.get("rt_cd") != "0":
            if got_any:
                break
            raise RuntimeError(f"KIS 응답 오류 [{body.get('msg_cd')}] {body.get('msg1')}")
        o1 = body.get("output1") if isinstance(body.get("output1"), dict) else {}
        if _num(o1.get("stck_prdy_clpr")):
            c["prev"] = _num(o1.get("stck_prdy_clpr"))
        rows = [r for r in (body.get("output2") or []) if r.get("stck_bsop_date") and r.get("stck_cntg_hour") and _num(r.get("stck_prpr"))]
        if not rows:
            c["full"] = True
            break
        rows = _drop_future_rows(rows)
        if not rows:                           # 개장 전: 오늘 것이 아직 없음
            break
        got_any = True
        newest = max(r["stck_bsop_date"] for r in rows)
        if c["day"] and newest > c["day"]:       # 날짜가 바뀜: 어제 것은 버림
            c["rows"], c["full"], have_max = {}, False, ""
        for r in rows:
            c["rows"][(r["stck_bsop_date"], r["stck_cntg_hour"])] = r
        c["day"] = max(newest, c["day"] or "")
        first = min(r["stck_cntg_hour"] for r in rows if r["stck_bsop_date"] == newest)
        if first <= "090100":                  # 09:00까지 다 받음
            c["full"] = True
            break
        if have_max and first <= have_max:     # 이미 받아 둔 분과 이어짐
            break
        anchor = _hour_minus_minute(first)
        time.sleep(0.06)
    else:
        c["full"] = False
    if _is_preopen():
        data = _preopen_minutes(code, c)
        tail = _stock_prev_tail(code, data)    # 오늘 장중에 왼쪽에 붙일 꼬리도 이때 저장됨
        if tail:
            data["prev_tail"] = tail
        c["data"], c["fetched_at"] = data, now
        return data
    if not c["day"]:
        raise RuntimeError("종목 분 데이터가 없어요.")
    bars = _stock_min_bars(c["rows"], c["day"])
    if not bars:
        raise RuntimeError("종목 분 데이터가 없어요.")
    day = c["day"]
    data = {"date": f"{day[:4]}-{day[4:6]}-{day[6:]}", "prev": c["prev"], "step": 5, "bars": bars}
    tail = _stock_prev_tail(code, data)
    if tail:
        data["prev_tail"] = tail
    c["data"], c["fetched_at"] = data, now
    return data
