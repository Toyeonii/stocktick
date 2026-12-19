"""장 마감 요약 이미지 카드 (텔레그램 사진). 글자 메시지로는 파란 아래 삼각형을 못 그려서, 빨강(▲)·파랑(▼) 삼각형을 직접 그린 PNG를 만듦.

- 라이브러리: Pillow (fpdf2가 같이 설치함), 글꼴은 PDF와 같은 한글 글꼴(report_pdf.find_font)
- 만드는 것은 render(summary, path) 하나. summary는 daily_report.summary() 결과. 실패하면 예외 -> 호출한 쪽이 글자 요약을 대신 보냄
- 색은 한국식: 상승 빨강, 하락 파랑
"""
import report_pdf as _p

W = 920   # 폭을 줄이면 텔레그램에서 같은 폭으로 보일 때 글자가 상대적으로 커짐
PAD = 48
SS = 2   # 2배로 그린 뒤 줄여서 가장자리를 부드럽게
BG = (255, 255, 255)


def _sgn(v, unit="", dec=0):
    return _p._sgn(v, unit, dec)


def render(sm, path):
    from PIL import Image, ImageDraw, ImageFont
    reg, bold = _p.find_font()
    img = Image.new("RGB", (W * SS, 4000 * SS), BG)
    d = ImageDraw.Draw(img)

    def font(size, b=False):
        return ImageFont.truetype(bold if b else reg, int(size * SS))

    def tw(t, f):
        return d.textlength(t, font=f) / SS

    def text(x, y, t, f, fill):
        d.text((x * SS, y * SS), t, font=f, fill=fill)

    def tri(x, y, s, v):
        """x,y = 왼쪽 위, s = 크기. 상승 빨강 ▲, 하락 파랑 ▼, 보합 회색 막대"""
        if v > 0:
            pts, c = [(x + s / 2, y), (x, y + s * 0.88), (x + s, y + s * 0.88)], _p.UP
        elif v < 0:
            pts, c = [(x, y + s * 0.06), (x + s, y + s * 0.06), (x + s / 2, y + s * 0.94)], _p.DN
        else:
            d.rectangle([x * SS, (y + s * 0.4) * SS, (x + s) * SS, (y + s * 0.6) * SS], fill=_p.MUTED)
            return
        d.polygon([(a * SS, b * SS) for a, b in pts], fill=c)

    def pl_line(x, y, pnl, rate, big):
        """삼각형 + 금액(굵게) + 등락률. 반환: 줄 높이"""
        fs, fr, ts = (58, 36, 34) if big else (50, 30, 28)
        col = _p._col(pnl)
        tri(x, y + (fs - ts) * 0.45 + 14, ts, pnl)
        ax = x + ts + 16
        amt = f"{_sgn(pnl)}원"
        text(ax, y, amt, font(fs, True), col)
        text(ax + tw(amt, font(fs, True)) + 18, y + (fs - fr) * 0.62, f"({_sgn(rate, '%', 2)})", font(fr), col)
        return fs * 1.25

    y = PAD
    text(PAD, y, "장 마감 수익률", font(46, True), _p.INK)
    st = sm.get("stamp") or ""
    text(W - PAD - tw(st, font(30)), y + 14, st, font(30), _p.MUTED)
    y += 82
    d.line([PAD * SS, y * SS, (W - PAD) * SS, y * SS], fill=_p.LINE, width=2 * SS)
    y += 30

    for i, g in enumerate(sm["groups"]):
        big = g["name"].startswith("전체")
        sub = g.get("sub")
        if sub is None and g.get("total") is not None:
            tp = g.get("total_pnl")
            sub = f"총수익률 {_sgn(g['total'], '%', 1)}" + (f" ({_sgn(tp)}원)" if tp is not None else "")
        h = 168 if sub is None else 206
        d.rounded_rectangle([PAD * SS, y * SS, (W - PAD) * SS, (y + h) * SS], radius=22 * SS, fill=_p.CARD_BG)
        text(PAD + 30, y + 22, g["name"], font(30, True), _p.MUTED)
        ly = y + 66
        lh = pl_line(PAD + 30, ly, g["pnl"], g["rate"], big)
        if sub is not None:
            fs = 28
            while fs > 20 and tw(sub, font(fs)) > W - 2 * PAD - 30 - 50 - 20:   # 긴 값이면 줄 안에 들어가게 글자를 조금 줄임
                fs -= 1
            text(PAD + 30 + 50, ly + lh + 2, sub, font(fs), _p.MUTED)
        y += h + 22

    for key, label in (("best", "최고"), ("worst", "최저")):
        s = sm.get(key)
        if not s:
            continue
        qty = s.get("qty") or 0
        bh = 160 if not qty else 204
        d.rounded_rectangle([PAD * SS, y * SS, (W - PAD) * SS, (y + bh) * SS], radius=22 * SS, fill=_p.CARD_BG)
        text(PAD + 30, y + 20, label, font(28, True), _p.MUTED)
        text(PAD + 30 + tw(label, font(28, True)) + 18, y + 20, s["name"], font(32, True), _p.INK)
        lh = pl_line(PAD + 30, y + 78, s["pnl"], s["rate"], False)
        if qty:   # 왜 이 금액인지: 오늘 손익 = 주당 변동 × 보유 수량
            text(PAD + 30 + 50, y + 78 + lh + 2, f"주당 {_sgn(s['pnl'] / qty)}원 × {qty:,.0f}주", font(28), _p.MUTED)
        y += bh + 22

    y += 4
    notes = ["상세는 첨부 PDF 참고"] + [f"※ {n} 조회 실패" for n in sm.get("errors") or []] + ["※ 최고·최저는 오늘 손익 금액(주당 변동 × 보유 수량) 기준"] + ["※ 전일 종가 대비" + (" (코인은 24시간 기준)" if any(g["name"].startswith("코인") for g in sm["groups"]) else ""), "※ 오늘 산 종목은 실제와 다를 수 있음"]
    for n in notes:
        text(PAD, y, n, font(26), _p.MUTED)
        y += 40
    y += PAD - 10
    out = img.crop((0, 0, W * SS, int(y * SS))).resize((W, int(y)), Image.LANCZOS)
    out.save(path, "PNG")
    return path
