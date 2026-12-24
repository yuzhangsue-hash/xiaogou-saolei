#!/usr/bin/env python3
"""Fetch verified closing quotes for a cloud portfolio build.

Only public market data is requested. Holdings and debt are supplied separately
to the runner as repository secrets and are never written to the site artifact.
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from html import escape
import json
import os
from pathlib import Path
import re
import sys
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo


BEIJING = ZoneInfo("Asia/Shanghai")
DATA_DIR = Path(os.environ.get("PORTFOLIO_DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
TENCENT_KLINE_URL = "https://web.ifzq.gtimg.cn/appstock/app/kline/kline"
GOOGLE_FX_URL = "https://www.google.com/finance/quote/HKD-CNY?hl=zh"
QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
A_STOCKS = {
    "000063": "中兴通讯", "301280": "珠城科技", "300568": "星源材质",
    "002965": "祥鑫科技", "300235": "方直科技", "300733": "西菱动力",
    "000518": "四环生物", "300614": "百川畅银", "688359": "三孚新科",
    "002741": "光华科技",
}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; PortfolioClose/1.0)", "Accept-Language": "zh-CN,zh;q=0.9"}


class VisibleText(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ignored = 0
        self.parts = []

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.ignored += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.ignored:
            self.ignored -= 1

    def handle_data(self, data):
        if not self.ignored:
            value = data.strip()
            if value:
                self.parts.append(value)


def get(url, retries=3):
    last = None
    for attempt in range(retries):
        try:
            with urlopen(Request(url, headers=HEADERS), timeout=18) as response:
                return response.read().decode("utf-8")
        except Exception as exc:
            last = exc
            if attempt < retries - 1:
                time.sleep(3 * (attempt + 1))
    raise RuntimeError(f"Public data source unavailable: {url.split('?')[0]} ({type(last).__name__} {getattr(last, 'code', '')})") from last


def decimal(value, label):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise ValueError(f"Missing numeric {label}") from exc
    if not result.is_finite() or result <= 0:
        raise ValueError(f"Invalid {label}")
    return result


def market_id(code):
    return "116" if code == "06067" else "1" if code.startswith("688") else "0"


def quote_url(code):
    prefix = "hk/" if code == "06067" else "sh" if code.startswith("688") else "sz"
    return f"https://quote.eastmoney.com/{prefix}{code}.html"


def hk_auction_start(day):
    # HKEX Christmas Eve and New Year's Eve are half trading days when open.
    return (12, 8) if (day.month, day.day) in {(12, 24), (12, 31)} else (16, 8)


def fetch_quotes(names, today, now, final, endpoint=QUOTE_URL):
    secids = ",".join(f"{market_id(code)}.{code}" for code in names)
    params = urlencode({"fltt": 2, "invt": 2, "fields": "f12,f13,f14,f2,f18,f124", "secids": secids})
    payload = json.loads(get(f"{endpoint}?{params}", retries=1))
    rows = (payload.get("data") or {}).get("diff") or []
    if len(rows) != len(names) or {r.get("f12") for r in rows} != set(names):
        raise ValueError(f"Quote coverage {len(rows)}/{len(names)}")
    found = {}
    for row in rows:
        code = row.get("f12")
        if code not in names or row.get("f14") != names[code] or str(row.get("f13")) != market_id(code):
            raise ValueError(f"Unexpected stock identity for {code}")
        timestamp = datetime.fromtimestamp(int(row["f124"]), BEIJING)
        if timestamp.date() != today:
            raise ValueError(f"Stale quote for {code}: {timestamp.isoformat()}")
        if timestamp > now + timedelta(minutes=3):
            raise ValueError(f"Future quote timestamp for {code}")
        if code != "06067" and timestamp.time() < datetime.strptime("15:00", "%H:%M").time():
            raise ValueError(f"A-share close not confirmed for {code}")
        # HKEX's closing auction ends randomly between 16:08 and 16:10.
        # A final quote can therefore legitimately carry a pre-16:10 timestamp.
        if code == "06067" and final and timestamp.time() < now.replace(hour=hk_auction_start(today)[0], minute=hk_auction_start(today)[1], second=0, microsecond=0).time():
            raise ValueError("Hong Kong closing auction quote not confirmed yet")
        current = decimal(row.get("f2"), f"{code} price")
        previous = decimal(row.get("f18"), f"{code} previous close")
        found[code] = {
            "price": str(current), "previous_close": str(previous),
            "time": timestamp.strftime("%Y-%m-%d %H:%M:%S") + (" 北京时间，港股已收盘" if code == "06067" and final else " 北京时间，港股盘中" if code == "06067" else " 北京时间，A股收盘后"),
            "url": quote_url(code), "source": "东方财富",
        }
    return found


def write_a_report(prices, now):
    rows = []
    for code, name in A_STOCKS.items():
        current = Decimal(prices[code]["price"])
        previous = Decimal(prices[code]["previous_close"])
        change = (current / previous - 1) * 100
        rows.append(f'<tr><th>{escape(name)}<small>{code}</small></th><td>{current:.2f}</td><td class="{("up" if change >= 0 else "down")}">{change:+.2f}%</td></tr>')
    page = '''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><meta name="color-scheme" content="dark"><meta name="robots" content="noindex,nofollow"><title>持仓汇总</title><style>:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;padding:16px;background:#101722;color:#eef3f8;font-family:"PingFang SC","Microsoft YaHei",sans-serif}.card{max-width:1100px;margin:auto;background:#18212f;border:1px solid #374659;border-radius:18px;overflow:hidden}header{background:#101a29;padding:22px}h1{margin:0;font-size:23px}p{color:#b9c9d9;font-size:13px;line-height:1.6}main{padding:20px}h2{font-size:17px}.table{overflow-x:auto}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{padding:12px 8px;border-bottom:1px solid #374659;text-align:right}th{text-align:left;font-weight:500}small{display:block;color:#a9b5c3}.up{color:#ee7777}.down{color:#69c49c}@media(max-width:540px){body{padding:8px}header,main{padding:18px}}</style></head><body><div class="card"><header><h1>持仓汇总</h1><p>''' + escape(now.strftime('%Y-%m-%d %H:%M 北京时间')) + ''' · A 股收盘速报</p></header><main><h2>A 股收盘价</h2><p>港股、饼图及全部盈亏将在港股收盘后更新。</p><div class="table"><table><thead><tr><th>股票</th><th>收盘价 ¥/股</th><th>较昨收</th></tr></thead><tbody>''' + ''.join(rows) + '''</tbody></table></div></main></div></body></html>'''
    target = Path(os.environ.get("PORTFOLIO_OUTPUT", DATA_DIR.parent / "dist" / "index.html"))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(page)


def tencent_quote(code, name, today, now):
    """Verify unadjusted daily close against Tencent's snapshot and market state."""
    prefix = "hk" if code == "06067" else "sh" if code.startswith("6") else "sz"
    symbol = prefix + code
    start = today - timedelta(days=14)
    query = urlencode({"param": f"{symbol},day,{start},{today},15"})
    payload = json.loads(get(f"{TENCENT_KLINE_URL}?{query}", retries=1))
    if payload.get("code") != 0:
        raise ValueError("Tencent daily quote unavailable")
    data = payload["data"][symbol]
    bars, snapshot = data["day"], data["qt"][symbol]
    if snapshot[2] != code or snapshot[1].replace(" ", "") != name.replace(" ", ""):
        raise ValueError(f"Tencent identity mismatch for {code}")
    market = data["qt"]["market"][0]
    parts = market.split("|")
    market_stamp = datetime.strptime(parts[0], "%Y-%m-%d %H:%M:%S").replace(tzinfo=BEIJING)
    if market_stamp.date() != today or market_stamp > now + timedelta(minutes=3):
        raise ValueError(f"Tencent market state date mismatch for {code}")
    state = next((p for p in parts[1:] if p.startswith(prefix.upper() + "_")), "")
    if not state.startswith(prefix.upper() + "_close_"):
        raise ValueError(f"Tencent market not confirmed closed for {code}")
    cutoff = hk_auction_start(today) if prefix == "hk" else (15, 0)
    # On an HK trading day, wait until the random closing auction has finished.
    minute = cutoff[1] + (2 if prefix == "hk" else 0)
    if now < now.replace(hour=cutoff[0], minute=minute, second=0, microsecond=0):
        raise ValueError(f"Closing window not finished for {code}")
    if len(bars) < 2 or bars[-1][0] <= bars[-2][0]:
        raise ValueError(f"Tencent daily history incomplete for {code}")
    day = datetime.strptime(bars[-1][0], "%Y-%m-%d").date()
    price = decimal(bars[-1][2], f"{code} daily close")
    current = decimal(snapshot[3], f"{code} snapshot price")
    if price != current:
        raise ValueError(f"Tencent daily close and quote disagree for {code}")
    if prefix == "hk":
        stamp = datetime.strptime(snapshot[30], "%Y/%m/%d %H:%M:%S").replace(tzinfo=BEIJING)
    else:
        stamp = datetime.strptime(snapshot[30], "%Y%m%d%H%M%S").replace(tzinfo=BEIJING)
    if stamp.date() != day or stamp > now + timedelta(minutes=3):
        raise ValueError(f"Tencent snapshot trading date mismatch for {code}")
    if day == today:
        if prefix != "hk" and stamp.hour < 15:
            raise ValueError(f"Tencent A-share closing snapshot not confirmed for {code}")
        previous = decimal(snapshot[4], f"{code} previous close")
        label = f"{day} 日线收盘价（腾讯证券，核验于 {market_stamp:%H:%M:%S} 北京时间）"
        label += "，港股已收盘" if prefix == "hk" else "，A股收盘后"
    elif prefix == "hk" and "休市" in state and 0 < (today-day).days <= 7:
        # No HK trade today: retain the last actual close; today's HK price P/L is zero.
        previous = price
        label = f"{day} 港股休市，沿用上一交易日收盘价（腾讯证券）"
    else:
        raise ValueError(f"Tencent stale daily quote for {code}: {day}")
    return {
        "price": str(price), "previous_close": str(previous), "time": label,
        "url": f"https://gu.qq.com/{symbol}", "source": "腾讯证券",
    }


def fetch_tencent_quotes(names, today):
    # Only public security symbols are sent, individually, never quantities or account data.
    with ThreadPoolExecutor(max_workers=min(5, len(names))) as pool:
        futures = {code: pool.submit(tencent_quote, code, name, today, datetime.now(BEIJING))
                   for code, name in names.items()}
        return {code: future.result() for code, future in futures.items()}


def quote_sources(prices):
    return "、".join(sorted({q.get("source", "东方财富") for q in prices.values()}))


def retry_quotes(names, today, final, deadline):
    market = "HK" if "06067" in names else "A"
    while True:
        for endpoint in (QUOTE_URL, QUOTE_URL.replace("//push2.", "//82.push2.")):
            try:
                result = fetch_quotes(names, today, datetime.now(BEIJING), final, endpoint)
                print(f"Verified {market} closes via {endpoint}", flush=True)
                return result
            except (ValueError, RuntimeError, KeyError, TypeError, AttributeError) as error:
                print(f"{market} close pending: {error}", flush=True)
        try:
            result = fetch_tencent_quotes(names, today)
            print(f"Verified {market} daily closes via Tencent fallback", flush=True)
            return result
        except (ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError) as error:
            print(f"{market} Tencent fallback pending: {error}", flush=True)
        if datetime.now(BEIJING) >= deadline:
            raise RuntimeError(f"{market} close unavailable from Eastmoney and Tencent")
        time.sleep(15 if final else 8)


def fetch_fx(today, now, url=GOOGLE_FX_URL):
    parser = VisibleText()
    parser.feed(get(url, retries=1))
    parts = parser.parts
    try:
        marker = next(i for i, part in enumerate(parts) if re.sub(r"\s+", "", part) in
                      ("港元/人民币", "港币/人民币", "港元兑人民币", "HKD/CNY"))
    except StopIteration as exc:
        raise ValueError("Google Finance HKD/CNY label missing") from exc
    candidate = next((part for part in parts[marker + 1:marker + 9] if re.fullmatch(r"\d+\.\d{3,6}", part)), None)
    rate = decimal(candidate, "HKD/CNY rate")
    if not Decimal("0.5") < rate < Decimal("1.5"):
        raise ValueError("HKD/CNY rate outside plausibility range")
    nearby = " ".join(parts[marker + 1:marker + 32])
    stamp = re.search(r"(\d{1,2})月(\d{1,2})日\s*,?\s*UTC\s*(\d{2}):(\d{2}):(\d{2})", nearby)
    if not stamp:
        raise ValueError("Google Finance quote timestamp missing")
    month, day, hour, minute, second = map(int, stamp.groups())
    timestamp = datetime(today.year, month, day, hour, minute, second, tzinfo=timezone.utc).astimezone(BEIJING)
    if timestamp.date() != today or not timedelta(0) <= now - timestamp <= timedelta(minutes=45):
        raise ValueError(f"Stale HKD/CNY rate: {timestamp.isoformat()}")
    return {"rate": str(rate), "time": timestamp.strftime("%Y-%m-%d %H:%M:%S 北京时间（Google财经）"), "url": url}


def backup_fx(today, now):
    url = "https://query1.finance.yahoo.com/v8/finance/chart/HKDCNY=X?interval=1m&range=1d"
    meta = json.loads(get(url, retries=1))["chart"]["result"][0]["meta"]
    if meta["symbol"] != "HKDCNY=X" or meta["currency"] != "CNY":
        raise ValueError("Unexpected FX pair")
    stamp = datetime.fromtimestamp(int(meta["regularMarketTime"]), BEIJING)
    rate = decimal(meta["regularMarketPrice"], "HKD/CNY")
    if stamp.date() != today or not timedelta(0) <= now - stamp <= timedelta(minutes=45):
        raise ValueError("Stale FX")
    if not Decimal("0.5") < rate < Decimal("1.5"):
        raise ValueError("Invalid FX")
    print("Verified current Yahoo Finance HKD/CNY fallback", flush=True)
    return {"rate": str(rate), "time": stamp.isoformat(), "url": url}


def retry_fx(today, deadline):
    urls = (GOOGLE_FX_URL, GOOGLE_FX_URL + "-CN",
            GOOGLE_FX_URL.replace("www.google.com/", "www.google.com.hk/"))
    while True:
        for url in urls:
            try:
                fx = fetch_fx(today, datetime.now(BEIJING), url)
                print("Verified current Google Finance HKD/CNY rate", flush=True)
                return fx
            except (ValueError, RuntimeError) as error:
                print(f"Waiting for current HKD/CNY rate: {error}", flush=True)
        try:
            return backup_fx(today, datetime.now(BEIJING))
        except (ValueError, RuntimeError, KeyError, TypeError, IndexError, AttributeError) as error:
            print(f"Backup FX unavailable: {type(error).__name__}", flush=True)
        if datetime.now(BEIJING) >= deadline:
            raise RuntimeError("No verified current HKD/CNY rate")
        time.sleep(15)


def main():
    now = datetime.now(BEIJING)
    today = now.date()
    if now.weekday() >= 5:
        print("No weekday close; retaining previous report")
        return 0
    market_close = now.replace(hour=15, minute=0, second=0, microsecond=0)
    if now < market_close:
        if (market_close - now) > timedelta(minutes=15):
            raise ValueError("Outside A-share close window")
        time.sleep((market_close - now).total_seconds())
        now = datetime.now(BEIJING)
    hong_kong_close = now.replace(hour=16, minute=10, second=0, microsecond=0)
    if now >= now.replace(hour=16, minute=0, second=0, microsecond=0) and now < hong_kong_close:
        time.sleep((hong_kong_close - now).total_seconds())
        now = datetime.now(BEIJING)
    final = now >= hong_kong_close
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        try:
            live = get("https://yuzhangsue-hash.github.io/xiaogou-saolei/portfolio/index.html", retries=1)
            if f"本次报价 {today}" in live and "港股及饼图沿用上一完整报告" not in live and (
                    '<span class="badge">港股已收盘</span>' in live or '<span class="badge">港股休市 · ' in live):
                print("Today's full report is already deployed; recovery run not needed")
                return 0
        except RuntimeError:
            pass
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    for filename, secret in (("holdings.json", "PORTFOLIO_HOLDINGS_JSON"), ("debt.json", "PORTFOLIO_DEBT_JSON")):
        target = DATA_DIR / filename
        if not target.exists():
            raw = os.environ.get(secret)
            if not raw:
                raise ValueError(f"Missing required repository secret {secret}")
            json.loads(raw)
            target.write_text(raw)
            target.chmod(0o600)
    if not final:
        prices = retry_quotes(A_STOCKS, today, False, market_close + timedelta(minutes=12))
        quote = {
            "as_of": datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M A股收盘后报价（北京时间）") + " · " + quote_sources(prices),
            "prices": prices,
        }
        (DATA_DIR / "quotes.json").write_text(json.dumps(quote, ensure_ascii=False))
        print(f"Verified {len(prices)} A-share closes for {today.isoformat()}")
        if os.environ.get("GITHUB_OUTPUT"):
            with open(os.environ["GITHUB_OUTPUT"], "a") as output:
                output.write("publish=true\nstage=a\n")
        return 0
    holdings = json.loads((DATA_DIR / "holdings.json").read_text())
    names = {lot["code"]: lot["name"].removesuffix(" A").removesuffix(" H") for lot in holdings["lots"]}
    if len(names) != 11 or "06067" not in names:
        raise ValueError("Expected 11 unique holdings, including 06067")
    deadline = max(now.replace(hour=16, minute=30, second=0, microsecond=0), now + timedelta(minutes=2))
    with ThreadPoolExecutor(max_workers=3) as pool:
        a = pool.submit(retry_quotes, A_STOCKS, today, True, deadline)
        hk = pool.submit(retry_quotes, {"06067": names["06067"]}, today, True, deadline)
        currency = pool.submit(retry_fx, today, deadline)
        prices = {**a.result(), **hk.result()}
        fx = currency.result()
    if set(prices) != set(names):
        raise ValueError("Closing prices do not match holdings")
    now = datetime.now(BEIJING)
    quote = {
        "as_of": now.strftime("%Y-%m-%d %H:%M 收盘后报价（北京时间）"),
        "previous_close_date": "上一交易日",
        "previous_close_source": quote_sources(prices) + "行情昨收字段；休市市场沿用最近实际收盘价，" + now.strftime("%Y-%m-%d %H:%M 北京时间读取"),
        "stock_source": quote_sources(prices) + "行情接口，" + now.strftime("%Y-%m-%d %H:%M 北京时间读取") + "；港股：" + prices["06067"]["time"],
        "prices": prices, "fx": fx,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if "finance.yahoo.com/" in fx["url"]:
        quote["stock_source"] += "；港股折算采用 Yahoo 财经备用汇率"
    dest = DATA_DIR / "quotes.json"
    temporary = dest.with_suffix(".tmp")
    temporary.write_text(json.dumps(quote, ensure_ascii=False, indent=2) + "\n")
    os.replace(temporary, dest)
    print(f"Verified {len(prices)} stocks for {today.isoformat()}; stage={'HK-close' if final else 'A-close'}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("publish=true\n")
            output.write("stage=final\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"No report published: {error}", file=sys.stderr)
        sys.exit(1)
