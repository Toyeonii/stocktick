"""장 마감 일일 수익률 텔레그램 리포트: 평일 15:40 이후 하루 한 번, 계좌별·종목별 '오늘 손익(전일 종가 대비)'을 텔레그램으로 보냄.
  텔레그램 본문은 짧은 요약, 종목별 상세는 PDF(report_pdf.py)로 첨부. PDF를 못 만들어도(글꼴·라이브러리 없음 등) 요약은 감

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


def analyze(accounts, quotes):
    """계좌별 오늘 손익 계산(텍스트 요약·PDF 공용). 시세 없는 종목은 day=None.
    -> [{name, day_pnl, day_rate, base, rows:[{code,name,qty,avg,price,chg,rate,day,val,pnl,total_rate}], 계좌 합계 키는 그대로}]"""
    out = []
    for acc in accounts:
        rows, pnl, base = [], 0.0, 0.0
        for h in acc.get("holdings") or []:
            q = quotes.get(h["code"]) or {}
            price, chg = q.get("price"), q.get("change")
            r = {"code": h["code"], "name": h["name"], "qty": h["qty"], "avg": h.get("avg") or 0, "price": price or h.get("price") or 0,
                 "chg": None, "rate": None, "day": None, "val": h.get("val") or 0, "pnl": h.get("pnl"),
                 "total_rate": h.get("rate") if h.get("avg") and h.get("rate") is not None else None}
            if price and chg is not None:
                prev = price - chg                                   # 전일 종가
                if h.get("val") and h["qty"] > 0:
                    # KB 평가금액은 KB의 평가 기준가(정규장 종가)로 계산돼 시세(애프터 포함)와 다를 수 있음 ->
                    # 현재가·전일대비·오늘 손익을 평가금액과 같은 기준으로 맞춤 (표의 수량×현재가 = 평가금액)
                    kbp = h["val"] / h["qty"]
                    chg = kbp - prev
                    r["price"], r["chg"], r["day"] = kbp, chg, h["val"] - h["qty"] * prev
                else:
                    r["chg"], r["day"] = chg, h["qty"] * chg
                    r["val"] = h["qty"] * price
                r["rate"] = chg / prev * 100 if prev else 0.0
                pnl += r["day"]
                base += h["qty"] * prev
            rows.append(r)
        if not rows:
            continue
        rows.sort(key=lambda r: (r["day"] is None, -(r["day"] or 0)))   # 손익 큰 순, 시세 없는 종목은 맨 아래
        out.append({**{k: v for k, v in acc.items() if k != "holdings"}, "day_pnl": pnl, "base": base,
                    "day_rate": pnl / base * 100 if base > 0 else 0.0, "rows": rows})
    return out


def _won(v):
    return f"{v:,.0f}"


def _mark(v):
    """손익 부호 표시: 상승 빨간 삼각형(🔺), 하락 파란 아래 삼각형(🔽 — 🔻는 빨강이라 못 씀), 보합 ➖"""
    return "🔺" if v > 0 else "🔽" if v < 0 else "➖"


def _pl(pnl, rate):
    return f"{_mark(pnl)} {_sgn(pnl)}원 ({_sgn(rate, '%', 2)})"


def summary(accounts, quotes, errors=None, stamp="", coin=None):
    """텍스트 요약·이미지 카드 공용 요약 값 -> {stamp, groups:[{name, pnl, rate, total, total_pnl, sub}], best, worst, errors:[계좌 이름]}. 보유가 없으면 None
    coin = 업비트 잔고(upbit_client.get_balance 결과, 없으면 None): 있으면 전체 손익에 코인 24h 손익을 더하고, 코인 그룹과 전체 총자산 줄을 더함 (글자 요약에는 안 나옴)"""
    an = analyze(accounts, quotes)
    if not an:
        return None
    hs = (coin or {}).get("holdings") or []
    d24 = sum(h["val"] - h["val"] / (1 + (h.get("day_rate") or 0) / 100) for h in hs)   # 코인 24시간 손익 (업비트는 전일 종가 개념이 없음)
    cv = sum(h["val"] for h in hs)
    groups = []
    if len(an) > 1 or hs:   # 전체 = 국내 주식 오늘 손익(전일 종가 대비) + 코인 24시간 손익
        pnl, base = sum(a["day_pnl"] for a in an) + d24, sum(a["base"] for a in an) + (cv - d24 if hs else 0)
        groups.append({"name": "전체", "pnl": pnl, "rate": pnl / base * 100 if base > 0 else 0.0, "total": None})
    for a in an:
        groups.append({"name": a["name"], "pnl": a["day_pnl"], "rate": a["day_rate"],
                       "total": a["rate"] if a.get("cost") and a.get("rate") is not None else None,
                       "total_pnl": a.get("pnl") if a.get("cost") and a.get("rate") is not None else None})   # KB 평가손익(총수익금)
    stock_total = sum(a.get("total") or 0 for a in an)
    coin_total = (coin or {}).get("total") or 0
    if groups and groups[0]["name"] == "전체" and (stock_total > 0 or coin_total > 0):   # 전체 카드 아래 줄: 총자산 (주식 계좌 + 코인)
        sub = f"총자산 {_won(stock_total + coin_total)}원"
        if stock_total > 0 and coin_total > 0:
            sub += f" (주식 {_won(stock_total)} · 코인 {_won(coin_total)})"
        groups[0]["sub"] = sub
    if hs:
        groups.append({"name": "코인 (업비트) · 24시간", "pnl": d24, "rate": d24 / (cv - d24) * 100 if cv - d24 > 0 else 0.0,
                       "total": coin.get("rate") or 0.0, "total_pnl": coin.get("pnl") or 0.0})
    byc = {}   # 같은 종목은 계좌를 합쳐서 최고·최저를 고름
    for a in an:
        for r in a["rows"]:
            if r["day"] is not None:
                c = byc.setdefault(r["code"], {"name": r["name"], "pnl": 0.0, "rate": r["rate"], "qty": 0})
                c["pnl"] += r["day"]
                c["qty"] += r["qty"]   # 카드 설명용: 오늘 손익 = 주당 변동 × 보유 수량(계좌 합산)
    best = worst = None
    if byc:
        best, worst = max(byc.values(), key=lambda c: c["pnl"]), min(byc.values(), key=lambda c: c["pnl"])
        if worst is best:
            worst = None
    return {"stamp": stamp, "groups": groups, "best": best, "worst": worst, "errors": [e["name"] for e in (errors or [])]}


def build_message(accounts, quotes, errors=None, stamp=""):
    """텔레그램 짧은 요약(폰 한 화면): 전체·계좌별 오늘 손익 + 최고·최저 종목 (종목별 상세는 첨부 PDF).
    이름 줄 + 손익 줄 두 줄씩(폰 텔레그램은 한 줄이 약 20자라 이어 쓰면 꺾임). 보유가 없으면 None"""
    sm = summary(accounts, quotes, errors, stamp)
    if not sm:
        return None
    lines = [f"📊 장 마감 {stamp}".rstrip(), ""]
    for g in sm["groups"]:
        lines += [g["name"], _pl(g["pnl"], g["rate"])]
        if g["total"] is not None:
            lines.append(f"   총수익률 {_sgn(g['total'], '%', 1)}")
        lines.append("")
    for label, c in (("최고", sm["best"]), ("최저", sm["worst"])):
        if c:
            lines += [f"{label} {c['name']}", _pl(c["pnl"], c["rate"])]
    if sm["best"]:
        lines.append("")
    lines.append("상세는 첨부 PDF 참고")
    lines += [f"※ {n} 조회 실패" for n in sm["errors"]]
    lines += ["※ 전일 종가 대비", "※ 오늘 산 종목은 실제와 다를 수 있음"]
    return "\n".join(lines)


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


def card_caption(sm):
    """이미지 아래 한 줄 (폰 알림 미리보기에 보이는 글자)"""
    g = sm["groups"][0]
    return f"장 마감 {sm.get('stamp') or ''} · {g['name']} {_sgn(g['pnl'])}원 ({_sgn(g['rate'], '%', 2)})".strip()


def run_once(fetch_balance, quote_fn, send_fn, state_path, now=None, trade_day=True, pdf_fn=None, doc_fn=None, card_fn=None, photo_fn=None, coin_fn=None):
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
    sent = False
    if card_fn and photo_fn:   # 이미지 카드(삼각형을 빨강·파랑으로 직접 그림) 우선, 못 만들거나 못 보내면 글자 요약
        try:
            coin = None
            if coin_fn:   # 코인 조회가 실패해도 카드는 코인 없이 보냄
                try:
                    coin = coin_fn()
                except Exception as e:
                    print(f"[일일리포트] 코인 조회 실패(카드에서 빠짐): {type(e).__name__}: {e}", flush=True)
            sm = summary(bal.get("accounts", []), quotes, bal.get("errors"), time.strftime("%m/%d %H:%M", k), coin)
            photo_fn(card_fn(sm), card_caption(sm))
            sent = True
        except Exception as e:
            print(f"[일일리포트] 이미지 카드 실패(글자 요약으로 보냄): {type(e).__name__}: {e}", flush=True)
    if not sent:
        send_fn(text)
    _write_state(state_path, time.strftime("%Y%m%d", k))   # 요약을 보냈으면 오늘 몫은 끝 (PDF 실패는 다시 시도하지 않고 로그만)
    if pdf_fn and doc_fn:
        try:
            path = pdf_fn(bal, quotes, time.strftime("%m/%d %H:%M", k))
            if path:
                doc_fn(path, "장 마감 수익률 상세")   # 파일은 서버에 남김(reports 폴더, 오래된 것은 app.py가 정리)
        except Exception as e:
            print(f"[일일리포트] PDF 전송 실패(요약은 보냄): {type(e).__name__}: {e}", flush=True)
    return True


def start(fetch_balance, quote_fn, send_fn, state_path, trade_day_fn=None, pdf_fn=None, doc_fn=None, card_fn=None, photo_fn=None, coin_fn=None):
    def loop():
        print("[일일리포트] 켜짐 (평일 %02d:%02d 이후 하루 한 번, 계좌별·종목별 오늘 수익률)" % REPORT_HM, flush=True)
        wait = 60
        while True:
            time.sleep(wait)
            wait = 60
            try:
                if run_once(fetch_balance, quote_fn, send_fn, state_path, trade_day=(trade_day_fn() if trade_day_fn else True), pdf_fn=pdf_fn, doc_fn=doc_fn, card_fn=card_fn, photo_fn=photo_fn, coin_fn=coin_fn):
                    print("[일일리포트] 텔레그램으로 보냈어요", flush=True)
            except Exception as e:
                print(f"[일일리포트] 실패: {type(e).__name__}: {e}", flush=True)
                wait = RETRY_SEC

    threading.Thread(target=loop, daemon=True, name="daily-report").start()
