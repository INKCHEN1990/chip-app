"""抓自選股（watchlist.txt）的券商分點進出，存每檔前 15 大買超、賣超。
資料來源：證交所「買賣日報表查詢系統」，每次查詢要辨識驗證碼。
只能抓「當天」的資料，所以要每天收盤後跑。目前只支援上市股票。
"""
import csv
import io
import re
import time

import requests
from urllib.parse import urljoin

from common import UA, load, log, num, save, today

BASE = "https://bsr.twse.com.tw/bshtm/"
KEEP = 20  # 每檔保留幾天


def hidden(html, name):
    m = re.search(r'id="%s"[^>]*value="([^"]*)"' % name, html)
    return m.group(1) if m else ""


def parse(txt):
    agg = {}
    for row in csv.reader(io.StringIO(txt)):
        for k in (0, 6):  # 一列左右各一筆
            seg = row[k:k + 5]
            if len(seg) < 5 or not seg[0].strip().isdigit():
                continue
            name = seg[1].strip().replace("　", "").replace(" ", "")
            price, b, s = num(seg[2]), num(seg[3]) or 0, num(seg[4]) or 0
            if price is None:
                continue
            a = agg.setdefault(name, [0, 0, 0])
            a[0] += b
            a[1] += s
            a[2] += price * (b + s)
    rows = []
    for name, (b, s, amt) in agg.items():
        rows.append([name[4:] or name, round(b / 1000), round(s / 1000), round(amt / (b + s), 2) if b + s else 0])
    by_net = sorted(rows, key=lambda x: x[1] - x[2])
    return {"buy": [r for r in by_net[::-1][:15] if r[1] - r[2] > 0],
            "sell": [r for r in by_net[:15] if r[1] - r[2] < 0]}


def one(code, ocr):
    shown = False
    for attempt in range(6):
        s = requests.Session()
        s.headers["User-Agent"] = UA
        try:
            r = s.get(BASE + "bsMenu.aspx", timeout=30)
            html = r.text
            m = re.search(r'src=["\']?([^"\'>\s]*CaptchaImage\.aspx\?guid=[^"\'>\s]+)', html, re.I)
            if not m:
                if not shown:  # 只印一次，方便判斷是不是被擋
                    text = re.sub(r"<[^>]+>|\s+", " ", html)[:200]
                    log(f"  找不到驗證碼圖片：HTTP {r.status_code}，網址 {r.url}，長度 {len(html)}")
                    log(f"  網頁內容開頭：{text}")
                    shown = True
                time.sleep(5)
                continue
            img = s.get(urljoin(r.url, m.group(1)), timeout=30).content
            cap = re.sub(r"[^A-Z0-9]", "", ocr.classification(img).upper())
            if len(cap) != 5:
                continue
            form = {"__EVENTTARGET": "", "__EVENTARGUMENT": "", "__LASTFOCUS": "",
                    "__VIEWSTATE": hidden(html, "__VIEWSTATE"),
                    "__VIEWSTATEGENERATOR": hidden(html, "__VIEWSTATEGENERATOR"),
                    "__EVENTVALIDATION": hidden(html, "__EVENTVALIDATION"),
                    "RadioButton_Normal": "RadioButton_Normal", "TextBox_Stkno": code,
                    "CaptchaControl1": cap, "btnOK": "查詢"}
            res = s.post(BASE + "bsMenu.aspx", data=form, timeout=30).text
            if "HyperLink_DownloadCSV" not in res:
                if "查無資料" in res:
                    log("  查無資料")
                    return None
                time.sleep(3)
                continue
            txt = s.get(BASE + "bsContent.aspx", timeout=30).content.decode("cp950", errors="replace")
            data = parse(txt)
            if data["buy"] or data["sell"]:
                return data
        except requests.RequestException as e:
            log("  連線錯誤", e.__class__.__name__)
            time.sleep(10)
    return None


def main():
    import ddddocr
    ocr = ddddocr.DdddOcr(show_ad=False)
    codes = []
    with open("watchlist.txt", encoding="utf-8") as f:
        for line in f:
            m = re.match(r"\s*([0-9A-Z]{4,6})", line.split("#")[0])
            if m:
                codes.append(m.group(1))
    stocks = {c: m for c, n, m in load("stocks.json", [])}
    dates = load("market.json", {}).get("dates") or [today().strftime("%Y%m%d")]
    ds = dates[0]
    ok = fail = 0
    for code in codes:
        if ok == 0 and fail >= 3:
            log("前 3 檔都失敗，看起來是被擋了，先停止，省得白跑")
            break
        if stocks.get(code) == "上櫃":
            log(code, "是上櫃股票，分點先跳過")
            continue
        log("分點：", code)
        data = one(code, ocr)
        if data:
            old = load(f"br/{code}.json", {"d": {}})
            old["d"][ds] = data
            old["d"] = {d: old["d"][d] for d in sorted(old["d"], reverse=True)[:KEEP]}
            save(f"br/{code}.json", old)
            ok += 1
        else:
            fail += 1
        time.sleep(4)
    log(f"分點完成 {ok}/{len(codes)} 檔")


if __name__ == "__main__":
    main()
