"""KB증권 Open API 클라이언트 (읽기 전용: 잔고·총자산 조회, 여러 계좌 합산).

- 시세는 계속 kis_client(한국투자증권)가 맡고, 이 파일은 내 KB 계좌의 보유종목·평단·총자산만 가져옴
- 주문 기능은 일부러 넣지 않음 (KB는 모의투자 환경이 없어서 실계좌로만 확인 가능)
- KB는 계좌마다 App Key를 따로 발급함 (요청에 계좌번호 칸이 없고 키가 계좌를 정함)
  -> .env 에 KB_APP_KEY/KB_APP_SECRET (+ 선택 KB_NAME), 계좌가 더 있으면 _2, _3 ... 로 이어서 넣음
- 인증: POST /oauth2/token (client_credentials, 유효 24시간) -> Authorization: Bearer (계좌마다 토큰 따로)
- 잔고: POST /api/v1/ssqm2952 (잔고현황 조회, 체결기준) — 주식·금융상품·예수금 합산 총자산
- 문서: https://openapi.kbsec.com (개발가이드 /guide_b2c, API문서 /doc-intro)
"""
import json
import os
import re
import socket
import threading
import time
import uuid

import requests

from paths import app_path

BASE = "https://developer.kbsec.com:32484"
TOKEN_FILE = app_path(".kb_token.json")
BALANCE_TTL = 10          # 초: 버튼을 연타해도 KB로는 10초에 한 번만 조회
MAX_ACCOUNTS = 5
_TIMEOUT = 10


def _load_accounts():
    """.env 의 KB_APP_KEY[_N] / KB_APP_SECRET[_N] / KB_NAME[_N] -> [{id, name, key, secret}]"""
    accs = []
    for i in range(1, MAX_ACCOUNTS + 1):
        suf = "" if i == 1 else f"_{i}"
        key, sec = os.environ.get(f"KB_APP_KEY{suf}", "").strip(), os.environ.get(f"KB_APP_SECRET{suf}", "").strip()
        if key and sec:
            accs.append({"id": str(i), "name": os.environ.get(f"KB_NAME{suf}", "").strip() or f"계좌{i}", "key": key, "secret": sec})
    return accs


ACCOUNTS = _load_accounts()

_lock = threading.Lock()
_tokens = {}              # 계좌 id -> {"token", "expires_at"}
_token_fail = {}          # 계좌 id -> {"at", "msg"}
_file_loaded = False
_cache = {"data": None, "at": 0.0}


def configured():
    return bool(ACCOUNTS)


def _load_token_file():
    """저장된 토큰 불러오기. 키가 바뀐 계좌의 토큰은 버림. 예전 형식(계좌 1개)도 읽음"""
    try:
        with open(TOKEN_FILE, "r", encoding="utf-8") as f:
            d = json.load(f)
    except Exception:
        return
    if "token" in d:                                   # 예전 형식: 계좌 1개짜리
        d = {"1": d}
    for acc in ACCOUNTS:
        t = d.get(acc["id"]) or {}
        if t.get("token") and t.get("key") == acc["key"][:6]:
            _tokens[acc["id"]] = {"token": t["token"], "expires_at": t["expires_at"]}


def _save_token_file():
    try:
        data = {a["id"]: {"token": _tokens[a["id"]]["token"], "expires_at": _tokens[a["id"]]["expires_at"], "key": a["key"][:6]}
                for a in ACCOUNTS if a["id"] in _tokens}
        with open(TOKEN_FILE, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception as e:
        print(f"[KB] 토큰 파일 저장 실패: {e}", flush=True)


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


def _get_token(acc):
    global _file_loaded
    with _lock:
        now = time.time()
        t = _tokens.get(acc["id"])
        if t and now < t["expires_at"] - 60:
            return t["token"]
        if not _file_loaded:
            _file_loaded = True
            _load_token_file()
            t = _tokens.get(acc["id"])
            if t and now < t["expires_at"] - 60:
                return t["token"]
        fail = _token_fail.get(acc["id"]) or {}
        wait = 30 - (now - fail.get("at", 0))      # 실패 직후 연속 재시도로 발급 제한에 걸리지 않게
        if wait > 0 and fail.get("msg"):
            raise RuntimeError(f"KB 토큰 발급이 실패했어요. {int(wait)}초 후 다시 시도해요 ({fail['msg']})")
        ip, mac = _client_ids()   # 포털 샘플(token.json)처럼 dataHeader/dataBody로 감싸서 보냄
        resp = requests.post(f"{BASE}/oauth2/token",
                             json={"dataHeader": {"ipAddr": ip, "macAddr": mac},
                                   "dataBody": {"appKey": acc["key"], "appSecret": acc["secret"], "grantType": "client_credentials"}},
                             timeout=_TIMEOUT)
        try:
            data = resp.json()
        except Exception:
            data = {}
        data = data.get("dataBody") or data     # 응답도 dataBody 안에 들어 있음 (감싸지 않은 응답이면 그대로)
        if resp.status_code != 200 or not data.get("access_token"):
            msg = f"HTTP {resp.status_code} {resp.text[:200]}"
            _token_fail[acc["id"]] = {"at": now, "msg": msg}
            print(f"[KB] 토큰 발급 실패 ({acc['name']}): {msg}", flush=True)
            raise RuntimeError(f"KB 토큰 발급 실패 ({msg})")
        _tokens[acc["id"]] = {"token": data["access_token"], "expires_at": now + int(data.get("expires_in", 86400))}
        _token_fail.pop(acc["id"], None)
        _save_token_file()
        print(f"[KB] access token 발급/갱신 완료 ({acc['name']})", flush=True)
        return _tokens[acc["id"]]["token"]


def _call(acc, api, body):
    """KB API 1회 호출 -> dataBody. 실패하면 RuntimeError"""
    ip, mac = _client_ids()
    payload = {"dataHeader": {"ipAddr": ip, "macAddr": mac}, "dataBody": body}
    resp = requests.post(f"{BASE}/api/v1/{api}", json=payload,
                         headers={"Authorization": f"Bearer {_get_token(acc)}", "Content-Type": "application/json"},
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
    """계좌 1개의 잔고현황 응답(dataBody) -> 화면용 값. 국내 종목만 holdings에 담고, 그 밖의 행은 others로 센다"""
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


_SUM_KEYS = ("total", "stock_val", "cost", "pnl", "cash", "cash_d2", "withdrawable", "others")


def merge_accounts(parts, errors=None):
    """[(계좌 이름, parse_balance 결과), ...] -> 계좌를 합친 값.
    합계는 더하고, 같은 종목은 수량을 더하고 평단은 매입금액 기준 가중평균. 종목마다 계좌별 수량·평단(accs)을 남김"""
    out = {k: sum(p[k] for _, p in parts) for k in _SUM_KEYS}
    out["rate"] = round(out["pnl"] / out["cost"] * 100, 2) if out["cost"] > 0 else 0.0
    merged = {}
    for name, p in parts:
        for h in p["holdings"]:
            m = merged.setdefault(h["code"], {"code": h["code"], "name": h["name"], "kind": h["kind"], "qty": 0, "cost": 0.0,
                                              "price": h["price"], "val": 0.0, "pnl": 0.0, "accs": []})
            m["qty"] += h["qty"]
            m["cost"] += h["qty"] * h["avg"]
            m["val"] += h["val"]
            m["pnl"] += h["pnl"]
            m["price"] = h["price"] or m["price"]
            m["accs"].append({"name": name, "qty": h["qty"], "avg": h["avg"]})
    holdings = []
    for m in merged.values():
        cost = m.pop("cost")
        m["avg"] = round(cost / m["qty"], 2) if m["qty"] else 0.0
        m["rate"] = round(m["pnl"] / cost * 100, 2) if cost > 0 else 0.0
        holdings.append(m)
    out["holdings"] = holdings
    out["accounts"] = [{"name": n, "total": p["total"], "stock_val": p["stock_val"], "cost": p["cost"], "pnl": p["pnl"], "rate": p["rate"],
                        "cash_d2": p["cash_d2"], "count": len(p["holdings"]), "holdings": p["holdings"]} for n, p in parts]   # 화면에서 계좌별로 보여줌
    out["errors"] = errors or []
    return out


def get_balance(force=False):
    """내 KB 계좌들의 잔고를 합친 값 + fetched_at. 10초 캐시.
    한 계좌만 실패하면 나머지만 합치고 errors 에 실패한 계좌를 알림 (전부 실패하면 오류)"""
    now = time.time()
    if not force and _cache["data"] and now - _cache["at"] < BALANCE_TTL:
        return _cache["data"]
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    parts, errors = [], []
    for acc in ACCOUNTS:
        try:
            parts.append((acc["name"], parse_balance(_call(acc, "ssqm2952", {"excg_mktpr_ccd": "A"}))))   # A: 통합시세 (K: KRX, N: NXT)
        except Exception as e:
            print(f"[KB] {acc['name']} 잔고 조회 실패: {type(e).__name__}: {e}", flush=True)
            errors.append({"name": acc["name"], "error": str(e)})
    if not parts:
        raise RuntimeError("; ".join(f"{e['name']}: {e['error']}" for e in errors))
    data = merge_accounts(parts, errors)
    data["fetched_at"] = int(now)
    _cache["data"], _cache["at"] = data, now
    return data


def _kst_today():
    return time.strftime("%Y%m%d", time.gmtime(time.time() + 9 * 3600))


def parse_orders(body, acc_name, acc_id=""):
    """ssqm2341(체결/미체결) 응답 -> 주문 목록 (보기 전용)"""
    out = []
    for r in body.get("Record1") or []:
        side = (r.get("trd_dl_ccd_nm") or "").strip()
        out.append({
            "acc": acc_name, "accId": acc_id, "no": (r.get("ordr_no") or "").strip(), "orgNo": (r.get("orgn_ordr_no") or "").strip().lstrip("0"),
            "code": _code(r.get("stnd_is_no")), "name": (r.get("hngl_shrt_nm") or "").strip(),
            "side": "buy" if "매수" in side else "sell" if "매도" in side else "", "sideNm": side,
            "kind": (r.get("ordr_typ_cd") or "").strip(), "type": (r.get("ordr_ccd") or "").strip(), "route": (r.get("sor_ordr_ccdnm") or "").strip(),
            "amend": (r.get("crct_cncl_ccd") or "").strip(), "reject": (r.get("rfsl_rsn_nm") or "").strip(),
            "price": _n(r.get("ordr_uprc")), "qty": _n(r.get("ordr_q")), "filled": _n(r.get("tl_ccls_q")),
            "remain": _n(r.get("nccls_q")), "fillPrice": _n(r.get("ccls_uprc")), "time": (r.get("ordr_tm") or "").strip(),
        })
    return out


def _fetch_orders(acc, date, ccls):
    """한 계좌의 주문 체결/미체결 (계속조회 최대 5쪽)"""
    out, key = [], ""
    for _ in range(5):
        body = _call(acc, "ssqm2341", {"ccls_clsf": ccls, "ordr_dt": date, "nxt_key": key})
        out += parse_orders(body, acc["name"], acc["id"])
        nk = (body.get("nxt_key") or "").strip()
        if not nk or nk == key or "계속" not in (body.get("o_msg") or ""):
            break
        key = nk
    return out


# ---- 주문 취소 (이 앱에서 만든 유일한 주문 기능: 이미 걸린 미체결 주문의 취소만, 신규 주문·정정은 없음) ----
ORDER_LOG = app_path("order_log.jsonl")
_cancel_lock = threading.Lock()


def order_enabled():
    """.env 에 KB_ORDER_ENABLED=1 이 있어야 취소 기능이 켜짐 (기본 꺼짐)"""
    return os.environ.get("KB_ORDER_ENABLED", "").strip() == "1"


def _order_log(rec):
    rec["at"] = time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(time.time() + 9 * 3600))
    try:
        with open(ORDER_LOG, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception as e:
        print(f"[KB] 주문 로그 쓰기 실패: {e}", flush=True)


def _live_order(acc, order_no, code):
    """화면이 보낸 값을 믿지 않고 KB 에서 그 주문을 다시 조회해, 취소·정정해도 되는 '미체결 수량이 남은 살아 있는 주문'인지 확인.
    이미 체결·취소된 주문, 더블탭 재전송은 여기서 걸러짐"""
    rows = _fetch_orders(acc, _kst_today(), "0")
    me = next((o for o in rows if o["no"] == order_no and o["code"] == code), None)
    if not me:
        raise RuntimeError("오늘 낸 그 주문을 KB에서 찾지 못했어요 (목록을 새로고침해 보세요)")
    # 정정으로 생긴 주문은 구분 칸에 '11주정완' 같은 글자가 있어도 살아 있는 주문.
    # 막는 것: 취소 행 자체, 거부된 행, 미체결 0, 이 주문을 가리키는 정정·취소 행이 따로 있는 경우(이미 새 주문으로 바뀜)
    if "취소" in me["amend"] or "해지" in me["amend"] or me["reject"]:
        raise RuntimeError("취소 요청 행이거나 거부된 주문이라 취소·정정할 수 없어요")
    if me["remain"] <= 0:
        raise RuntimeError("미체결 수량이 없어요 (이미 체결됐거나 취소됐어요)")
    # 이 주문을 가리키는 정정·취소 행이 있어도, 일부정정·일부취소라면 원주문은 남은 수량만큼 살아 있음
    # (미체결 + 정정·취소로 넘어간 수량 합이 주문수량-체결수량을 넘으면 아직 미체결 값이 안 줄어든 '이미 바뀐 주문')
    mine = order_no.lstrip("0")
    moved = sum(o["qty"] for o in rows if o["orgNo"] == mine and o["amend"])
    if moved and me["remain"] + moved > me["qty"] - me["filled"]:
        raise RuntimeError("이미 정정·취소가 접수돼 다른 주문으로 바뀐 주문이에요 (목록을 새로고침해 보세요)")
    return me


def _pos_int(v, what):
    try:
        n = int(str(v).replace(",", "").strip())
    except Exception:
        raise RuntimeError(f"{what}을(를) 숫자로 넣어 주세요")
    if n <= 0:
        raise RuntimeError(f"{what}은(는) 1 이상이어야 해요")
    return n


def _prepare(acc_id, order_no, code):
    if not order_enabled():
        raise RuntimeError("주문 기능이 꺼져 있어요 (.env 에 KB_ORDER_ENABLED=1 이 있어야 해요)")
    acc = next((a for a in ACCOUNTS if a["id"] == str(acc_id)), None)
    order_no, code = str(order_no or "").strip(), str(code or "").strip()
    if not acc or not order_no.isdigit() or not code:
        raise RuntimeError("주문 정보가 잘못됐어요")
    return acc, order_no, code


def _send(acc, api, params, rec, me):
    try:
        body = _call(acc, api, params)
    except Exception as e:
        _order_log(dict(rec, ok=False, error=str(e)))
        raise
    msg = (body.get("o_msg") or "").strip() or "접수"
    # KB 는 거절해도 HTTP 200 으로 o_msg 에 사유만 담아 줌(예: '주문수량을 확인하십시오.') -> 새 주문번호가 없고 '정상' 문구도 없으면 실패로 처리
    if not (body.get("ordr_no") or "").strip(" 0") and "정상" not in msg:
        _order_log(dict(rec, ok=False, error="KB 거절: " + msg, body=body))
        raise RuntimeError("KB가 거절했어요: " + msg)
    _order_log(dict(rec, ok=True, msg=msg, newOrderNo=(body.get("ordr_no") or "").strip()))
    _cache["at"] = 0.0   # 잔고·주문 영향 -> 캐시 무효화
    return {"ok": True, "message": msg, "name": me["name"]}


def cancel_order(acc_id, order_no, code, qty=None):
    """오늘 낸 미체결 주문 1건을 취소 (ssam1806). qty 가 없거나 미체결 수량 이상이면 전부취소, 그보다 작으면 그 수량만 일부취소
    (일부취소의 수량 의미는 KB 문서에 없어 '취소할 수량'으로 보냄 -> 첫 실제 사용 때 확인 필요)"""
    acc, order_no, code = _prepare(acc_id, order_no, code)
    with _cancel_lock:
        me = _live_order(acc, order_no, code)
        part = None
        if qty not in (None, "", 0, "0"):
            q = _pos_int(qty, "취소 수량")
            if q < me["remain"]:
                part = q
        rec = {"act": "cancel" if part is None else "cancel_part", "acc": acc["name"], "orderNo": order_no, "code": code, "name": me["name"],
               "side": me["sideNm"], "price": me["price"], "qty": me["qty"], "remain": me["remain"], "reqQty": part}
        params = {"is_cd": code, "ordr_q": "" if part is None else str(part), "crct_clsf": "2" if part is None else "1", "orgn_ordr_no": order_no}
        return _send(acc, "ssam1806", params, rec, me)


def amend_max_pct():
    """정정 가격이 원래 주문 가격에서 벗어날 수 있는 최대 비율(%) — .env KB_AMEND_MAX_PCT, 기본 10"""
    try:
        return float(os.environ.get("KB_AMEND_MAX_PCT", "10"))
    except ValueError:
        return 10.0


def amend_order(acc_id, order_no, code, price, qty=None, mode="all", limits=None):
    """오늘 낸 미체결 지정가 주문의 가격 정정 (ssam1805). mode: all 전부정정(미체결 잔량 전부), part 일부정정(qty 만큼만).
    안전장치: 주문 기능 켜짐, 서버 재조회, limits=(하한가, 상한가) 안의 가격만(그 값을 못 구했으면 원래 가격에서 ±KB_AMEND_MAX_PCT% 안), 일부정정 수량은 미체결 수량 미만, 시장가·시간외 제외.
    일부정정 수량 의미(정정할 수량 vs 정정 후 수량)와 전부정정의 ordr_q 는 KB 문서에 없어 '정정할 수량'·미체결 잔량으로 보냄 -> 첫 실제 사용 때 확인 필요"""
    acc, order_no, code = _prepare(acc_id, order_no, code)
    if mode not in ("all", "part"):
        raise RuntimeError("정정 구분이 잘못됐어요")
    new_price = _pos_int(price, "정정 가격")
    with _cancel_lock:
        me = _live_order(acc, order_no, code)
        if me["price"] <= 0 or (me["type"] or "00") not in ("00", "0", "지정가"):
            raise RuntimeError("지정가 주문만 정정할 수 있어요 (시장가·시간외·특수 주문 제외)")
        if int(me["price"]) == new_price:
            raise RuntimeError("지금 주문 가격과 같아요")
        lo, hi = (limits or (0, 0))[:2] if limits else (0, 0)
        if lo and hi and 0 < lo < hi:
            if not lo <= new_price <= hi:
                raise RuntimeError(f"하한가({int(lo):,}원) ~ 상한가({int(hi):,}원) 밖의 가격은 정정할 수 없어요")
        else:   # 상·하한가를 못 구했을 때만: 원래 가격 기준 안전 한도
            lim = amend_max_pct()
            if abs(new_price - me["price"]) / me["price"] * 100 > lim:
                raise RuntimeError(f"상·하한가를 알 수 없어서 원래 가격({int(me['price']):,}원)에서 ±{lim:g}% 안의 가격만 정정할 수 있어요")
        if mode == "part":
            q = _pos_int(qty, "정정 수량")
            if q >= me["remain"]:
                raise RuntimeError(f"일부정정 수량은 미체결 수량({int(me['remain']):,}주)보다 작아야 해요 (전부 바꾸려면 전부정정)")
            qs = str(q)
        else:
            q, qs = int(me["remain"]), ""   # 전부정정은 수량을 비움 (문서: '일부정정시 입력'. 미체결 잔량을 넣었더니 KB가 '주문수량을 확인하십시오' 로 거절, 2026-12-15)
        rec = {"act": "amend_" + mode, "acc": acc["name"], "orderNo": order_no, "code": code, "name": me["name"], "side": me["sideNm"],
               "price": me["price"], "newPrice": new_price, "qty": me["qty"], "remain": me["remain"], "reqQty": q}
        params = {"mkt_tm_clsf": "1", "is_cd": code, "ordr_q": qs, "ordr_uprc": str(new_price), "ordr_ccd": "00",
                  "crct_clsf": "1" if mode == "part" else "2", "orgn_ordr_no": order_no}
        return _send(acc, "ssam1805", params, rec, me)


# ---------------- 신규 주문 (매수 ssam1802 / 매도 ssam1801, 지정가·국내만) ----------------
_new_lock = threading.Lock()
_recent_new = {}          # nonce 또는 (계좌,종목,방향,가격,수량) -> 시각 (중복 전송 방지)
_pin_fail = {"n": 0, "until": 0.0}


def new_order_enabled():
    """신규 주문은 KB_ORDER_ENABLED=1 에 더해 KB_NEW_ORDER_ENABLED=1 도 있어야 켜짐 (기본 꺼짐)"""
    return order_enabled() and os.environ.get("KB_NEW_ORDER_ENABLED", "").strip() == "1"


def _env_num(name, default):
    try:
        return float(os.environ.get(name, "").strip() or default)
    except ValueError:
        return float(default)


def order_limits():
    return {"maxAmt": int(_env_num("KB_ORDER_MAX_AMT", 3_000_000)), "dayMaxAmt": int(_env_num("KB_ORDER_DAY_MAX_AMT", 10_000_000)),
            "maxPct": _env_num("KB_NEW_ORDER_MAX_PCT", 10), "pinRequired": bool(os.environ.get("KB_ORDER_PIN", "").strip())}


def tick_size(price):
    """KRX 호가단위(일반 주식). ETF·ETN 등은 다를 수 있어 서버는 검사하지 않고 화면 ± 버튼에만 씀"""
    for lim, t in ((2000, 1), (5000, 5), (20000, 10), (50000, 50), (200000, 100), (500000, 500)):
        if price < lim:
            return t
    return 1000


def _day_total():
    """오늘 이 앱에서 성공한 신규 주문 금액 합계 (order_log.jsonl)"""
    today, tot = _kst_today(), 0
    try:
        with open(ORDER_LOG, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except Exception:
                    continue
                if r.get("act") == "new" and r.get("ok") and str(r.get("at", ""))[:10].replace("-", "") == today:
                    tot += int(r.get("price", 0)) * int(r.get("qty", 0))
    except FileNotFoundError:
        pass
    return tot


def order_capacity(acc_id, code, side):
    """읽기 전용: 매수는 현금 주문가능 금액(ssqm1802 ordr_psbl_csh, 미수·담보 제외), 매도는 매도가능 수량(ssqm1801 ordr_psbl_q)"""
    acc = next((a for a in ACCOUNTS if a["id"] == str(acc_id)), None)
    code = str(code or "").strip().upper()
    if not acc or len(code) != 6 or not code.isalnum():
        raise RuntimeError("계좌 또는 종목 정보가 잘못됐어요")
    if side == "sell":
        b = _call(acc, "ssqm1801", {"inq_clsf": "1", "is_no": code, "mkt_tm_ccd": "1", "nxt_key": ""})
        return {"side": "sell", "qty": int(_n(b.get("ordr_psbl_q")))}
    if side == "buy":
        b = _call(acc, "ssqm1802", {"is_no": code})
        return {"side": "buy", "cash": int(_n(b.get("ordr_psbl_csh")))}
    raise RuntimeError("매수/매도 구분이 잘못됐어요")


def place_order(acc_id, side, code, price, qty, nonce, ref_price=None, limits=None, trading_ok=True, pin=None, name=None):
    """신규 지정가 주문 1건. 화면 값은 믿지 않고 여기서 전부 다시 검사.
    ref_price: 서버가 직접 조회한 현재가, limits=(하한가, 상한가). 결과가 불확실하면(타임아웃 등) 자동 재시도하지 않음"""
    if not new_order_enabled():
        raise RuntimeError("신규 주문이 꺼져 있어요 (.env 에 KB_ORDER_ENABLED=1 과 KB_NEW_ORDER_ENABLED=1 이 모두 있어야 해요)")
    acc = next((a for a in ACCOUNTS if a["id"] == str(acc_id)), None)
    code = str(code or "").strip().upper()
    if not acc:
        raise RuntimeError("계좌를 골라 주세요")
    if side not in ("buy", "sell"):
        raise RuntimeError("매수/매도 구분이 잘못됐어요")
    if len(code) != 6 or not code.isalnum():
        raise RuntimeError("국내 종목(6자리 코드)만 주문할 수 있어요")
    price, qty = _pos_int(price, "가격"), _pos_int(qty, "수량")
    nonce = str(nonce or "").strip()
    if not nonce:
        raise RuntimeError("주문 식별값이 없어요")
    if not trading_ok:
        raise RuntimeError("지금은 주문할 수 있는 시간이 아니에요 (평일 08:00~20:00, 휴장일 제외)")
    lim = order_limits()
    # PIN (설정한 경우만): 5번 틀리면 5분 잠금
    want = os.environ.get("KB_ORDER_PIN", "").strip()
    if want:
        now = time.time()
        if _pin_fail["until"] > now:
            raise RuntimeError("주문 PIN을 여러 번 틀려서 잠시 잠겼어요 (5분 뒤 다시)")
        if str(pin or "").strip() != want:
            _pin_fail["n"] += 1
            if _pin_fail["n"] >= 5:
                _pin_fail.update(n=0, until=now + 300)
            raise RuntimeError("주문 PIN이 달라요")
        _pin_fail["n"] = 0
    amt = price * qty
    if amt > lim["maxAmt"]:
        raise RuntimeError(f"1회 주문금액 한도({lim['maxAmt']:,}원)를 넘어요 (이 주문 {amt:,}원)")
    if _day_total() + amt > lim["dayMaxAmt"]:
        raise RuntimeError(f"오늘 누적 주문금액 한도({lim['dayMaxAmt']:,}원)를 넘어요")
    lo, hi = (limits or (0, 0))[:2] if limits else (0, 0)
    if lo and hi and 0 < lo < hi and not lo <= price <= hi:
        raise RuntimeError(f"하한가({int(lo):,}원) ~ 상한가({int(hi):,}원) 밖의 가격이에요")
    if not ref_price or ref_price <= 0:
        raise RuntimeError("현재가를 확인하지 못해서 주문할 수 없어요 (잠시 후 다시)")
    if abs(price - ref_price) / ref_price * 100 > lim["maxPct"]:
        raise RuntimeError(f"현재가({int(ref_price):,}원)에서 ±{lim['maxPct']:g}% 넘게 벗어난 가격이에요")
    with _new_lock:
        now = time.time()
        for k in [k for k, t in _recent_new.items() if now - t > 30]:
            _recent_new.pop(k, None)
        dup = ("d", acc["id"], code, side, price, qty)
        if nonce in _recent_new or dup in _recent_new:
            raise RuntimeError("같은 주문이 방금 접수됐어요 (중복 전송 방지, 주문 내역을 확인하세요)")
        cap = order_capacity(acc["id"], code, side)
        if side == "buy" and amt > cap["cash"]:
            raise RuntimeError(f"현금 주문가능 금액({cap['cash']:,}원)보다 커요 (미수·신용은 쓰지 않아요)")
        if side == "sell" and qty > cap["qty"]:
            raise RuntimeError(f"매도가능 수량({cap['qty']:,}주)보다 많아요")
        _recent_new[nonce] = _recent_new[dup] = now   # 전송 시도 전에 기록 -> 응답이 불확실해도 재전송 안 됨
        rec = {"act": "new", "acc": acc["name"], "code": code, "name": name or code, "side": side, "price": price, "qty": qty, "ref": ref_price}
        params = {"ordr_uprc": str(price), "ordr_ccd": "00", "mkt_tm_clsf": "1", "is_cd": code, "ordr_q": str(qty), "sor_ordr_ccd": os.environ.get("KB_SOR_ORDR_CCD", "").strip() or "K"}   # K=KRX 전용 (S=스마트는 NXT로도 보내서 NXT 미지원 종목은 "NXT에서 거래할 수 없습니다"로 거절됨, 2026-12-17 대덕전자)
        try:
            return _send(acc, "ssam1802" if side == "buy" else "ssam1801", params, rec, {"name": name or code})
        except Exception as e:
            if str(e).startswith("KB가 거절했어요"):
                _recent_new.pop(nonce, None); _recent_new.pop(dup, None)   # KB가 분명히 거절한 주문은 접수된 게 아니므로 바로 다시 시도할 수 있게
                raise
            # 연결·응답 오류: KB 에 접수됐는지 모름 -> 절대 자동 재시도 안 함
            raise RuntimeError("주문이 접수됐는지 확인되지 않았어요. 다시 누르지 말고 주문 내역에서 확인하세요 (" + str(e) + ")")


def get_orders(date=None, ccls="0"):
    """국내 주식 주문 체결/미체결 내역 (읽기 전용, ssqm2341). date: YYYYMMDD(기본 오늘), ccls: 0 전체 1 체결 2 미체결.
    계좌마다 조회해 합치고, 계속조회(nxt_key)는 최대 5쪽까지. 한 계좌만 실패하면 errors 에 담음"""
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    date = (date or _kst_today()).strip()
    if len(date) != 8 or not date.isdigit() or ccls not in ("0", "1", "2"):
        raise RuntimeError("날짜(YYYYMMDD) 또는 구분 값이 잘못됐어요")
    orders, errors = [], []
    for acc in ACCOUNTS:
        try:
            orders += _fetch_orders(acc, date, ccls)
        except Exception as e:
            print(f"[KB] {acc['name']} 주문내역 조회 실패: {type(e).__name__}: {e}", flush=True)
            errors.append({"name": acc["name"], "error": str(e)})
    if not orders and errors and len(errors) == len(ACCOUNTS):
        raise RuntimeError("; ".join(f"{e['name']}: {e['error']}" for e in errors))
    orders.sort(key=lambda o: (o["time"], o["no"]), reverse=True)
    return {"date": date, "orders": orders, "errors": errors, "cancelEnabled": order_enabled(), "amendMaxPct": amend_max_pct(), "newEnabled": new_order_enabled(), "orderLimits": order_limits(), "accounts": [{"id": a["id"], "name": a["name"]} for a in ACCOUNTS]}


def get_orders_raw(date=None, ccls="1", acc_id="1"):
    """진단용(체결 시각 필드 확인): ssqm2341 응답에서 필드 이름 목록과 체결된 행(체결수량>0) 하나의 원본 값만 (acc_id: 1, 2 ... 계좌 순서)"""
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    acc = next((a for a in ACCOUNTS if a["id"] == str(acc_id)), None)
    if not acc:
        raise RuntimeError(f"{acc_id}번 계좌 키가 .env 에 없어요 (있는 계좌: {', '.join(a['id'] for a in ACCOUNTS)})")
    date = (date or _kst_today()).strip()
    if len(date) != 8 or not date.isdigit() or ccls not in ("0", "1", "2"):
        raise RuntimeError("날짜(YYYYMMDD) 또는 구분 값이 잘못됐어요")
    body = _call(acc, "ssqm2341", {"ccls_clsf": ccls, "ordr_dt": date, "nxt_key": ""})
    rows = body.get("Record1") or []
    filled = [r for r in rows if str(r.get("tl_ccls_q") or "0").strip().replace(",", "") not in ("", "0")]
    sample = filled[0] if filled else (rows[0] if rows else None)
    return {"date": date, "ccls": ccls, "rows": len(rows), "filledRows": len(filled), "keys": sorted(sample.keys()) if sample else [],
            "sample(체결된 행 우선)": sample}


def get_balance_raw(acc_id="1"):
    """진단용: KB가 준 응답 그대로 (acc_id: 1, 2 ... 계좌 순서)"""
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    acc = next((a for a in ACCOUNTS if a["id"] == str(acc_id)), None)
    if not acc:
        raise RuntimeError(f"{acc_id}번 계좌 키가 .env 에 없어요 (있는 계좌: {', '.join(a['id'] for a in ACCOUNTS)})")
    return _call(acc, "ssqm2952", {"excg_mktpr_ccd": "A"})


# ---- 알림용 조회 (2026-12-23): 계좌 권리 발생(배당·증자 등)·배당금 입금. 보기 전용 ----
def _dt(s):
    s = "".join(ch for ch in str(s or "") if ch.isdigit())
    return f"{s[4:6]}/{s[6:8]}" if len(s) >= 8 else ""


def get_rights(days=120):
    """계좌 권리 발생 내역(srqm3051) -> [{key, accName, name, kind, base, hold, alloc, expect, fixed, payDt}]. 계좌 하나가 실패해도 나머지는 돌려줌(errors)"""
    start = time.strftime("%Y%m%d", time.gmtime(time.time() + 9 * 3600 - days * 86400))
    out, errors = [], []
    for acc in ACCOUNTS:
        try:
            body = _call(acc, "srqm3051", {"strt_dt": start, "rgt_clsf": "0", "is_cd": "", "nxt_key": ""})
        except Exception as e:
            errors.append({"name": acc["name"], "error": str(e)})
            continue
        for r in body.get("Record1") or []:
            code = (r.get("is_cd") or "").strip()
            kind = (r.get("rgt_ccd_nm") or "").strip()
            base = (r.get("bss_dt") or "").strip()
            out.append({"key": f"rt|{acc['id']}|{code}|{kind}|{base}", "accName": acc["name"], "code": _code(code) or code,
                        "name": (r.get("is_nm") or "").strip(), "kind": kind, "base": base,
                        "hold": _n(r.get("hld_q")), "alloc": _n(r.get("alct_q")), "expect": _n(r.get("dvdnd_expt_amt")),
                        "fixed": _n(r.get("dvdnd_dfnt_amt")), "payDt": (r.get("csh_py_dt") or "").strip()})
    return {"items": out, "errors": errors}


def get_dividend_deposits(days=14):
    """최근 거래내역(swqa2301)에서 배당금 입금만 -> [{key, accName, date, name, amount}]"""
    end = _kst_today()
    start = time.strftime("%Y%m%d", time.gmtime(time.time() + 9 * 3600 - days * 86400))
    out, errors = [], []
    for acc in ACCOUNTS:
        try:
            body = _call(acc, "swqa2301", {"strt_dt": start, "end_dt": end, "is_no": "", "nxt_key": "", "srt_clsf": "2"})
        except Exception as e:
            errors.append({"name": acc["name"], "error": str(e)})
            continue
        for r in body.get("Record1") or []:
            smry = (r.get("smry_nm") or "").strip()
            if "배당" not in smry or "입금" not in smry:
                continue
            amt = _n((r.get("ec_amt") or "").strip()) or _n((r.get("dl_amt") or "").replace(",", ""))
            out.append({"key": f"dv|{acc['id']}|{(r.get('dl_dt') or '').strip()}|{(r.get('dl_sq') or '').strip()}", "accName": acc["name"],
                        "date": (r.get("dl_dt") or "").strip(), "name": (r.get("is_nm") or "").strip(), "amount": amt})
    return {"items": out, "errors": errors}


# ---- 실현손익 (2026-12-23): ssqm2442 실현손익현황, 보기 전용. 매도 행(trd_dl_ccd 01)만, 손익은 KB 값 그대로(수수료·세금 반영) ----
def _fetch_realized(acc, start, end):
    out, key = [], ""
    for _ in range(10):
        body = _call(acc, "ssqm2442", {"inq_strt_dt": start, "inq_end_dt": end, "nxt_key": key, "is_cd": ""})
        for r in body.get("Record1") or []:
            sell_amt = _n(r.get("s_amt"))
            if (r.get("trd_dl_ccd") or "").strip() != "01" and sell_amt <= 0:
                continue   # 매수 행은 실현손익이 0이라 뺌
            code = _code(r.get("shrt_is_cd")) or (r.get("shrt_is_cd") or "").strip()
            out.append({"date": (r.get("trd_dt") or "").strip(), "accId": acc["id"], "acc": acc["name"], "code": code,
                        "name": (r.get("is_nm") or "").strip(), "qty": _n(r.get("ccls_q")), "sellPrice": _n(r.get("ccls_uprc")),
                        "buyPrice": _n(r.get("b_uprc")), "buyAmt": _n(r.get("b_amt")), "sellAmt": sell_amt, "fee": _n(r.get("fee")),
                        "tax": _n(r.get("svrl_tx")), "pl": _n(r.get("rlztn_pl")), "yld": _n(r.get("yld"))})
        nk = (body.get("nxt_key") or "").strip()
        if not nk or nk == key or "계속" not in (body.get("o_msg") or ""):
            break
        key = nk
    return out


def get_realized(start, end):
    """기간(YYYYMMDD)별 실현손익 -> {items(매도 건별, 최신순), errors, accounts}. 한 계좌만 실패하면 errors 에 담음"""
    if not configured():
        raise RuntimeError("KB_APP_KEY / KB_APP_SECRET 이 .env 에 없어요")
    start, end = (start or "").strip(), (end or "").strip()
    if len(start) != 8 or len(end) != 8 or not (start.isdigit() and end.isdigit()) or start > end:
        raise RuntimeError("기간(YYYYMMDD)이 잘못됐어요")
    items, errors = [], []
    for acc in ACCOUNTS:
        try:
            items += _fetch_realized(acc, start, end)
        except Exception as e:
            print(f"[KB] {acc['name']} 실현손익 조회 실패: {type(e).__name__}: {e}", flush=True)
            errors.append({"name": acc["name"], "error": str(e)})
    if not items and errors and len(errors) == len(ACCOUNTS):
        raise RuntimeError("; ".join(f"{e['name']}: {e['error']}" for e in errors))
    items.sort(key=lambda x: (x["date"], x["name"]), reverse=True)
    return {"start": start, "end": end, "items": items, "errors": errors, "accounts": [{"id": a["id"], "name": a["name"]} for a in ACCOUNTS]}



# ---- 배당 정보 (2026-12-29): 종목 정보 탭의 배당수익률·결산월 ----
# KB 종목 기본정보(ivm10050)의 dvdnd_yld_p2(배당수익률 %)·clsac_mm(결산월)을 씀. KB가 계산한 값 그대로라서 KIS 값과 다를 수 있음.
# 배당이 없거나(우선주·ETF·적자) KB가 0을 주면 None -> 화면이 줄을 숨김.
DIV_TTL = 6 * 3600     # 배당수익률은 주가에 따라 조금씩 변하지만 줄 표시용이라 6시간이면 충분
DIV_FAIL_TTL = 60      # 실패는 1분만 기억 (화면이 열 때마다 KB를 두드리지 않게)
_div_cache = {}


def get_div_info(code):
    """{'yield': 배당수익률(%) 또는 None, 'settle_month': 결산월 또는 None}. KB 키가 없거나 조회에 실패하면 RuntimeError"""
    now = time.time()
    c = _div_cache.get(code)
    if c and now - c[0] < (DIV_TTL if c[1] is not None else DIV_FAIL_TTL):
        if c[1] is None:
            raise RuntimeError(c[2])
        return c[1]
    try:
        if not ACCOUNTS:
            raise RuntimeError("KB 키가 없어요.")
        body = _call(ACCOUNTS[0], "ivm10050", {"is_cd": code})
        y = _n(body.get("dvdnd_yld_p2"))
        m = str(body.get("clsac_mm") or "").strip()
        data = {"yield": y if y > 0 else None, "settle_month": int(m) if m.isdigit() and 1 <= int(m) <= 12 else None}
    except Exception as e:
        _div_cache[code] = (now, None, str(e))
        raise
    _div_cache[code] = (now, data)
    return data
