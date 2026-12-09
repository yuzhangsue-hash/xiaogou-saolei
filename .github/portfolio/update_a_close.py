#!/usr/bin/env python3
"""Refresh A-share figures in the last full report; keep its HK data and pies."""

from collections import defaultdict
from datetime import datetime
from decimal import Decimal
from html import escape
import json
import os
from pathlib import Path
import re

from build_report import amount, money, percent, tag


DATA_DIR = Path(os.environ["PORTFOLIO_DATA_DIR"])
PREVIOUS = Path(os.environ["PORTFOLIO_PREVIOUS_HTML"])
OUTPUT = Path(os.environ["PORTFOLIO_OUTPUT"])


def number(text):
    return Decimal(re.sub(r"[^0-9.−-]", "", text).replace("−", "-"))


def replace_once(pattern, replacement, page, label, flags=0):
    page, count = re.subn(pattern, replacement, page, count=1, flags=flags)
    if count != 1:
        raise ValueError(f"Previous report is missing {label}")
    return page


def main():
    page = PREVIOUS.read_text()
    if '<div id="portfolio-report"' not in page or '个股市值占比' not in page or '账户持仓市值占比' not in page:
        raise ValueError("Previous full report is unavailable; keeping the published page")
    quotes = json.loads((DATA_DIR / "quotes.json").read_text())
    lots = json.loads((DATA_DIR / "holdings.json").read_text())["lots"]
    prices = quotes["prices"]
    if "06067" in prices or any(code not in prices for code in {lot["code"] for lot in lots if lot["currency"] == "CNY"}):
        raise ValueError("A-close quote coverage is invalid")

    stock_rows = {}
    old_prices = {}
    stock_pattern = re.compile(r'<tr><th scope="row">([^<]+) <small>\((\d{6})\)</small></th>((?:<td[^>]*>[^<]*</td>){7})</tr>')
    for match in stock_pattern.finditer(page):
        code = match.group(2)
        if code in prices:
            cells = re.findall(r'<td(?: class="[^"]+")?>([^<]*)</td>', match.group(3))
            if len(cells) != 7:
                raise ValueError(f"Cannot read {code} from previous report")
            old_prices[code] = number(cells[2])
            stock_rows[code] = match.group(0)
    if set(old_prices) != set(prices):
        raise ValueError("Previous report does not contain every A-share position")

    by_stock = defaultdict(list)
    by_account = defaultdict(list)
    for lot in lots:
        by_account[lot["account"]].append(lot)
        if lot["currency"] == "CNY":
            by_stock[lot["code"]].append(lot)

    # Rebuild the A-share warnings from the same closing quotes as the tables.
    # The Hong Kong quote has not closed yet, so retain its previous warning row.
    alert_pattern = re.compile(r'<section class="alert-panel" aria-label="回本预警">.*?</section>', re.S)
    alert_match = alert_pattern.search(page)
    if not alert_match:
        raise ValueError("Previous report is missing break-even warnings")
    hk_warnings = []
    for row in re.findall(r'<tr><th scope="row">.*?</tr>', alert_match.group(0)):
        if '<small>06067</small>' in row:
            rise_match = re.search(r'</td><td>([0-9.]+)%</td>', row)
            if not rise_match:
                raise ValueError("Invalid Hong Kong break-even warning")
            hk_warnings.append((Decimal(rise_match.group(1)), row))
    warning_rows = list(hk_warnings)
    for account, items in by_account.items():
        grouped = defaultdict(list)
        for lot in items:
            if lot["currency"] == "CNY":
                grouped[lot["code"]].append(lot)
        for code, group in grouped.items():
            shares = sum(lot["quantity"] for lot in group)
            average_cost = sum((Decimal(lot["cost"]) * lot["quantity"] for lot in group), Decimal(0)) / shares
            current = Decimal(prices[code]["price"])
            if current >= average_cost:
                continue
            rise = average_cost / current - 1
            limit = Decimal("0.20") if code.startswith(("3", "688")) else Decimal("0.10")
            if rise <= limit:
                fmt = lambda value: f'{value:.4f}'.rstrip('0').rstrip('.')
                row = (f'<tr><th scope="row">{escape(account)}</th>'
                       f'<td>{escape(group[0]["name"])}<small>{code}</small></td>'
                       f'<td>{rise * 100:.2f}%</td>'
                       f'<td>{fmt(average_cost)}<small>元/股</small></td>'
                       f'<td>{fmt(current)}<small>元/股</small></td></tr>')
                warning_rows.append((rise * 100, row))
    warning_rows.sort(key=lambda item: item[0])
    alert = f'<section class="alert-panel" aria-label="回本预警"><h2>回本预警 · {len(warning_rows)} 笔</h2>'
    if warning_rows:
        alert += ('<table class="alert-table"><thead><tr><th scope="col">账户</th><th scope="col">股票名称</th>'
                  '<th scope="col">需上涨比例</th><th scope="col">回本价格</th><th scope="col">现价</th>'
                  '</tr></thead><tbody>' + ''.join(row for _, row in warning_rows) + '</tbody></table>')
    else:
        alert += '<p>目前没有进入回本预警区间的持仓。</p>'
    page = page[:alert_match.start()] + alert + '</section>' + page[alert_match.end():]

    account_delta = defaultdict(lambda: Decimal(0))
    account_day = defaultdict(lambda: Decimal(0))
    total_day = Decimal(0)
    for code, group in by_stock.items():
        current = Decimal(prices[code]["price"])
        previous = Decimal(prices[code]["previous_close"])
        shares = sum(lot["quantity"] for lot in group)
        cost = sum((Decimal(lot["cost"]) * lot["quantity"] for lot in group), Decimal(0))
        market = current * shares
        pnl = market - cost
        day = Decimal(0)
        for lot in group:
            basis = Decimal(lot["trade_price"]) if lot.get("trade_date") == quotes["as_of"][:10] else previous
            lot_day = lot["quantity"] * (current - basis)
            day += lot_day
            account_day[lot["account"]] += lot_day
            account_delta[lot["account"]] += lot["quantity"] * (current - old_prices[code])
        total_day += day
        row = stock_rows[code]
        row = re.sub(r'<td(?: class="[^"]+")?>[^<]*</td>', lambda m, values=iter([
            f'<td>{shares:,}</td>', f'<td>{cost / shares:.4f}</td>', f'<td>{current:.4f}</td>',
            f'<td>{amount(market)}</td>', f'<td class="{tag(pnl)}">{money(pnl)}</td>',
            f'<td class="{tag(pnl)}">{percent(pnl, cost)}</td>', f'<td class="{tag(day)}">{money(day)}</td>',
        ]): next(values), row)
        page = page.replace(stock_rows[code], row, 1)

    # The previous full report supplies the unchanged HK figures and both pies.
    total_delta = sum(account_delta.values(), Decimal(0))
    page = replace_once(
        r'(<div class="head"><h1>持仓汇总</h1><p>).*?(</p>)',
        lambda m: m.group(1) + '交易日 15:00 开始更新 · 本次报价 ' + escape(quotes["as_of"]) +
        ' · 人民币 · 港股及饼图沿用上一完整报告' + m.group(2), page, "report date")
    page = replace_once(
        r'<div class="metric today"><span>今日盈亏(?:（仅 A 股）)?</span><strong class="[^"]+">[^<]*</strong><em>[^<]*</em></div>',
        f'<div class="metric today"><span>今日盈亏（仅 A 股）</span><strong class="{tag(total_day)}">¥ {money(total_day)}</strong><em>港股今日盈亏将在 16:10 更新</em></div>',
        page, "daily total")

    # Keep the original layout, debt, and HK amount. A-share price changes flow
    # through the existing net asset, market value, and cumulative P/L cards.
    for label in ("净资产估算", "股票参考市值", "股票浮动盈亏"):
        pattern = rf'(<div class="metric"><span>{label}</span><strong(?: class="[^"]+")?>)¥ ([^<]+)(</strong>)'
        match = re.search(pattern, page)
        if not match:
            raise ValueError(f"Missing {label} card")
        value = number(match.group(2)) + total_delta
        formatted = money(value) if label == "股票浮动盈亏" else amount(value)
        page = page[:match.start(2)] + formatted + page[match.end(2):]

    summary_pattern = re.compile(
        r'(<tr><th scope="row"><button class="account-toggle"[^>]*>([^<]+)</button></th>)'
        r'(<td>[^<]*</td>)(<td>[^<]*</td>)(<td class="[^"]+">[^<]*</td>)'
        r'(<td class="[^"]+">[^<]*</td>)(<td>[^<]*</td></tr>)')
    seen_accounts = set()

    def update_account(match):
        account = match.group(2)
        if account not in by_account:
            raise ValueError(f"Unexpected account {account}")
        seen_accounts.add(account)
        delta = account_delta[account]
        day = account_day[account]
        return (match.group(1) + f'<td>{amount(number(match.group(3)) + delta)}</td>' +
                f'<td>{amount(number(match.group(4)) + delta)}</td>' +
                f'<td class="{tag(day)}">{money(day)}</td>' +
                f'<td class="{tag(number(match.group(6)) + delta)}">{money(number(match.group(6)) + delta)}</td>' +
                match.group(7))

    page = summary_pattern.sub(update_account, page)
    if seen_accounts != set(by_account):
        raise ValueError("Previous report account coverage changed")

    detail_pattern = re.compile(r'(<tr class="account-detail" id="account-detail-\d+" hidden>)(.*?)(</table></div></td></tr>)', re.S)
    detail_count = 0
    accounts = list(by_account)

    def update_detail(match):
        nonlocal detail_count
        account = accounts[detail_count]
        detail_count += 1
        body = match.group(2)
        for code, group in ((code, [lot for lot in by_account[account] if lot["code"] == code])
                            for code in {lot["code"] for lot in by_account[account] if lot["currency"] == "CNY"}):
            shares = sum(lot["quantity"] for lot in group)
            current = Decimal(prices[code]["price"])
            cost = sum((Decimal(lot["cost"]) * lot["quantity"] for lot in group), Decimal(0))
            market = current * shares
            pnl = market - cost
            day = sum((lot["quantity"] * (current - (Decimal(lot["trade_price"]) if lot.get("trade_date") == quotes["as_of"][:10] else Decimal(prices[code]["previous_close"]))) for lot in group), Decimal(0))
            pattern = rf'(<tr><td>[^<]* \({code}\)</td>)(?:<td[^>]*>.*?</td>){{7}}</tr>'
            old = re.search(pattern, body)
            if not old:
                raise ValueError(f"Missing {account} {code} detail")
            # Preserve cost, but calculate break-even status from today's close.
            raw_cells = re.findall(r'<td(?: class="[^"]+")?>.*?</td>', old.group(0))
            cells = [re.sub(r'^<td(?: class="[^"]+")?>|</td>$', '', cell) for cell in raw_cells]
            if len(cells) != 8:
                raise ValueError(f"Invalid {account} {code} detail")
            average_cost = cost / shares
            if current >= average_cost:
                alert_cell = '<td class="gain">已回本</td>'
            else:
                rise = average_cost / current - 1
                limit = Decimal("0.20") if code.startswith(("3", "688")) else Decimal("0.10")
                near = rise <= limit
                label = ('回本预警 · ' if near else '') + f'距回本还需上涨 {rise * 100:.2f}%'
                alert_cell = f'<td class="{"break-even near" if near else "break-even"}">{label}</td>'
            row = (f'<tr><td>{cells[0]}</td><td>{shares:,}</td>{raw_cells[2]}'
                   f'<td>¥ {current:.3f}</td>{alert_cell}'
                   f'<td>{amount(market)}</td><td class="{tag(pnl)}">{money(pnl)}</td>'
                   f'<td class="{tag(day)}">{money(day)}</td></tr>')
            body = body[:old.start()] + row + body[old.end():]
        return match.group(1) + body + match.group(3)

    page = detail_pattern.sub(update_detail, page)
    if detail_count != len(accounts):
        raise ValueError("Previous report detail coverage changed")
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(page)
    print(f"Updated A-share close in full report: {len(by_stock)} stocks, {len(accounts)} accounts")


if __name__ == "__main__":
    main()
