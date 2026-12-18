"""장 마감 일일 수익률 텔레그램 리포트: 평일 15:40 이후 하루 한 번, 계좌별·종목별 '오늘 손익(전일 종가 대비)'을 텔레그램으로 보냄.

- 보유 종목·수량은 KB 잔고(계좌별), 현재가·전일대비는 화면과 같은 시세(/api/quotes 방법). 국내 종목만(해외·코인 제외)
- '총'은 KB가 준 매입 대비 평가수익률(KB 앱과 같은 값). 종목 손익 = 수량 × 전일대비, 수익률 = 손익 / (수량 × 전일 종가). 오늘 새로 산 종목은 실제 오늘 손익과 다를 수 있음(화면 합계 막대와 같은 계산)
- 보낸 날짜는 파일에 기억해서 서버를 다시 켜도 중복으로 안 보냄. 보내기 실패하면 5분 뒤 다시 시도
- .env의 DAILY_REPORT=0 이면 끔. 텔레그램 설정이 없으면 아무것도 안 함
"""
import json
import os
import threading
import time

REPORT_HM = (15, 40)    # 이 시각 이후
END_HM = (20, 10)       # 이 시각 전까지만 (그 뒤 늦게 켜진 서버는 다음 거래일에)
RETRY_SEC = 300


def _kst(t=None):
    return time.gmtime((t if t is not None else time.time()) + 9 * 3600)


def _sgn(v, unit="", dec=0):
    s = f"{abs(v):,.{dec}f}{unit}"
    return ("+" if v > 0 else "-" if v < 0 else "") + s


def build_message(accounts, quotes, errors=None, stamp=""):
    """accounts: [{name, holdings:[{code,name,qty}]}], quotes: {code: {price, change}} -> 텔레그램 본문(없으면 None)"""
    blocks = []
    for acc in accounts:
        rows, pnl, base = [], 0.0, 0.0
        for h in acc.get("holdings") or []:
            q = quotes.get(h["code"]) or {}
            price, chg = q.get("price"), q.get("change")
            if not price or chg is None:
                rows.append((None, f"· {h['name']} {h['qty']}주  시세 없음"))
                continue
            d = h["qty"] * chg
            b = h["qty"] * (price - chg)
            pnl += d
            base += b
            rate = chg / (price - chg) * 100 if price - chg else 0.0
            tot = f" · 총 {_sgn(h['rate'], '%', 1)}" if h.get("avg") and h.get("rate") is not None else ""   # 매입 대비 총수익률(KB 값)
            # 폰 텔레그램은 한 줄에 약 20자라 종목당 두 줄(좁게): 이름+손익금 / 등락률·수량·총수익률
            rows.append((d, f"· {h['name']} {_sgn(d)}원\n   {_sgn(rate, '%', 2)} · {h['qty']}주{tot}"))
        if not rows:
            continue
        rows.sort(key=lambda r: (r[0] is None, -(r[0] or 0)))   # 손익 큰 순, 시세 없는 종목은 맨 아래
        rate = pnl / base * 100 if base > 0 else 0.0
        atot = f" · 총 {_sgn(acc['rate'], '%', 1)}" if acc.get("cost") and acc.get("rate") is not None else ""
        blocks.append(f"[{acc['name']}] 오늘 {_sgn(pnl)}원 ({_sgn(rate, '%', 2)}){atot}\n" + "\n".join(r[1] for r in rows))
    if not blocks:
        return None
    tail = "\n".join(f"※ {e['name']} 조회 실패" for e in (errors or []))
    head = f"장 마감 수익률{(' · ' + stamp) if stamp else ''} (전일 종가 대비)"
    foot = "오늘 새로 산 종목은 실제 손익과 다를 수 있어요."
    return "\n\n".join([head] + blocks) + ("\n\n" + tail if tail else "") + "\n\n" + foot


def _read_state(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _write_state(path, date):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"date": date}, f)
    os.replace(tmp, path)


def due(now, state, trade_day=True):
    """지금 보낼 때인가: 평일·거래일, 15:40~20:10, 오늘 아직 안 보냄"""
    k = _kst(now)
    hm = (k.tm_hour, k.tm_min)
    return trade_day and k.tm_wday < 5 and REPORT_HM <= hm < END_HM and state.get("date") != time.strftime("%Y%m%d", k)


def run_once(fetch_balance, quote_fn, send_fn, state_path, now=None, trade_day=True):
    """한 번 확인: 보낼 때면 잔고·시세를 받아 전송. 보냈으면 True"""
    now = now if now is not None else time.time()
    if not due(now, _read_state(state_path), trade_day):
        return False
    bal = fetch_balance()
    codes = sorted({h["code"] for a in bal.get("accounts", []) for h in a.get("holdings") or []})
    quotes = quote_fn(codes) if codes else {}
    k = _kst(now)
    text = build_message(bal.get("accounts", []), quotes, bal.get("errors"), time.strftime("%m/%d %H:%M", k))
    if not text:
        return False
    send_fn(text)
    _write_state(state_path, time.strftime("%Y%m%d", k))
    return True


def start(fetch_balance, quote_fn, send_fn, state_path, trade_day_fn=None):
    def loop():
        print("[일일리포트] 켜짐 (평일 %02d:%02d 이후 하루 한 번, 계좌별·종목별 오늘 수익률)" % REPORT_HM, flush=True)
        wait = 60
        while True:
            time.sleep(wait)
            wait = 60
            try:
                if run_once(fetch_balance, quote_fn, send_fn, state_path, trade_day=(trade_day_fn() if trade_day_fn else True)):
                    print("[일일리포트] 텔레그램으로 보냈어요", flush=True)
            except Exception as e:
                print(f"[일일리포트] 실패: {type(e).__name__}: {e}", flush=True)
                wait = RETRY_SEC

    threading.Thread(target=loop, daemon=True, name="daily-report").start()
