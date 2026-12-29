import json
from concurrent.futures import ThreadPoolExecutor
import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser

from paths import FROZEN, app_path, res_path

# 콘솔 창 없이 만든 실행 파일은 print가 갈 곳이 없으므로 exe 옆 stocktick.log 에 기록
if FROZEN and (sys.stdout is None or sys.stderr is None):
    _log_path = app_path("stocktick.log")
    try:
        if os.path.exists(_log_path) and os.path.getsize(_log_path) > 5 * 1024 * 1024:
            os.remove(_log_path)   # 5MB 넘으면 새로 시작
    except OSError:
        pass
    _log = open(_log_path, "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = _log
    print(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} StockTick 시작 =====", flush=True)

# .env는 포트 설정에도 쓰이므로 가장 먼저 읽음
from dotenv import load_dotenv
load_dotenv(app_path(".env"))  # exe(또는 app.py) 옆의 .env에서 KIS 키, 포트 등 로드


def _port_from_env():
    """STOCKTICK_PORT로 포트 변경 (맥은 AirPlay 수신 모드가 5000번을 씀)"""
    raw = os.environ.get("STOCKTICK_PORT", "").strip()
    if not raw:
        return 5000
    if raw.isdigit() and 1024 <= int(raw) <= 65535:
        return int(raw)
    print(f"STOCKTICK_PORT 값({raw})이 올바르지 않아 5000번을 씁니다. 1024~65535 사이 숫자로 지정해 주세요.", flush=True)
    return 5000


PORT = _port_from_env()
# 실행 파일: 앱 창에서 요청이 이 시간(초) 동안 없으면 서버 종료 (= 앱 창을 닫으면 잠시 뒤 꺼짐)
IDLE_EXIT_SEC = int(os.environ.get("STOCKTICK_IDLE_EXIT_SEC", "180"))
APP_URL = f"http://localhost:{PORT}"


def open_app_window():
    """실행 파일(과 데모 모드)로 켰을 때 브라우저 창 띄우기 (배치 파일이 하던 일).
    기본은 일반 웹 창: 주소창·탭이 있는 보통 브라우저 창으로 엶 (웨일 -> 엣지 순서로 찾고, 없으면 기본 브라우저).
    .env에 STOCKTICK_WINDOW=app 을 적으면 예전처럼 주소창 없는 앱 창(--app, 최대화)으로 엶"""
    candidates = [
        os.environ.get("STOCKTICK_BROWSER", ""),
        r"C:\Program Files\Naver\Naver Whale\Application\whale.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Naver\Naver Whale\Application\whale.exe"),
        r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    ]
    if os.environ.get("STOCKTICK_WINDOW", "web").strip().lower() != "app":
        for exe in candidates:
            if exe and os.path.exists(exe):
                subprocess.Popen([exe, APP_URL])   # 이미 떠 있는 브라우저면 새 탭으로 열림
                return
        webbrowser.open(APP_URL)
        return
    # 앱 창 모드 (STOCKTICK_WINDOW=app)
    # 기본은 최대화: 작업 표시줄을 뺀 화면을 꽉 채움 (해상도·배율이 달라도 겹치지 않음)
    # .env에 STOCKTICK_WINDOW_SIZE=1536,1112 처럼 지정하면 그 크기로 엶
    size = os.environ.get("STOCKTICK_WINDOW_SIZE", "").strip()
    window_opt = f"--window-size={size}" if size else "--start-maximized"
    # 데모 모드는 실제 앱과 브라우저 저장소(관심종목·접힘 상태 등)가 섞이지 않게 whale-profile 안의 demo 폴더를 따로 씀
    profile = os.path.join(app_path("whale-profile"), "demo") if MOCK else app_path("whale-profile")
    for exe in candidates:
        if exe and os.path.exists(exe):
            if MOCK:
                os.makedirs(profile, exist_ok=True)
            subprocess.Popen([exe, f"--app={APP_URL}", window_opt, f"--user-data-dir={profile}"])
            return
    webbrowser.open(APP_URL)


def _debug_mode():
    """Flask 디버그 모드. 실행 파일은 끔. 같은 네트워크(0.0.0.0)에 열려 있을 때는 오류 화면(디버거)이
    접속한 누구에게나 보일 수 있어서 기본으로 끄고, .env에 STOCKTICK_DEBUG=1을 적으면 켬. 데모(127.0.0.1)는 켬"""
    if FROZEN:
        return False
    return MOCK or os.environ.get("STOCKTICK_DEBUG", "").strip() == "1"


def _idle_exit_enabled():
    """STOCKTICK_IDLE_EXIT_SEC=0 이면 자동 종료를 끔 (폰으로만 접속할 때처럼 PC 앱 창 없이 켜 둘 때)"""
    return IDLE_EXIT_SEC > 0


def _phone_urls(ips=None, port=None):
    """폰에서 접속할 주소: (같은 Wi-Fi용 사설 IP 주소들, Tailscale 100.x 주소들)"""
    import ipaddress
    port = port or PORT
    if ips is None:
        ips = set()
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ips.add(info[4][0])
        except OSError:
            pass
    private = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")]
    cgnat = ipaddress.ip_network("100.64.0.0/10")   # Tailscale이 쓰는 대역
    addrs = [ipaddress.ip_address(ip) for ip in sorted(ips)]
    lan = [f"http://{a}:{port}" for a in addrs if any(a in n for n in private)]
    ts = [f"http://{a}:{port}" for a in addrs if a in cgnat]
    return lan, ts


def _opens_own_window():
    """서버가 직접 브라우저 창을 여는 경우: 실행 파일, 데모 모드, 또는 STOCKTICK_OPEN=1 (StockTick실행(웹창).bat이 설정).
    예전 StockTick실행.bat처럼 배치 파일이 창을 직접 여는 경우에는 이 값이 없어서 서버는 창을 열지 않음 (중복 방지)"""
    return FROZEN or MOCK or os.environ.get("STOCKTICK_OPEN", "").strip() == "1"


_last_request = time.time()


def _idle_watchdog():
    """앱 창이 열려 있는 동안은 2초마다(최소화해도 1분에 한 번 이상) 요청이 옴.
    IDLE_EXIT_SEC 동안 아무 요청이 없으면 앱 창이 닫힌 것으로 보고 서버 종료"""
    while True:
        time.sleep(10)
        idle = time.time() - _last_request
        if idle > IDLE_EXIT_SEC:
            print(f"앱 창에서 {int(idle)}초 동안 요청이 없어 서버를 종료해요.", flush=True)
            os._exit(0)


def _open_when_ready():
    """서버가 응답하기 시작하면 앱 창을 띄움 (최대 20초 대기)"""
    for _ in range(80):
        try:
            with socket.create_connection(("127.0.0.1", PORT), timeout=0.5):
                break
        except OSError:
            time.sleep(0.25)
    open_app_window()


def _exit_if_already_running(port):
    """이미 서버가 떠 있으면 아무것도 시작하지 않고 종료 (KIS 웹소켓 중복 접속 방지).
    실시간 접속·종목 목록 다운로드보다 먼저 실행돼야 하므로 파일 맨 위에서 호출."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(1)
        if sock.connect_ex(("127.0.0.1", port)) != 0:
            return  # 포트가 비어 있음 -> 정상 시작
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/kis-status", timeout=3) as r:
            is_stocktick = "phase" in json.loads(r.read().decode("utf-8"))
    except Exception:
        is_stocktick = False
    if is_stocktick:
        print(f"StockTick 서버가 이미 실행 중이에요 (http://localhost:{port}). 새로 시작하지 않고 종료합니다.", flush=True)
        if FROZEN:
            open_app_window()   # 실행 파일을 또 눌렀으면 기존 서버에 연결된 창만 하나 더
        time.sleep(3)   # 메시지를 읽을 시간
        sys.exit(0)
    print(f"다른 프로그램이 {port}번 포트를 쓰고 있어서 StockTick 서버를 시작할 수 없어요.", flush=True)
    print("그 프로그램을 종료하거나, .env에 STOCKTICK_PORT=5050 처럼 다른 포트를 지정한 뒤 다시 실행해 주세요.", flush=True)
    if sys.platform == "darwin" and port == 5000:
        print("(맥이라면 시스템 설정 > 일반 > AirDrop 및 Handoff > 'AirPlay 수신 모드'가 5000번을 쓰고 있을 수 있어요.)", flush=True)
    time.sleep(15)
    sys.exit(1)


if __name__ == "__main__":
    _exit_if_already_running(PORT)

from flask import Flask, jsonify, request, Response, redirect

import kis_client

# 데모 모드: STOCKTICK_MOCK=1 이면 KIS에 접속하지 않고 가짜 시세로 동작 (회사처럼 KIS에 접속할 수 없는 곳에서 화면 작업용)
MOCK = os.environ.get("STOCKTICK_MOCK", "").strip() == "1"
if MOCK:
    import mock_kis
    mock_kis.install(kis_client)
    mock_kis.block_outbound()   # 이 프로세스는 127.0.0.1 말고는 어디에도 접속하지 못하게 (진단용 주소를 열어도 안전)
    for _rel in mock_kis.VENDOR_FILES:
        if not os.path.exists(res_path(_rel)):
            print(f"[데모] 경고: {_rel} 파일이 없어요. 차트·글꼴이 안 나올 수 있어요 (데모는 외부에서 내려받지 않고 이 파일을 써요).", flush=True)
    print("[데모] 데모 모드로 시작해요. 모든 시세는 가상이고, 한국투자증권에는 접속하지 않아요.", flush=True)

import kb_client   # KB증권 잔고 조회 (읽기 전용). KB_APP_KEY/KB_APP_SECRET 이 없으면 화면에서 안내만 나옴
if MOCK:
    kb_client.get_balance = mock_kis.get_kb_balance
    kb_client.get_div_info = mock_kis.get_div_info
    kb_client.get_orders = mock_kis.get_kb_orders
    kb_client.get_realized = mock_kis.get_kb_realized
    kb_client.cancel_order = mock_kis.cancel_kb_order
    kb_client.amend_order = mock_kis.amend_kb_order
    kb_client.place_order = mock_kis.place_kb_order
    kb_client.order_capacity = mock_kis.kb_order_capacity
    kb_client.new_order_enabled = lambda: True
    kb_client.configured = lambda: True

app = Flask(__name__, static_folder=res_path("static"))


# 2초·10초·1분마다 자동으로 오는 갱신 요청. KIS 호출 순서에서 화면 요청(차트·종목 정보 등)보다 뒤로 미룸
_BACKGROUND_PATHS = ("/api/quotes", "/api/kr-indices", "/api/us-indices", "/api/sparks", "/api/market-investor")


@app.before_request
def _mark_request():
    global _last_request
    _last_request = time.time()
    kis_client.set_background(request.path in _BACKGROUND_PATHS)


# ---- 접속 PIN (선택) ------------------------------------------------------------------
# .env에 STOCKTICK_PIN=숫자나 문자 를 적으면 /api/* 는 로그인(쿠키) 한 기기만 호출할 수 있음. 비워 두면 예전처럼 누구나 접속.
# 이 PC에서 직접 여는 창(localhost)은 PIN 없이 통과. 같은 Wi-Fi·Tailscale·Render로 들어오는 기기가 대상.
import hashlib
import hmac

PIN = os.environ.get("STOCKTICK_PIN", "").strip()
_PIN_COOKIE = "stocktick_auth"
_PIN_OPEN_PATHS = ("/", "/login", "/logout", "/manifest.json", "/sw.js")   # 앱 껍데기(데이터 없음)와 로그인 화면
_pin_fails = {}   # ip -> [실패 횟수, 잠금 해제 시각]


def _pin_token():
    return hmac.new(("stocktick:" + PIN).encode("utf-8"), b"session", hashlib.sha256).hexdigest()


def _is_local_request():
    return request.remote_addr in ("127.0.0.1", "::1") and "X-Forwarded-For" not in request.headers


@app.before_request
def _require_pin():
    if not PIN or _is_local_request():
        return None
    p = request.path
    if p in _PIN_OPEN_PATHS or p.startswith("/static/"):
        return None
    if hmac.compare_digest(request.cookies.get(_PIN_COOKIE, ""), _pin_token()):
        return None
    return jsonify({"error": "PIN 로그인이 필요해요", "auth": False}), 401


# ---- 진단용 주소 잠그기 ---------------------------------------------------------------
# *-debug, rate-test, net-test, kis-restart, kb-raw 같은 확인용 주소는 이 PC(localhost)에서만 열림.
# 폰·다른 기기에서도 열어야 하면 .env에 STOCKTICK_DEBUG_API=1 (PIN을 켠 경우 PIN 로그인 후에만)
DEBUG_API = os.environ.get("STOCKTICK_DEBUG_API", "").strip() == "1"
_DEBUG_PATHS = {"/api/rate-test", "/api/net-test", "/api/kis-restart", "/api/kis-approval-direct-test", "/api/kb-raw", "/api/kb-orders-raw", "/api/telegram-test", "/api/daily-report-test", "/api/event-test"}


@app.before_request
def _guard_debug_api():
    p = request.path
    if not (p.endswith("-debug") or p in _DEBUG_PATHS):
        return None
    if DEBUG_API or _is_local_request():
        return None
    return jsonify({"error": "진단용 주소는 이 PC에서만 열려요 (.env의 STOCKTICK_DEBUG_API=1로 허용)"}), 404


_LOGIN_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>StockTick 로그인</title>
<style>body{margin:0;min-height:100vh;display:grid;place-items:center;background:#12151f;color:#e8ecf4;font-family:system-ui,sans-serif}
form{width:min(300px,86vw);display:grid;gap:12px;text-align:center}h1{font-size:20px;margin:0 0 4px}
input,button{font-size:18px;padding:12px;border-radius:12px;border:1px solid #2a3042;background:#1b2030;color:inherit;text-align:center}
button{background:#d4a64a;color:#12151f;font-weight:700;border:0;cursor:pointer}.err{color:#ff7b7b;font-size:14px;min-height:18px}</style></head>
<body><form method="post" action="/login"><h1>StockTick</h1>
<input type="password" name="pin" placeholder="PIN" autocomplete="current-password" autofocus required>
<div class="err">__MSG__</div><button>들어가기</button></form></body></html>"""


@app.route("/login", methods=["GET", "POST"])
def login():
    if not PIN:
        return redirect("/")
    if request.method == "GET":
        return Response(_LOGIN_HTML.replace("__MSG__", ""), mimetype="text/html")
    ip = request.remote_addr or "?"
    fails, until = _pin_fails.get(ip, [0, 0])
    if until > time.time():
        return Response(_LOGIN_HTML.replace("__MSG__", "시도가 너무 많아요. 5분 뒤에 다시 해 주세요."), status=429, mimetype="text/html")
    if hmac.compare_digest(request.form.get("pin", "").strip().encode("utf-8"), PIN.encode("utf-8")):
        _pin_fails.pop(ip, None)
        resp = redirect("/")
        resp.set_cookie(_PIN_COOKIE, _pin_token(), max_age=90 * 86400, httponly=True, samesite="Lax")
        return resp
    fails += 1
    _pin_fails[ip] = [fails, time.time() + 300 if fails >= 5 else 0]
    if fails >= 5:
        _pin_fails[ip][0] = 0
    return Response(_LOGIN_HTML.replace("__MSG__", "PIN이 달라요"), status=401, mimetype="text/html")


@app.route("/logout")
def logout():
    resp = redirect("/login")
    resp.delete_cookie(_PIN_COOKIE)
    return resp

import stock_master
import us_stocks
import alert_notifier   # 서버 쪽 가격 알림(텔레그램)
import fill_notifier   # KB 주문 체결 알림(주문 내역을 주기적으로 비교)
import event_notifier   # 종목 이벤트(공시·일정·상태·권리·배당 입금) 텔레그램 알림
import upbit_notice   # 업비트 새 공지(상장·유의·입출금 중단·점검) 텔레그램 알림 (공지 WebSocket)
import backup   # 관심종목 하루 한 번 날짜별 백업
import upbit_client
import coin_market   # 업비트 코인 시세 (공개 시세 API, 키 필요 없음). 코드는 "CR.KRW-BTC" 형식

with open(res_path("stock_list.json"), encoding="utf-8") as f:
    STOCK_LIST = json.load(f)  # [{name, code, market}, ...] - 마스터 로딩 전/실패 시 쓰는 기본 목록

ETF_NAME_RE = re.compile(r"^(KODEX|TIGER|KBSTAR|ACE|SOL|RISE|HANARO|ARIRANG|PLUS|KOSEF|TIMEFOLIO|WON|1Q|KIWOOM|BNK|히어로즈|마이티|파워)")


def _etf_codes(stocks):
    """애프터마켓(16~20시) 거래가 없는 ETF·ETN 종목코드. 마스터의 구분(type: EF·EN)이 있으면 그걸 쓰고, 없으면(내장 목록) 이름으로 추정"""
    return {s["code"] for s in stocks if (s["type"] in ("EF", "EN") if "type" in s else bool(ETF_NAME_RE.match(s["name"])))}


NO_AFTER = _etf_codes(STOCK_LIST)


def _load_master():
    """전체 종목 마스터를 백그라운드로 로딩해서 STOCK_LIST 교체 (서버 시작을 막지 않도록)"""
    global STOCK_LIST, NO_AFTER
    data = stock_master.load()
    if data:
        STOCK_LIST = data
        NO_AFTER = _etf_codes(data)
        print(f"[MASTER] 검색 목록 교체: {len(data)}건 ({stock_master.last_info['source']})", flush=True)
    else:
        print("[MASTER] 마스터를 못 받아 내장 stock_list.json으로 검색합니다.", flush=True)


if not MOCK:   # 데모 모드는 종목 목록 내려받기도 하지 않고 내장 stock_list.json만 씀
    threading.Thread(target=_load_master, daemon=True).start()


def _norm(t):
    return t.replace(" ", "").upper()


@app.route("/api/search")
def search():
    """종목명/코드로 검색 (외부 API 없이 내장 리스트에서 검색) -> [{name, code, market}]"""
    q = request.args.get("q", "").strip()
    if not q:
        return jsonify([])

    nq = _norm(q)
    ranked = []
    for s in STOCK_LIST:
        nm = _norm(s["name"])
        if nm == nq or s["code"] == q:
            rank = 0          # 정확히 일치
        elif nm.startswith(nq):
            rank = 1          # 앞부분 일치
        elif nq in nm or q in s["code"]:
            rank = 2          # 포함
        else:
            continue
        ranked.append((rank, len(s["name"]), s))
    ranked.sort(key=lambda x: (x[0], x[1]))
    results = [x[2] for x in ranked]

    # 6자리 숫자 코드를 직접 입력했는데 리스트에 없는 경우, KIS API로 이름 조회해서 추가
    if re.fullmatch(r"\d{6}", q) and not any(s["code"] == q for s in results):
        name = kis_client.get_stock_name(q)
        results.insert(0, {
            "name": name if name else f"코드 {q} (이름 조회 실패)",
            "code": q,
            "market": "?",
        })

    # 미국 종목도 같이 검색 (내장 목록의 이름·티커). 영문 티커만 입력했으면 미국 종목을 앞에 둠
    if not re.fullmatch(r"\d{6}", q):
        us = [{"name": s["name"], "code": "US." + s["ticker"], "market": "미국"} for s in us_stocks.search(q)]
        t = q.upper()
        if not results and not us and re.fullmatch(r"[A-Z]{1,5}", t):   # 어디에도 없는 티커는 KIS로 조회해서 확인
            try:
                if kis_client.get_us_quote(t, None):
                    us = [{"name": t, "code": "US." + t, "market": "미국"}]
            except Exception as e:
                print(f"[KIS REST] 미국 티커 확인 실패 ({t}): {type(e).__name__}: {e}", flush=True)
        results = (us[:8] + results) if re.fullmatch(r"[A-Za-z]{1,6}", q) else (results[:10] + us)
        try:   # 코인(업비트 원화 마켓)도 같이 검색: 이름·영문명·심볼
            coins = upbit_client.search(q, 5)
        except Exception as e:
            print(f"[업비트] 검색 실패: {type(e).__name__}: {e}", flush=True)
            coins = []
        if coins:
            exact = coins[0]["code"][3:].split("-")[-1].upper() == q.upper() or coins[0]["name"].replace(" ", "") == q.replace(" ", "")
            results = (coins[:1] + results) if exact else (results[:10] + coins)   # 심볼·이름이 딱 맞으면 맨 앞
    return jsonify(results[:15])


@app.route("/api/quotes")
def quotes():
    """콤마로 구분된 종목코드 리스트 -> KIS 웹소켓 캐시에서 최신 체결가 반환.
    웹소켓 실시간 틱이 아직 없으면(장마감 등) REST로 종가/마지막 체결가를 대신 조회함."""
    codes = request.args.get("codes", "").strip()
    if not codes:
        return jsonify([])

    all_codes = [c.strip() for c in codes.split(",") if c.strip()]
    us_codes = [c for c in all_codes if c.startswith("US.")]
    coin_codes = [c for c in all_codes if c.startswith("CR.")]
    code_list = [c for c in all_codes if not c.startswith(("US.", "CR."))]
    ticks = {}
    for code in code_list:
        kis_client.ensure_subscribed(code)
        tick = kis_client.get_quote(code)
        if tick:
            ticks[code] = tick
    # 실시간 틱이 없는 종목은 멀티종목 시세로 한 번에 조회 (예전에는 종목마다 1번씩)
    rest = kis_client.get_rest_quotes([c for c in code_list if c not in ticks])

    out = []
    for code in code_list:
        name = next((s["name"] for s in STOCK_LIST if s["code"] == code), None)
        q = ticks.get(code) or rest.get(code)
        if q:
            out.append({**q, "name": name, "noAfter": code in NO_AFTER,
                        "subbed": code not in ticks and code in getattr(kis_client, "_subscribed_codes", ())})   # 실시간 구독은 됐는데 오늘 체결이 아직 없는 종목
            continue
        out.append({
            "code": code, "name": name, "price": None, "change": None,
            "rate": None, "open": None, "high": None, "low": None,
            "volume": None, "sign": None, "live": False, "noAfter": code in NO_AFTER,
        })

    def _us_one(code):
        symb = code[3:]
        try:
            fn = getattr(kis_client, "get_us_quote_fast", kis_client.get_us_quote)   # 90초 안의 옛 값은 바로 보여 주고 뒤에서 갱신 (데모엔 없음)
            return fn(symb, us_stocks.US_HINT.get(symb))
        except Exception as e:
            print(f"[KIS REST] 미국 시세 오류 ({symb}): {type(e).__name__}: {e}", flush=True)
            return None
    # 미국 종목: 5초 캐시, 종목마다 REST 조회를 4개씩 동시에 (호출 간격은 kis_client가 조절)
    if len(us_codes) > 1:
        with ThreadPoolExecutor(max_workers=4) as ex:
            us_q = list(ex.map(_us_one, us_codes))
    else:
        us_q = [_us_one(c) for c in us_codes]
    for code, q in zip(us_codes, us_q):
        symb = code[3:]
        if q:
            out.append({**q, "code": code, "name": us_stocks.US_NAME.get(symb, symb), "live": True})
        else:
            out.append({"code": code, "name": symb, "price": None, "change": None, "rate": None, "open": None,
                        "high": None, "low": None, "volume": None, "sign": None, "live": False})

    if coin_codes:   # 코인: 업비트에 묶음으로 한 번 조회 (2초 캐시)
        cq = upbit_client.get_quotes(coin_codes)
        for code in coin_codes:
            q = cq.get(code)
            name = upbit_client.name_of(code[3:])
            if q:
                out.append({**q, "code": code, "name": name, "live": True})
            else:
                out.append({"code": code, "name": name, "price": None, "change": None, "rate": None, "open": None,
                            "high": None, "low": None, "volume": None, "sign": None, "live": False})
    return jsonify(out)


@app.route("/api/coin-history")
def coin_history():
    """코인 기간별 시세: ?code=CR.KRW-BTC&start=YYYYMMDD&end=YYYYMMDD&period=D|W|M|Y -> {"bars": [...]}"""
    code = request.args.get("code", "").strip().upper()
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip() or kis_client.today_kst()
    period = request.args.get("period", "D").strip()
    if not re.fullmatch(r"CR\.KRW-[A-Z0-9]{1,10}", code):
        return jsonify({"error": "코인 코드가 올바르지 않아요."}), 400
    if period in upbit_client.INTRA:   # 분·시간봉(m1 m5 m15 h1 h4): 기간 대신 최근 N개
        try:
            return jsonify(upbit_client.get_intraday(code, period))
        except Exception as e:
            print(f"[업비트] 분·시간봉 실패 ({code} {period}): {type(e).__name__}: {e}", flush=True)
            return jsonify({"error": f"시세 조회 실패: {e}"}), 502
    period = period.upper()
    if not (re.fullmatch(r"\d{8}", start) and re.fullmatch(r"\d{8}", end)) or start > end:
        return jsonify({"error": "날짜 범위가 올바르지 않아요."}), 400
    if period not in ("D", "W", "M", "Y"):
        return jsonify({"error": "period는 D, W, M, Y, m1, m5, m15, h1, h4 중 하나예요."}), 400
    try:
        return jsonify(upbit_client.get_history(code, start, end, period))
    except Exception as e:
        print(f"[업비트] 기간별 시세 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"시세 조회 실패: {e}"}), 502


@app.route("/api/us-info")
def us_info():
    """미국 종목 시세정보: ?code=US.NVDA -> {w52_high, w52_low, per, pbr, eps, bps, cap, shares, amount, ...} (못 구한 값은 null)"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"US\.[A-Z]{1,5}", code):
        return jsonify({"error": "미국 종목 코드가 올바르지 않아요."}), 400
    try:
        return jsonify(kis_client.get_us_info(code[3:]))
    except Exception as e:
        print(f"[KIS REST] 미국 시세정보 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"시세정보 조회 실패: {e}"}), 502


@app.route("/api/us-info-debug")
def us_info_debug():
    """[확인용] 미국 현재가상세 원본 응답 (필드명 확인): ?code=US.NVDA&excd=NAS"""
    code = request.args.get("code", "").strip().upper()
    excd = request.args.get("excd", "NAS").strip().upper()
    if not re.fullmatch(r"US\.[A-Z]{1,5}", code):
        return jsonify({"error": "미국 종목 코드가 올바르지 않아요."}), 400
    try:
        status, body = kis_client._fetch_overseas_detail_raw(excd, code[3:])
        return jsonify({"status": status, "body": body})
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 502


@app.route("/api/us-history")
def us_history():
    """미국 종목 기간별 시세: ?code=US.NVDA&start=YYYYMMDD&end=YYYYMMDD&period=D|W|M|Y -> {"bars": [...]}"""
    code = request.args.get("code", "").strip().upper()
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip() or kis_client.today_kst()
    period = request.args.get("period", "D").strip().upper()
    if not re.fullmatch(r"US\.[A-Z]{1,5}", code):
        return jsonify({"error": "미국 종목 코드가 올바르지 않아요."}), 400
    if not (re.fullmatch(r"\d{8}", start) and re.fullmatch(r"\d{8}", end)) or start > end:
        return jsonify({"error": "날짜 범위가 올바르지 않아요."}), 400
    if period not in ("D", "W", "M", "Y"):
        return jsonify({"error": "period는 D, W, M, Y, m1, m5, m15, h1, h4 중 하나예요."}), 400
    try:
        return jsonify(kis_client.get_us_history(code[3:], start, end, period))
    except Exception as e:
        print(f"[KIS REST] 미국 기간별 시세 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"시세 조회 실패: {e}"}), 502


@app.route("/api/history")
def history():
    """기간별 시세: ?code=005930&start=20260101&end=20261126&period=D(일)|W(주)|M(월)|Y(년)
    -> {"code", "name", "period", "bars": [{time, open, high, low, close, volume}, ...]} (오래된 순)"""
    code = request.args.get("code", "").strip().upper()
    start = request.args.get("start", "").strip()
    end = request.args.get("end", "").strip() or kis_client.today_kst()
    period = request.args.get("period", "D").strip().upper()
    adj = "1" if request.args.get("adj") == "1" else "0"  # 기본은 수정주가

    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    if not (re.fullmatch(r"\d{8}", start) and re.fullmatch(r"\d{8}", end)):
        return jsonify({"error": "날짜는 YYYYMMDD 형식이어야 해요."}), 400
    if start > end:
        return jsonify({"error": "시작일이 종료일보다 늦어요."}), 400
    if period not in ("D", "W", "M", "Y"):
        return jsonify({"error": "period는 D, W, M, Y, m1, m5, m15, h1, h4 중 하나예요."}), 400

    try:
        data = kis_client.get_history(code, start, end, period, adj)
    except Exception as e:
        print(f"[KIS REST] 기간별 시세 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"시세 조회 실패: {e}"}), 502

    name = data["name"] or next((s["name"] for s in STOCK_LIST if s["code"] == code), None)
    return jsonify({"code": code, "name": name, "period": period, **{k: data[k] for k in ("bars", "pages")}})


@app.route("/api/sparks")
def sparks():
    """스파크라인용 최근 1개월 종가(어제까지): ?codes=005930,000660 -> {code: [{time, close}] 또는 null}
    서버의 spark_cache.json에 하루 동안 저장해 두므로, 같은 날 다시 켜면 KIS를 부르지 않음"""
    codes = [c.strip().upper() for c in request.args.get("codes", "").split(",") if c.strip()]
    coins = [c for c in codes if re.fullmatch(r"CR\.KRW-[A-Z0-9]{1,10}", c)][:20]
    codes = [c for c in codes if re.fullmatch(r"[0-9A-Z]{6}", c)][:20]
    if not codes and not coins:
        return jsonify({})
    out = kis_client.get_sparks(codes) if codes else {}
    if coins:
        out.update(upbit_client.get_sparks(coins))
    return jsonify(out)


@app.route("/api/info")
def stock_info():
    """종목 정보: 52주 최고/최저, 기준가, 거래대금, 시가총액, 외국인 소진율, PER/PBR/EPS/BPS, 업종"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    kis_client.set_priority(code)   # 상세 화면에서 보는 종목은 실시간 구독 우선
    try:
        return jsonify(kis_client.get_stock_info(code))
    except Exception as e:
        print(f"[KIS REST] 종목 정보 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"종목 정보 조회 실패: {e}"}), 502


@app.route("/api/investor")
def investor():
    """투자자별 매매동향: ?code=353200&date=YYYYMMDD(생략 시 오늘)
    date부터 과거로 30거래일의 개인/외국인/기관 순매수 수량(주), 최신순"""
    code = request.args.get("code", "").strip().upper()
    date = request.args.get("date", "").strip() or kis_client.today_kst()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    if not re.fullmatch(r"\d{8}", date):
        return jsonify({"error": "날짜는 YYYYMMDD 형식이어야 해요."}), 400
    try:
        return jsonify(kis_client.get_investor_daily(code, date))   # {"rows": [...], "market": "UN" 또는 "J"}
    except Exception as e:
        print(f"[KIS REST] 투자자 매매동향 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"투자자 매매동향 조회 실패: {e}"}), 502


@app.route("/api/investor-debug")
def investor_debug():
    """투자자 매매동향 원본 응답 확인용 (필드명/단위 검증)"""
    code = request.args.get("code", "005930")
    try:
        raw = kis_client._fetch_investor_raw(code, request.args.get("market", "J").upper())
        rows = raw.get("output") or []
        out = {"rt_cd": raw.get("rt_cd"), "msg1": raw.get("msg1"), "row_count": len(rows),
               "first_row": rows[0] if rows else None, "second_row": rows[1] if len(rows) > 1 else None}
        # 보유율용 일자별 시세 API 원본도 함께 (필드명 확인용)
        try:
            dp = kis_client._fetch_daily_price_raw(code)
            dprows = dp.get("output") or []
            out["daily_price"] = {"rt_cd": dp.get("rt_cd"), "msg1": dp.get("msg1"), "row_count": len(dprows),
                                  "first_row": dprows[0] if dprows else None}
        except Exception as e:
            out["daily_price"] = {"error": f"{type(e).__name__}: {e}"}
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


@app.route("/api/investor-daily-debug")
def investor_daily_debug():
    """[검증용] 날짜 지정 투자자매매동향 API의 원본 응답 - 필드명, 건수, 날짜 범위 확인"""
    code = request.args.get("code", "353200")
    date = request.args.get("date", kis_client.today_kst())
    market = request.args.get("market", "J").upper()   # J: KRX, NX: NXT, UN: 통합
    try:
        status, raw = kis_client._fetch_investor_daily_raw(code, date, market)
        out = {"market": market, "http_status": status, "rt_cd": raw.get("rt_cd"), "msg_cd": raw.get("msg_cd"), "msg1": raw.get("msg1")}
        # 네이버와 비교하기 쉽게: 날짜 / 외국인 / 기관 / 개인 순매수만 10줄
        rows = raw.get("output2") if isinstance(raw.get("output2"), list) else []
        out["compare"] = [f"{r.get('stck_bsop_date')}  외국인 {r.get('frgn_ntby_qty')}  기관 {r.get('orgn_ntby_qty')}  개인 {r.get('prsn_ntby_qty')}"
                          for r in rows[:10]]
        for key in ("output", "output1", "output2"):
            v = raw.get(key)
            if isinstance(v, list):
                out[key] = {"row_count": len(v), "first_row": v[0] if v else None, "last_row": v[-1] if v else None}
            elif v is not None:
                out[key] = v
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


@app.route("/api/nxt")
def nxt_quote():
    """NXT(넥스트레이드) 현재가 - KRX가 닫혀 있는 프리마켓/애프터마켓 시간에 표시용"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_nxt_quote(code))
    except Exception as e:
        print(f"[KIS REST] NXT 시세 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"NXT 시세 조회 실패: {e}"}), 502


@app.route("/api/regular-close")
def regular_close():
    """KRX 정규장 종가(15:30) - 애프터마켓 시간에 상세 화면 '정규장 종가' 줄 표시용. &debug=1 이면 분봉 응답 일부도 같이"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_regular_close(code, debug=bool(request.args.get("debug"))))
    except Exception as e:
        print(f"[KIS REST] 정규장 종가 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"available": False, "error": str(e)})


@app.route("/api/nxt-quotes")
def nxt_quotes():
    """목록용: 여러 종목의 NXT 현재가를 한 번에. 종목별 조회 결과는 5초 캐시라 화면이 5초마다 불러도 KIS 호출은 늘지 않음"""
    codes = [c.strip().upper() for c in request.args.get("codes", "").split(",") if c.strip()][:40]
    out = []
    for code in codes:
        if not re.fullmatch(r"[0-9A-Z]{6}", code):
            continue
        try:
            out.append({"code": code, **kis_client.get_nxt_quote(code)})
        except Exception as e:
            print(f"[KIS REST] NXT 시세 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            out.append({"code": code, "available": None, "error": str(e)})
    return jsonify(out)


@app.route("/api/nxt-debug")
def nxt_debug():
    """[확인용] 같은 종목의 KRX(J) / NXT(NX) / 통합(UN) 현재가 비교"""
    code = request.args.get("code", "005380")
    out = {}
    for m in ("J", "NX", "UN"):
        try:
            status, body = kis_client._fetch_price_raw(code, m)
            o = body.get("output") or {}
            out[m] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                      "현재가": o.get("stck_prpr"), "전일대비": o.get("prdy_vrss"), "등락률": o.get("prdy_ctrt"),
                      "누적거래량": o.get("acml_vol"), "기준가": o.get("stck_sdpr")}
        except Exception as e:
            out[m] = {"error": f"{type(e).__name__}: {e}"}
    return jsonify(out)


@app.route("/api/after-debug")
def after_debug():
    """[확인용] KRX 애프터마켓(16:00~20:00) 중 KIS 응답 확인: KRX(J)/NXT(NX)/통합(UN) 현재가 + 실시간 틱 시각.
    J의 현재가가 애프터마켓 체결가로 바뀌는지, 웹소켓(H0STCNT0)으로 16시 이후 틱이 오는지 보는 용도"""
    code = request.args.get("code", "005930")
    out = {"확인시각": time.strftime("%H:%M:%S"), "종목": code}
    keys = {"현재가": "stck_prpr", "전일대비": "prdy_vrss", "등락률": "prdy_ctrt", "기준가": "stck_sdpr",
            "시가": "stck_oprc", "고가": "stck_hgpr", "저가": "stck_lwpr", "누적거래량": "acml_vol",
            "업종": "bstp_kor_isnm", "종목상태": "iscd_stat_cls_code", "임시정지": "temp_stop_yn"}
    for m in ("J", "NX", "UN"):
        try:
            status, body = kis_client._fetch_price_raw(code, m)
            o = body.get("output") or {}
            row = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1")}
            row.update({k: o.get(f) for k, f in keys.items()})
            if m == "J":
                row["output 전체"] = o   # 애프터마켓 전용 필드가 있는지 찾아보기 위해
            out[m] = row
        except Exception as e:
            out[m] = {"error": f"{type(e).__name__}: {e}"}
    raw = kis_client.LAST_RAW_TICK.get(code)
    out["실시간 틱"] = ({"체결시각": raw[1], "현재가": raw[2], "전일대비": raw[4], "누적거래량": raw[13],
                     "서버수신": kis_client.LAST_TICK_RECV.get(code)}
                    if raw else "이 종목 실시간 틱 없음 (서버를 켠 뒤 한 번도 안 옴)")
    out["H0STCNT0 구독"] = {"구독중": code in kis_client.get_status()["subscribed_codes"],
                          "구독응답": kis_client._status["sub_results"].get(code)}
    return jsonify(out)


@app.route("/api/market-investor")
def market_investor():
    """시장 현황용 코스피·코스닥 투자자 순매수(억원). 상승·하락 종목 수는 /api/kr-indices의 detail에 있음"""
    try:
        return jsonify(kis_client.get_market_investor())
    except Exception as e:
        return jsonify({"error": f"투자자 동향 조회 실패: {e}"}), 502


@app.route("/api/program-trade")
def program_trade():
    """시장 현황용 코스피·코스닥 프로그램매매 순매수(억원): 전체·차익·비차익"""
    try:
        return jsonify(kis_client.get_program_trade())
    except Exception as e:
        return jsonify({"error": f"프로그램매매 조회 실패: {e}"}), 502


@app.route("/api/market-debug")
def market_debug():
    """[확인용] 시장 현황: 상승·보합·하락 종목 수(업종 현재지수 응답) + 시장별 투자자 순매수
    투자자 동향은 시장/업종 코드 조합을 정확히 몰라서 후보 몇 개를 함께 조회"""
    out = {"확인시각": time.strftime("%H:%M:%S")}
    breadth_keys = {"상승": "ascn_issu_cnt", "상한": "uplm_issu_cnt", "보합": "stnr_issu_cnt",
                    "하락": "down_issu_cnt", "하한": "lslm_issu_cnt", "지수": "bstp_nmix_prpr", "거래대금": "acml_tr_pbmn"}
    for name, code in (("코스피", "0001"), ("코스닥", "1001")):
        try:
            status, body = kis_client._fetch_kr_index_raw(code)
            o = body.get("output") or {}
            out[f"종목수 {name}"] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                                   **{k: o.get(f) for k, f in breadth_keys.items()},
                                   "issu 들어간 필드": {k: v for k, v in o.items() if "issu" in k}}
        except Exception as e:
            out[f"종목수 {name}"] = {"error": f"{type(e).__name__}: {e}"}
    inv_keys = {"외국인 순매수대금": "frgn_ntby_tr_pbmn", "기관 순매수대금": "orgn_ntby_tr_pbmn",
                "개인 순매수대금": "prsn_ntby_tr_pbmn", "외국인 순매수수량": "frgn_ntby_qty"}
    for market, sector in (("999", "S001"), ("KSP", "0001"), ("KSQ", "1001"), ("0001", "0001"), ("1001", "1001")):
        key = f"투자자 {market}/{sector}"
        try:
            status, body = kis_client._fetch_market_investor_raw(market, sector)
            o = body.get("output")
            first = (o[0] if isinstance(o, list) and o else o) or {}
            out[key] = {"http": status, "rt_cd": body.get("rt_cd"), "msg_cd": body.get("msg_cd"), "msg1": body.get("msg1"),
                        "행수": len(o) if isinstance(o, list) else None,
                        **{k: first.get(f) for k, f in inv_keys.items()}, "첫 행 전체": first}
        except Exception as e:
            out[key] = {"error": f"{type(e).__name__}: {e}"}
    return jsonify(out)


@app.route("/api/expected")
def expected():
    """동시호가 예상체결가 (장 시작 08:30~09:00, 장 마감 15:20~15:30에 표시용)"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_expected(code))
    except Exception as e:
        print(f"[KIS REST] 예상체결 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"예상체결 조회 실패: {e}"}), 502


@app.route("/api/expected-quotes")
def expected_quotes():
    """목록용: 여러 종목의 동시호가 예상체결가를 한 번에. 종목별 결과는 짧게 캐시되어 화면이 3초마다 불러도 KIS 호출은 그만큼만 늘어남"""
    codes = [c.strip().upper() for c in request.args.get("codes", "").split(",") if c.strip()][:40]
    out = []
    for code in codes:
        if not re.fullmatch(r"[0-9A-Z]{6}", code):
            continue
        try:
            out.append({"code": code, **kis_client.get_expected(code)})
        except Exception as e:
            print(f"[KIS REST] 예상체결 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            out.append({"code": code, "available": None, "error": str(e)})
    return jsonify(out)


def _kr_market():
    """?market=NX 이면 NXT(프리마켓 때 화면이 붙임), 그 밖에는 모두 KRX(J)"""
    return "NX" if request.args.get("market", "").strip().upper() == "NX" else "J"


@app.route("/api/orderbook")
def orderbook():
    """호가창: 매도·매수 10단과 잔량 (선택한 종목만, 화면이 2초마다 조회)"""
    code = request.args.get("code", "").strip().upper()
    if re.fullmatch(r"CR\.KRW-[A-Z0-9]{1,10}", code):   # 코인: 업비트 호가 (10단으로 줄여서)
        try:
            return jsonify(upbit_client.get_orderbook(code))
        except Exception as e:
            print(f"[업비트] 호가 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            return jsonify({"error": f"호가 조회 실패: {e}"}), 502
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_orderbook(code, _kr_market()))
    except Exception as e:
        print(f"[KIS REST] 호가 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"호가 조회 실패: {e}"}), 502


@app.route("/api/ticks")
def ticks():
    """최근 체결 내역 10건 (호가 탭 왼쪽 아래, 선택한 종목만)"""
    code = request.args.get("code", "").strip().upper()
    if re.fullmatch(r"CR\.KRW-[A-Z0-9]{1,10}", code):   # 코인: 업비트 최근 체결
        try:
            return jsonify(upbit_client.get_ticks(code))
        except Exception as e:
            print(f"[업비트] 체결 내역 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
            return jsonify({"error": f"체결 내역 조회 실패: {e}"}), 502
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_ticks(code, _kr_market()))
    except Exception as e:
        print(f"[KIS REST] 체결 내역 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"체결 내역 조회 실패: {e}"}), 502


@app.route("/api/members")
def members():
    """거래원: 매도·매수 상위 5개 회원사와 외국계 합계 (거래원 탭을 열었을 때만 화면이 몇 초마다 조회)"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kis_client.get_members(code, _kr_market()))
    except Exception as e:
        print(f"[KIS REST] 거래원 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"거래원 조회 실패: {e}"}), 502


@app.route("/api/members-debug")
def members_debug():
    """거래원 원본 응답 확인용 (필드명 검증). 응답이 어떤 모양인지와 처음 몇 개 값만 보여줌"""
    code = request.args.get("code", "005930")
    try:
        status, body = kis_client._fetch_members_raw(code)
        out = {"http": status, "rt_cd": body.get("rt_cd"), "msg_cd": body.get("msg_cd"), "msg1": body.get("msg1")}
        for k, v in body.items():
            if k.startswith("output"):
                if isinstance(v, list):
                    out[k] = {"type": "list", "len": len(v), "first": v[0] if v else None}
                elif isinstance(v, dict):
                    out[k] = {"type": "dict", "len": len(v), "keys": list(v.keys())[:60], "sample": dict(list(v.items())[:12])}
                else:
                    out[k] = {"type": type(v).__name__, "value": v}
        return jsonify(out)
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


@app.route("/api/expected-debug")
def expected_debug():
    """[확인용] 동시호가 예상체결가 원본. output2에 예상체결 정보가 있을 것으로 예상 (필드명 확인용)"""
    code = request.args.get("code", "005930")
    market = request.args.get("market", "J").upper()
    try:
        status, body = kis_client._fetch_expected_raw(code, market)
        o1 = body.get("output1") or {}
        return jsonify({
            "확인시각": time.strftime("%H:%M:%S"), "market": market, "http": status,
            "rt_cd": body.get("rt_cd"), "msg_cd": body.get("msg_cd"), "msg1": body.get("msg1"),
            "output2": body.get("output2"),                       # 예상체결가 등 (전체)
            "output1_keys": sorted(o1.keys()) if isinstance(o1, dict) else None,   # 호가 필드 목록만
            "output1": o1,                                        # 호가 원본 (askp1·bidp1·askp_rsqn1 등 확인용)
        })
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


# ---------- 관심종목 그룹 (서버 파일에 저장: 브라우저/프로필이 바뀌어도 유지) ----------
WATCH_FILE = app_path("watchlists_demo.json" if MOCK else "watchlists.json")   # 데모 목록은 실제 목록과 섞이지 않게 다른 파일


def _valid_watchlists(d):
    """{"groups": [{"name": str, "items": [{"code","name","market"}]}], "active": int} 형태인지 검사"""
    if not isinstance(d, dict) or not isinstance(d.get("groups"), list) or not (1 <= len(d["groups"]) <= 50):
        return False
    for g in d["groups"]:
        if not isinstance(g, dict) or not isinstance(g.get("name"), str) or not (1 <= len(g["name"]) <= 30):
            return False
        if g.get("kind", "") not in ("", "us"):
            return False
        items = g.get("items")
        if not isinstance(items, list) or len(items) > 300:
            return False
        for it in items:
            if not isinstance(it, dict) or not re.fullmatch(r"[0-9A-Z]{6}|US\.[A-Z]{1,5}|CR\.KRW-[A-Z0-9]{1,10}", str(it.get("code", ""))):
                return False
            if not isinstance(it.get("name"), str) or len(it["name"]) > 60:
                return False
            for k in ("qty", "avg", "alertUp", "alertDown"):   # 보유 수량(주)·매입단가(원)·목표가·손절가(원): 있으면 0 이상의 숫자여야 함
                if k in it and (isinstance(it[k], bool) or not isinstance(it[k], (int, float)) or not (0 <= it[k] <= 1e12)):
                    return False
    return isinstance(d.get("active", 0), int)


@app.route("/api/watchlists", methods=["GET", "PUT"])
def watchlists():
    if request.method == "GET":
        try:
            with open(WATCH_FILE, encoding="utf-8") as f:
                return jsonify(json.load(f))
        except FileNotFoundError:
            if MOCK:
                return jsonify(mock_kis.DEFAULT_WATCHLISTS)   # 데모는 처음부터 종목이 채워져 있게
            return jsonify({})   # 아직 저장된 적 없음 -> 브라우저에 있던 목록을 올려 보내게 됨
        except Exception as e:
            return jsonify({"error": f"관심종목 파일을 읽지 못했어요: {e}"}), 500
    d = request.get_json(silent=True)
    if not _valid_watchlists(d):
        return jsonify({"error": "관심종목 형식이 올바르지 않아요."}), 400
    d["active"] = max(0, min(d.get("active", 0), len(d["groups"]) - 1))
    tmp = WATCH_FILE + ".tmp"
    with alert_notifier.file_lock:   # 서버 알림 확인과 동시에 파일을 쓰지 않게
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, WATCH_FILE)   # 쓰는 도중 꺼져도 기존 파일이 깨지지 않게
    return jsonify({"ok": True})


@app.route("/api/index-history")
def index_history():
    """지수 차트: ?key=kospi|kosdaq|dji|spx|comp|sox&start=YYYYMMDD&end=YYYYMMDD&period=D|W|M"""
    key = request.args.get("key", "")
    start = request.args.get("start", "")
    end = request.args.get("end", "") or kis_client.today_kst()
    period = request.args.get("period", "D").upper()
    if not (re.fullmatch(r"\d{8}", start) and re.fullmatch(r"\d{8}", end)) or start > end or period not in ("D", "W", "M", "Y"):
        return jsonify({"error": "기간 형식이 올바르지 않아요."}), 400
    try:
        return jsonify(kis_client.get_index_history(key, start, end, period))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 지수 차트 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"지수 시세 조회 실패: {e}"}), 502


@app.route("/api/index-min")
def index_min():
    """국내 지수 당일 분 차트('1일'): ?key=kospi|kosdaq"""
    key = request.args.get("key", "")
    try:
        return jsonify(kis_client.get_index_minutes(key))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 지수 분 차트 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"지수 분 데이터 조회 실패: {e}"}), 502


@app.route("/api/fx-history")
def fx_history():
    """환율 차트: ?key=usd|jpy&start=YYYYMMDD&end=YYYYMMDD&period=D|W|M|Y"""
    key = request.args.get("key", "")
    start = request.args.get("start", "")
    end = request.args.get("end", "") or kis_client.today_kst()
    period = request.args.get("period", "D").upper()
    if not (re.fullmatch(r"\d{8}", start) and re.fullmatch(r"\d{8}", end)) or start > end or period not in ("D", "W", "M", "Y"):
        return jsonify({"error": "기간 형식이 올바르지 않아요."}), 400
    try:
        return jsonify(kis_client.get_fx_history(key, start, end, period))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 환율 차트 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"환율 조회 실패: {e}"}), 502


@app.route("/api/kr-indices")
def kr_indices():
    """국내 지수: 코스피, 코스닥"""
    try:
        return jsonify(kis_client.get_kr_indices())
    except Exception as e:
        return jsonify({"error": f"국내 지수 조회 실패: {e}"}), 502


@app.route("/api/stock-min")
def stock_min():
    """국내 종목 당일 분 차트('1일', 정규장만): ?code=005930"""
    code = request.args.get("code", "")
    try:
        return jsonify(kis_client.get_stock_minutes(code))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 종목 분 차트 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"종목 분 데이터 조회 실패: {e}"}), 502


@app.route("/api/us-index-min")
def us_index_min():
    """미국 지수 당일 분 차트('1일', 정규장만, 한국시간 축): ?key=dji|spx|comp|sox"""
    key = request.args.get("key", "")
    try:
        return jsonify(kis_client.get_us_index_minutes(key))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 미국 지수 분 차트 조회 실패 ({key}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"미국 지수 분 데이터 조회 실패: {e}"}), 502


@app.route("/api/us-min")
def us_min():
    """미국 종목 당일 분 차트('1일', 정규장만, 한국시간 축): ?code=US.NVDA"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"US\.[A-Z]{1,5}", code):
        return jsonify({"error": "미국 종목 코드가 올바르지 않아요."}), 400
    try:
        return jsonify(kis_client.get_us_minutes(code[3:]))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[KIS REST] 미국 종목 분 차트 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"미국 종목 분 데이터 조회 실패: {e}"}), 502


@app.route("/api/index-min-debug")
def index_min_debug():
    """[확인용] 지수 당일 분 데이터 API 후보 3개의 응답 모양(코스피·미국 지수). ?code=0001(코스닥 1001)&us=SPX(COMP·.DJI·SOX)"""
    code, us = request.args.get("code", "0001"), request.args.get("us", "SPX")
    cands = {"국내A 시간별지수(FHPUP02110200)": lambda: kis_client._fetch_kr_index_min_a_raw(code),
             "국내B 업종분봉(FHKUP03500200)": lambda: kis_client._fetch_kr_index_min_b_raw(code),
             "해외지수분봉(FHKST03030200)": lambda: kis_client._fetch_us_index_min_raw(us)}
    out = {}
    for name, fn in cands.items():
        try:
            status, body = fn()
            lists = {k: v for k, v in body.items() if isinstance(v, list)}
            rows = max(lists.values(), key=len) if lists else []
            out[name] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                         "리스트": {k: len(v) for k, v in lists.items()}, "행수": len(rows),
                         "첫행": rows[0] if rows else None, "마지막행": rows[-1] if rows else None,
                         "output1": body.get("output1") if isinstance(body.get("output1"), dict) else None}
        except Exception as e:
            out[name] = {"error": f"{type(e).__name__}: {e}"}
    return jsonify(out)


@app.route("/api/kr-index-debug")
def kr_index_debug():
    """[확인용] 코스피(0001) 현재지수와 일별 시세 원본"""
    from datetime import datetime, timedelta
    code = request.args.get("code", "0001")
    end = kis_client.today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
    out = {}
    try:
        status, body = kis_client._fetch_kr_index_raw(code)
        out["현재지수"] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"), "output": body.get("output")}
    except Exception as e:
        out["현재지수"] = {"error": f"{type(e).__name__}: {e}"}
    try:
        status, body = kis_client._fetch_kr_index_daily_raw(code, start, end)
        rows = body.get("output2") if isinstance(body.get("output2"), list) else []
        out["일별"] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                       "행수": len(rows), "첫행": rows[0] if rows else None}
    except Exception as e:
        out["일별"] = {"error": f"{type(e).__name__}: {e}"}
    return jsonify(out)


@app.route("/api/qqq")
def qqq():
    """나스닥100 ETF(QQQ): 한국 낮에는 주간거래, 그 밖에는 나스닥(프리·정규장) 가격"""
    try:
        return jsonify(kis_client.get_qqq())
    except Exception as e:
        return jsonify({"error": f"QQQ 조회 실패: {e}"}), 502


@app.route("/api/kb-balance")
def kb_balance():
    """내 KB증권 계좌 잔고·총자산·보유종목(수량·평단). 버튼을 눌렀을 때만 조회 (읽기 전용)"""
    if not kb_client.configured():
        return jsonify({"error": "KB증권 키가 없어요. 이 PC의 .env 에 KB_APP_KEY, KB_APP_SECRET 을 넣어 주세요. (계좌가 여러 개면 KB_APP_KEY_2 ... 로 이어서)"}), 503
    try:
        return jsonify(kb_client.get_balance(force=request.args.get("force") == "1"))
    except Exception as e:
        print(f"[KB] 잔고 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


@app.route("/api/kb-orders")
def kb_orders():
    """KB증권 체결/미체결 주문 내역 (읽기 전용, 주문·취소 기능 없음). ?date=YYYYMMDD(기본 오늘)&ccls=0전체|1체결|2미체결"""
    if not kb_client.configured():
        return jsonify({"error": "KB증권 키가 없어요. 이 PC의 .env 에 KB_APP_KEY, KB_APP_SECRET 을 넣어 주세요."}), 503
    try:
        return jsonify(kb_client.get_orders(request.args.get("date"), request.args.get("ccls", "0")))
    except Exception as e:
        print(f"[KB] 주문내역 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


@app.route("/api/kb-realized")
def kb_realized():
    """KB증권 기간별 실현손익 (읽기 전용, ssqm2442). ?start=YYYYMMDD&end=YYYYMMDD (기본: 올해 1월 1일~오늘)"""
    if not kb_client.configured():
        return jsonify({"error": "KB증권 키가 없어요. 이 PC의 .env 에 KB_APP_KEY, KB_APP_SECRET 을 넣어 주세요."}), 503
    today = kb_client._kst_today()
    try:
        return jsonify(kb_client.get_realized(request.args.get("start") or today[:4] + "0101", request.args.get("end") or today))
    except Exception as e:
        print(f"[KB] 실현손익 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


def _kb_order_guard():
    """KB 취소·정정 공통 검사: 통과하면 (JSON 본문, None), 막히면 (None, 오류 응답).
    .env 의 KB_ORDER_ENABLED=1 일 때만, PIN 을 쓰거나 이 PC 에서만, JSON 본문 + 같은 출처만(다른 사이트의 폼·스크립트가 몰래 보내는 요청 차단)"""
    if not kb_client.order_enabled() and not MOCK:
        return None, (jsonify({"error": "주문 기능이 꺼져 있어요 (.env 에 KB_ORDER_ENABLED=1 이 있어야 해요)"}), 403)
    if not PIN and not _is_local_request() and not MOCK:
        return None, (jsonify({"error": "접속 PIN(STOCKTICK_PIN)을 켜지 않으면 이 PC 에서만 취소·정정할 수 있어요"}), 403)
    origin = request.headers.get("Origin")
    if not request.is_json or (origin and origin.split("://", 1)[-1] != request.host):
        return None, (jsonify({"error": "잘못된 요청이에요"}), 400)
    return (request.get_json(silent=True) or {}), None


@app.route("/api/kb-cancel", methods=["POST"])
def kb_cancel():
    """KB 미체결 주문 취소 (qty 가 미체결보다 작으면 일부취소)"""
    d, err = _kb_order_guard()
    if err:
        return err
    try:
        return jsonify(kb_client.cancel_order(d.get("accId"), d.get("orderNo"), d.get("code"), d.get("qty")))
    except Exception as e:
        print(f"[KB] 주문 취소 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


@app.route("/api/kb-amend", methods=["POST"])
def kb_amend():
    """KB 미체결 지정가 주문 정정 (mode all 전부 / part 일부, 가격만 바꿈)"""
    d, err = _kb_order_guard()
    if err:
        return err
    try:
        limits = None
        try:   # 상·하한가 범위 안에서만 정정 허용 (못 구하면 kb_client 가 원래 가격 ±N% 로 대신 제한)
            info = kis_client.get_stock_info(str(d.get("code") or "").strip().upper())
            if info.get("lower_limit") and info.get("upper_limit"):
                limits = (info["lower_limit"], info["upper_limit"])
        except Exception as e:
            print(f"[KB] 상·하한가 조회 실패 -> 원래 가격 기준 한도로 대신: {e}", flush=True)
        return jsonify(kb_client.amend_order(d.get("accId"), d.get("orderNo"), d.get("code"), d.get("price"), d.get("qty"), d.get("mode") or "all", limits))
    except Exception as e:
        print(f"[KB] 주문 정정 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


def _trading_ok():
    """평일 08:00~20:00(한국시간), 휴장일 제외 — 그 밖의 시간엔 신규 주문 안 받음"""
    if MOCK:
        return True
    from datetime import datetime, timedelta, timezone
    k = datetime.now(timezone(timedelta(hours=9)))
    if k.weekday() >= 5 or not (8 <= k.hour < 20):
        return False
    try:
        return k.strftime("%Y%m%d") not in set(kis_client.get_holidays().get("days") or [])
    except Exception:
        return True


@app.route("/api/kb-capacity")
def kb_capacity():
    """신규 주문 화면용 읽기 전용: 매수는 현금 주문가능 금액, 매도는 매도가능 수량 (?accId&code&side=buy|sell)"""
    if not kb_client.configured():
        return jsonify({"error": "KB증권 키가 없어요"}), 503
    try:
        return jsonify(kb_client.order_capacity(request.args.get("accId"), request.args.get("code"), request.args.get("side")))
    except Exception as e:
        print(f"[KB] 주문가능 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


@app.route("/api/kb-order", methods=["POST"])
def kb_order():
    """KB 신규 지정가 주문(매수·매도). 가드 + 서버가 현재가·상하한가를 직접 조회해 한도 검사"""
    d, err = _kb_order_guard()
    if err:
        return err
    if not kb_client.new_order_enabled():
        return jsonify({"error": "신규 주문이 꺼져 있어요 (.env 에 KB_NEW_ORDER_ENABLED=1)"}), 403
    code = str(d.get("code") or "").strip().upper()
    try:
        info = kis_client.get_stock_info(code)
        nm, ref = _alert_prices([code]).get(code, (None, 0))   # 현재가는 화면 시세와 같은 방법으로 서버가 직접 조회 (화면이 보낸 값은 안 믿음)
        info = dict(info, name=nm)
        limits = (info["lower_limit"], info["upper_limit"]) if info.get("lower_limit") and info.get("upper_limit") else None
        return jsonify(kb_client.place_order(d.get("accId"), d.get("side"), code, d.get("price"), d.get("qty"), d.get("nonce"),
                                             ref_price=ref, limits=limits, trading_ok=_trading_ok(), pin=d.get("pin"), name=info.get("name")))
    except Exception as e:
        print(f"[KB] 신규 주문 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


@app.route("/api/upbit-balance")
def upbit_balance():
    """내 업비트 코인 자산 (읽기 전용, 자산조회 권한 키). 버튼을 눌렀을 때만 조회"""
    if not upbit_client.configured():
        return jsonify({"error": "업비트 키가 없어요. 이 PC의 .env 에 UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY 를 넣어 주세요. (업비트 Open API 관리에서 '자산조회' 권한만 켜서 발급)"}), 503
    try:
        return jsonify(upbit_client.get_balance(force=request.args.get("force") == "1"))
    except Exception as e:
        print(f"[업비트] 자산 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


@app.route("/api/upbit-staking", methods=["GET", "PUT"])
def upbit_staking():
    """직접 입력한 스테이킹 수량. GET·PUT: {items: [{sym, qty, avg}]} (업비트 API가 스테이킹을 안 줘서 자산에 합칠 값을 파일에 보관)"""
    try:
        d = upbit_client.set_staking((request.get_json(silent=True) or {}).get("items")) if request.method == "PUT" else upbit_client.get_staking()
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[업비트] 스테이킹 저장 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"저장하지 못했어요: {e}"}), 500
    return jsonify({"items": [{"sym": k, **v} for k, v in d.items()]})


@app.route("/api/upbit-trades")
def upbit_trades():
    """내 업비트 체결 내역 (읽기 전용, 주문조회 권한 키). ?days=30 (최대 90)"""
    if not upbit_client.configured():
        return jsonify({"error": "업비트 키가 없어요. 이 PC의 .env 에 UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY 를 넣어 주세요."}), 503
    try:
        days = int(request.args.get("days", "30"))
    except ValueError:
        days = 30
    try:
        return jsonify(upbit_client.get_trades(days))
    except Exception as e:
        print(f"[업비트] 체결 내역 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


def _upbit_order_guard():
    """업비트 취소·정정 공통 검사(KB와 같은 규칙): UPBIT_ORDER_ENABLED=1, PIN 을 쓰거나 이 PC 에서만, JSON 본문 + 같은 출처만"""
    if not upbit_client.order_enabled() and not MOCK:
        return None, (jsonify({"error": "주문 기능이 꺼져 있어요 (.env 에 UPBIT_ORDER_ENABLED=1 이 있어야 해요)"}), 403)
    if not PIN and not _is_local_request() and not MOCK:
        return None, (jsonify({"error": "접속 PIN(STOCKTICK_PIN)을 켜지 않으면 이 PC 에서만 취소·정정할 수 있어요"}), 403)
    origin = request.headers.get("Origin")
    if not request.is_json or (origin and origin.split("://", 1)[-1] != request.host):
        return None, (jsonify({"error": "잘못된 요청이에요"}), 400)
    return (request.get_json(silent=True) or {}), None


@app.route("/api/upbit-cancel", methods=["POST"])
def upbit_cancel():
    d, err = _upbit_order_guard()
    if err:
        return err
    try:
        return jsonify(upbit_client.cancel_order(d.get("uuid")))
    except Exception as e:
        print(f"[업비트] 주문 취소 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


@app.route("/api/upbit-amend", methods=["POST"])
def upbit_amend():
    d, err = _upbit_order_guard()
    if err:
        return err
    try:
        return jsonify(upbit_client.amend_order(d.get("uuid"), d.get("price")))
    except Exception as e:
        print(f"[업비트] 주문 정정 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 400


@app.route("/api/upbit-transfers")
def upbit_transfers():
    """내 업비트 입출금 내역 (읽기 전용, 입출금조회 권한 키). ?days=30 (최대 365)"""
    if not upbit_client.configured():
        return jsonify({"error": "업비트 키가 없어요. 이 PC의 .env 에 UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY 를 넣어 주세요."}), 503
    try:
        days = int(request.args.get("days", "30"))
    except ValueError:
        days = 30
    try:
        return jsonify(upbit_client.get_transfers(days))
    except Exception as e:
        print(f"[업비트] 입출금 내역 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


@app.route("/api/upbit-trades-debug")
def upbit_trades_debug():
    """진단용(localhost 전용): 업비트 종료 주문 원본을 7일 구간 하나씩 보여 줌. ?days=7&state=done (state: done|cancel|빈 값=기본)"""
    if not upbit_client.configured() or upbit_client.MOCK:
        return jsonify({"error": "업비트 키가 없거나 데모예요."}), 503
    from datetime import datetime, timedelta, timezone
    from urllib.parse import quote
    days = max(1, min(int(request.args.get("days", "7")), 365))
    state = request.args.get("state", "done")
    kst = timezone(timedelta(hours=9)); end = datetime.now(kst); out = []
    for i in range(0, days, 7):
        e = end - timedelta(days=i); b = max(end - timedelta(days=days), e - timedelta(days=7))
        q = {"start_time": b.isoformat(timespec="seconds"), "end_time": e.isoformat(timespec="seconds"), "limit": "1000", "order_by": "desc"}
        if state:
            q["state"] = state
        plain = "&".join(f"{k}={v}" for k, v in q.items())
        sent = "&".join(f"{k}={quote(v, safe='')}" for k, v in q.items())
        try:
            r = upbit_client._http().get(upbit_client.BASE + "/orders/closed?" + sent, headers={"Authorization": "Bearer " + upbit_client._jwt(plain)}, timeout=10)
            body = r.json()
            out.append({"from": q["start_time"], "to": q["end_time"], "status": r.status_code, "count": len(body) if isinstance(body, list) else None,
                        "sample": (body[:2] if isinstance(body, list) else body)})
        except Exception as ex:
            out.append({"from": q["start_time"], "error": f"{type(ex).__name__}: {ex}"})
    return jsonify(out)


@app.route("/api/upbit-orders")
def upbit_orders():
    """내 업비트 미체결 주문 (읽기 전용, 주문조회 권한 키). 주문·취소 기능은 없음"""
    if not upbit_client.configured():
        return jsonify({"error": "업비트 키가 없어요. 이 PC의 .env 에 UPBIT_ACCESS_KEY, UPBIT_SECRET_KEY 를 넣어 주세요."}), 503
    try:
        return jsonify({"orders": upbit_client.get_open_orders(), "enabled": upbit_client.order_enabled() or MOCK, "amendMaxPct": upbit_client.amend_max_pct()})
    except Exception as e:
        print(f"[업비트] 미체결 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": str(e)}), 502


ASSET_FILE = app_path("asset_history_demo.json" if MOCK else "asset_history.json")   # 전체 자산 하루 한 번 기록 {"YYYYMMDD": {"total", "cost", "pnl"}}
_asset_lock = threading.Lock()
ASSET_KEEP_DAYS = 800


def _read_assets():
    try:
        with open(ASSET_FILE, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def _write_assets(data, vals):
    """오늘 값으로 기록 (_asset_lock 안에서 호출)"""
    data[kis_client.today_kst()] = vals
    for old in sorted(data)[:-ASSET_KEEP_DAYS]:
        del data[old]
    tmp = ASSET_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, ASSET_FILE)


AUTO_ASSET_HOUR_MIN = (20, 10)   # 한국시간 20:10 이후(NXT 애프터 마감 뒤)에 하루 한 번 자동 기록


def _auto_record_assets():
    """창을 열지 않은 날에도 추이가 쌓이게, 서버가 하루 한 번(20:10 이후) KB·업비트 합계를 기록. 한쪽이라도 실패하면 기록 안 하고 다음 확인 때 다시 시도.
    이미 오늘 값이 있으면(창을 열어 기록됨) 건드리지 않음"""
    from datetime import datetime, timedelta, timezone
    last_try = 0
    while True:
        time.sleep(60)
        try:
            now = datetime.now(timezone(timedelta(hours=9)))
            if (now.hour, now.minute) < AUTO_ASSET_HOUR_MIN or time.time() - last_try < 1200:
                continue
            with _asset_lock:
                if kis_client.today_kst() in _read_assets():
                    continue
            if not (kb_client.configured() and upbit_client.configured()):
                continue
            last_try = time.time()
            kb, cx = kb_client.get_balance(force=True), upbit_client.get_balance(force=True)
            vals = {"total": kb["total"] + cx["total"], "cost": kb["cost"] + cx["cost"], "pnl": kb["pnl"] + cx["pnl"]}
            if not all(isinstance(v, (int, float)) and math.isfinite(v) for v in vals.values()) or vals["total"] <= 0:
                continue
            with _asset_lock:
                data = _read_assets()
                if kis_client.today_kst() not in data:
                    _write_assets(data, vals)
                    print(f"[자산] 오늘 자산 자동 기록: {vals['total']:,.0f}원", flush=True)
        except Exception as e:
            print(f"[자산] 자동 기록 실패: {type(e).__name__}: {e}", flush=True)


@app.route("/api/asset-history", methods=["GET", "POST"])
def asset_history():
    """전체 자산 추이. GET: [{date, total, cost, pnl}] 오래된 순. POST {total,cost,pnl}: 오늘 값으로 기록(하루 한 번, 마지막 값만 남김).
    화면이 KB·업비트를 둘 다 불러왔을 때만 보냄(한쪽만이면 합계가 틀려서 기록하지 않음)"""
    with _asset_lock:
        data = _read_assets()
        if request.method == "POST":
            b = request.get_json(silent=True) or {}
            vals = {}
            for k in ("total", "cost", "pnl"):
                v = b.get(k)
                if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or abs(v) > 1e15:
                    return jsonify({"error": f"{k} 값이 올바르지 않아요."}), 400
                vals[k] = v
            if vals["total"] <= 0:
                return jsonify({"error": "총자산이 0 이하라 기록하지 않았어요."}), 400
            _write_assets(data, vals)
        return jsonify({"history": [{"date": d, **v} for d, v in sorted(data.items())]})


@app.route("/api/kb-raw")
def kb_raw():
    """[확인용] KB 잔고 응답 원본 (?acc=1,2 ... 계좌 순서). 데모 모드에서는 쓸 수 없음"""
    if MOCK:
        return jsonify({"error": "데모 모드에서는 KB에 접속하지 않아요"}), 400
    try:
        return jsonify(kb_client.get_balance_raw(request.args.get("acc", "1")))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/kb-orders-raw")
def kb_orders_raw():
    """[확인용] KB 주문 체결/미체결(ssqm2341) 응답의 필드 이름과 체결된 행 하나의 원본 (?date=YYYYMMDD&ccls=1&acc=1). 체결 시각 필드 확인용, 이 PC(localhost)에서만 열림"""
    if MOCK:
        return jsonify({"error": "데모 모드에서는 KB에 접속하지 않아요"}), 400
    try:
        return jsonify(kb_client.get_orders_raw(request.args.get("date"), request.args.get("ccls", "1"), request.args.get("acc", "1")))
    except Exception as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/qqq-debug")
def qqq_debug():
    """[확인용] QQQ(나스닥100 ETF)를 주간거래(BAQ)와 정규(NAS) 시장 코드로 조회해서 응답 비교"""
    symb = request.args.get("symb", "QQQ").upper()
    excd_now, ses_now = kis_client._qqq_session()
    out = {"확인시각": time.strftime("%H:%M:%S"), "미국동부시각": kis_client._us_eastern_now().strftime("%a %H:%M (UTC%z)"),
           "앱 판단": f"{ses_now} ({excd_now})", "종목": symb}
    # ?excd=AMS,NYS 처럼 거래소를 직접 지정하면 그것만 조회 (예: 다우 ETF DIA는 NYSE Arca라 NAS/BAQ가 아닐 수 있음)
    excds = [e.strip().upper() for e in request.args.get("excd", "").split(",") if e.strip()] or ["BAQ", "NAS"]
    for excd in excds:
        try:
            status, body = kis_client._fetch_overseas_price_raw(excd, symb)
            out[excd] = {"http": status, "rt_cd": body.get("rt_cd"), "msg_cd": body.get("msg_cd"),
                         "msg1": body.get("msg1"), "output": body.get("output")}
        except Exception as e:
            out[excd] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.5)   # 지금 키의 낮은 호출 한도 고려
    return jsonify(out)


@app.route("/api/us-indices")
def us_indices():
    """미국 지수: 다우, S&P500, 나스닥, 필라델피아 반도체"""
    try:
        return jsonify(kis_client.get_us_indices())
    except Exception as e:
        return jsonify({"error": f"미국 지수 조회 실패: {e}"}), 502


@app.route("/api/fx-debug")
def fx_debug():
    """[확인용] 환율 후보 코드를 시도 (해외 기간별시세, 시장구분 X). 기본은 엔화 후보. 직접 시험: ?code=XXX&div=X
    행수가 0보다 크고 최근행에 값이 있는 코드가 쓸 수 있는 코드 (원/달러는 FX@KRW)"""
    from datetime import datetime, timedelta
    end = kis_client.today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
    div = request.args.get("div", "X")
    codes = [request.args["code"]] if request.args.get("code") else [
        "FX@JPY", "FX@JY", "FX@JPYKRW", "FX@JPYKMB", "FX@JYKRW", "FX@100JPY", "FX@JPY100", "FX@KRWJPY", "FX@USDJPY", "FX@JPN"]
    out = {"조회기간": f"{start}~{end}", "시장구분": div}
    for c in codes:
        try:
            status, body = kis_client._fetch_overseas_index_raw(c, start, end, "D", div)
            rows = body.get("output2") if isinstance(body.get("output2"), list) else []
            o1 = body.get("output1") or {}
            out[c] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                      "현재값": o1.get("ovrs_nmix_prpr"), "전일대비": o1.get("ovrs_nmix_prdy_vrss"), "부호": o1.get("prdy_vrss_sign"), "등락률": o1.get("prdy_ctrt"),
                      "이름": o1.get("hts_kor_isnm"), "행수": len(rows), "최근행들": rows[:4]}
        except Exception as e:
            out[c] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.3)
    return jsonify(out)


@app.route("/api/sector-debug")
def sector_debug():
    """[확인용] 코스닥 업종 목록을 주는 조회 조합 찾기 (FHPUP02140000): 시장구분·업종구분·입력코드를 바꿔 가며 개수와 앞 8개 이름만 요약"""
    combos = [("1001", "Q", "0"), ("1001", "Q", "1"), ("1001", "Q", "2"), ("1001", "Q", "3"), ("1001", "K", "0"),
              ("0001", "Q", "0"), ("2001", "Q", "0"), ("2001", "K2", "0"), ("1001", "K2", "0"), ("0001", "K2", "0")]
    out = {"확인시각": time.strftime("%H:%M:%S")}
    for iscd, mk, blng in combos:
        key = f"ISCD={iscd} MRKT={mk} BLNG={blng}"
        try:
            st, b = kis_client._kis_get("FHPUP02140000", "/uapi/domestic-stock/v1/quotations/inquire-index-category-price", {
                "FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": iscd, "FID_COND_SCR_DIV_CODE": "20214",
                "FID_MRKT_CLS_CODE": mk, "FID_BLNG_CLS_CODE": blng})
            rows = b.get("output2") if isinstance(b.get("output2"), list) else []
            o1 = b.get("output1") or {}
            out[key] = {"rt_cd": b.get("rt_cd"), "msg1": b.get("msg1"), "output1지수": o1.get("hts_kor_isnm") or o1.get("bstp_nmix_prpr"),
                        "행수": len(rows), "앞8개": [f"{r.get('bstp_cls_code')} {r.get('hts_kor_isnm')}" for r in rows[:8]]}
        except Exception as e:
            out[key] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.3)
    return jsonify(out)


@app.route("/api/fx-min-debug")
def fx_min_debug():
    """[확인용] 환율을 해외지수 분봉조회(FHKST03030200)로 받을 수 있는지: FX@KRW·FX@JPY를 시장구분 X·N, 시간구분 0·1로 조회
    행수가 0보다 크고 마지막 행 시각이 지금 가까우면 분 단위 환율로 쓸 수 있음. 직접 시험: ?code=FX@KRW"""
    codes = [request.args["code"]] if request.args.get("code") else ["FX@KRW", "FX@JPY"]
    out = {"확인시각": time.strftime("%H:%M:%S")}
    for c in codes:
        for div in ("X", "N"):
            for hcls in ("0", "1"):
                key = f"{c} 시장{div} 시간구분{hcls}"
                try:
                    status, body = kis_client._kis_get("FHKST03030200", "/uapi/overseas-price/v1/quotations/inquire-time-indexchartprice",
                                                       {"FID_COND_MRKT_DIV_CODE": div, "FID_INPUT_ISCD": c, "FID_HOUR_CLS_CODE": hcls, "FID_PW_DATA_INCU_YN": "Y"})
                    rows = body.get("output2") if isinstance(body.get("output2"), list) else []
                    o1 = body.get("output1") or {}
                    out[key] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                                "현재값": o1.get("ovrs_nmix_prpr"), "전일종가": o1.get("ovrs_nmix_prdy_clpr"), "행수": len(rows),
                                "앞2행": rows[:2], "뒤2행": rows[-2:]}
                except Exception as e:
                    out[key] = {"error": f"{type(e).__name__}: {e}"}
                time.sleep(0.3)
    return jsonify(out)


@app.route("/api/yahoo-index-debug")
def yahoo_index_debug():
    """[확인용] 야후 지수 분 차트 응답 모양 (미국 지수 1일 차트 소스 후보, 조회만 함): ?sym=^GSPC,^IXIC,^DJI,^SOX&interval=5m&range=5d
    볼 것: 하루 전체(정규장 현지 09:30~16:00)와 전 거래일이 오는지, 시각(타임스탬프)·gmtoffset, 마지막 값의 지연, 빈 값(null) 비율, 거래량"""
    import requests
    from datetime import datetime, timezone
    syms = [x for x in request.args.get("sym", "^GSPC,^IXIC,^DJI,^SOX").split(",") if x]
    interval, rng = request.args.get("interval", "5m"), request.args.get("range", "5d")
    out = {"확인시각(KST)": time.strftime("%Y-%m-%d %H:%M:%S")}
    for sym in syms:
        try:
            r = requests.get("https://query1.finance.yahoo.com/v8/finance/chart/" + requests.utils.quote(sym, safe=""),
                             params={"interval": interval, "range": rng, "includePrePost": "false"},
                             headers={"User-Agent": "Mozilla/5.0"}, timeout=10)
            info = {"http": r.status_code}
            j = r.json()
            res = (j.get("chart") or {}).get("result")
            if not res:
                info["error"] = (j.get("chart") or {}).get("error")
                out[sym] = info
                continue
            res = res[0]
            m = res.get("meta", {})
            ts = res.get("timestamp") or []
            q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
            cl = q.get("close") or []

            def at(i):
                t = ts[i]
                return {"UTC": datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%d %H:%M"), "현지(gmtoffset)": datetime.fromtimestamp(t + (m.get("gmtoffset") or 0), timezone.utc).strftime("%Y-%m-%d %H:%M"),
                        "open": (q.get("open") or [None] * len(ts))[i], "high": (q.get("high") or [None] * len(ts))[i], "low": (q.get("low") or [None] * len(ts))[i], "close": cl[i], "volume": (q.get("volume") or [None] * len(ts))[i]}
            days = {}
            for i, t in enumerate(ts):
                d = datetime.fromtimestamp(t + (m.get("gmtoffset") or 0), timezone.utc).strftime("%Y-%m-%d")
                days[d] = days.get(d, 0) + 1
            info.update({"symbol": m.get("symbol"), "거래소시간대": m.get("exchangeTimezoneName"), "gmtoffset": m.get("gmtoffset"),
                         "현재값": m.get("regularMarketPrice"), "시세시각(UTC)": datetime.fromtimestamp(m["regularMarketTime"], timezone.utc).strftime("%Y-%m-%d %H:%M") if m.get("regularMarketTime") else None,
                         "전일종가(chartPreviousClose)": m.get("chartPreviousClose"), "전일종가(previousClose)": m.get("previousClose"),
                         "정규장시간": (m.get("currentTradingPeriod") or {}).get("regular"), "봉수": len(ts), "날짜별봉수(현지)": days,
                         "close가 null인 봉": sum(1 for x in cl if x is None), "첫봉": at(0) if ts else None, "마지막봉": at(len(ts) - 1) if ts else None})
            out[sym] = info
        except Exception as e:
            out[sym] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.3)
    return app.response_class(json.dumps(out, ensure_ascii=False, indent=1), mimetype="application/json")


@app.route("/api/us-min-debug")
def us_min_debug():
    """[확인용] 미국 지수·종목 당일 분 데이터 API 응답 모양 (집 PC에서 1일 차트 구현 전 확인용, 조회만 함)
    지수: 해외지수 분봉조회(FHKST03030200) — 시간구분 0·1 × 과거포함 Y·N, 기본 SPX·COMP (?idx=SPX,COMP,.DJI,SOX)
    종목: 해외주식 분봉조회(HHDFS76950200) — 분 간격 1·5, 기본 NVDA/NAS (?stock=NVDA&excd=NAS), 2쪽째(KEYB)까지 받아 이어지는지 확인
    볼 것: 시각 필드가 미국 현지인지 한국인지(종목은 xhms=현지·khms=한국 둘 다 줌), 행 수, 날짜 범위, 쪽 이어붙이기, 장 마감 후 직전 거래일 전체가 오는지"""
    def rows_of(body):
        for k in ("output2", "output"):
            if isinstance(body.get(k), list):
                return body[k]
        return []

    def span(rows, dk, hk):
        ds = sorted({r.get(dk) for r in rows if r.get(dk)})
        hs = sorted(r.get(hk) for r in rows if r.get(hk))
        return {"날짜": ds, "시각범위": [hs[0], hs[-1]] if hs else None}

    def call(tr, path, params):
        try:
            status, body = kis_client._kis_get(tr, path, params)
            return status, body, None
        except Exception as e:
            return None, {}, f"{type(e).__name__}: {e}"

    out = {"확인시각(KST)": time.strftime("%Y-%m-%d %H:%M:%S")}
    idxs = [x for x in request.args.get("idx", "SPX,COMP").split(",") if x]
    for sym in idxs:
        for hcls in ("0", "1"):
            for incu in ("Y", "N"):
                key = f"지수 {sym} 시간구분{hcls} 과거포함{incu}"
                status, body, err = call("FHKST03030200", "/uapi/overseas-price/v1/quotations/inquire-time-indexchartprice",
                                         {"FID_COND_MRKT_DIV_CODE": "N", "FID_INPUT_ISCD": sym, "FID_HOUR_CLS_CODE": hcls, "FID_PW_DATA_INCU_YN": incu})
                if err:
                    out[key] = {"error": err}
                else:
                    rows = rows_of(body)
                    out[key] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"), "행수": len(rows),
                                **span(rows, "stck_bsop_date", "stck_cntg_hour"), "output1": body.get("output1"),
                                "앞2행": rows[:2], "뒤2행": rows[-2:]}
                time.sleep(0.3)
    stock, excd = request.args.get("stock", "NVDA").strip().upper(), request.args.get("excd", "NAS").strip().upper()
    path = "/uapi/overseas-price/v1/quotations/inquire-time-itemchartprice"
    for nmin in ("5", "1"):
        key = f"종목 {stock}/{excd} {nmin}분"
        base = {"AUTH": "", "EXCD": excd, "SYMB": stock, "NMIN": nmin, "PINC": "1", "NEXT": "", "NREC": "120", "FILL": "", "KEYB": ""}
        status, body, err = call("HHDFS76950200", path, base)
        if err:
            out[key] = {"error": err}
            continue
        rows = rows_of(body)
        res = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"), "행수": len(rows),
               "현지": span(rows, "xymd", "xhms"), "한국": span(rows, "kymd", "khms"), "output1": body.get("output1"),
               "앞2행": rows[:2], "뒤2행": rows[-2:]}
        if rows:    # 2쪽: 받은 가장 오래된 행의 현지 일시를 KEYB로
            old = min(rows, key=lambda r: (r.get("xymd", ""), r.get("xhms", "")))
            time.sleep(0.3)
            st2, b2, e2 = call("HHDFS76950200", path, {**base, "NEXT": "1", "KEYB": f"{old.get('xymd', '')}{old.get('xhms', '')}"})
            r2 = rows_of(b2)
            res["2쪽"] = {"error": e2} if e2 else {"rt_cd": b2.get("rt_cd"), "msg1": b2.get("msg1"), "행수": len(r2),
                                                 "현지": span(r2, "xymd", "xhms"), "앞1행": r2[:1], "뒤1행": r2[-1:]}
        out[key] = res
        time.sleep(0.3)
    return app.response_class(json.dumps(out, ensure_ascii=False, indent=1), mimetype="application/json")   # 한글 그대로 보이게


@app.route("/api/kimchi")
def kimchi():
    """코인 김치프리미엄: ?code=CR.KRW-BTC -> {premium(%), usd, rate}. 해외 가격을 못 구하면 premium null (화면은 줄을 숨김)"""
    code = request.args.get("code", "").strip()
    if not upbit_client.is_coin(code):
        return jsonify({"error": "코인 코드가 아니에요."}), 400
    try:
        q = upbit_client.get_quotes([code]).get(code)
        rate = (kis_client.get_fx() or {}).get("price")
        res = upbit_client.get_kimchi(code, q and q.get("price"), rate)
        return jsonify(res or {"premium": None})
    except Exception as e:
        print(f"[김프] 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"premium": None, "error": f"김치프리미엄 조회 실패: {e}"}), 502


@app.route("/api/coin-market")
def coin_market_info():
    """코인 상세 '시장' 탭: ?code=CR.KRW-BTC -> {warning, caution[], cap, deriv, market} (각 부분은 못 구하면 null). 참고용 외부 공개 시세"""
    code = request.args.get("code", "").strip()
    try:
        return jsonify(coin_market.get_info(code))
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        print(f"[코인시장] 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"코인 시장 정보 조회 실패: {e}"}), 502


@app.route("/api/fx")
def fx():
    """원/달러 환율"""
    try:
        return jsonify(kis_client.get_fx())
    except Exception as e:
        return jsonify({"error": f"환율 조회 실패: {e}"}), 502


@app.route("/api/vix")
def vix():
    """VIX(공포지수): KIS 해외지수 코드 후보를 시도. 안 되면 502 (화면은 칸을 숨김)"""
    try:
        return jsonify(kis_client.get_vix())
    except Exception as e:
        return jsonify({"error": f"VIX 조회 실패: {e}"}), 502


@app.route("/api/nq-futures")
def nq_futures():
    """나스닥100 선물 참고 시세(야후, 약 10분 지연). 안 되면 502 (화면은 칸을 숨김). 데모는 가짜 값"""
    try:
        if MOCK:
            return jsonify(mock_kis.get_nq_futures())
        import futures_client
        return jsonify(futures_client.get_nq())
    except Exception as e:
        return jsonify({"error": f"선물 시세 조회 실패: {e}"}), 502


@app.route("/api/holidays")
def holidays():
    """KRX 휴장일(평일 휴장) 목록. 못 받으면 빈 목록 (화면은 평일 기준으로 계속 동작)"""
    return jsonify(kis_client.get_holidays())


def _extra_by_code(fn, label):
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(fn(code))
    except Exception as e:
        print(f"[KIS REST] {label} 조회 실패 ({code}): {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"{label} 조회 실패: {e}"}), 502


@app.route("/api/short-sale")
def short_sale():
    return _extra_by_code(kis_client.get_short_sale, "공매도")


@app.route("/api/credit")
def credit():
    return _extra_by_code(kis_client.get_credit_balance, "신용잔고")


@app.route("/api/dividend")
def dividend():
    """정보 탭 '배당수익률'(국내 종목): KB 종목 기본정보 기준 {yield(%), settle_month}. KB 키가 없거나 실패하면 502 (화면은 줄을 숨김)"""
    code = request.args.get("code", "").strip().upper()
    if not re.fullmatch(r"[0-9A-Z]{6}", code):
        return jsonify({"error": "종목코드는 6자리여야 해요."}), 400
    try:
        return jsonify(kb_client.get_div_info(code))
    except Exception as e:
        return jsonify({"error": f"배당 정보 조회 실패: {e}"}), 502


@app.route("/api/fin-opinion")
def fin_opinion():
    """정보 탭 '실적·의견': 최근 3년 실적·추정과 증권사별 최신 투자의견 (국내 종목, 하루 한 번 조회)"""
    return _extra_by_code(kis_client.get_fin_opinion, "실적·의견")


@app.route("/api/overtime-daily")
def overtime_daily():
    return _extra_by_code(kis_client.get_overtime_daily, "시간외 일별")


def kis_client_feat_kinds():
    return ("high", "low", "frgn", "orgn", "power", "expup", "expdown")


@app.route("/api/rank")
def rank():
    """순위: ?kind=up|down|amount&market=all|kospi|kosdaq|coin (coin은 업비트 원화 마켓)"""
    kind = request.args.get("kind", "up")
    market = request.args.get("market", "all")
    feat = kind in kis_client_feat_kinds()
    if (kind not in ("up", "down", "amount") and not feat) or market not in ("all", "kospi", "kosdaq", "coin") or (feat and market == "coin"):
        return jsonify({"error": "kind/market 값이 올바르지 않아요."}), 400
    try:
        if feat:
            return jsonify(kis_client.get_feature_rank(kind, market))
        if market == "coin":
            return jsonify(upbit_client.get_rank(kind))
        return jsonify(kis_client.get_rank(kind, market))
    except Exception as e:
        print(f"[KIS REST] 순위 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"순위 조회 실패: {e}"}), 502


@app.route("/api/sectors")
def sectors():
    market = "kosdaq" if request.args.get("market") == "kosdaq" else "kospi"
    try:
        return jsonify(kis_client.get_sectors(market))
    except Exception as e:
        print(f"[KIS REST] 업종 조회 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": f"업종 조회 실패: {e}"}), 502


@app.route("/api/themes")
def themes():
    """테마별 대표종목(종목 분류용): themes.json을 그대로 내려줌. 시세는 화면이 /api/quotes로 따로 받음"""
    try:
        with open(res_path("themes.json"), encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        print(f"[테마] themes.json 읽기 실패: {type(e).__name__}: {e}", flush=True)
        return jsonify({"error": "테마 목록(themes.json)을 읽지 못했어요."}), 500
    return jsonify({"themes": data.get("themes", [])})


@app.route("/api/fin-debug")
def fin_debug():
    """[확인용] 재무·추정실적·투자의견 API 응답 모양 (정보 탭 '실적·의견' 구현 전 집 PC 확인용, 조회만 함): ?codes=005930,247540,069500
    TR·경로·요청 값은 한국투자증권 공식 예제(open-trading-api) 기준. 첫 종목은 행을 넉넉히, 나머지는 행 수와 첫 행만"""
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=9)))
    d2, d1 = now.strftime("%Y%m%d"), (now - timedelta(days=180)).strftime("%Y%m%d")
    out = {"확인시각(KST)": now.strftime("%Y-%m-%d %H:%M:%S")}
    codes = [c for c in request.args.get("codes", "005930,247540,007390,069500").split(",") if re.fullmatch(r"[0-9A-Z]{6}", c)][:5]
    fin = "/uapi/domestic-stock/v1/finance/"
    for n, code in enumerate(codes):
        base = {"fid_cond_mrkt_div_code": "J", "fid_input_iscd": code}
        jobs = [(f"{nm} {pn}", tr, fin + path, {"FID_DIV_CLS_CODE": pv, **base})
                for nm, tr, path in (("손익계산서", "FHKST66430200", "income-statement"), ("재무비율", "FHKST66430300", "financial-ratio"), ("안정성비율", "FHKST66430600", "stability-ratio"))
                for pn, pv in (("연간", "0"), ("분기", "1"))]
        jobs += [("추정실적", "HHKST668300C0", "/uapi/domestic-stock/v1/quotations/estimate-perform", {"SHT_CD": code}),
                 ("투자의견", "FHKST663300C0", "/uapi/domestic-stock/v1/quotations/invest-opinion",
                  {"FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "16633", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": d1, "FID_INPUT_DATE_2": d2})]
        res = out[code] = {}
        for name, tr, path, params in jobs:
            try:
                status, body = kis_client._kis_get(tr, path, params)
                r = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": (body.get("msg1") or "").strip()}
                for k, v in body.items():
                    if k.startswith("output"):
                        rows = v if isinstance(v, list) else [v]
                        r[k] = {"행수": len(rows), "행": rows[:(12 if name in ("추정실적", "투자의견") else 6) if n == 0 else 1]}
                res[name] = r
            except Exception as e:
                res[name] = {"error": f"{type(e).__name__}: {e}"}
            time.sleep(0.15)
    return app.response_class(json.dumps(out, ensure_ascii=False, indent=1), mimetype="application/json")


@app.route("/api/kis-raw-debug")
def kis_raw_debug():
    """[확인용] KIS 조회 API 원본 응답: ?tr=FHPST04830000&path=/uapi/domestic-stock/v1/quotations/daily-short-sale&p=KEY=값,KEY=값
    새 API의 응답 필드가 구현과 맞는지 집 PC에서 확인할 때 씀 (조회 전용, /uapi/domestic-stock/v1/quotations·ranking 경로만 허용)"""
    tr, path = request.args.get("tr", "").strip(), request.args.get("path", "").strip()
    if not re.fullmatch(r"[A-Z0-9]{8,14}", tr) or not re.fullmatch(r"/uapi/domestic-stock/v1/(quotations|ranking|ksdinfo)/[a-z0-9\-]+", path):
        return jsonify({"error": "tr(TR ID)과 path(/uapi/domestic-stock/v1/quotations|ranking/이름)를 확인하세요."}), 400
    params = {}
    for kv in request.args.get("p", "").split(","):
        if "=" in kv:
            k, v = kv.split("=", 1)
            params[k.strip()] = v.strip()
    try:
        status, body = kis_client._kis_get(tr, path, params)
        return jsonify({"status": status, "body": body})
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"}), 502


@app.route("/api/futures-debug")
def futures_debug():
    """[확인용] 나스닥100 선물(NQ)이 KIS 해외선물 현재가(HHDFC55010000)로 조회되는지 확인. ?code=NQZ26,NQH27 로 후보 직접 지정
    조회 전용. 응답이 JSON이 아니어도 HTTP 상태·본문 앞부분을 그대로 보여 줌 (계좌·시세 신청이 없으면 rt_cd/msg1에 사유)"""
    codes = [c.strip().upper() for c in request.args.get("code", "NQZ26,NQH27,NQM27").split(",") if c.strip()][:6]
    out = {}
    for code in codes:
        if not re.fullmatch(r"[A-Z0-9]{2,10}", code):
            out[code] = {"error": "코드 형식이 올바르지 않아요"}
            continue
        try:
            headers = {"authorization": f"Bearer {kis_client._get_access_token()}", "appkey": kis_client.APP_KEY,
                       "appsecret": kis_client.APP_SECRET, "tr_id": "HHDFC55010000", "custtype": "P"}
            r = kis_client._rest_session.get(f"{kis_client.REST_BASE}/uapi/overseas-futureoption/v1/quotations/inquire-price",
                                             headers=headers, params={"SRS_CD": code}, timeout=kis_client.REST_TIMEOUT)
            try:
                b = r.json()
                out[code] = {"http": r.status_code, "rt_cd": b.get("rt_cd"), "msg_cd": b.get("msg_cd"), "msg1": b.get("msg1"), "output1": b.get("output1")}
            except ValueError:
                out[code] = {"http": r.status_code, "content_type": r.headers.get("content-type"), "본문": r.text[:400]}
        except Exception as e:
            out[code] = {"error": f"{type(e).__name__}: {e}"}
    return jsonify(out)


@app.route("/api/vix-debug")
def vix_debug():
    """[확인용] VIX 후보 코드(?code=로 직접 지정 가능)를 해외지수 기간별시세로 조회해 응답 확인"""
    from datetime import datetime, timedelta
    codes = [c.strip() for c in request.args.get("code", "").split(",") if c.strip()] or ["VIX", ".VIX", "VIX.X", "VIX.CBOE", "$VIX"]
    today = kis_client.today_kst()
    start = (datetime.strptime(today, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
    out = {}
    for code in codes:
        try:
            status, body = kis_client._fetch_overseas_index_raw(code, start, today)
            rows = body.get("output2") if isinstance(body.get("output2"), list) else []
            out[code] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"), "output1": body.get("output1"),
                         "행수": len(rows), "최근행": rows[:2]}
        except Exception as e:
            out[code] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.3)
    return jsonify(out)


@app.route("/api/fx-jpy")
def fx_jpy():
    """원/100엔 (원/달러 ÷ 엔/달러 × 100 으로 계산)"""
    try:
        return jsonify(kis_client.get_fx_jpy())
    except Exception as e:
        return jsonify({"error": f"엔화 환율 조회 실패: {e}"}), 502


@app.route("/api/program-debug")
def program_debug():
    """[확인용] 프로그램매매 현황 후보 API를 조회해서 응답 구조 확인 (코스피 1 / 코스닥 4)"""
    base = "/uapi/domestic-stock/v1/quotations/"
    today = kis_client.today_kst()
    tries = {
        "시간 코스피 J/K": ("FHPPG04600101", "comp-program-trade-today", {"FID_COND_MRKT_DIV_CODE": "J", "FID_MRKT_CLS_CODE": "K", "FID_SCTN_CLS_CODE": "", "FID_INPUT_ISCD": "", "FID_COND_MRKT_DIV_CODE1": "", "FID_INPUT_HOUR_1": ""}),
        "시간 코스닥 J/Q": ("FHPPG04600101", "comp-program-trade-today", {"FID_COND_MRKT_DIV_CODE": "J", "FID_MRKT_CLS_CODE": "Q", "FID_SCTN_CLS_CODE": "", "FID_INPUT_ISCD": "", "FID_COND_MRKT_DIV_CODE1": "", "FID_INPUT_HOUR_1": ""}),
        "일별 코스피 J/K": ("FHPPG04600001", "comp-program-trade-daily", {"FID_COND_MRKT_DIV_CODE": "J", "FID_MRKT_CLS_CODE": "K", "FID_INPUT_DATE_1": today, "FID_INPUT_DATE_2": today}),
        "투자자별 EXCH=J MRKT=1": ("HHPPG046600C1", "investor-program-trade-today", {"EXCH_DIV_CLS_CODE": "J", "MRKT_DIV_CLS_CODE": "1"}),
        "투자자별 EXCH=UN MRKT=1": ("HHPPG046600C1", "investor-program-trade-today", {"EXCH_DIV_CLS_CODE": "UN", "MRKT_DIV_CLS_CODE": "1"}),
    }
    out = {"확인시각": time.strftime("%H:%M:%S")}
    for name, (tr_id, path, params) in tries.items():
        try:
            status, body = kis_client._kis_get(tr_id, base + path, params)
            summary = {}
            for k in [k for k in body if k.startswith("output")]:
                v = body[k]
                summary[k] = {"행수": len(v), "첫행": v[0] if v else None} if isinstance(v, list) else v
            out[name] = {"http": status, "rt_cd": body.get("rt_cd"), "msg_cd": body.get("msg_cd"), "msg1": body.get("msg1"), **summary}
        except Exception as e:
            out[name] = {"error": f"{type(e).__name__}: {e}"}
        time.sleep(0.2)
    return jsonify(out)


@app.route("/api/us-index-debug")
def us_index_debug():
    """[확인용] 미국 지수별 후보 코드를 모두 시도해서 어떤 코드가 응답하는지 확인"""
    from datetime import datetime, timedelta
    end = kis_client.today_kst()
    start = (datetime.strptime(end, "%Y%m%d") - timedelta(days=10)).strftime("%Y%m%d")
    candidates = {
        "다우": [".DJI", "DJI", "DJIA"],
        "S&P500": ["SPX", ".INX", "SPX500"],
        "나스닥": ["COMP", ".IXIC", "IXIC"],
        "필라델피아반도체": ["SOX", ".SOX", "PHLX"],
    }
    if request.args.get("code"):   # 직접 코드 하나를 시험할 때: ?code=XXX
        candidates = {"직접": [request.args["code"]]}
    out = {"조회기간": f"{start}~{end}"}
    for name, codes in candidates.items():
        out[name] = {}
        for c in codes:
            try:
                status, body = kis_client._fetch_overseas_index_raw(c, start, end)
                rows = body.get("output2") if isinstance(body.get("output2"), list) else []
                out[name][c] = {"http": status, "rt_cd": body.get("rt_cd"), "msg1": body.get("msg1"),
                                "output1": body.get("output1"), "행수": len(rows),
                                "최근행": rows[0] if rows else None,
                                "최근3행(날짜·종가)": [{"날짜": r.get("stck_bsop_date"), "종가": r.get("ovrs_nmix_prpr")} for r in rows[:3]],
                                "확인시각": time.strftime("%H:%M:%S")}
            except Exception as e:
                out[name][c] = {"error": f"{type(e).__name__}: {e}"}
            time.sleep(0.1)   # REST 초당 호출 제한 여유
    return jsonify(out)


@app.route("/api/rate-test")
def rate_test():
    """[확인용] 지금 앱키의 실제 초당 호출 한도와 응답 속도 측정.
    삼성전자 현재가 조회를 초당 2/5/10/20건 속도로 10번씩 보냄 (속도 조절 없이 직접). 약 15초 걸림"""
    import requests as _rq
    sess = _rq.Session()
    sess.trust_env = False
    token = kis_client._get_access_token()
    headers = {"authorization": f"Bearer {token}", "appkey": kis_client.APP_KEY, "appsecret": kis_client.APP_SECRET,
               "tr_id": "FHKST01010100", "custtype": "P"}
    url = f"{kis_client.REST_BASE}/uapi/domestic-stock/v1/quotations/inquire-price"
    params = {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": "005930"}
    out = {"앱키_앞자리": kis_client.APP_KEY[:4] + "...", "측정시각": time.strftime("%H:%M:%S")}
    for rps in (2, 5, 10, 20):
        ok = limited = other = 0
        lat = []
        other_msgs = set()
        for _ in range(10):
            t0 = time.monotonic()
            try:
                r = sess.get(url, headers=headers, params=params, timeout=5)
                lat.append(time.monotonic() - t0)
                # rt_cd는 응답 끝에 있으므로 JSON으로 읽어서 판정
                try:
                    j = r.json()
                except ValueError:
                    j = {}
                if "EGW00201" in r.text or "초당 거래건수" in r.text:
                    limited += 1
                elif r.status_code == 200 and j.get("rt_cd") == "0":
                    ok += 1
                else:
                    other += 1
                    other_msgs.add(f"HTTP {r.status_code} [{j.get('msg_cd')}] {j.get('msg1') or r.text[:60]}")
            except Exception as e:
                other += 1
                other_msgs.add(f"{type(e).__name__}")
            time.sleep(max(0.0, 1.0 / rps - (time.monotonic() - t0)))
        out[f"초당 {rps}건"] = {"성공": ok, "한도초과": limited, "기타오류": other,
                              "평균응답(초)": round(sum(lat) / len(lat), 3) if lat else None,
                              **({"기타오류내용": sorted(other_msgs)[:3]} if other_msgs else {})}
        time.sleep(1.5)   # 다음 측정 전에 한도 회복
    return jsonify(out)


@app.route("/api/master-status")
def master_status():
    """종목 마스터 로딩 상태 확인용"""
    return jsonify({**stock_master.last_info, "search_list_size": len(STOCK_LIST),
                    "sample": [s for s in STOCK_LIST if "대덕" in s["name"]][:5]})


@app.route("/api/history-debug")
def history_debug():
    """기간별시세 1페이지 원본 응답을 그대로 노출 (필드/정렬/건수 검증용)"""
    code = request.args.get("code", "005930")
    end = request.args.get("end", kis_client.today_kst())
    start = request.args.get("start", "20250101")
    period = request.args.get("period", "D")
    try:
        raw = kis_client._fetch_chart_page(code, start, end, period, "0")
        rows = raw.get("output2") or []
        return jsonify({
            "rt_cd": raw.get("rt_cd"), "msg1": raw.get("msg1"),
            "row_count": len(rows),
            "first_row": rows[0] if rows else None,
            "last_row": rows[-1] if rows else None,
            "output1": raw.get("output1"),
        })
    except Exception as e:
        return jsonify({"error": f"{type(e).__name__}: {e}"})


@app.route("/api/kis-restart")
def kis_restart():
    """재배포 없이 KIS 연결 스레드를 강제로 새로 시작 (디버깅용)"""
    kis_client.restart()
    return jsonify({"ok": True, "message": "재시작 요청함, 몇 초 후 /api/kis-status 확인"})


@app.route("/api/kis-approval-direct-test")
def kis_approval_direct_test():
    """백그라운드 스레드가 실제로 사용하는 kis_client._get_approval_key()를
    그대로 호출해서 그 함수/세션 자체에 문제가 있는지 직접 확인"""
    import time as _time
    t0 = _time.time()
    try:
        key = kis_client._get_approval_key()
        return jsonify({"ok": True, "elapsed_sec": round(_time.time() - t0, 2), "key_preview": key[:8] + "..."})
    except Exception as e:
        return jsonify({"ok": False, "elapsed_sec": round(_time.time() - t0, 2), "error": f"{type(e).__name__}: {e}"})


@app.route("/api/net-test")
def net_test():
    """Shell 없이도 서버에서 직접 아웃바운드 네트워크 상태를 진단"""
    import os as _os
    import socket
    import time as _time

    import requests as _requests

    results = {}

    # 0) 프록시 관련 환경변수가 설정되어 있는지 확인 (있으면 requests가 자동으로 그쪽을 타려다 멈출 수 있음)
    results["proxy_env"] = {
        k: _os.environ.get(k) for k in
        ("HTTP_PROXY", "HTTPS_PROXY", "http_proxy", "https_proxy", "NO_PROXY", "no_proxy")
        if _os.environ.get(k)
    }

    session = _requests.Session()
    session.trust_env = False  # 환경변수의 프록시 설정을 무시하도록 강제

    # 1) REST API 포트(HTTPS, 9443) - DNS + TCP + TLS까지
    t0 = _time.time()
    try:
        r = session.get("https://openapi.koreainvestment.com:9443/", timeout=8)
        results["https_9443"] = {"ok": True, "status": r.status_code, "elapsed_sec": round(_time.time() - t0, 2)}
    except Exception as e:
        results["https_9443"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "elapsed_sec": round(_time.time() - t0, 2)}

    # 2) 웹소켓 포트(21000) - 순수 TCP 연결만 테스트 (프로토콜 핸드셰이크 전)
    t0 = _time.time()
    try:
        s = socket.create_connection(("ops.koreainvestment.com", 21000), timeout=8)
        s.close()
        results["tcp_21000"] = {"ok": True, "elapsed_sec": round(_time.time() - t0, 2)}
    except Exception as e:
        results["tcp_21000"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "elapsed_sec": round(_time.time() - t0, 2)}

    # 3) DNS 조회 자체가 되는지 (앞의 둘이 다 실패하면 이걸로 원인 좁히기)
    t0 = _time.time()
    try:
        ip = socket.gethostbyname("ops.koreainvestment.com")
        results["dns"] = {"ok": True, "resolved_ip": ip, "elapsed_sec": round(_time.time() - t0, 2)}
    except Exception as e:
        results["dns"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "elapsed_sec": round(_time.time() - t0, 2)}

    # 4) 실제 approval_key 발급 요청을 여기서 직접 한번 호출 (백그라운드 스레드가 아닌
    #    일반 요청 컨텍스트에서도 똑같이 멈추는지 확인용 - 키/시크릿 값 자체는 응답에 노출 안 함)
    t0 = _time.time()
    try:
        body = {
            "grant_type": "client_credentials",
            "appkey": kis_client.APP_KEY,
            "secretkey": kis_client.APP_SECRET,
        }
        r = session.post(f"{kis_client.REST_BASE}/oauth2/Approval", json=body, timeout=8)
        ok = r.status_code == 200 and "approval_key" in r.json()
        results["oauth_approval"] = {
            "ok": ok, "status": r.status_code,
            "elapsed_sec": round(_time.time() - t0, 2),
            "body_preview": r.text[:150],
        }
    except Exception as e:
        results["oauth_approval"] = {"ok": False, "error": f"{type(e).__name__}: {e}", "elapsed_sec": round(_time.time() - t0, 2)}

    return jsonify(results)


@app.route("/api/mode")
def mode():
    """화면에 DEMO 표시를 띄우기 위한 현재 실행 모드"""
    return jsonify({"mock": MOCK})


@app.route("/api/kis-status")
def kis_status():
    """진단용: 웹소켓 연결 단계, 마지막 에러, 캐시 원본을 그대로 보여줌"""
    return jsonify({**kis_client.get_status(), "cache": kis_client.QUOTE_CACHE})


@app.route("/manifest.json")
def manifest():
    with open(res_path("manifest.json"), encoding="utf-8") as f:
        return Response(f.read(), mimetype="application/manifest+json")


@app.route("/sw.js")
def service_worker():
    with open(res_path("sw.js"), encoding="utf-8") as f:
        # 서비스워커는 루트 스코프여야 전체 앱을 제어할 수 있음
        return Response(f.read(), mimetype="application/javascript")


@app.route("/")
def index():
    with open(res_path("index.html"), encoding="utf-8") as f:
        html = f.read()
    if MOCK:
        html = mock_kis.localize_html(html)   # CDN 주소를 로컬 파일로 바꿔 브라우저도 외부에 접속하지 않게
    return Response(html, mimetype="text/html")


kis_client.start_background()


@app.route("/api/key-expiry")
def key_expiry():
    """API 키 만료가 30일 안으로 다가왔거나 지난 것만: [{name, date, days}]. 날짜는 .env의 KB_KEY_EXPIRES / UPBIT_KEY_EXPIRES (YYYY-MM-DD).
    KB는 키가 설정돼 있으면 .env에 없어도 발급 만료일(2027-12-04)을 기본으로 씀"""
    from datetime import date
    keys = []
    kb_date = os.environ.get("KB_KEY_EXPIRES", "").strip() or ("2027-12-04" if kb_client.configured() else "")
    if kb_date:
        keys.append(("KB증권 API 키", kb_date))
    up_date = os.environ.get("UPBIT_KEY_EXPIRES", "").strip()
    if up_date:
        keys.append(("업비트 API 키", up_date))
    out = []
    for name, ds in keys:
        try:
            days = (date.fromisoformat(ds) - date.today()).days
        except ValueError:
            continue
        if days <= 30:
            out.append({"name": name, "date": ds, "days": days})
    return jsonify(out)


def _alert_prices(codes):
    """서버 알림용 현재가: 화면이 쓰는 /api/quotes와 같은 방법으로 조회 -> {코드: (이름, 가격)}"""
    with app.test_request_context("/api/quotes", query_string={"codes": ",".join(codes)}):
        data = quotes().get_json()
    return {q["code"]: (q.get("name") or q["code"], q.get("price")) for q in data if q.get("price")}


def _report_quotes(codes):
    """일일 리포트용: {코드: {price, change}} (화면 시세와 같은 방법, change는 전일 종가 대비 금액)"""
    with app.test_request_context("/api/quotes", query_string={"codes": ",".join(codes)}):
        data = quotes().get_json()
    return {q["code"]: {"price": q.get("price"), "change": q.get("change")} for q in data}


def _is_trade_day_kst():
    from datetime import datetime, timedelta, timezone
    k = datetime.now(timezone(timedelta(hours=9)))
    try:
        return k.strftime("%Y%m%d") not in set(kis_client.get_holidays().get("days") or [])
    except Exception:
        return True


@app.route("/api/fill-events")
def fill_events():
    """체결 알림 이벤트 (화면이 주기적으로 가져가 토스트로 띄움). since 없으면 마지막 id 만"""
    since = request.args.get("since", type=int)
    return jsonify(fill_notifier.get_events(since))


def _fill_fetch():
    """체결 알림용: 오늘 주문 전체와 조회에 성공한 계좌 id"""
    d = kb_client.get_orders(None, "0")
    failed = {e["name"] for e in d.get("errors", [])}
    return {"date": d["date"], "orders": d["orders"], "okAccIds": [a["id"] for a in kb_client.ACCOUNTS if a["name"] not in failed]}


REPORT_KEEP = int(os.environ.get("REPORT_KEEP", "90") or 90)   # 서버에 보관할 일일 리포트 PDF 개수


def _report_coin():
    """요약 카드용 업비트 잔고 (없거나 실패하면 None -> 카드에 코인 줄 없음)"""
    try:
        return upbit_client.get_balance(force=True) if upbit_client.configured() else None
    except Exception as e:
        print(f"[일일리포트] 코인 조회 실패(카드에서 빠짐): {type(e).__name__}: {e}", flush=True)
        return None


def _report_card(sm):
    """장 마감 요약 이미지 카드(PNG)를 만들어 경로를 돌려줌 (reports 폴더의 summary.png, 매번 덮어씀). 실패하면 예외 -> 글자 요약을 대신 보냄"""
    import report_card
    folder = app_path("reports")
    os.makedirs(folder, exist_ok=True)
    return report_card.render(sm, os.path.join(folder, "summary-card.png"))


def _report_pdf(bal, quotes, stamp, path=None):
    """일일 리포트 PDF를 만들어 파일 경로를 돌려줌 (글꼴·라이브러리가 없으면 예외 -> 호출한 쪽이 요약만 보냄).
    부가 정보(코인·자산 추이·52주·주문·휴장 메모)는 하나가 실패해도 그 부분만 빠짐"""
    import daily_report
    import report_pdf
    accounts = daily_report.analyze(bal.get("accounts", []), quotes)

    def safe(what, fn, default=None):
        try:
            return fn()
        except Exception as e:
            print(f"[일일리포트] {what} 조회 실패(PDF에서 빠짐): {type(e).__name__}: {e}", flush=True)
            return default

    coin = safe("코인", lambda: upbit_client.get_balance(force=True)) if upbit_client.configured() else None
    history = [{"date": d, **v} for d, v in sorted(_read_assets().items())]
    w52 = {}
    for code in sorted({r["code"] for a in accounts for r in a["rows"]}):
        info = safe(f"52주({code})", lambda: kis_client.get_stock_info(code))
        if info:
            w52[code] = {"high": info.get("w52_high"), "low": info.get("w52_low")}
    orders = (safe("주문 내역", lambda: kb_client.get_orders(None, "0")) or {}).get("orders", [])
    notes = []
    days = set((safe("휴장일", kis_client.get_holidays) or {}).get("days") or [])
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone(timedelta(hours=9)))
    nxt = now + timedelta(days=1)
    if nxt.weekday() >= 5 or nxt.strftime("%Y%m%d") in days:
        notes.append(f"내일({nxt.strftime('%m/%d')})은 휴장일이에요.")
    else:
        notes.append(f"내일({nxt.strftime('%m/%d')})은 정상 개장일이에요.")
    upcoming = sorted(d for d in days if now.strftime("%Y%m%d") < d <= (now + timedelta(days=45)).strftime("%Y%m%d"))
    if upcoming:
        notes.append("다음 평일 휴장일: " + ", ".join(f"{d[4:6]}/{d[6:]}" for d in upcoming[:3]))
    if not path:
        folder = app_path("reports")   # 날짜별로 서버에 보관 (같은 날 다시 만들면 덮어씀)
        os.makedirs(folder, exist_ok=True)
        path = os.path.join(folder, f"StockTick-수익률리포트-{now.strftime('%Y%m%d')}.pdf")
    out = report_pdf.render(path, {"stamp": stamp, "accounts": accounts, "coin": coin, "history": history, "w52": w52,
                                    "orders": orders, "notes": notes, "errors": bal.get("errors") or []})
    old = sorted(f for f in os.listdir(os.path.dirname(out)) if f.startswith("StockTick-수익률리포트-") and f.endswith(".pdf"))[:-REPORT_KEEP]
    for f in old:   # 최근 REPORT_KEEP개만 보관
        try:
            os.remove(os.path.join(os.path.dirname(out), f))
        except OSError:
            pass
    return out


@app.route("/api/daily-report-test")
def daily_report_test():
    """[확인용] 장 마감 수익률 리포트를 시간·하루 한 번 제한 없이 지금 만들어 보여 줌 (이 PC에서만). ?send=1 이면 텔레그램으로도 전송"""
    import daily_report
    try:
        bal = kb_client.get_balance(force=True)
        codes = sorted({h["code"] for a in bal.get("accounts", []) for h in a.get("holdings") or []})
        text = daily_report.build_message(bal.get("accounts", []), _report_quotes(codes) if codes else {}, bal.get("errors"), time.strftime("%m/%d %H:%M"))
        send = bool(text) and request.args.get("send") == "1"
        if send and not alert_notifier.configured():
            return jsonify({"ok": False, "error": ".env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 없어요", "text": text}), 400
        pdf_err, path = None, None
        if text and request.args.get("pdf", "1") != "0":   # 상세 PDF도 만들어 봄 (?send=1이면 요약 다음에 같이 전송, ?pdf=0이면 건너뜀)
            try:
                path = _report_pdf(bal, _report_quotes(codes) if codes else {}, time.strftime("%m/%d %H:%M"))
            except Exception as e:
                pdf_err = f"{type(e).__name__}: {e}"
        card_err = None
        if send:
            try:   # 이미지 카드 우선, 실패하면 글자 요약 (?card=0 이면 글자만)
                if request.args.get("card", "1") == "0":
                    raise RuntimeError("card=0")
                sm = daily_report.summary(bal.get("accounts", []), _report_quotes(codes) if codes else {}, bal.get("errors"), time.strftime("%m/%d %H:%M"), _report_coin())
                alert_notifier.send_photo(_report_card(sm), daily_report.card_caption(sm))
            except Exception as e:
                card_err = f"{type(e).__name__}: {e}"
                alert_notifier.send(text)
            if path:
                try:
                    alert_notifier.send_document(path, "장 마감 수익률 상세")
                except Exception as e:
                    pdf_err = f"{type(e).__name__}: {e}"
        return jsonify({"ok": True, "sent": send, "text": text, "pdfError": pdf_err, "cardError": card_err})
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 502


@app.route("/api/upbit-notice-status")
def upbit_notice_status():
    """[확인용] 업비트 공지 알림 상태. ?send=1 이면 샘플 공지를 텔레그램으로 한 통 (이 PC에서만)"""
    if not _is_local_request():
        return jsonify({"ok": False, "error": "이 PC에서만 볼 수 있어요"}), 403
    out = {"ok": True, "configured": upbit_client.configured(), "telegram": alert_notifier.configured(),
           "categories": upbit_notice.categories(), "status": dict(upbit_notice.status)}
    if request.args.get("send") == "1":
        if not alert_notifier.configured():
            return jsonify({"ok": False, "error": ".env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 없어요"}), 400
        try:
            alert_notifier.send(upbit_notice.format_notice({"type": "announcement", "event_type": "CREATED", "category": "trade", "title": "[샘플] 업비트 공지 알림 테스트",
                                                             "url": "https://upbit.com/service_center/notice", "listed_at": time.strftime("%Y-%m-%dT%H:%M:%S+09:00")}))
            out["sent"] = True
        except Exception as e:
            return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 502
    return jsonify(out)


def _event_codes():
    """이벤트 알림 대상: (보유 종목 코드, 관심종목 코드, {코드: 이름}) — 국내 6자리만"""
    held, names = [], {}
    try:
        for a in (kb_client.get_balance().get("accounts") or []):
            for h in a.get("holdings") or []:
                if h["code"] not in held:
                    held.append(h["code"])
                names[h["code"]] = h.get("name") or h["code"]
    except Exception as e:
        print(f"[이벤트알림] 보유 종목 조회 실패: {type(e).__name__}: {e}", flush=True)
    watch = []
    try:
        with alert_notifier.file_lock:
            data = json.load(open(WATCH_FILE, encoding="utf-8"))
        for g in data.get("groups", []):
            for it in g.get("items", []):
                c = it.get("code") or ""
                if len(c) == 6 and c.isalnum() and c not in watch:
                    watch.append(c)
                    names.setdefault(c, it.get("name") or c)
    except Exception:
        pass
    return held, watch, names


def _event_ctx():
    cache = {"at": 0, "v": ([], [], {})}

    def codes():
        if time.time() - cache["at"] > 60:
            cache["v"], cache["at"] = _event_codes(), time.time()
        return cache["v"]

    ctx = {"held": lambda: codes()[0], "watch": lambda: codes()[1], "names": lambda: codes()[2],
           "news": kis_client.get_news_titles, "tags": lambda c: kis_client.get_stock_info(c).get("status") or [],
           "events": kis_client.get_ksd_events}
    if kb_client.configured():
        ctx["rights"], ctx["deposits"] = kb_client.get_rights, kb_client.get_dividend_deposits
    return ctx


@app.route("/api/event-test")
def event_test():
    """[확인용] 종목 이벤트 알림 상태·샘플. ?send=1 이면 샘플 알림 한 통, ?what=news|status|schedule|rights|deposits&code=005930 이면 그 조회 결과를 그대로 (이 PC에서만)"""
    if not _is_local_request():
        return jsonify({"ok": False, "error": "이 PC에서만 볼 수 있어요"}), 403
    what, code = request.args.get("what", ""), request.args.get("code", "005930").strip()
    try:
        if what == "news":
            return jsonify({"ok": True, "items": kis_client.get_news_titles(code)})
        if what == "status":
            return jsonify({"ok": True, "tags": kis_client.get_stock_info(code).get("status")})
        if what == "schedule":
            kind = request.args.get("kind", "dividend")
            return jsonify({"ok": True, "items": kis_client.get_ksd_events(kind, code, event_notifier._ymd(), event_notifier._ymd(None, 120))})
        if what == "rights":
            return jsonify({"ok": True, **kb_client.get_rights()})
        if what == "deposits":
            return jsonify({"ok": True, **kb_client.get_dividend_deposits(int(request.args.get("days", "30")))})
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 502
    out = {"ok": True, "telegram": alert_notifier.configured(), "status": {k: v for k, v in event_notifier.status.items()}}
    if request.args.get("send") == "1":
        if not alert_notifier.configured():
            return jsonify({"ok": False, "error": ".env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 없어요"}), 400
        alert_notifier.send(event_notifier.news_text("삼성전자", "보유", {"title": "[샘플] 종목 이벤트 알림 테스트", "time": time.strftime("%m/%d %H:%M"), "source": "StockTick"}))
        out["sent"] = True
    return jsonify(out)


@app.route("/api/telegram-test")
def telegram_test():
    """[확인용] 텔레그램으로 테스트 메시지 한 통 (이 PC에서만)"""
    if not alert_notifier.configured():
        return jsonify({"ok": False, "error": ".env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID가 없어요"}), 400
    try:
        alert_notifier.send("StockTick 테스트 알림이에요. 이 메시지가 보이면 서버 가격 알림이 연결된 거예요.")
        return jsonify({"ok": True})
    except Exception as e:
        return jsonify({"ok": False, "error": f"{type(e).__name__}: {e}"}), 502


if not MOCK:
    alert_notifier.start(WATCH_FILE, _alert_prices)
    if kb_client.configured():
        fill_notifier.start(_fill_fetch, alert_notifier.send if alert_notifier.configured() else None, _alert_prices, float(os.environ.get("FILL_NEAR_PCT", "3") or 0))
    if kb_client.configured() and alert_notifier.configured() and os.environ.get("DAILY_REPORT", "1").strip() != "0":
        import daily_report   # 장 마감(15:40) 계좌별·종목별 오늘 수익률을 텔레그램으로
        daily_report.start(lambda: kb_client.get_balance(force=True), _report_quotes, alert_notifier.send, app_path("daily_report.json"), _is_trade_day_kst,
                           pdf_fn=_report_pdf, doc_fn=alert_notifier.send_document, card_fn=_report_card, photo_fn=alert_notifier.send_photo, coin_fn=_report_coin)
    if upbit_client.configured() and alert_notifier.configured():   # 업비트 새 공지 → 텔레그램 (UPBIT_NOTICE=0 이면 끔)
        upbit_notice.start(upbit_client._jwt, alert_notifier.send)
    if alert_notifier.configured() and os.environ.get("EVENT_NOTIFY", "1").strip() != "0":   # 보유·관심종목 공시·일정·상태 + KB 권리·배당 입금 → 텔레그램
        event_notifier.start(_event_ctx(), alert_notifier.send, app_path("event_seen.json"))
    backup.start(WATCH_FILE, app_path("backups"), alert_notifier.file_lock)   # 관심종목 하루 한 번 날짜별 백업 (최근 7개)
    threading.Thread(target=_auto_record_assets, daemon=True, name="asset-recorder").start()   # 전체 자산 하루 한 번 자동 기록


if __name__ == "__main__":
    if _opens_own_window():
        # 실행 파일(과 데모 모드): 앱 창을 직접 띄움 (배치 파일 불필요). 개발 중(python app.py)에는 배치 파일이 띄움
        if _idle_exit_enabled():
            print(f"StockTick 서버를 시작해요 ({APP_URL}). 앱 창을 닫으면 약 {IDLE_EXIT_SEC // 60}분 뒤 서버도 종료돼요.", flush=True)
        else:
            print(f"StockTick 서버를 시작해요 ({APP_URL}). 자동 종료가 꺼져 있어서 이 창을 닫아야 서버가 꺼져요.", flush=True)
        threading.Thread(target=_open_when_ready, daemon=True).start()
        if _idle_exit_enabled():
            threading.Thread(target=_idle_watchdog, daemon=True).start()
        # 2초마다 오는 시세 요청 기록은 로그가 커지기만 하므로 경고 이상만 남김
        import logging
        logging.getLogger("werkzeug").setLevel(logging.WARNING)
    if not MOCK:   # 폰에서 접속할 주소 안내 (데모는 이 PC에서만 열려서 안내하지 않음)
        try:
            _lan, _ts = _phone_urls()
            if _lan or _ts:
                print("폰에서 접속하려면 (PC와 같은 Wi-Fi):  " + "  또는  ".join(_lan or ["(사설 IP를 못 찾았어요. ipconfig로 확인하세요)"]), flush=True)
                if _ts:
                    print("Tailscale로 접속하려면:  " + "  또는  ".join(_ts), flush=True)
        except Exception:
            pass
    # debug=True의 자동 재시작 기능은 프로세스를 두 번 띄워서
    # KIS 웹소켓 세션도 두 번 생성되는 문제가 있어 reloader는 꺼둠.
    # 실행 파일에서는 디버그 모드를 끔 (오류 화면에 내부 정보가 노출되지 않게)
    app.run(host="127.0.0.1" if MOCK else "0.0.0.0", port=PORT, debug=_debug_mode(), use_reloader=False)
