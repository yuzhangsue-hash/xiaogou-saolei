#!/usr/bin/env python3
"""Fetch verified closing quotes for a cloud portfolio build.

Only public market data is requested. Holdings and debt are supplied separately
to the runner as repository secrets and are never written to the site artifact.
"""

from datetime import datetime, timezone, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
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
GOOGLE_FX_URL = "https://www.google.com/finance/quote/HKD-CNY?hl=zh"
QUOTE_URL = "https://push2.eastmoney.com/api/qt/ulist.np/get"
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
    raise RuntimeError(f"Public data source unavailable: {url.split('?')[0]} ({type(last).__name__})") from last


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


def fetch_quotes(holdings, today, now, final):
    names = {}
    for lot in holdings["lots"]:
        names[lot["code"]] = lot["name"].removesuffix(" A").removesuffix(" H")
    if len(names) != 11 or "06067" not in names:
        raise ValueError("Expected 11 unique holdings, including 06067")
    secids = ",".join(f"{market_id(code)}.{code}" for code in names)
    params = urlencode({"fltt": 2, "invt": 2, "fields": "f12,f13,f14,f2,f18,f124", "secids": secids})
    payload = json.loads(get(f"{QUOTE_URL}?{params}"))
    rows = payload.get("data", {}).get("diff", [])
    if len(rows) != len(names):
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
        if code == "06067" and final and timestamp.time() < datetime.strptime("16:00", "%H:%M").time():
            raise ValueError("Hong Kong close not confirmed yet")
        current = decimal(row.get("f2"), f"{code} price")
        previous = decimal(row.get("f18"), f"{code} previous close")
        found[code] = {
            "price": str(current), "previous_close": str(previous),
            "time": timestamp.strftime("%Y-%m-%d %H:%M:%S") + (" 北京时间，港股已收盘" if code == "06067" and final else " 北京时间，港股盘中" if code == "06067" else " 北京时间，A股收盘后"),
            "url": quote_url(code),
        }
    return found


def fetch_fx(today, now):
    parser = VisibleText()
    parser.feed(get(GOOGLE_FX_URL))
    parts = parser.parts
    try:
        marker = parts.index("港元 / 人民币")
    except ValueError as exc:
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
    return {"rate": str(rate), "time": timestamp.strftime("%Y-%m-%d %H:%M:%S 北京时间（Google财经）"), "url": GOOGLE_FX_URL}


def main():
    now = datetime.now(BEIJING)
    today = now.date()
    if now.weekday() >= 5:
        print("No weekday close; retaining previous report")
        return 0
    if now.time() < datetime.strptime("15:05", "%H:%M").time():
        raise ValueError("Market close window has not started")
    final = now.time() >= datetime.strptime("16:15", "%H:%M").time()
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
    holdings = json.loads((DATA_DIR / "holdings.json").read_text())
    prices = fetch_quotes(holdings, today, now, final)
    fx = fetch_fx(today, now)
    quote = {
        "as_of": now.strftime("%Y-%m-%d %H:%M 收盘后报价（北京时间）"),
        "previous_close_date": "上一交易日",
        "previous_close_source": "东方财富行情接口昨收字段 f18，" + now.strftime("%Y-%m-%d %H:%M 北京时间读取"),
        "stock_source": "东方财富行情接口，" + ("A股与港股收盘后" if final else "A股收盘后、港股盘中") + "，" + now.strftime("%Y-%m-%d %H:%M 北京时间读取"),
        "prices": prices, "fx": fx,
    }
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    dest = DATA_DIR / "quotes.json"
    temporary = dest.with_suffix(".tmp")
    temporary.write_text(json.dumps(quote, ensure_ascii=False, indent=2) + "\n")
    os.replace(temporary, dest)
    print(f"Verified {len(prices)} stocks for {today.isoformat()}; stage={'HK-close' if final else 'A-close'}")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as output:
            output.write("publish=true\n")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        print(f"No report published: {error}", file=sys.stderr)
        sys.exit(1)
