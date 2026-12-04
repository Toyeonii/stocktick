"""KB증권 Open API 클라이언트 (읽기 전용: 잔고·총자산 조회).

- 시세는 계속 kis_client(한국투자증권)가 맡고, 이 파일은 내 KB 계좌의 보유종목·평단·총자산만 가져옴
- 주문 기능은 일부러 넣지 않음 (KB는 모의투자 환경이 없어서 실계좌로만 확인 가능)
- 인증: POST /oauth2/token (client_credentials, 유효 24시간) -> Authorization: Bearer
- 잔고: POST /api/v1/ssqm2952 (잔고현황 조회, 체결기준) — 주식·금융상품·예수금 합산 총자산
- 문서: https://openapi.kbsec.com (개발가이드 /guide_b2c, API문서 /doc-intro)
"""
import json
import os
import socket
import threading
import time
import uuid

import requests

from paths import app_path

BASE = "https://developer.kbsec.com:32484"
APP_KEY = os.environ.get("KB_APP_KEY", "")
APP_SECRET = os.environ.get("KB_APP_SECRET", "")
TOKEN_FILE = app_path(".kb_token.json")
BALANCE_TTL = 10          # 초: 버튼을 연타해도 KB로는 10초에 한 번만 조회
_TIMEOUT = 10

_lock = threading.Lock()
_token = {"token": None, "expires_at": 0}
_token_fail = {"at": 0.0, "msg": None}
_file_checked = False
_cache = {"data": None, "at": 0.0}


def configured():
    return bool(APP_KEY and APP_SECRET)


def _load_token_file():
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
        if d.get("key") == APP_KEY[:6]:           # 다른 키로 받은 토큰이면 버림
            _token["token"], _token["expires_at"] = d["token"], d["expires_at"]
    except Exception:
        pass


def _save_token_file():
    try:
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump({"token": _token["token"], "expires_at": _token["expires_at"], "key": APP_KEY[:6]}, f)
    except Exception as e:
        print(f"[KB] 토큰 파일 저장 실패: {e}", flush=True)


def _get_token():
    global _file_checked
    with _lock:
        now = time.time()
        if _token["token"] and now < _token["expires_at"] - 60:
            return _token["token"]
        if not _file_checked:
            _file_checked = True
            _load_token_file()
            if _token["token"] and now < _token["expires_at"] - 60:
                return _token["token"]
        wait = 30 - (now - _token_fail["at"])     # 실패 직후 연속 재시도로 발급 제한에 걸리지 않게
        if wait > 0 and _token_fail["msg"]:
            raise RuntimeError(f"KB 토큰 발급이 실패했어요. {int(wait)}초 후 다시 시도해요 ({_token_fail['msg']})")
        ip, mac = _client_ids()   # 포털 샘플(token.json)처럼 dataHeader/dataBody로 감싸서 보냄
        resp = requests.post(f"{BASE}/oauth2/token",
                             json={"dataHeader": {"ipAddr": ip, "macAddr": mac},
                                   "dataBody": {"appKey": APP_KEY, "appSecret": APP_SECRET, "grantType": "client_credentials"}},
                             timeout=_TIMEOUT)
        try:
            data = resp.json()
        except Exception:
            data = {}
        data = data.get("dataBody") or data     # 응답도 dataBody 안에 들어 있음 (감싸지 않은 응답이면 그대로)
        if resp.status_code != 200 or not data.get("access_token"):
            _token_fail["at"] = now
            _token_fail["msg"] = f"HTTP {resp.status_code} {resp.text[:200]}"
            print(f"[KB] 토큰 발급 실패: {_token_fail['msg']}", flush=True)
            raise RuntimeError(f"KB 토큰 발급 실패 ({_token_fail['msg']})")
        _token["token"] = data["access_token"]
        _token["expires_at"] = now + int(data.get("expires_in", 86400))
        _token_fail["msg"] = None
        _save_token_file()
        print("[KB] access token 발급/갱신 완료", flush=True)
        return _token["token"]


def _client_ids():
    """요청 헤더에 넣는 이 PC의 IP·MAC (문서 예시 형식: 1A-2B-3C-4D-5E-67)"""
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))          # 실제로 패킷을 보내지 않고 나갈 인터페이스 주소만 알아냄
        ip = s.getsockname()[0]
        s.close()
    except Exception:
        ip = "127.0.0.1"
    mac = "-".join(f"{(uuid.getnode() >> k) & 0xff:02X}" for k in range(40, -1, -8))
    return ip, mac


def _call(api, body):
    """KB API 1회 호출 -> dataBody. 실패하면 RuntimeError"""
    ip, mac = _client_ids()
    payload = {"dataHeader": {"ipAddr": ip, "macAddr": mac}, "dataBody": body}
    resp = requests.post(f"{BASE}/api/v1/{api}", json=payload,
                         headers={"Authorization": f"Bearer {_get_token()}", "Content-Type": "application/json"},
                         timeout=_TIMEOUT)
    try:
        data = resp.json()
    except Exception:
        raise RuntimeError(f"KB 응답을 읽지 못했어요 (HTTP {resp.status_code} {resp.text[:200]})")
    head = data.get("dataHeader") or {}
    if resp.status_code != 200 or str(head.get("resultCode", "200")) != "200":
        msg = head.get("resultMessage") or head.get("processMessage") or resp.text[:200]
        raise RuntimeError(f"KB 조회 실패 ({head.get('resultCode', resp.status_code)} {msg})")
    return data.get("dataBody") or {}


def _n(v):
    """'000000000001066450' / '000000000018.45' / '   ' -> float (비면 0)"""
    try:
        return float(str(v).strip() or 0)
    except ValueError:
        return 0.0


def _code(c):
    """KB 종목코드 'A005930' -> '005930' (국내 6자리). 그 밖의 형식은 None"""
    c = (c or "").strip()
    if len(c) == 7 and c[0] == "A":
        c = c[1:]
    return c if len(c) == 6 and c.isalnum() else None


def parse_balance(body):
    """잔고현황 응답(dataBody) -> 화면용 값. 국내 종목만 holdings에 담고, 그 밖의 행은 others로 센다"""
    holdings, others = [], 0
    for r in body.get("Record1") or []:
        code = _code(r.get("is_cd"))
        qty = _n(r.get("hld_q")) + _n(r.get("nstmt_b_q")) - _n(r.get("nstmt_s_q"))   # 체결기준: 미결제 매수·매도 반영
        price = _n(r.get("now_prc"))
        if qty <= 0 and price > 0:
            qty = round(_n(r.get("val_amt")) / price)
        if not code or r.get("crncy_cd", "").strip() or qty <= 0:
            others += 1
            continue
        holdings.append({"code": code, "name": (r.get("is_nm") or "").strip(), "kind": (r.get("clsf") or "").strip(),
                         "qty": int(qty), "avg": _n(r.get("byng_avr_prc")), "price": price,
                         "val": _n(r.get("val_amt")), "pnl": _n(r.get("val_pl")), "rate": _n(r.get("val_yld"))})
    return {
        "total": _n(body.get("nt_asts_val_amt")),        # 순자산평가금액 (주식+예수금 등)
        "stock_val": _n(body.get("val_amt_sum")),         # 평가금액 합계
        "cost": _n(body.get("byng_amt_sum")),             # 매입금액 합계
        "pnl": _n(body.get("val_pl_sum")),                # 평가손익 합계
        "rate": _n(body.get("val_yld_sum")),              # 평가수익률 합계
        "cash": _n(body.get("dy_tfnd")),                  # 당일 예수금
        "cash_d2": _n(body.get("nxt2_dy_tfnd")),          # 익익일(D+2) 예수금
        "withdrawable": _n(body.get("ndy_o_amt_psbl_amt")),
        "holdings": holdings,
        "others": others,
    }


def get_balance(force=False):
    """내 KB 계좌 잔고 -> parse_balance 결과 + fetched_at. 10초 캐시"""
    now = time.time()
    if not force and _cache["data"] and now - _cache["at"] < BALANCE_TTL:
        return _cache["data"]
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    data = parse_balance(_call("ssqm2952", {"excg_mktpr_ccd": "A"}))   # A: 통합시세 (K: KRX, N: NXT)
    data["fetched_at"] = int(now)
    _cache["data"], _cache["at"] = data, now
    return data


def get_balance_raw():
    """진단용: KB가 준 응답 그대로 (펀드 등 금융상품이 포함되는지 확인할 때)"""
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    return _call("ssqm2952", {"excg_mktpr_ccd": "A"})
