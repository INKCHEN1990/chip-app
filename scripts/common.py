"""共用工具：連線、數字轉換、讀寫資料檔。"""
import datetime as dt
import json
import os
import re
import time

import requests

DATA = os.environ.get("DATA_DIR", "site-data")
TW = dt.timezone(dt.timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120 Safari/537.36"

S = requests.Session()
S.headers["User-Agent"] = UA


def log(*a):
    print(*a, flush=True)


def num(x):
    """'1,234.5' -> 1234.5；'--'、空白、除權息等 -> None"""
    if x is None:
        return None
    s = re.sub(r"<[^>]+>", "", str(x)).replace(",", "").replace("+", "").strip()
    if s in ("", "-", "--", "---", "X"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def sign_of(x):
    s = re.sub(r"<[^>]+>", "", str(x))
    return -1 if "-" in s else 1


def get(url, params=None, method="GET", data=None, tries=3):
    for i in range(tries):
        try:
            r = S.request(method, url, params=params, data=data, timeout=40)
            if r.status_code == 200:
                return r
            log("  HTTP", r.status_code, url)
        except requests.RequestException as e:
            log("  連線錯誤", e.__class__.__name__, url)
        time.sleep(6 * (i + 1))
    return None


def load(path, default):
    p = os.path.join(DATA, path)
    try:
        with open(p, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, obj):
    p = os.path.join(DATA, path)
    os.makedirs(os.path.dirname(p) or ".", exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))


def today():
    return dt.datetime.now(TW).date()
