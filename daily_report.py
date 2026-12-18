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
                r["chg"], r["day"] = chg, h["qty"] * chg
                r["rate"] = chg / (price - chg) * 100 if price - chg else 0.0
                r["val"] = h["qty"] * price if not r["val"] else r["val"]
                pnl += r["day"]
                base += h["qty"] * (price - chg)
            rows.append(r)
        if not rows:
            continue
        rows.sort(key=lambda r: (r["day"] is None, -(r["day"] or 0)))   # 손익 큰 순, 시세 없는 종목은 맨 아래
        out.append({**{k: v for k, v in acc.items() if k != "holdings"}, "day_pnl": pnl, "base": base,
                    "day_rate": pnl / base * 100 if base > 0 else 0.0, "rows": rows})
    return out


def build_message(accounts, quotes, errors=None, stamp=""):
    """텔레그램 짧은 요약: 계좌별 오늘 손익 + 최고·최저 종목 (종목별 상세는 첨부 PDF). 보유가 없으면 None"""
    an = analyze(accounts, quotes)
    if not an:
        return None
    lines = [f"장 마감 수익률 · {stamp}" if stamp else "장 마감 수익률", ""]
    if len(an) > 1:
        pnl, base = sum(a["day_pnl"] for a in an), sum(a["base"] for a in an)
        lines += [f"전체: {_sgn(pnl)}원 ({_sgn(pnl / base * 100 if base > 0 else 0.0, '%', 2)})", ""]
    for a in an:   # 계좌마다: 오늘 손익 줄 + 총수익률 줄 (한 줄에 이어 쓰면 폰에서 줄이 꺾여 지저분함)
        lines.append(f"{a['name']}: {_sgn(a['day_pnl'])}원 ({_sgn(a['day_rate'], '%', 2)})")
        if a.get("cost") and a.get("rate") is not None:
            lines.append(f"  총수익률 {_sgn(a['rate'], '%', 1)}")
        lines.append("")
    byc = {}   # 같은 종목은 계좌를 합쳐서 최고·최저를 고름
    for a in an:
        for r in a["rows"]:
            if r["day"] is not None:
                c = byc.setdefault(r["code"], {"name": r["name"], "day": 0.0, "rate": r["rate"]})
                c["day"] += r["day"]
    if byc:
        best, worst = max(byc.values(), key=lambda c: c["day"]), min(byc.values(), key=lambda c: c["day"])
        lines += [f"▲ 최고 {best['name']}", f"   {_sgn(best['day'])}원 ({_sgn(best['rate'], '%', 2)})"]
        if worst is not best:
            lines += [f"▼ 최저 {worst['name']}", f"   {_sgn(worst['day'])}원 ({_sgn(worst['rate'], '%', 2)})"]
        lines.append("")
    lines.append("종목별 상세는 첨부 PDF를 확인하세요.")
    tail = "\n".join(f"※ {e['name']} 조회 실패" for e in (errors or []))
    return "\n".join(lines) + ("\n" + tail if tail else "") + "\n\n※ 전일 종가 대비 기준\n※ 오늘 새로 산 종목은 실제 손익과 다를 수 있어요."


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


def run_once(fetch_balance, quote_fn, send_fn, state_path, now=None, trade_day=True, pdf_fn=None, doc_fn=None):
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
    _write_state(state_path, time.strftime("%Y%m%d", k))   # 요약을 보냈으면 오늘 몫은 끝 (PDF 실패는 다시 시도하지 않고 로그만)
    if pdf_fn and doc_fn:
        try:
            path = pdf_fn(bal, quotes, time.strftime("%m/%d %H:%M", k))
            if path:
                try:
                    doc_fn(path, "장 마감 수익률 상세")
                finally:
                    try:
                        os.remove(path)
                    except OSError:
                        pass
        except Exception as e:
            print(f"[일일리포트] PDF 전송 실패(요약은 보냄): {type(e).__name__}: {e}", flush=True)
    return True


def start(fetch_balance, quote_fn, send_fn, state_path, trade_day_fn=None, pdf_fn=None, doc_fn=None):
    def loop():
        print("[일일리포트] 켜짐 (평일 %02d:%02d 이후 하루 한 번, 계좌별·종목별 오늘 수익률)" % REPORT_HM, flush=True)
        wait = 60
        while True:
            time.sleep(wait)
            wait = 60
            try:
                if run_once(fetch_balance, quote_fn, send_fn, state_path, trade_day=(trade_day_fn() if trade_day_fn else True), pdf_fn=pdf_fn, doc_fn=doc_fn):
                    print("[일일리포트] 텔레그램으로 보냈어요", flush=True)
            except Exception as e:
                print(f"[일일리포트] 실패: {type(e).__name__}: {e}", flush=True)
                wait = RETRY_SEC

    threading.Thread(target=loop, daemon=True, name="daily-report").start()
