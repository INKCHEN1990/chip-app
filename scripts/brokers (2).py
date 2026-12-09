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


def decode(b):
    """證交所的檔案可能是 UTF-8 也可能是 Big5，兩種都試"""
    for enc in ("utf-8-sig", "cp950"):
        try:
            return b.decode(enc)
        except UnicodeDecodeError:
            pass
    return b.decode("cp950", errors="replace")


def form_fields(html):
    """把網頁上表單的欄位全部讀出來，不用猜欄位名稱"""
    fields, names = {}, []
    for tag in re.findall(r"<input[^>]*>", html, re.I):
        name = re.search(r'name="([^"]*)"', tag)
        if not name:
            continue
        name = name.group(1)
        typ = (re.search(r'type="([^"]*)"', tag) or [None, "text"])[1].lower()
        val = re.search(r'value="([^"]*)"', tag)
        val = val.group(1) if val else ""
        names.append((name, typ, val))
        if typ in ("radio", "checkbox") and "checked" not in tag.lower():
            continue
        if typ in ("submit", "button", "image"):
            continue
        fields[name] = val
    return fields, names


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
                if not shown:
                    text = re.sub(r"<[^>]+>|\s+", " ", html)[:200]
                    log(f"  找不到驗證碼圖片：HTTP {r.status_code}，長度 {len(html)}，內容：{text}")
                    shown = True
                time.sleep(5)
                continue
            img = s.get(urljoin(r.url, m.group(1)), timeout=30).content
            cap = re.sub(r"[^A-Z0-9]", "", ocr.classification(img).upper())
            fields, names = form_fields(html)
            stk = next((n for n, t, v in names if "stkno" in n.lower()), "TextBox_Stkno")
            capf = next((n for n, t, v in names if "captcha" in n.lower() and t == "text"), "CaptchaControl1")
            btn = next(((n, v) for n, t, v in names if t == "submit"), ("btnOK", "查詢"))
            if attempt == 0 and code == FIRST[0]:
                log(f"  表單欄位：{[(n, t) for n, t, v in names if not n.startswith('__')]}")
            fields[stk] = code
            fields[capf] = cap
            fields[btn[0]] = btn[1]
            res = s.post(r.url, data=fields, timeout=30).text
            if "HyperLink_DownloadCSV" not in res and "bsContent" not in res:
                if "查無資料" in res:
                    log("  查無資料")
                    return None
                msg = re.findall(r"驗證碼[^<\s]{0,10}|錯誤[^<\s]{0,20}|[^<>\s]{0,10}失敗[^<\s]{0,10}", res)
                log(f"  第{attempt + 1}次：辨識成 {cap!r}，沒成功；網頁訊息：{msg[:3] or re.sub(r'<[^>]+>|\s+', ' ', res)[:120]}")
                time.sleep(3)
                continue
            txt = decode(s.get(BASE + "bsContent.aspx", timeout=30).content)
            data = parse(txt)
            if data["buy"] or data["sell"]:
                log(f"  成功（第{attempt + 1}次）")
                return data
            log(f"  下載的內容讀不出資料，開頭：{txt[:150]!r}")
        except requests.RequestException as e:
            log("  連線錯誤", e.__class__.__name__)
            time.sleep(10)
    return None


FIRST = [""]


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
    FIRST[0] = codes[0] if codes else ""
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
