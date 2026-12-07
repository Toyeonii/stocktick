"""관심종목 자동 백업: watchlists.json(보유 수량·평단·알림 값)을 하루 한 번 날짜별 사본으로 남김.

- backups/watchlists-YYYYMMDD.json, 최근 KEEP개만 유지 (오래된 것은 지움)
- 같은 날 안에서는 내용이 바뀌었을 때만 그날 파일을 덮어씀. 파일이 없거나 비어 있으면 아무것도 안 함
- 서버를 켤 때 한 번, 그 뒤 6시간마다 확인. 복원은 backups 안의 파일을 watchlists.json 자리에 복사하면 됨 (앱의 '관심종목 복원'으로 올려도 됨)
"""
import glob
import json
import os
import shutil
import threading
import time

KEEP = 7
INTERVAL_SEC = 6 * 3600


def snapshot(watch_file, backup_dir, today=None, keep=KEEP):
    """한 번 백업. 새로 쓰면 그 경로, 안 썼으면 None"""
    try:
        with open(watch_file, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, ValueError, OSError):
        return None
    if not isinstance(data, dict) or not data.get("groups"):
        return None   # 비어 있거나 깨진 파일로 좋은 백업을 덮어쓰지 않게
    today = today or time.strftime("%Y%m%d")
    os.makedirs(backup_dir, exist_ok=True)
    dest = os.path.join(backup_dir, f"watchlists-{today}.json")
    if os.path.exists(dest):
        try:
            with open(dest, encoding="utf-8") as f:
                if json.load(f) == data:
                    return None
        except (ValueError, OSError):
            pass
    tmp = dest + ".tmp"
    shutil.copyfile(watch_file, tmp)
    os.replace(tmp, dest)
    files = sorted(glob.glob(os.path.join(backup_dir, "watchlists-*.json")))
    for old in files[:-keep] if keep > 0 else []:
        try:
            os.remove(old)
        except OSError:
            pass
    return dest


def start(watch_file, backup_dir, lock=None):
    def loop():
        while True:
            try:
                if lock:
                    with lock:   # 화면 저장·서버 알림이 파일을 쓰는 도중에 복사하지 않게
                        snapshot(watch_file, backup_dir)
                else:
                    snapshot(watch_file, backup_dir)
            except Exception as e:
                print(f"[백업] 관심종목 백업 실패: {type(e).__name__}: {e}", flush=True)
            time.sleep(INTERVAL_SEC)

    threading.Thread(target=loop, daemon=True).start()
