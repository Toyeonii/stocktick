"""서버 쪽 가격 알림: 앱 화면이 꺼져 있어도 목표가·손절가에 닿으면 텔레그램으로 알려 줌.

- 알림 값(alertUp/alertDown)은 관심종목 파일(watchlists.json)에 이미 들어 있어서, 서버가 주기적으로 그 파일을 읽어 시세와 비교함
- 알린 알림은 화면과 똑같이 파일에서 지움(한 번만 알림). 화면이 예전 목록으로 다시 저장해도 10분 안에는 다시 알리지 않고 다시 지움
- .env에 TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID 가 없으면 아무것도 하지 않음 (화면 알림은 예전 그대로)
"""
import json
import os
import threading
import time
import urllib.parse
import urllib.request

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
INTERVAL_SEC = 20
FIRE_TTL_SEC = 600

file_lock = threading.Lock()   # 관심종목 파일을 읽고 쓰는 쪽(화면 저장, 이 스캔)이 서로 덮어쓰지 않게
_fired = {}   # (code, kind, 값) -> 알린 시각


def configured():
    return bool(TOKEN and CHAT_ID)


def send(text):
    """텔레그램 메시지 한 통. 실패하면 예외"""
    body = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": text}).encode("utf-8")
    req = urllib.request.Request(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=body, method="POST")
    with urllib.request.urlopen(req, timeout=10) as r:
        if r.status != 200:
            raise RuntimeError(f"텔레그램 응답 {r.status}")


def send_document(path, caption=""):
    """텔레그램으로 파일(PDF 등) 한 개. 실패하면 예외"""
    import requests
    with open(path, "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendDocument", data={"chat_id": CHAT_ID, "caption": caption},
                          files={"document": (os.path.basename(path), f)}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"텔레그램 파일 전송 응답 {r.status_code}")


def send_photo(path, caption=""):
    """텔레그램으로 사진 한 장 (PNG). 실패하면 예외"""
    import requests
    with open(path, "rb") as f:
        r = requests.post(f"https://api.telegram.org/bot{TOKEN}/sendPhoto", data={"chat_id": CHAT_ID, "caption": caption},
                          files={"photo": (os.path.basename(path), f)}, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"텔레그램 사진 전송 응답 {r.status_code}")


def _fmt(code, x):
    if code.startswith("US."):
        return f"${x:,.2f}"
    s = f"{x:,.0f}" if x >= 100 else f"{x:,.4f}".rstrip("0").rstrip(".")
    return s + "원"


def _collect(data):
    """{(code, kind, 값)} 와 코드 목록"""
    alerts, codes = set(), []
    for g in data.get("groups", []):
        for it in g.get("items", []):
            for kind, key in (("up", "alertUp"), ("down", "alertDown")):
                v = it.get(key)
                if isinstance(v, (int, float)) and v > 0:
                    alerts.add((it["code"], kind, v))
                    if it["code"] not in codes:
                        codes.append(it["code"])
    return alerts, codes


def scan_once(watch_file, fetch_prices, send_fn=send, now=None):
    """한 번 확인. 알린 개수를 돌려줌. fetch_prices(codes) -> {code: (이름, 가격)}"""
    now = now if now is not None else time.time()
    try:
        with open(watch_file, encoding="utf-8") as f:
            alerts, codes = _collect(json.load(f))
    except (FileNotFoundError, ValueError):
        return 0
    if not alerts:
        return 0
    prices = fetch_prices(codes)
    done = set()   # 알렸거나 이미 알려서 지울 것
    sent = 0
    for code, kind, v in sorted(alerts):
        k = (code, kind, v)
        if k in _fired and now - _fired[k] < FIRE_TTL_SEC:
            done.add(k)   # 화면이 예전 목록을 다시 저장한 경우 -> 다시 알리지 않고 지움
            continue
        name_price = prices.get(code)
        if not name_price or not (name_price[1] and name_price[1] > 0):
            continue
        name, price = name_price
        if kind == "up" and price >= v:
            text = f"목표가 도달: {name}\n현재 {_fmt(code, price)} (목표 {_fmt(code, v)} 이상)"
        elif kind == "down" and price <= v:
            text = f"손절가 도달: {name}\n현재 {_fmt(code, price)} (손절 {_fmt(code, v)} 이하)"
        else:
            continue
        try:
            send_fn(text)
        except Exception as e:
            print(f"[알림] 텔레그램 전송 실패, 다음에 다시 시도: {type(e).__name__}: {e}", flush=True)
            continue
        _fired[k] = now
        done.add(k)
        sent += 1
    if done:
        with file_lock:   # 가격 조회 중에 화면이 저장했을 수 있으니 다시 읽어서 해당 알림만 지움
            with open(watch_file, encoding="utf-8") as f:
                data = json.load(f)
            for g in data.get("groups", []):
                for it in g.get("items", []):
                    for kind, key in (("up", "alertUp"), ("down", "alertDown")):
                        if (it.get("code"), kind, it.get(key)) in done:
                            del it[key]
            tmp = watch_file + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, watch_file)
    return sent


def start(watch_file, fetch_prices):
    if not configured():
        return False

    def loop():
        print("[알림] 서버 가격 알림 켜짐 (텔레그램)", flush=True)
        while True:
            try:
                scan_once(watch_file, fetch_prices)
            except Exception as e:
                print(f"[알림] 확인 중 오류: {type(e).__name__}: {e}", flush=True)
            time.sleep(INTERVAL_SEC)

    threading.Thread(target=loop, daemon=True).start()
    return True
