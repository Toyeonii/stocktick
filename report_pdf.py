"""장 마감 일일 리포트 PDF (A4 가로). 텔레그램 요약 메시지에 첨부해서 보냄.

- 라이브러리: fpdf2 (그래프도 직접 그려서 matplotlib 불필요). 한글 글꼴 파일(.ttf)이 있어야 함:
  .env의 REPORT_FONT, 또는 Windows 맑은 고딕 / 리눅스 나눔고딕·Noto CJK 를 순서대로 찾음. 못 찾으면 RuntimeError (호출한 쪽이 요약만 보냄)
- 만드는 것은 render(path, data) 하나. data는 daily_report.analyze() 결과 + 부가 정보(코인·자산 추이·52주·주문·메모)
- 색은 한국식: 상승 빨강, 하락 파랑
"""
import logging
import os

logging.getLogger("fontTools").setLevel(logging.ERROR)   # 글꼴 일부만 넣을 때 나오는 경고 숨김

UP = (214, 48, 49)
DN = (37, 99, 235)
INK = (30, 34, 40)
MUTED = (110, 118, 130)
LINE = (220, 224, 230)
HEAD_BG = (240, 243, 247)
CARD_BG = (246, 248, 251)
ACCENT = (52, 73, 94)

FONT_CANDIDATES = [
    ("C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/malgunbd.ttf"),
    ("/usr/share/fonts/truetype/nanum/NanumGothic.ttf", "/usr/share/fonts/truetype/nanum/NanumGothicBold.ttf"),
    ("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc"),
    ("/Library/Fonts/AppleGothic.ttf", "/Library/Fonts/AppleGothic.ttf"),
]


def find_font():
    env = os.environ.get("REPORT_FONT", "").strip()
    cands = ([(env, env.replace(".ttf", "bd.ttf"))] if env else []) + FONT_CANDIDATES
    for reg, bold in cands:
        if os.path.isfile(reg):
            return reg, (bold if os.path.isfile(bold) else reg)
    raise RuntimeError("PDF용 한글 글꼴을 못 찾았어요 (.env의 REPORT_FONT에 .ttf 경로를 적으세요)")


def _won(v):
    return f"{v:,.0f}"


def _sgn(v, unit="", dec=0):
    s = f"{abs(v):,.{dec}f}{unit}"
    return ("+" if v > 0 else "-" if v < 0 else "") + s


def _col(v):
    return UP if v > 0 else DN if v < 0 else INK


def _price(v):
    return f"{v:,.0f}" if v >= 100 else f"{v:,.4f}".rstrip("0").rstrip(".")


class _Doc:
    def __init__(self, stamp):
        from fpdf import FPDF
        reg, bold = find_font()
        self.stamp = stamp

        class P(FPDF):
            def footer(self_):
                self_.set_y(-9)
                self_.set_font("K", "", 8)
                self_.set_text_color(*MUTED)
                self_.cell(0, 5, f"StockTick · {stamp} · {self_.page_no()}쪽", align="C")

        self.p = P(orientation="L", unit="mm", format="A4")
        self.p.add_font("K", "", reg)
        self.p.add_font("K", "B", bold)
        self.p.set_auto_page_break(False)
        self.p.set_margins(12, 12, 12)
        self.w = 297 - 24      # 본문 폭
        self.bottom = 210 - 14

    # --- 기본 도구 ---
    def font(self, size=9, bold=False, color=INK):
        self.p.set_font("K", "B" if bold else "", size)
        self.p.set_text_color(*color)

    def fit(self, text, w):
        text = str(text)
        while len(text) > 1 and self.p.get_string_width(text) > w - 1.5:
            text = text[:-1]
        return text

    def page(self, title=None, sub=None):
        self.p.add_page()
        self.p.set_xy(12, 12)
        if title:
            self.font(15, True, ACCENT)
            self.p.cell(0, 8, title)
            if sub:
                self.font(9, False, MUTED)
                self.p.set_xy(12, 20)
                self.p.cell(0, 5, sub)
            self.p.set_y(28)
            self.p.set_draw_color(*LINE)
            self.p.line(12, 27, 285, 27)
            self.p.set_y(30)

    def h2(self, text):
        if self.p.get_y() + 14 > self.bottom:
            self.page()
        self.p.set_x(12)
        self.font(11, True, ACCENT)
        self.p.cell(0, 7, text)
        self.p.ln(8)

    def note(self, text, h=5):
        self.p.set_x(12)
        self.font(8.5, False, MUTED)
        self.p.multi_cell(self.w, h, text)

    def table(self, cols, rows, row_h=6.2, title=None):
        """cols: [(제목, 폭mm, 정렬 L/R/C)], rows: [[(텍스트, 색 또는 None, 굵게?), ...]]. 페이지가 넘치면 머리글을 다시 그림"""
        p = self.p

        def head():
            p.set_x(12)
            p.set_fill_color(*HEAD_BG)
            self.font(8.5, True, MUTED)
            for t, w, a in cols:
                p.cell(w, row_h, self.fit(t, w), align=a, fill=True)
            p.ln(row_h)

        if p.get_y() + row_h * 2 > self.bottom:
            self.page()
        head()
        for i, r in enumerate(rows):
            if p.get_y() + row_h > self.bottom:
                self.page()
                head()
            p.set_x(12)
            if i % 2:
                p.set_fill_color(250, 251, 253)
            for (t, w, a), cell in zip(cols, r):
                txt, color, bold = (list(cell) + [None, False])[:3] if isinstance(cell, (list, tuple)) else (cell, None, False)
                self.font(8.8, bool(bold), color or INK)
                p.cell(w, row_h, self.fit(txt, w), align=a, fill=bool(i % 2))
            p.ln(row_h)
        p.set_draw_color(*LINE)
        p.line(12, p.get_y(), 12 + sum(c[1] for c in cols), p.get_y())
        p.ln(3)

    def cards(self, items):
        """items: [(라벨, 값, 색 또는 None, 보조문구)] 가로로 나란히"""
        p = self.p
        n = len(items)
        gap = 4
        w = (self.w - gap * (n - 1)) / n
        y = p.get_y()
        for i, (label, val, color, sub) in enumerate(items):
            x = 12 + i * (w + gap)
            p.set_fill_color(*CARD_BG)
            p.rect(x, y, w, 24, style="F")
            p.set_xy(x + 3, y + 2.5)
            self.font(8.5, False, MUTED)
            p.cell(w - 6, 5, label)
            p.set_xy(x + 3, y + 8.5)
            self.font(15, True, color or INK)
            p.cell(w - 6, 8, self.fit(val, w - 6))
            if sub:
                p.set_xy(x + 3, y + 17.5)
                self.font(8.5, False, color or MUTED)
                p.cell(w - 6, 5, self.fit(sub, w - 6))
        p.set_y(y + 28)

    # --- 그래프 ---
    def hbars(self, x, y, w, items, label_w=40, row_h=6.5, zero_center=False, fmt=None):
        """가로 막대. items: [(이름, 값, 색)]. zero_center면 0을 가운데 두고 양·음 막대"""
        p = self.p
        if not items:
            return y
        vmax = max(abs(v) for _, v, _ in items) or 1
        bw = w - label_w - 26
        zero = x + label_w + (bw / 2 if zero_center else 0)
        half = (bw / 2 if zero_center else bw)
        for i, (name, v, color) in enumerate(items):
            yy = y + i * row_h
            self.font(8.5)
            p.set_xy(x, yy)
            p.cell(label_w - 1, row_h, self.fit(name, label_w - 1))
            ln = abs(v) / vmax * half
            p.set_fill_color(*color)
            if v >= 0:
                p.rect(zero, yy + 1.2, max(ln, 0.3), row_h - 2.4, style="F")
                tx = zero + ln + 1
            else:
                p.rect(zero - ln, yy + 1.2, max(ln, 0.3), row_h - 2.4, style="F")
                tx = zero + 1
            p.set_xy(tx, yy)
            self.font(8, False, color)
            if v >= 0 or not zero_center:
                p.cell(26, row_h, fmt(v) if fmt else _won(v))
            else:
                p.set_xy(zero - ln - 25, yy)
                p.cell(24, row_h, fmt(v) if fmt else _won(v), align="R")
        if zero_center:
            p.set_draw_color(*MUTED)
            p.line(zero, y, zero, y + len(items) * row_h)
        return y + len(items) * row_h

    def line_chart(self, x, y, w, h, pts, labels):
        """pts: [값...] 오래된 순. 꺾은선 + 최소·최대 눈금"""
        p = self.p
        lo, hi = min(pts), max(pts)
        if hi == lo:
            hi, lo = hi + 1, lo - 1
        pad = (hi - lo) * 0.1
        lo, hi = lo - pad, hi + pad
        gx, gw = x + 30, w - 34
        p.set_draw_color(*LINE)
        p.set_line_width(0.2)
        for k in range(5):
            yy = y + h * k / 4
            p.line(gx, yy, gx + gw, yy)
            self.font(7.5, False, MUTED)
            p.set_xy(x, yy - 2.5)
            p.cell(28, 5, _won(hi - (hi - lo) * k / 4), align="R")
        n = len(pts)
        xy = [(gx + (gw * i / (n - 1) if n > 1 else 0), y + h - (v - lo) / (hi - lo) * h) for i, v in enumerate(pts)]
        color = UP if pts[-1] >= pts[0] else DN
        p.set_draw_color(*color)
        p.set_line_width(0.7)
        for a, b in zip(xy, xy[1:]):
            p.line(a[0], a[1], b[0], b[1])
        p.set_fill_color(*color)
        for px, py in xy:
            p.ellipse(px - 0.9, py - 0.9, 1.8, 1.8, style="F")
        p.set_line_width(0.2)
        step = max(1, n // 8)
        self.font(7.5, False, MUTED)
        for i in range(0, n, step):
            p.set_xy(xy[i][0] - 9, y + h + 1)
            p.cell(18, 4, labels[i], align="C")
        return y + h + 7


def _label_date(d):
    d = str(d)
    return f"{d[4:6]}/{d[6:8]}" if len(d) == 8 else d


def render(path, data):
    """data: {stamp, accounts(analyze 결과), coin, history, w52, orders, notes, errors} -> PDF 파일 경로"""
    d = _Doc(data.get("stamp", ""))
    p = d.p
    accs = data.get("accounts") or []
    coin = data.get("coin")
    errors = data.get("errors") or []

    # ── 1쪽: 전체 요약 ──
    d.page("장 마감 수익률 리포트", f"{data.get('stamp', '')} 기준 · 전일 종가 대비 · 국내 주식 중심")
    day = sum(a["day_pnl"] for a in accs)
    base = sum(a["base"] for a in accs)
    total = sum(a.get("total") or 0 for a in accs) + (coin["total"] if coin else 0)
    pnl_sum = sum(a.get("pnl") or 0 for a in accs)
    cost_sum = sum(a.get("cost") or 0 for a in accs)
    items = [("총자산 (주식 계좌 + 코인)", f"{_won(total)}원", None, f"주식 {_won(sum(a.get('total') or 0 for a in accs))}원" + (f" · 코인 {_won(coin['total'])}원" if coin else "")),
             ("오늘 손익 (국내 주식)", f"{_sgn(day)}원", _col(day), f"{_sgn(day / base * 100 if base > 0 else 0.0, '%', 2)} (전일 종가 대비)"),
             ("주식 총 평가손익", f"{_sgn(pnl_sum)}원", _col(pnl_sum), f"{_sgn(pnl_sum / cost_sum * 100 if cost_sum > 0 else 0.0, '%', 2)} (매입 {_won(cost_sum)}원)")]
    if coin:
        items.append(("코인 평가손익", f"{_sgn(coin.get('pnl') or 0)}원", _col(coin.get("pnl") or 0), f"{_sgn(coin.get('rate') or 0, '%', 2)} (업비트)"))
    d.cards(items)

    d.h2("계좌별 요약")
    cols = [("계좌", 38, "L"), ("총자산", 32, "R"), ("주식 평가", 32, "R"), ("예수금(D+2)", 30, "R"), ("매입금액", 32, "R"),
            ("평가손익", 30, "R"), ("총수익률", 22, "R"), ("오늘 손익", 30, "R"), ("오늘 %", 22, "R")]
    rows = []
    for a in accs:
        rows.append([(a["name"], None, True), _won(a.get("total") or 0), _won(a.get("stock_val") or 0), _won(a.get("cash_d2") or 0), _won(a.get("cost") or 0),
                     (_sgn(a.get("pnl") or 0), _col(a.get("pnl") or 0)), (_sgn(a.get("rate") or 0, "%", 2), _col(a.get("rate") or 0)),
                     (_sgn(a["day_pnl"]), _col(a["day_pnl"]), True), (_sgn(a["day_rate"], "%", 2), _col(a["day_rate"]))])
    d.table(cols, rows)

    # 자산 구성 막대
    parts = [(a["name"], a.get("total") or 0) for a in accs] + ([("코인(업비트)", coin["total"])] if coin else [])
    parts = [(n, v) for n, v in parts if v > 0]
    if len(parts) >= 1 and sum(v for _, v in parts) > 0:
        d.h2("자산 구성")
        palette = [(52, 73, 94), (46, 134, 171), (241, 143, 1), (88, 129, 87), (162, 59, 114)]
        tot = sum(v for _, v in parts)
        x, y = 12, p.get_y() + 1
        for i, (n, v) in enumerate(parts):
            w = d.w * v / tot
            p.set_fill_color(*palette[i % len(palette)])
            p.rect(x, y, w, 9, style="F")
            x += w
        y += 12
        x = 12
        for i, (n, v) in enumerate(parts):
            p.set_fill_color(*palette[i % len(palette)])
            p.rect(x, y + 1.2, 3, 3, style="F")
            d.font(8.5)
            p.set_xy(x + 4, y)
            t = f"{n} {_won(v)}원 ({v / tot * 100:.1f}%)"
            p.cell(p.get_string_width(t) + 2, 5.2, t)
            x += p.get_string_width(t) + 12
        p.set_y(y + 9)
    notes = list(data.get("notes") or []) + [f"※ {e['name']} 조회 실패" for e in errors]
    if notes:
        d.h2("메모")
        for n in notes:
            d.note("· " + n)
    d.note("오늘 손익 = 평가금액 − 수량 × 전일 종가 (평가금액·현재가는 KB가 평가에 쓰는 가격 기준이라 시간외 가격과 다를 수 있어요). 오늘 새로 산 종목은 실제 손익과 다를 수 있어요. 총수익률·평가손익은 KB증권이 준 값(KB 앱과 같음).")

    # ── 계좌별: 종목 표 + 그래프 ──
    for a in accs:
        sv = a.get("stock_val") or sum(r["val"] for r in a["rows"]) or 1
        d.page(f"{a['name']}", f"총자산 {_won(a.get('total') or 0)}원 · 주식 평가 {_won(sv)}원 · 오늘 {_sgn(a['day_pnl'])}원 ({_sgn(a['day_rate'], '%', 2)}) · 총 {_sgn(a.get('rate') or 0, '%', 2)}")
        cols = [("종목", 40, "L"), ("수량", 16, "R"), ("평단", 22, "R"), ("현재가", 22, "R"), ("전일대비", 22, "R"), ("등락률", 18, "R"),
                ("오늘 손익", 26, "R"), ("평가금액", 28, "R"), ("평가손익", 26, "R"), ("총수익률", 20, "R"), ("비중", 14, "R")]
        rows = []
        for r in a["rows"]:
            w = r["val"] / sv * 100 if sv else 0
            rows.append([(r["name"], None, True), f"{r['qty']:,}", _price(r["avg"]) if r["avg"] else "-", _price(r["price"]) if r["price"] else "-",
                         (_sgn(r["chg"]), _col(r["chg"])) if r["chg"] is not None else "-", (_sgn(r["rate"], "%", 2), _col(r["rate"])) if r["rate"] is not None else "-",
                         (_sgn(r["day"]), _col(r["day"]), True) if r["day"] is not None else "시세 없음",
                         _won(r["val"]), (_sgn(r["pnl"]), _col(r["pnl"])) if r["pnl"] is not None else "-",
                         (_sgn(r["total_rate"], "%", 1), _col(r["total_rate"])) if r["total_rate"] is not None else "-", f"{w:.1f}%"])
        d.table(cols, rows, row_h=6.6)
        # 그래프 (표 아래 공간이 모자라면 새 쪽)
        n = len(a["rows"])
        need = 12 + n * 6.5
        if p.get_y() + need > d.bottom:
            d.page(f"{a['name']} · 그래프")
        y0 = p.get_y()
        d.font(10.5, True, ACCENT)
        p.set_xy(12, y0)
        p.cell(130, 6, "종목별 오늘 손익 (원)")
        p.set_xy(152, y0)
        p.cell(130, 6, "종목 비중 (평가금액 기준)")
        y = y0 + 8
        d.hbars(12, y, 134, [(r["name"], r["day"], _col(r["day"])) for r in a["rows"] if r["day"] is not None], zero_center=True, fmt=lambda v: _sgn(v))
        d.hbars(152, y, 133, [(r["name"], r["val"] / sv * 100, (52, 73, 94)) for r in sorted(a["rows"], key=lambda r: -r["val"])], fmt=lambda v: f"{v:.1f}%")

    # ── 52주 위치 ──
    w52 = data.get("w52") or {}
    seen, w_rows = set(), []
    for a in accs:
        for r in a["rows"]:
            m = w52.get(r["code"])
            if r["code"] in seen or not m or not m.get("high") or not m.get("low") or not r["price"]:
                continue
            seen.add(r["code"])
            span = m["high"] - m["low"]
            pos = (r["price"] - m["low"]) / span * 100 if span > 0 else 50.0
            w_rows.append((pos, r, m))
    if w_rows:
        d.page("52주 위치", "52주 최저~최고 구간에서 현재가가 어디에 있는지 (100%에 가까울수록 고점권)")
        cols = [("종목", 40, "L"), ("현재가", 24, "R"), ("52주 최저", 24, "R"), ("52주 최고", 24, "R"), ("위치", 70, "L"), ("위치%", 16, "R"), ("최고 대비", 20, "R"), ("비고", 30, "L")]
        w_rows.sort(key=lambda t: -t[0])
        p.set_y(p.get_y() + 1)
        # 표 + 막대는 행마다 직접 그림
        head_y = p.get_y()
        p.set_x(12)
        p.set_fill_color(*HEAD_BG)
        d.font(8.5, True, MUTED)
        for t, w, al in cols:
            p.cell(w, 6.4, t, align=al, fill=True)
        p.ln(6.4)
        for pos, r, m in w_rows:
            if p.get_y() + 6.6 > d.bottom:
                d.page("52주 위치 (이어서)")
            y = p.get_y()
            x = 12
            vals = [(r["name"], "L", True, None), (_price(r["price"]), "R", False, None), (_price(m["low"]), "R", False, DN), (_price(m["high"]), "R", False, UP)]
            for (t, w, al), (txt, al2, b, c) in zip(cols[:4], vals):
                d.font(8.8, b, c or INK)
                p.set_xy(x, y)
                p.cell(w, 6.6, d.fit(txt, w), align=al2)
                x += w
            bx, bw = x + 2, 66
            p.set_fill_color(*LINE)
            p.rect(bx, y + 2.6, bw, 1.6, style="F")
            p.set_fill_color(*(UP if pos >= 50 else DN))
            p.ellipse(bx + bw * min(max(pos, 0), 100) / 100 - 1.4, y + 1.9, 2.8, 3, style="F")
            x += 70
            from_high = (r["price"] / m["high"] - 1) * 100 if m["high"] else 0
            flag = "고점권" if pos >= 90 else "저점권" if pos <= 10 else ""
            d.font(8.8, False, INK)
            p.set_xy(x, y)
            p.cell(16, 6.6, f"{min(max(pos, 0), 100):.0f}%", align="R")
            d.font(8.8, False, _col(from_high))
            p.cell(20, 6.6, _sgn(from_high, "%", 1), align="R")
            d.font(8.8, True, UP if flag == "고점권" else DN)
            p.cell(30, 6.6, "  " + flag)
            p.set_y(y + 6.6)

    # ── 자산 추이 ──
    hist = [h for h in (data.get("history") or []) if h.get("total")][-60:]
    d.page("자산 추이", "KB 주식 + 업비트 코인 합계 (매일 20:10 이후 자동 기록된 값)")
    if len(hist) >= 2:
        y = p.get_y() + 2
        yend = d.line_chart(12, y, d.w, 85, [h["total"] for h in hist], [_label_date(h["date"]) for h in hist])
        p.set_y(yend + 3)
        first, last = hist[0], hist[-1]
        chg = last["total"] - first["total"]
        d.h2("기간 변화")
        d.table([("항목", 50, "L"), ("값", 50, "R")],
                [["기간", f"{_label_date(first['date'])} ~ {_label_date(last['date'])} ({len(hist)}일 기록)"],
                 ["시작 총자산", _won(first["total"]) + "원"], ["최근 총자산", _won(last["total"]) + "원"],
                 ["변화", (_sgn(chg) + "원", _col(chg), True)],
                 ["최고 / 최저", f"{_won(max(h['total'] for h in hist))} / {_won(min(h['total'] for h in hist))}"]])
    else:
        d.note("기록이 2일 미만이라 그래프를 그리지 않았어요. (앱에서 전체 자산 창을 열거나 서버를 켜 둔 채 20:10이 지나면 하루 한 번 기록돼요.)")

    # ── 코인 ──
    if coin and coin.get("holdings"):
        hs = coin["holdings"]
        cv = sum(h["val"] for h in hs) or 1
        d24 = [h["val"] - h["val"] / (1 + (h.get("day_rate") or 0) / 100) for h in hs]   # 24h 손익 = 평가금액 − 24시간 전 평가금액
        d.page("코인 (업비트)", f"평가금액 {_won(coin['total'])}원 · 원화 {_won(coin.get('cash') or 0)}원 · 평가손익 {_sgn(coin.get('pnl') or 0)}원 ({_sgn(coin.get('rate') or 0, '%', 2)}) · 24h {_sgn(sum(d24))}원")
        cols = [("코인", 42, "L"), ("수량", 30, "R"), ("매수평균가", 28, "R"), ("현재가", 28, "R"), ("24h 등락", 20, "R"), ("24h 손익", 26, "R"),
                ("평가금액", 30, "R"), ("평가손익", 28, "R"), ("수익률", 20, "R"), ("비중", 14, "R")]
        rows = []
        for h, dp in zip(hs, d24):
            rows.append([(f"{h['name']} ({h['sym']})", None, True), f"{h['qty']:,.8g}", _price(h["avg"]) if h["avg"] else "-", _price(h["price"]),
                         (_sgn(h.get("day_rate") or 0, "%", 2), _col(h.get("day_rate") or 0)), (_sgn(dp), _col(dp), True), _won(h["val"]),
                         (_sgn(h["pnl"]), _col(h["pnl"])) if h["avg"] else "-", (_sgn(h["rate"], "%", 1), _col(h["rate"])) if h["avg"] else "-",
                         f"{h['val'] / cv * 100:.1f}%"])
        d.table(cols, rows, row_h=6.6)
        d.note("24h 등락·24h 손익은 업비트 24시간 기준(전일 종가 대비가 아님). 비중은 코인 평가금액 합계 기준.")
        # 그래프: 표 아래 남은 자리에 맞춰 줄 높이를 줄이고(최소 4.8mm), 그래도 모자라면 큰 것 위주로 보이고 나머지는 '기타 N개'로 합침. 자리가 너무 없으면 새 쪽
        if p.get_y() + 12 + 4 * 4.8 > d.bottom:
            d.page("코인 (업비트) · 그래프")
        y0 = p.get_y() + 3
        avail = d.bottom - (y0 + 8)
        n_fit = max(3, int(avail // 4.8))
        rh = min(6.5, avail / min(len(hs), n_fit)) if hs else 6.5

        def fold(items, key):   # items: [(이름, 값)] → n_fit줄 안으로 (큰 순, 나머지는 기타)
            items = sorted(items, key=key)
            if len(items) <= n_fit:
                return items
            rest = items[n_fit - 1:]
            return items[:n_fit - 1] + [(f"기타 {len(rest)}개", sum(v for _, v in rest))]

        d.font(10.5, True, ACCENT)
        p.set_xy(12, y0)
        p.cell(130, 6, "코인별 24h 손익 (원)")
        p.set_xy(152, y0)
        p.cell(130, 6, "코인 비중 (평가금액 기준)")
        y = y0 + 8
        d.hbars(12, y, 134, [(n, v, _col(v)) for n, v in fold([(h["name"], dp) for h, dp in zip(hs, d24)], lambda t: -abs(t[1]))], row_h=rh, zero_center=True, fmt=lambda v: _sgn(v))
        d.hbars(152, y, 133, [(n, v, (52, 73, 94)) for n, v in fold([(h["name"], h["val"] / cv * 100) for h in hs], lambda t: -t[1])], row_h=rh, fmt=lambda v: f"{v:.1f}%")

    # ── 오늘 주문·체결 ──
    orders = [o for o in (data.get("orders") or []) if o.get("code") and not o.get("reject")]
    orders.sort(key=lambda o: o.get("time") or "")
    if orders:
        d.page("오늘 주문 · 체결", f"KB증권 주문 내역 {len(orders)}건 (취소·정정 행 포함)")
        cols = [("시각", 20, "L"), ("계좌", 36, "L"), ("종목", 42, "L"), ("구분", 22, "L"), ("주문가", 26, "R"), ("수량", 18, "R"), ("체결", 18, "R"), ("체결가", 24, "R"), ("미체결", 18, "R"), ("상태", 49, "L")]
        rows = []
        for o in orders:
            t = (o.get("time") or "")
            t = f"{t[:2]}:{t[2:4]}:{t[4:6]}" if len(t) >= 6 and t.isdigit() else t
            status = o.get("amend") or ("체결" if o.get("filled") and not o.get("remain") else "일부체결" if o.get("filled") else "미체결" if o.get("remain") else "")
            sc = UP if o.get("side") == "buy" else DN if o.get("side") == "sell" else None
            rows.append([t, o.get("acc", ""), (o["name"], None, True), (o.get("sideNm") or "", sc), _price(o["price"]) if o.get("price") else "-", f"{o.get('qty', 0):,.0f}",
                         f"{o.get('filled', 0):,.0f}", _price(o["fillPrice"]) if o.get("fillPrice") else "-", f"{o.get('remain', 0):,.0f}", status])
        d.table(cols, rows)

    p.output(path)
    return path
