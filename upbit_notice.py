"""업비트 공지 텔레그램 알림: 상장·거래지원 종료·유의 종목·입출금 중단·점검 같은 새 공지를 바로 알려 줌.

- 업비트 Open API의 공지사항 WebSocket(wss://api.upbit.com/websocket/v1/private)을 구독. 새 공지·공지 수정이 올 때만 데이터가 옴(푸시)
- 인증이 필요해서 UPBIT_ACCESS_KEY / UPBIT_SECRET_KEY 가 있어야 하고, 키에 따로 권한(scope)을 켤 필요는 없음. 포켓당 동시 연결 최대 5개
- 받을 분류는 .env 의 UPBIT_NOTICE_CATEGORIES (쉼표로 구분, 기본: notice,trade,wallet,maintenance,digital_asset). event·nft·service 는 기본 제외
- UPBIT_NOTICE_UPDATED=1 이면 공지 '수정'도 알림 (기본은 새 공지만). UPBIT_NOTICE=0 이면 끔
- 연결이 끊기면 자동 재연결(5초 → 최대 5분까지 늘림). 인증 오류면 5분 간격으로만 재시도
"""
import json
import os
import threading
import time

URL = "wss://api.upbit.com/websocket/v1/private"
ALL_CATEGORIES = {"notice": "안내", "trade": "거래", "wallet": "입출금", "maintenance": "점검",
                  "digital_asset": "디지털 자산", "nft": "NFT", "service": "서비스+", "event": "이벤트"}
DEFAULT_CATEGORIES = ["notice", "trade", "wallet", "maintenance", "digital_asset"]
_seen = {}   # (uuid, event_type, listed_at) -> 시각. 재연결 직후 같은 공지가 다시 와도 한 번만 알림
status = {"running": False, "connected": False, "last_msg": None, "last_error": None, "sent": 0}


def categories():
    raw = os.environ.get("UPBIT_NOTICE_CATEGORIES", "").strip()
    items = [c.strip() for c in raw.split(",") if c.strip()] if raw else list(DEFAULT_CATEGORIES)
    items = [c for c in items if c in ALL_CATEGORIES]   # 모르는 값은 업비트가 INVALID_PARAM 으로 거절하니 걸러냄
    return items or list(DEFAULT_CATEGORIES)


def subscribe_message(cats=None):
    return json.dumps([{"ticket": "stocktick-announcement"},
                       {"type": "announcement", "categories": cats or categories(), "include_body": False},
                       {"format": "DEFAULT"}])


def format_notice(m):
    """공지 한 건 -> 텔레그램 글. 알림 대상이 아니면 None"""
    if not isinstance(m, dict) or m.get("type") != "announcement":
        return None
    et = m.get("event_type")
    if et not in ("CREATED", "UPDATED"):
        return None
    if et == "UPDATED" and os.environ.get("UPBIT_NOTICE_UPDATED", "0").strip() != "1":
        return None
    cat = ALL_CATEGORIES.get(m.get("category"), m.get("category") or "")
    title = (m.get("title") or "").strip() or "(제목 없음)"
    when = str(m.get("listed_at") or m.get("first_listed_at") or "")
    when = (when[5:7] + "/" + when[8:10] + " " + when[11:16]) if len(when) >= 16 else ""
    lines = [f"📢 업비트 공지{' (수정)' if et == 'UPDATED' else ''} · {cat}", title]
    if m.get("url"):
        lines.append(str(m["url"]))
    if when:
        lines.append(f"게시 {when}")
    return "\n".join(lines)


def handle(raw, send, now=None):
    """수신 메시지 하나 처리. 알림을 보냈으면 True. 오류 메시지는 status 에 남김"""
    try:
        m = json.loads(raw if isinstance(raw, str) else raw.decode("utf-8"))
    except Exception:
        return False
    status["last_msg"] = time.time() if now is None else now
    if isinstance(m, dict) and m.get("error"):
        e = m["error"]
        status["last_error"] = f"{e.get('name')}: {e.get('message')}" if isinstance(e, dict) else str(e)
        return False
    text = format_notice(m)
    if not text:
        return False
    key = (m.get("uuid"), m.get("event_type"), m.get("listed_at"))
    t = time.time() if now is None else now
    if key in _seen:
        return False
    _seen[key] = t
    for k in [k for k, v in _seen.items() if t - v > 86400]:   # 하루 지난 기록 정리
        del _seen[k]
    send(text)
    status["sent"] += 1
    return True


def _run(make_jwt, send):
    import websocket   # websocket-client (requirements 에 이미 있음)
    delay = 5
    while True:
        auth_fail = []

        def on_open(ws):
            status["connected"] = True
            ws.send(subscribe_message())

        def on_message(ws, raw):
            handle(raw, send)
            if b"INVALID_AUTH" in (raw if isinstance(raw, bytes) else raw.encode("utf-8", "ignore")):
                auth_fail.append(1)

        def on_error(ws, err):
            status["last_error"] = f"{type(err).__name__}: {err}"

        app = websocket.WebSocketApp(URL, header=[f"Authorization: Bearer {make_jwt()}"],
                                     on_open=on_open, on_message=on_message, on_error=on_error)
        t0 = time.time()
        try:
            app.run_forever(ping_interval=30, ping_timeout=10)
        except Exception as e:
            status["last_error"] = f"{type(e).__name__}: {e}"
        status["connected"] = False
        if auth_fail:
            delay = 300
        elif time.time() - t0 > 120:   # 한동안 잘 붙어 있었으면 바로 다시
            delay = 5
        else:
            delay = min(delay * 2, 300)
        time.sleep(delay)


def start(make_jwt, send):
    """백그라운드 스레드로 시작. 이미 켜져 있으면 무시"""
    if status["running"] or os.environ.get("UPBIT_NOTICE", "1").strip() == "0":
        return False
    status["running"] = True

    def guard():
        while True:
            try:
                _run(make_jwt, send)
            except Exception as e:   # 어떤 예외로도 스레드가 죽지 않게
                status["last_error"] = f"{type(e).__name__}: {e}"
                time.sleep(60)

    threading.Thread(target=guard, daemon=True, name="upbit-notice").start()
    return True
