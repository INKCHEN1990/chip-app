"""每天收盤後抓：加權指數、全部上市股票日K、三大法人、融資融券、外資持股、
台指期/電子期收盤、期貨三大法人未平倉；上櫃股票先抓收盤價。

用法：
  python scripts/daily.py               抓今天
  python scripts/daily.py --backfill 60 回補最近 60 個交易日（第一次用）
  python scripts/daily.py --date 20261204
"""
import argparse
import csv
import datetime as dt
import io
import re
import time

from common import get, load, log, num, save, sign_of, today

KEEP_ROWS = 300      # 每檔股票保留幾天 K 線
KEEP_DAYS = 120      # 大盤資料保留幾天
TWSE = "https://www.twse.com.tw/rwd/zh/"


# ---------- 證交所 ----------
def twse(path, **params):
    time.sleep(3.5)  # 放慢速度，避免被擋
    r = get(TWSE + path, dict(params, response="json"))
    if not r:
        return None
    try:
        j = r.json()
    except ValueError:
        log("  不是 JSON，可能被擋了：", path)
        return None
    return j if j.get("stat") == "OK" else None


def tables(j):
    if j.get("tables"):
        return [t for t in j["tables"] if t.get("fields")]
    return [{"title": j.get("title", ""), "fields": j.get("fields", []), "data": j.get("data", [])}]


def col(fields, name, exact=False):
    fields = [str(f).strip() for f in fields]
    if name in fields:
        return fields.index(name)
    if exact:
        return None
    for i, f in enumerate(fields):
        if name in f:
            return i
    return None


def fetch_prices(d):
    j = twse("afterTrading/MI_INDEX", date=d, type="ALLBUT0999")
    if not j:
        return None, None
    taiex, out = None, {}
    for t in tables(j):
        F, rows = t["fields"], t["data"]
        if col(F, "收盤指數") is not None:
            for r in rows:
                if str(r[0]).strip() == "發行量加權股價指數":
                    taiex = {"c": num(r[col(F, "收盤指數")]),
                             "chg": sign_of(r[col(F, "漲跌(+/-)")]) * (num(r[col(F, "漲跌點數")]) or 0)}
        ic, icl = col(F, "證券代號"), col(F, "收盤價")
        if ic is None or icl is None:
            continue
        inm, io_, ih, il = col(F, "證券名稱"), col(F, "開盤價"), col(F, "最高價"), col(F, "最低價")
        isg, idf, iv = col(F, "漲跌(+/-)"), col(F, "漲跌價差"), col(F, "成交股數")
        for r in rows:
            c = num(r[icl])
            if c is None:
                continue
            out[str(r[ic]).strip()] = {
                "n": str(r[inm]).strip(), "o": num(r[io_]) or c, "h": num(r[ih]) or c, "l": num(r[il]) or c,
                "c": c, "chg": sign_of(r[isg]) * (num(r[idf]) or 0), "v": round((num(r[iv]) or 0) / 1000)}
    return out or None, taiex


def fetch_inst(d):
    j = twse("fund/T86", date=d, selectType="ALLBUT0999")
    out = {}
    if not j:
        return out
    F = j["fields"]
    ic = col(F, "證券代號")
    fa = col(F, "外陸資買賣超股數")
    fb = col(F, "外資自營商買賣超股數", exact=True)
    it = col(F, "投信買賣超股數", exact=True)
    idl = col(F, "自營商買賣超股數", exact=True)
    for r in j["data"]:
        f = (num(r[fa]) or 0) + ((num(r[fb]) or 0) if fb is not None else 0)
        t = (num(r[it]) or 0) if it is not None else 0
        dl = (num(r[idl]) or 0) if idl is not None else 0
        out[str(r[ic]).strip()] = [round(f / 1000), round(t / 1000), round(dl / 1000)]
    return out


def fetch_margin(d):
    j = twse("marginTrading/MI_MARGN", date=d, selectType="ALL")
    out = {}
    if not j:
        return out
    for t in tables(j):
        F = t["fields"]
        if not F or str(F[0]).strip() != "代號":
            continue
        for r in t["data"]:
            # 欄位順序：代號 名稱 融資(買 賣 現償 前日餘額 今日餘額 限額) 融券(買 賣 現償 前日餘額 今日餘額 限額) ...
            mb, mp, sb, sp = num(r[6]), num(r[5]), num(r[12]), num(r[11])
            if mb is None:
                continue
            out[str(r[0]).strip()] = [int(mb), int(mb - (mp or 0)), int(sb or 0), int((sb or 0) - (sp or 0))]
    return out


def fetch_qfii(d):
    j = twse("fund/MI_QFIIS", date=d, selectType="ALLBUT0999")
    out = {}
    if not j:
        return out
    F = j["fields"]
    ic, ip = col(F, "證券代號"), col(F, "全體外資及陸資持股比率")
    if ic is None or ip is None:
        return out
    for r in j["data"]:
        v = num(r[ip])
        if v is not None:
            out[str(r[ic]).strip()] = v
    return out


def fetch_spot(d):
    j = twse("fund/BFI82U", dayDate=d, type="day")
    if not j:
        return None
    f = t = dl = 0.0
    for r in j["data"]:
        name, diff = str(r[0]), num(r[3]) or 0
        if "合計" in name:
            continue
        if "外資" in name:
            f += diff
        elif "投信" in name:
            t += diff
        elif "自營商" in name:
            dl += diff
    return [round(f / 1e8, 2), round(t / 1e8, 2), round(dl / 1e8, 2)]


# ---------- 櫃買中心（先抓收盤價） ----------
def fetch_tpex_latest():
    r = get("https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes")
    if not r:
        return None, {}
    try:
        j = r.json()
    except ValueError:
        return None, {}
    out, date = {}, None

    def pick(x, *keys):
        for k in x:
            if any(key.lower() in k.lower() for key in keys):
                return x[k]
        return None

    for x in j:
        code = str(pick(x, "SecuritiesCompanyCode", "Code") or "").strip()
        c = num(pick(x, "Close"))
        if not code or c is None:
            continue
        roc = str(pick(x, "Date") or "")
        if len(roc) >= 7 and not date:
            date = f"{int(roc[:-4]) + 1911}{roc[-4:]}"
        out[code] = {"n": str(pick(x, "CompanyName", "Name") or "").strip(), "o": num(pick(x, "Open")) or c,
                     "h": num(pick(x, "High")) or c, "l": num(pick(x, "Low")) or c, "c": c,
                     "chg": num(pick(x, "Change")) or 0, "v": round((num(pick(x, "TradingShares", "Volume")) or 0) / 1000)}
    return date, out


# ---------- 期交所 ----------
def taifex_csv(url, data):
    time.sleep(2)
    r = get(url, method="POST", data=data)
    if not r:
        return []
    txt = r.content.decode("cp950", errors="replace")
    if "<html" in txt[:800].lower() or "," not in txt[:300]:
        snippet = re.sub(r"<[^>]+>|\s+", " ", txt)[:150]
        log("  期交所沒有回傳 CSV：", snippet)
        return []
    return list(csv.reader(io.StringIO(txt)))


def hcol(H, name):
    return next((i for i, h in enumerate(H) if name in h), None)


def fetch_fut_prices(start, end):
    res = {}
    for key, cid in (("tx", "TX"), ("te", "TE")):
        rows = taifex_csv("https://www.taifex.com.tw/cht/3/futDataDown",
                          {"down_type": "1", "commodity_id": cid, "commodity_id2": "",
                           "queryStartDate": start, "queryEndDate": end})
        if not rows:
            log("  期貨行情抓不到：", cid)
            continue
        H = [h.strip() for h in rows[0]]
        cd, cm, cc, cg, cv, cs = (hcol(H, n) for n in ("交易日期", "到期月份", "收盤價", "漲跌價", "成交量", "交易時段"))
        best = {}
        for r in rows[1:]:
            if len(r) <= max(cd, cm, cc, cg, cv):
                continue
            if cs is not None and cs < len(r) and "一般" not in r[cs]:
                continue
            m = r[cm].strip()
            if not re.fullmatch(r"\d{6}", m):
                continue
            d = r[cd].strip().replace("/", "")
            if d not in best or m < best[d][0]:
                best[d] = (m, num(r[cc]), num(r[cg]), num(r[cv]))
        for d, (m, c, g, v) in best.items():
            if c is not None:
                res.setdefault(d, {})[key] = {"c": c, "chg": g or 0, "v": int(v or 0)}
    return res


def fetch_fut_oi(start, end):
    res = {}
    for key, cid in (("tx", "TXF"), ("te", "EXF")):
        rows = taifex_csv("https://www.taifex.com.tw/cht/3/futContractsDateDown",
                          {"queryStartDate": start, "queryEndDate": end, "commodityId": cid})
        if not rows:
            log("  期貨法人抓不到：", cid)
            continue
        H = [h.strip() for h in rows[0]]
        cw, cn = hcol(H, "身份別"), hcol(H, "多空未平倉口數淨額")
        if cw is None or cn is None:
            continue
        for r in rows[1:]:
            if len(r) <= cn:
                continue
            v, w = num(r[cn]), r[cw]
            k = 0 if "外資" in w else 1 if "投信" in w else 2 if "自營" in w else None
            if v is None or k is None:
                continue
            res.setdefault(r[0].strip().replace("/", ""), {}).setdefault(key, [0, 0, 0])[k] = int(v)
    return res


# ---------- 主程式 ----------
def upsert(rows, row):
    rows[:] = [r for r in rows if r[0] != row[0]] + [row]
    rows.sort(key=lambda r: r[0])
    del rows[:-KEEP_ROWS]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--backfill", type=int, default=0)
    ap.add_argument("--date")
    a = ap.parse_args()

    if a.date:
        days = [dt.datetime.strptime(a.date, "%Y%m%d").date()]
    else:
        # 平常抓最近 2 個交易日：排程延遲到半夜 12 點後，也不會漏掉當天
        n, d, days = max(a.backfill, 2), today(), []
        while len(days) < n:
            if d.weekday() < 5:
                days.append(d)
            d -= dt.timedelta(days=1)
        days.reverse()

    market = load("market.json", {"dates": [], "d": {}})
    stocks = {c: [n, m] for c, n, m in load("stocks.json", [])}
    kcache = {}

    def krows(code):
        if code not in kcache:
            kcache[code] = load(f"k/{code}.json", {"r": []})["r"]
        return kcache[code]

    # 期交所一次最多查一個月，所以分段查
    fut, oi = {}, {}
    s = days[0] - dt.timedelta(days=14)
    while s <= days[-1]:
        e = min(s + dt.timedelta(days=27), days[-1])
        a1, a2 = s.strftime("%Y/%m/%d"), e.strftime("%Y/%m/%d")
        log("期交所：", a1, "~", a2)
        for d, v in fetch_fut_prices(a1, a2).items():
            fut.setdefault(d, {}).update(v)
        for d, v in fetch_fut_oi(a1, a2).items():
            oi.setdefault(d, {}).update(v)
        s = e + dt.timedelta(days=1)
    log(f"  期貨行情 {len(fut)} 天、期貨法人 {len(oi)} 天")

    for day in days:
        ds = day.strftime("%Y%m%d")
        log("證交所：", ds)
        prices, taiex = fetch_prices(ds)
        if not prices:
            log("  沒有資料（休市或還沒公布），跳過")
            continue
        inst, marg, qf, spot = fetch_inst(ds), fetch_margin(ds), fetch_qfii(ds), fetch_spot(ds)
        log(f"  股價 {len(prices)}、法人 {len(inst)}、資券 {len(marg)}、外資持股 {len(qf)}")

        for code, p in prices.items():
            f, t, dl = inst.get(code, [0, 0, 0])
            mb, mbc, sb, sbc = marg.get(code, [None, None, None, None])
            stocks[code] = [p["n"], "上市"]
            upsert(krows(code), [ds, p["o"], p["h"], p["l"], p["c"], p["chg"], p["v"], f, t, dl,
                                 mb, mbc, sb, sbc, qf.get(code)])

        rank = {}
        for i, who in enumerate("ftd"):
            lst = []
            for code, v in inst.items():
                p = prices.get(code)
                if not p or not v[i]:
                    continue
                prev = p["c"] - p["chg"]
                lst.append([code, p["n"], v[i], round(p["chg"] / prev * 100, 2) if prev else 0])
            lst.sort(key=lambda x: x[2])
            rank[who] = {"buy": [x for x in lst[::-1] if x[2] > 0][:10], "sell": [x for x in lst if x[2] < 0][:10]}

        def oi_of(key):
            cur = oi.get(ds, {}).get(key)
            if not cur:
                return None, None
            prevs = sorted(d for d in oi if d < ds and key in oi[d])
            prev = oi[prevs[-1]][key] if prevs else None
            return cur, ([c - p for c, p in zip(cur, prev)] if prev else None)

        txo, txc = oi_of("tx")
        teo, tec = oi_of("te")
        market["d"][ds] = {"taiex": taiex, "tx": fut.get(ds, {}).get("tx"), "te": fut.get(ds, {}).get("te"),
                           "oi": {"tx": txo, "te": teo}, "oic": {"tx": txc, "te": tec},
                           "spot": spot, "rank": rank}

    if not a.backfill and not a.date:
        log("櫃買中心（上櫃收盤價）")
        tdate, tp = fetch_tpex_latest()
        if tdate and tp:
            for code, p in tp.items():
                stocks[code] = [p["n"], "上櫃"]
                upsert(krows(code), [tdate, p["o"], p["h"], p["l"], p["c"], p["chg"], p["v"],
                                     None, None, None, None, None, None, None, None])
            log(f"  上櫃 {len(tp)} 檔，日期 {tdate}")

    market["dates"] = sorted(market["d"], reverse=True)[:KEEP_DAYS]
    market["d"] = {d: market["d"][d] for d in market["dates"]}
    market["updated"] = dt.datetime.now().strftime("%Y-%m-%d %H:%M")
    save("market.json", market)
    save("stocks.json", sorted([c, n, m] for c, (n, m) in stocks.items()))
    for code, rows in kcache.items():
        save(f"k/{code}.json", {"n": stocks.get(code, [""])[0], "r": rows})
    log("完成：", len(market["dates"]), "天大盤資料，", len(kcache), "檔個股")


if __name__ == "__main__":
    main()
