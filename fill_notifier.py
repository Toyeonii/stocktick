"""KB 주문 체결 알림: KB Open API 에는 체결 통보가 없어서, 오늘 주문 내역(ssqm2341)을 주기적으로 조회해 체결수량이 늘었는지 비교함.

- 처음 한 번은 현재 상태만 기억(서버를 켠 사이에 체결된 건은 알리지 않음). 계좌가 나중에 조회되기 시작해도 그 계좌는 처음 한 번 기억만 함
- 미체결이 남아 있으면 ACTIVE_SEC 마다, 없으면 IDLE_SEC 마다 조회, 평일 08:00~20:00(한국시간)만 조회
- 알림은 ①화면 토스트용 이벤트 목록(/api/fill-events) ②텔레그램(.env 설정이 있을 때)
- 날짜가 바뀌면 기억을 비움
"""
import threading
import time

ACTIVE_SEC = 25
IDLE_SEC = 300
MAX_EVENTS = 50

lock = threading.Lock()
events = []   # [{"id", "text", "time"}]
_next_id = 1
_state = {"date": None, "filled": {}, "accs": set()}   # filled: (accId, 주문번호) -> 체결수량


def _won(x):
    return f"{x:,.0f}원"


def _qty(x):
    return f"{x:,.0f}주"


def _add_event(text, now):
    global _next_id
    with lock:
        events.append({"id": _next_id, "text": text, "time": now})
        _next_id += 1
        del events[:-MAX_EVENTS]


def get_events(since=None):
    """since 가 없으면 지금까지의 마지막 id 만(옛 알림을 다시 띄우지 않게), 있으면 그 이후 이벤트"""
    with lock:
        last = _next_id - 1
        if since is None:
            return {"last": last, "events": []}
        return {"last": last, "events": [e for e in events if e["id"] > since]}


def _message(o, delta):
    side = o.get("sideNm") or ("매수" if o.get("side") == "buy" else "매도")
    full = o["remain"] <= 0 and o["filled"] >= o["qty"] > 0
    head = "전량 체결" if full else "일부 체결"
    avg = f" (평균 {_won(o['fillPrice'])})" if o.get("fillPrice") else ""
    return f"{head}: {o['name']} {side}\n{_qty(delta)} 체결{avg} · 누적 {_qty(o['filled'])}/{_qty(o['qty'])}"


def scan_once(fetch, send_fn=None, today=None, now=None):
    """한 번 비교. 알린 개수와 '미체결 남음' 여부를 돌려줌. fetch() -> {"date", "orders", "okAccIds"}"""
    now = now if now is not None else time.time()
    d = fetch()
    date = today or d.get("date")
    if _state["date"] != date:
        _state.update(date=date, filled={}, accs=set())
    orders, ok = d.get("orders", []), set(d.get("okAccIds", []))
    sent, pending = 0, False
    for o in orders:
        if o.get("reject") or "취" in (o.get("amend") or ""):
            continue   # 거부·취소 행은 체결이 아님
        if o["remain"] > 0:
            pending = True
        key = (o["accId"], o["no"])
        prev = _state["filled"].get(key)
        _state["filled"][key] = o["filled"]
        if o["accId"] not in _state["accs"]:
            continue   # 이 계좌는 처음 보는 것 → 기억만
        delta = o["filled"] - (prev or 0)
        if delta > 0:
            text = _message(o, delta)
            _add_event(text, now)
            if send_fn:
                try:
                    send_fn(text)
                except Exception as e:
                    print(f"[체결알림] 텔레그램 전송 실패: {type(e).__name__}: {e}", flush=True)
            sent += 1
    _state["accs"] |= ok
    return sent, pending


def _market_hours(t):
    k = time.gmtime(t + 9 * 3600)
    return k.tm_wday < 5 and 8 * 60 <= k.tm_hour * 60 + k.tm_min < 20 * 60


def start(fetch, send_fn=None):
    def loop():
        print("[체결알림] KB 체결 알림 켜짐 (평일 08~20시, 미체결이 있으면 %d초마다 조회)" % ACTIVE_SEC, flush=True)
        wait = IDLE_SEC
        while True:
            time.sleep(wait)
            if not _market_hours(time.time()):
                wait = IDLE_SEC
                continue
            try:
                _, pending = scan_once(fetch, send_fn)
                wait = ACTIVE_SEC if pending else IDLE_SEC
            except Exception as e:
                print(f"[체결알림] 조회 실패: {type(e).__name__}: {e}", flush=True)
                wait = IDLE_SEC

    threading.Thread(target=loop, daemon=True, name="fill-notifier").start()
