# 국내 지수 '1일' 분 차트 ↔ 일·주·월·년봉 ↔ 시장 현황 교차 점검 (서버가 켜져 있어야 함)
# 사용: python check_index.py [kospi|kosdaq] [포트=5000]   (읽기 전용, 조회만 함)
import sys, json, urllib.request
from datetime import datetime, timedelta

key = sys.argv[1] if len(sys.argv) > 1 else "kospi"
port = sys.argv[2] if len(sys.argv) > 2 else "5000"
B = f"http://127.0.0.1:{port}"
def get(p):
    with urllib.request.urlopen(B + p, timeout=60) as r:
        return json.load(r)

today = datetime.now().strftime("%Y%m%d")
y1 = (datetime.now() - timedelta(days=366)).strftime("%Y%m%d")
ok_n = bad_n = 0
def chk(name, ok, detail=""):
    global ok_n, bad_n
    ok_n += ok; bad_n += (not ok)
    print(("  OK  " if ok else " 이상 ") + name + (f"  → {detail}" if detail else ""))

m = get(f"/api/index-min?key={key}")
bars = m["bars"]
d_ = get(f"/api/index-history?key={key}&start={y1}&end={today}&period=D")["bars"]
w_ = get(f"/api/index-history?key={key}&start={y1}&end={today}&period=W")["bars"]
mo = get(f"/api/index-history?key={key}&start={y1}&end={today}&period=M")["bars"]
yr = get(f"/api/index-history?key={key}&start=20000101&end={today}&period=Y")["bars"]
q = get("/api/kr-indices")
qi = next((x for x in (q.get("indices") if isinstance(q, dict) else q) if x.get("key") == key), None) or {}
det = qi.get("detail") or {}
inv = (get("/api/market-investor") or {}).get(key) or {}

day = (m.get("date") or "").replace("-", "")
print(f"[{key}] 1일 분 데이터: {len(bars)}개, 날짜 {day}, 간격 {m.get('step')}분, 전일 {m.get('prev')}")
tb = [b for b in bars if (b.get("d") or m.get("date") or "").replace("-", "") == day]
print(f"  첫 봉 {tb[0]['t']} / 마지막 봉 {tb[-1]['t']}")
dd = next((b for b in d_ if b["time"].replace("-", "") == day), None)
if not dd:
    print("  일봉에 해당 날짜가 없음 → 장 시작 전이거나 일봉 조회 실패"); sys.exit(1)

print("\n1) 1일 분봉 ↔ 일봉(같은 날)")
hi, lo = max(b["high"] for b in tb), min(b["low"] for b in tb)
chk("시가", abs(tb[0]["open"] - dd["open"]) < 0.01, f"분 {tb[0]['open']} / 일 {dd['open']}")
chk("고가", abs(hi - dd["high"]) < 0.01, f"분 {hi} / 일 {dd['high']}")
chk("저가", abs(lo - dd["low"]) < 0.01, f"분 {lo} / 일 {dd['low']}")
chk("종가", abs(tb[-1]["close"] - dd["close"]) < 0.01, f"분 {tb[-1]['close']} / 일 {dd['close']}")
chk("현재가(상단)", abs(qi.get('price', 0) - dd["close"]) < 0.01, f"상단 {qi.get('price')} / 일 {dd['close']}")
vs = sum(b["volume"] for b in tb)
print(f"\n2) 거래량 단위  분봉 합계 {vs:,.0f} / 일봉 {dd['volume']:,.0f} / 시장현황 {det.get('volume_k')}(천주)")
for nm, ref in (("일봉 거래량", dd["volume"]), ("시장현황 거래량(천주)", det.get("volume_k") or 0)):
    r = vs / ref if ref else 0
    unit = "같은 단위(천주)" if 0.97 < r < 1.03 else "분봉이 1000배 작음 → 분봉은 '천주'가 아니라 '주'?" if 0.0003 < r < 0.0033 else "?"
    print(f"   분봉합/{nm} = {r:.4f}  ({unit})")
chk("일봉 거래량 = 시장현황 거래량(천주)", abs((dd["volume"] - (det.get("volume_k") or 0))) < 2, f"{dd['volume']} / {det.get('volume_k')}")

print("\n3) 전일·등락")
prev = d_[[b["time"] for b in d_].index(dd["time"]) - 1]["close"]
chk("전일 종가", abs(prev - m.get("prev", 0)) < 0.01, f"일봉 전일 {prev} / 분 prev {m.get('prev')}")
chk("등락폭", abs(round(dd['close'] - prev, 2) - abs(qi.get('change', 0)) * (1 if dd['close'] >= prev else -1)) < 0.011, f"계산 {dd['close'] - prev:.2f} / 상단 {qi.get('change')}")
chk("등락률", abs((dd['close'] / prev - 1) * 100 - qi.get('rate', 0)) < 0.01, f"계산 {(dd['close'] / prev - 1) * 100:.2f}% / 상단 {qi.get('rate')}%")

print("\n4) 주·월·년봉 마지막 봉 ↔ 일봉 합산")
def agg(bars_, since):
    xs = [b for b in d_ if b["time"] >= since]
    return max(b["high"] for b in xs), min(b["low"] for b in xs), sum(b["volume"] for b in xs), xs[0]["open"]
for nm, arr in (("주봉", w_), ("월봉", mo)):
    lb = arr[-1]
    dt = datetime.strptime(lb["time"], "%Y-%m-%d")   # 봉 날짜는 기간의 '마지막 날'일 수 있어 주는 월요일, 월은 1일부터 합산
    since = (dt - timedelta(days=dt.weekday())).strftime("%Y-%m-%d") if nm == "주봉" else dt.strftime("%Y-%m-01")
    h, l, v, o = agg(d_, since)
    chk(f"{nm} 고/저/종/거래량({since}~)", abs(h - lb["high"]) < .01 and abs(l - lb["low"]) < .01 and abs(lb["close"] - dd["close"]) < .01 and abs(v - lb["volume"]) <= max(2, v * 0.001),
        f"{nm} 고{lb['high']} 저{lb['low']} 종{lb['close']} 량{lb['volume']:,.0f} / 일봉합산 고{h} 저{l} 량{v:,.0f}")
ly = yr[-1]
hy = max(b["high"] for b in d_ if b["time"] >= f"{ly['time'][:4]}-01-01"); lw = min(b["low"] for b in d_ if b["time"] >= f"{ly['time'][:4]}-01-01")
chk(f"연봉 고/저/종({ly['time']})", abs(hy - ly["high"]) < .01 and abs(lw - ly["low"]) < .01 and abs(ly["close"] - dd["close"]) < .01, f"연 고{ly['high']} 저{ly['low']} 종{ly['close']} / 일봉 고{hy} 저{lw}")

print("\n5) 52주 최고·최저 (일봉 1년)")
yb = [b for b in d_ if b["time"].replace('-', '') > (datetime.now() - timedelta(days=365)).strftime("%Y%m%d")]
h52 = max(yb, key=lambda b: b["high"]); l52 = min(yb, key=lambda b: b["low"])
chk("52주 최고", abs(h52["high"] - (det.get("year_high") or 0)) < .01 and h52["time"].replace('-', '') == str(det.get("year_high_date")), f"일봉 {h52['high']} {h52['time']} / 화면 {det.get('year_high')} {det.get('year_high_date')}")
chk("52주 최저", abs(l52["low"] - (det.get("year_low") or 0)) < .01 and l52["time"].replace('-', '') == str(det.get("year_low_date")), f"일봉 {l52['low']} {l52['time']} / 화면 {det.get('year_low')} {det.get('year_low_date')}")

print("\n6) 투자자 순매수 (참고용: 외국인+기관+개인에 기타법인이 더해져야 0 → 기타법인이 크면 합이 0이 아닐 수 있음)")
s = (inv.get("foreign") or 0) + (inv.get("inst") or 0) + (inv.get("person") or 0)
print(f"  참고  외국인 {inv.get('foreign')} + 기관 {inv.get('inst')} + 개인 {inv.get('person')} = {s}억, 나머지(기타법인 등) {-s}억 (시각 {(get('/api/market-investor') or {}).get('time')})")
print(f"\n결과: OK {ok_n} / 이상 {bad_n}")
