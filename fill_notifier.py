"""KB 주문 알림(체결·접수·정정·취소·거부·체결 임박·15:30 미체결 요약): KB Open API 에는 체결 통보가 없어서, 오늘 주문 내역(ssqm2341)을 주기적으로 조회해 체결수량이 늘었는지 비교함.

- 처음 한 번은 현재 상태만 기억(서버를 켠 사이에 체결된 건은 알리지 않음). 계좌가 나중에 조회되기 시작해도 그 계좌는 처음 한 번 기억만 함
- 미체결이 남아 있으면 ACTIVE_SEC 마다, 없으면 IDLE_SEC 마다 조회, 평일 08:00~20:00(한국시간)만 조회
- 알림은 ①화면 토스트용 이벤트 목록(/api/fill-events) ②텔레그램(.env 설정이 있을 때)
- 날짜가 바뀌면 기억을 비움
"""
import threading
import time

ACTIVE_SEC = 25
IDLE_SEC = 300
START_SEC = 10   # 서버를 켠 직후 첫 조회까지 기다리는 시간(첫 조회는 현재 상태만 기억) — 예전엔 5분(IDLE_SEC)이라 그 사이에 낸·정정한 주문은 알림이 없었음
MAX_EVENTS = 50

lock = threading.Lock()
events = []   # [{"id", "text", "time"}]
_next_id = 1
_state = {"date": None, "filled": {}, "accs": set(), "seen": set(), "near": set(), "summary": False}   # filled: (accId, 주문번호) -> 체결수량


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


def _is_cancel(o):
    return "취" in (o.get("amend") or "") or "해지" in (o.get("amend") or "")


def _live(o, orders):
    """아직 살아 있는 미체결인지 (취소·거부 행, 이미 다른 주문으로 바뀐 것 제외 — 화면 koSuperseded 와 같은 규칙)"""
    if o["remain"] <= 0 or o.get("reject") or _is_cancel(o):
        return False
    mine = o["no"].lstrip("0")
    moved = sum(r["qty"] for r in orders if r.get("orgNo") == mine and r.get("amend"))
    return not (moved > 0 and o["remain"] + moved > o["qty"] - o["filled"])


def _side(o):
    return o.get("sideNm") or ("매수" if o.get("side") == "buy" else "매도")


def _kst(t):
    return time.gmtime(t + 9 * 3600)


def _tm(o):
    """주문 시각 ' (HH:MM:SS)' — 접수·정정·취소 행이 만들어진 시각 (ordr_tm). 없으면 빈 문자열"""
    t = "".join(c for c in str(o.get("time") or "") if c.isdigit())
    if len(t) != 6:
        return ""
    return f" ({t[:2]}:{t[2:4]}:{t[4:]})"


def _status_message(o):
    """새로 생긴 주문 행의 안내 (접수·정정·취소·거부) — 첫 줄 끝에 그 행의 주문 시각"""
    h = f"{o['name']} {_side(o)}{_tm(o)}"
    if o.get("reject"):
        return f"주문 거부: {h}\n{o['reject']}"
    if _is_cancel(o):
        return f"주문 취소: {h}\n{_qty(o['qty'])} 취소"
    if "정" in (o.get("amend") or ""):
        return f"주문 정정: {h}\n{_qty(o['qty'])} · {_won(o['price'])}으로 정정"
    return f"주문 접수: {h}\n{_qty(o['qty'])} · {_won(o['price'])}"


def _send(send_fn, text, now):
    _add_event(text, now)
    if send_fn:
        try:
            send_fn(text)
        except Exception as e:
            print(f"[체결알림] 텔레그램 전송 실패: {type(e).__name__}: {e}", flush=True)


def scan_once(fetch, send_fn=None, today=None, now=None, price_fn=None, near_pct=3.0):
    """한 번 비교. (알린 개수, 미체결 남음 여부)를 돌려줌. fetch() -> {"date", "orders", "okAccIds"}
    알림 종류: 체결(체결수량 증가) · 접수/정정/취소/거부(새 주문 행) · 체결 임박(주문가와 현재가 차이 near_pct% 이내, price_fn(codes)->{code:(이름,가격)}) · 15:30 이후 미체결 요약(하루 한 번)"""
    now = now if now is not None else time.time()
    d = fetch()
    date = today or d.get("date")
    if _state["date"] != date:
        _state.update(date=date, filled={}, accs=set(), seen=set(), near=set(), summary=False)
    orders, ok = d.get("orders", []), set(d.get("okAccIds", []))
    sent = 0
    for o in orders:
        key = (o["accId"], o["no"])
        prev = _state["filled"].get(key)
        new = key not in _state["seen"]
        _state["filled"][key] = o["filled"]
        _state["seen"].add(key)
        if o["accId"] not in _state["accs"]:
            continue   # 이 계좌는 처음 보는 것 → 기억만 (서버를 켜기 전 주문은 알리지 않음)
        delta = o["filled"] - (prev or 0)
        if delta > 0 and not o.get("reject") and not _is_cancel(o):
            _send(send_fn, _message(o, delta), now); sent += 1
        elif new:
            _send(send_fn, _status_message(o), now); sent += 1
    _state["accs"] |= ok
    live = [o for o in orders if _live(o, orders)]
    # 체결 임박
    if price_fn and near_pct > 0 and live:
        try:
            prices = price_fn(sorted({o["code"] for o in live}))
        except Exception as e:
            prices = {}
            print(f"[체결알림] 현재가 조회 실패: {type(e).__name__}: {e}", flush=True)
        for o in live:
            key = (o["accId"], o["no"])
            np = prices.get(o["code"])
            if not np or not np[1] or not o["price"]:
                continue
            gap = abs(np[1] - o["price"]) / o["price"] * 100
            if gap <= near_pct and key not in _state["near"] and o["accId"] in _state["accs"]:
                _state["near"].add(key)
                _send(send_fn, f"체결 임박: {o['name']} {_side(o)} {_qty(o['remain'])}\n주문 {_won(o['price'])} / 현재 {_won(np[1])} (차이 {gap:.1f}%)", now); sent += 1
            elif gap > near_pct * 2:
                _state["near"].discard(key)   # 멀어지면 다시 가까워질 때 또 알림
    # 장 마감 후(15:30~20:00) 남은 미체결 요약, 하루 한 번
    k = _kst(now)
    if not _state["summary"] and k.tm_wday < 5 and 15 * 60 + 30 <= k.tm_hour * 60 + k.tm_min < 20 * 60 and date == time.strftime("%Y%m%d", k):
        _state["summary"] = True
        if live:
            lines = [f"· {o['name']} {_side(o)} {_qty(o['remain'])} @ {_won(o['price'])}" for o in live]
            _send(send_fn, f"장 마감: 미체결 {len(live)}건\n" + "\n".join(lines) + "\n(애프터마켓은 20시까지)", now); sent += 1
    return sent, bool(live)


def _market_hours(t):
    k = time.gmtime(t + 9 * 3600)
    return k.tm_wday < 5 and 8 * 60 <= k.tm_hour * 60 + k.tm_min < 20 * 60


def _secs_to_summary(t):
    k = _kst(t)
    if k.tm_wday >= 5:
        return None
    left = 15 * 3600 + 30 * 60 + 10 - (k.tm_hour * 3600 + k.tm_min * 60 + k.tm_sec)
    return left if left > 0 else None


def start(fetch, send_fn=None, price_fn=None, near_pct=3.0):
    def loop():
        print("[체결알림] KB 체결·주문 알림 켜짐 (평일 08~20시, 미체결이 있으면 %d초마다 조회, 체결 임박 %.1f%%, 15:30 미체결 요약)" % (ACTIVE_SEC, near_pct), flush=True)
        wait = START_SEC
        while True:
            time.sleep(wait)
            if not _market_hours(time.time()):
                wait = IDLE_SEC
                continue
            try:
                _, pending = scan_once(fetch, send_fn, price_fn=price_fn, near_pct=near_pct)
                wait = ACTIVE_SEC if pending else IDLE_SEC
            except Exception as e:
                print(f"[체결알림] 조회 실패: {type(e).__name__}: {e}", flush=True)
                wait = IDLE_SEC
            left = _secs_to_summary(time.time())
            if left:
                wait = min(wait, left)   # 쉬는 동안 15:30을 넘기지 않게 (요약이 늦어지지 않도록)

    threading.Thread(target=loop, daemon=True, name="fill-notifier").start()
