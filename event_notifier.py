"""종목 이벤트 텔레그램 알림 (2026-12-23): 보유·관심종목의 공시·뉴스, 예탁원 일정(배당·증자·감자·합병·액면·주총),
종목 상태 변경(거래정지·투자경고·위험·관리·단기과열 …), 내 계좌 권리 발생, 배당금 입금을 새로 생길 때만 알려 줌.

- 보유 종목 = KB 잔고, 관심종목 = watchlists.json. 국내 6자리 종목만
- 처음 도는 항목은 '지금 있는 것'을 알림 없이 기억만 함 (서버를 처음 켰다고 옛 공시가 쏟아지지 않게). 기억은 event_seen.json
- 주기: 뉴스·상태 NEWS_SEC, 일정 SCHEDULE_SEC, KB 권리·입금 KB_SEC. 호출 사이에 CALL_GAP 초 간격
- .env: EVENT_NOTIFY=0 끔 / EVENT_NEWS_WATCH=1 관심종목 뉴스도(기본은 보유 종목만) / EVENT_NEWS=1 공시·뉴스 알림 켬(기본 꺼짐) / EVENT_NEWS_ONLY=낱말,낱말 (제목·출처에 있는 것만) / EVENT_IPO=1 공모주 청약 일정도 (종목 지정 없이 전체) /
  EVENT_SCHEDULE_DAYS(기본 45, 앞으로 며칠 치 일정)
"""
import json
import os
import threading
import time

NEWS_SEC = 300
SCHEDULE_SEC = 6 * 3600
KB_SEC = 1800
CALL_GAP = 0.2
SEEN_TTL = 60 * 86400
STATUS_IGNORE = {"VI"}   # VI 는 장중에 자주 걸렸다 풀려서 알림 제외
SCHEDULE_KINDS = ["dividend", "paidin", "bonus", "capdcrs", "merger", "revsplit", "meeting"]

status = {"running": False, "last": {}, "sent": 0, "errors": []}


def _env_on(name, default):
    return os.environ.get(name, default).strip() not in ("0", "false", "False", "")


def _kst(now=None):
    return time.gmtime((time.time() if now is None else now) + 9 * 3600)


def _ymd(now=None, add_days=0):
    return time.strftime("%Y%m%d", _kst((time.time() if now is None else now) + add_days * 86400))


def _won(x):
    return f"{x:,.0f}원"


def _md(d):
    d = "".join(ch for ch in str(d or "") if ch.isdigit())
    return f"{d[4:6]}/{d[6:8]}" if len(d) >= 8 else ""


def _days_left(date, now=None):
    d = "".join(ch for ch in str(date or "") if ch.isdigit())[:8]
    if len(d) < 8:
        return None
    t = time.mktime(time.strptime(d, "%Y%m%d")) - time.mktime(time.strptime(_ymd(now), "%Y%m%d"))
    return round(t / 86400)


class Store:
    """알린 것(키 -> 시각)과 종목 상태·처음 기억한 항목 이름을 파일에 보관"""

    def __init__(self, path=None):
        self.path, self.lock = path, threading.Lock()
        self.seen, self.status, self.primed = {}, {}, set()
        if path and os.path.exists(path):
            try:
                with open(path, encoding="utf-8") as f:
                    d = json.load(f)
                self.seen, self.status, self.primed = d.get("seen", {}), d.get("status", {}), set(d.get("primed", []))
            except Exception:
                pass

    def save(self, now=None):
        if not self.path:
            return
        t = time.time() if now is None else now
        with self.lock:
            self.seen = {k: v for k, v in self.seen.items() if t - v < SEEN_TTL}
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"seen": self.seen, "status": self.status, "primed": sorted(self.primed)}, f, ensure_ascii=False)
            os.replace(tmp, self.path)

    def new(self, key, now=None):
        """처음 보는 키면 기억하고 True"""
        if key in self.seen:
            return False
        self.seen[key] = time.time() if now is None else now
        return True


# ---------- 메시지 ----------
def news_text(name, who, n, code=None):
    head = f"📰 {who} 공시·뉴스 · {name}"
    src = f" ({n['source']})" if n.get("source") else ""
    lines = [head, n["title"], f"{n['time']}{src}".strip()]
    if code:   # KIS 는 제목만 줘서 본문은 네이버 증권 종목 공시 목록 링크로 (공시 원문은 거기서 DART 로 이어짐)
        lines.append(f"https://m.stock.naver.com/domestic/stock/{code}/disclosure")
    return "\n".join(lines).strip()


def schedule_text(name, who, ev, now=None, reminder=False):
    dl = _days_left(ev["date"], now)
    when = "오늘" if dl == 0 else f"D-{dl}" if dl and dl > 0 else ""
    head = f"{'⏰ 임박' if reminder else '📅'} {who} {ev['label']} 일정 · {name}"
    lines = [head, f"기준일 {_md(ev['date'])}" + (f" ({when})" if when else "")]
    if ev.get("detail"):
        lines.append(ev["detail"])
    return "\n".join(lines)


def status_text(name, who, added, removed):
    lines = [f"🚨 {who} 종목 상태 변경 · {name}"]
    if added:
        lines.append("지정: " + ", ".join(added))
    if removed:
        lines.append("해제: " + ", ".join(removed))
    return "\n".join(lines)


def right_text(r):
    head = f"📌 내 계좌 권리 발생 · {r['accName']}"
    line = f"{r['name'] or r['code']} · {r['kind']}" + (f" · 기준일 {_md(r['base'])}" if r["base"] else "")
    extra = []
    if r["hold"]:
        extra.append(f"보유 {r['hold']:,.0f}주")
    if r["alloc"]:
        extra.append(f"배정 {r['alloc']:,.0f}주")
    amt = r["fixed"] or r["expect"]
    if amt:
        extra.append(("확정 " if r["fixed"] else "예정 ") + _won(amt))
    if r["payDt"]:
        extra.append(f"지급 {_md(r['payDt'])}")
    return "\n".join([head, line] + ([" · ".join(extra)] if extra else []))


def deposit_text(d):
    return f"💰 배당금 입금 · {d['accName']}\n{d['name'] or '(종목 미표시)'} {_won(d['amount'])} ({_md(d['date'])})"


# ---------- 스캔 ----------
def _emit(text, send, store):
    send(text)
    status["sent"] += 1


def _guard(name, fn, store=None):
    """한 소스의 실패가 다른 소스를 막지 않게. 실패는 status 에 남김"""
    try:
        fn()
        status["last"][name] = time.time()
        status["errors"] = [e for e in status["errors"] if not e.startswith(name + ":")]
    except Exception as e:
        msg = f"{name}: {type(e).__name__}: {e}"
        status["errors"] = [x for x in status["errors"] if not x.startswith(name + ":")] + [msg]
        print(f"[이벤트알림] {msg}", flush=True)


def scan_news(store, held, watch, names, fetch_news, send, sleep=time.sleep, include_watch=False):
    """공시·뉴스: 보유 종목(+옵션으로 관심종목)"""
    codes = list(held) + ([c for c in watch if c not in held] if include_watch else [])
    first = "news" not in store.primed
    for c in codes:
        try:
            items = fetch_news(c)
        except Exception as e:
            print(f"[이벤트알림] 뉴스 {c}: {type(e).__name__}: {e}", flush=True)
            continue
        for n in reversed(items):   # 오래된 것부터 보냄
            if store.new("news|" + n["key"]) and not first:
                _emit(news_text(names.get(c, c), "보유" if c in held else "관심", n, c), send, store)
        sleep(CALL_GAP)
    store.primed.add("news")
    store.save()


def scan_status(store, held, watch, names, fetch_tags, send, sleep=time.sleep):
    """종목 상태: 지정·해제가 바뀐 종목만"""
    first = "status" not in store.primed
    for c in list(held) + [x for x in watch if x not in held]:
        try:
            tags = sorted(set(fetch_tags(c)) - STATUS_IGNORE)
        except Exception as e:
            print(f"[이벤트알림] 상태 {c}: {type(e).__name__}: {e}", flush=True)
            continue
        old = store.status.get(c)
        store.status[c] = tags
        if old is None or first:
            sleep(CALL_GAP)
            continue
        added, removed = [t for t in tags if t not in old], [t for t in old if t not in tags]
        if added or removed:
            _emit(status_text(names.get(c, c), "보유" if c in held else "관심", added, removed), send, store)
        sleep(CALL_GAP)
    store.primed.add("status")
    store.save()


def scan_schedule(store, held, watch, names, fetch_events, send, days=45, now=None, sleep=time.sleep, kinds=None, ipo=None):
    """예탁원 일정: 새로 잡힌 일정만 알림(기준일 임박 재알림은 2026-12-31 사용자 결정으로 뺌)"""
    first = "schedule" not in store.primed
    start, end = _ymd(now), _ymd(now, days)
    for c in list(held) + [x for x in watch if x not in held]:
        who = "보유" if c in held else "관심"
        for kind in kinds or SCHEDULE_KINDS:
            try:
                events = fetch_events(kind, c, start, end)
            except Exception as e:
                print(f"[이벤트알림] 일정 {kind} {c}: {type(e).__name__}: {e}", flush=True)
                sleep(CALL_GAP)
                continue
            for ev in events:
                if store.new("sc|" + ev["key"], now) and not first:
                    _emit(schedule_text(names.get(c, c), who, ev, now), send, store)
            sleep(CALL_GAP)
    if ipo is not None:   # 공모주 청약은 종목 지정 없이 전체 (EVENT_IPO=1)
        try:
            for ev in fetch_events("ipo", "", start, end):
                if store.new("sc|" + ev["key"], now) and not first:
                    _emit("\n".join(["🆕 공모주 청약 일정", names.get(ev["code"], ev["code"]) or "(종목명 미표시)", ev["detail"]]).strip(), send, store)
        except Exception as e:
            print(f"[이벤트알림] 공모주: {type(e).__name__}: {e}", flush=True)
    store.primed.add("schedule")
    store.save()


def scan_kb(store, fetch_rights, fetch_deposits, send):
    """KB: 내 계좌 권리 발생·배당금 입금. 첫 조회에서 일부라도 실패하면 기억만 하고 '처음' 상태를 유지(다음에 다시 기억)"""
    first = "kb" not in store.primed
    failed = False
    for fn, text in ((fetch_rights, right_text), (fetch_deposits, deposit_text)):
        if fn is None:
            continue
        try:
            res = fn()
        except Exception as e:
            failed = True
            print(f"[이벤트알림] KB 조회: {type(e).__name__}: {e}", flush=True)
            continue
        for e in res.get("errors", []):
            failed = True
            print(f"[이벤트알림] KB {e.get('name')}: {e.get('error')}", flush=True)
        for it in res.get("items", []):
            if store.new(it["key"]) and not first:
                _emit(text(it), send, store)
    if not (first and failed):
        store.primed.add("kb")
    store.save()


def start(ctx, send, state_path):
    """ctx: held()->[코드], watch()->[코드], names()->{코드: 이름}, news(code), tags(code), events(kind, code, start, end), rights(), deposits()
    (없는 것은 None 이면 그 항목은 건너뜀)"""
    if not send:
        return False
    store = Store(state_path)
    days = int(os.environ.get("EVENT_SCHEDULE_DAYS", "45") or 45)
    include_watch = _env_on("EVENT_NEWS_WATCH", "0")
    news_on = _env_on("EVENT_NEWS", "0")   # 기본 꺼짐(제목만 와서 불편, 2026-12-23). 1 이면 공시·뉴스 알림 켬 (일정·상태·권리·배당은 항상)
    only = [w.strip() for w in os.environ.get("EVENT_NEWS_ONLY", "").split(",") if w.strip()]   # 제목·출처에 이 낱말이 있는 것만

    def news_fetch(code):
        items = ctx["news"](code)
        return [n for n in items if any(w in n["title"] or w in n.get("source", "") for w in only)] if only else items
    ipo = True if _env_on("EVENT_IPO", "0") else None
    # 2026-12-31 사용자 결정: 기본은 배당금 입금 알림만. 나머지는 .env 로 켬(EVENT_SCHEDULE/EVENT_STATUS/EVENT_RIGHTS=1)
    sched_on = _env_on("EVENT_SCHEDULE", "0")
    status_on = _env_on("EVENT_STATUS", "0")
    rights_on = _env_on("EVENT_RIGHTS", "0")

    def codes():
        held = [c for c in (ctx["held"]() if ctx.get("held") else []) if len(c) == 6]
        watch = [c for c in (ctx["watch"]() if ctx.get("watch") else []) if len(c) == 6 and c.isalnum()]
        return held, watch, (ctx["names"]() if ctx.get("names") else {})

    def loop():
        status["running"] = True
        print("[이벤트알림] 종목 이벤트 알림 켜짐 (" + ("공시·뉴스·" if news_on else "") + ("일정·" if sched_on else "") + ("상태·" if status_on else "") + ("권리·" if rights_on else "") + "배당 입금)", flush=True)   # 뉴스는 EVENT_NEWS=1 일 때만 표시
        due = {"news": time.time() + 20, "schedule": time.time() + 60, "kb": time.time() + 30}
        while True:
            now = time.time()
            try:
                held, watch, names = codes()
                if now >= due["news"]:
                    if ctx.get("news") and news_on:
                        _guard("뉴스", lambda: scan_news(store, held, watch, names, news_fetch, send, include_watch=include_watch))
                    if ctx.get("tags") and status_on:
                        _guard("상태", lambda: scan_status(store, held, watch, names, ctx["tags"], send))
                    due["news"] = time.time() + NEWS_SEC
                if now >= due["schedule"] and ctx.get("events") and sched_on:
                    _guard("일정", lambda: scan_schedule(store, held, watch, names, ctx["events"], send, days=days, ipo=ipo))
                    due["schedule"] = time.time() + SCHEDULE_SEC
                if now >= due["kb"] and ctx.get("deposits"):
                    _guard("KB", lambda: scan_kb(store, ctx["rights"] if rights_on else None, ctx["deposits"], send))
                    due["kb"] = time.time() + KB_SEC
            except Exception as e:
                print(f"[이벤트알림] 오류: {type(e).__name__}: {e}", flush=True)
            time.sleep(30)

    threading.Thread(target=loop, daemon=True, name="event-notifier").start()
    return True
