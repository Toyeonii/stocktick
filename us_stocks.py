"""미국 종목 검색용 내장 목록 (티커, 한글 이름, 거래소 힌트). KIS에는 해외 종목 이름 검색 API가 없어서 자주 보는 종목만 넣어 둠.
목록에 없는 종목은 티커를 직접 입력하면 KIS로 조회해서 추가함. 거래소 힌트가 틀려도 조회할 때 NAS/NYS/AMS를 차례로 시도함"""

US_STOCKS = [
    ("AAPL", "애플", "NAS"), ("MSFT", "마이크로소프트", "NAS"), ("NVDA", "엔비디아", "NAS"), ("GOOGL", "알파벳 A", "NAS"),
    ("GOOG", "알파벳 C", "NAS"), ("AMZN", "아마존", "NAS"), ("META", "메타", "NAS"), ("TSLA", "테슬라", "NAS"),
    ("AVGO", "브로드컴", "NAS"), ("COST", "코스트코", "NAS"), ("NFLX", "넷플릭스", "NAS"), ("AMD", "AMD", "NAS"),
    ("INTC", "인텔", "NAS"), ("QCOM", "퀄컴", "NAS"), ("ADBE", "어도비", "NAS"), ("CSCO", "시스코", "NAS"),
    ("PEP", "펩시코", "NAS"), ("TXN", "텍사스인스트루먼트", "NAS"), ("AMAT", "어플라이드머티어리얼즈", "NAS"),
    ("MU", "마이크론", "NAS"), ("LRCX", "램리서치", "NAS"), ("ASML", "ASML", "NAS"), ("ARM", "ARM홀딩스", "NAS"),
    ("PLTR", "팔란티어", "NAS"), ("SBUX", "스타벅스", "NAS"), ("PYPL", "페이팔", "NAS"), ("CRWD", "크라우드스트라이크", "NAS"),
    ("PANW", "팔로알토네트웍스", "NAS"), ("MRVL", "마벨테크놀로지", "NAS"), ("SMCI", "슈퍼마이크로컴퓨터", "NAS"),
    ("COIN", "코인베이스", "NAS"), ("MSTR", "스트래티지", "NAS"), ("RIVN", "리비안", "NAS"), ("LCID", "루시드", "NAS"),
    ("JPM", "JP모건", "NYS"), ("V", "비자", "NYS"), ("MA", "마스터카드", "NYS"), ("WMT", "월마트", "NYS"),
    ("XOM", "엑슨모빌", "NYS"), ("JNJ", "존슨앤존슨", "NYS"), ("PG", "프록터앤갬블", "NYS"), ("UNH", "유나이티드헬스", "NYS"),
    ("HD", "홈디포", "NYS"), ("BAC", "뱅크오브아메리카", "NYS"), ("KO", "코카콜라", "NYS"), ("DIS", "디즈니", "NYS"),
    ("NKE", "나이키", "NYS"), ("ORCL", "오라클", "NYS"), ("CRM", "세일즈포스", "NYS"), ("TSM", "TSMC", "NYS"),
    ("BABA", "알리바바", "NYS"), ("UBER", "우버", "NYS"), ("SHOP", "쇼피파이", "NYS"), ("SNOW", "스노우플레이크", "NYS"),
    ("PFE", "화이자", "NYS"), ("MRK", "머크", "NYS"), ("LLY", "일라이릴리", "NYS"), ("ABBV", "애브비", "NYS"),
    ("CVX", "쉐브론", "NYS"), ("VZ", "버라이즌", "NYS"), ("GS", "골드만삭스", "NYS"), ("MS", "모건스탠리", "NYS"),
    ("IBM", "IBM", "NYS"), ("BA", "보잉", "NYS"), ("F", "포드", "NYS"), ("GM", "제너럴모터스", "NYS"),
    ("SPY", "SPDR S&P500 ETF", "AMS"), ("QQQ", "인베스코 QQQ (나스닥100)", "NAS"), ("DIA", "SPDR 다우존스 ETF", "AMS"),
    ("IWM", "러셀2000 ETF", "AMS"), ("VOO", "뱅가드 S&P500 ETF", "AMS"), ("VTI", "뱅가드 토탈마켓 ETF", "AMS"),
    ("SCHD", "슈왑 미국배당 ETF", "AMS"), ("JEPI", "JP모건 에퀴티 프리미엄 ETF", "AMS"), ("TQQQ", "나스닥100 3배 ETF", "NAS"),
    ("SQQQ", "나스닥100 인버스 3배 ETF", "NAS"), ("SOXL", "반도체 3배 ETF", "AMS"), ("SOXS", "반도체 인버스 3배 ETF", "AMS"),
    ("TLT", "미국 20년 국채 ETF", "NAS"), ("GLD", "SPDR 골드 ETF", "AMS"), ("ARKK", "ARK 이노베이션 ETF", "AMS"),
]

US_NAME = {t: n for t, n, _ in US_STOCKS}
US_HINT = {t: e for t, _, e in US_STOCKS}


def search(q, limit=15):
    """티커/이름으로 내장 목록 검색 -> [{name, code(티커), market}]"""
    nq = q.replace(" ", "").upper()
    ranked = []
    for t, n, e in US_STOCKS:
        nn = n.replace(" ", "").upper()
        if t == nq or nn == nq:
            r = 0
        elif t.startswith(nq) or nn.startswith(nq):
            r = 1
        elif nq in nn:
            r = 2
        else:
            continue
        ranked.append((r, len(t), {"name": n, "ticker": t, "excd": e}))
    ranked.sort(key=lambda x: x[:2])
    return [x[2] for x in ranked][:limit]
