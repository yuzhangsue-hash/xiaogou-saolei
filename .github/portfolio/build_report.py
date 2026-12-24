#!/usr/bin/env python3
"""Build an interactive holdings report from verified quotes."""

from collections import defaultdict
from decimal import Decimal, ROUND_HALF_UP
from html import escape
import json
import os
from math import cos, pi, sin
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("PORTFOLIO_DATA_DIR", ROOT / "data"))
HOLDINGS = DATA_DIR / "holdings.json"
QUOTES = DATA_DIR / "quotes.json"
DEBT = DATA_DIR / "debt.json"
OUTPUT = Path(os.environ.get("PORTFOLIO_OUTPUT", ROOT / "dist" / "index.html"))


def money(value):
    if value is None:
        return "待核实"
    value = value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return f"{'−' if value < 0 else '+'}{abs(value):,.2f}" if value != 0 else "0.00"


def amount(value):
    if value is None:
        return "待核实"
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}"


def price(value):
    return f"{value:,.3f}" if value is not None else "待核实"


def tag(value):
    if value is None:
        return "missing"
    return "gain" if value >= 0 else "loss"


def percent(value, base):
    if value is None or base in (None, 0):
        return "待核实"
    return f"{value / base * 100:+.2f}%"


def pie_chart(title, rows):
    if any(value is None for _, value in rows):
        return f'<section><h2>{escape(title)}</h2><p class="note">报价尚未齐全，暂不显示占比。</p></section>'
    total = sum((value for _, value in rows), Decimal(0))
    if total <= 0:
        return ''
    colors = ["#276fbf", "#e28f41", "#52a67d", "#a16cc1", "#d35f6b",
              "#44a5b5", "#b6a043", "#6d87d7", "#da729a", "#738a55", "#a87250"]
    slices = []
    legend = []
    start = -90.0
    for index, (name, value) in enumerate(rows):
        share = float(value / total)
        end = start + share * 360
        color = colors[index % len(colors)]
        label = f'{name}：{share * 100:.1f}%，¥ {amount(value)}'
        if share >= 0.999999:
            slices.append(f'<circle cx="120" cy="120" r="100" fill="{color}"><title>{escape(label)}</title></circle>')
        elif value > 0:
            x1, y1 = 120 + 100 * cos(start * pi / 180), 120 + 100 * sin(start * pi / 180)
            x2, y2 = 120 + 100 * cos(end * pi / 180), 120 + 100 * sin(end * pi / 180)
            large = 1 if share > 0.5 else 0
            slices.append(f'<path d="M120 120 L{x1:.3f} {y1:.3f} A100 100 0 {large} 1 {x2:.3f} {y2:.3f} Z" fill="{color}"><title>{escape(label)}</title></path>')
        legend.append(f'<div class="pie-legend-item"><span class="pie-dot" style="background:{color}"></span><span class="pie-name">{escape(name)}</span><span class="pie-amount">¥ {amount(value)} · {share * 100:.1f}%</span></div>')
        start = end
    return (f'<section><h2>{escape(title)}</h2><div class="pie-card"><div class="pie-layout">'
            f'<svg class="pie-svg" viewBox="0 0 240 240" role="img" aria-label="{escape(title)}">'
            + ''.join(slices) + '</svg><div class="pie-legend">' + ''.join(legend)
            + '</div></div><p class="pie-note">按股票参考市值计算；港股已折算为人民币，未扣除融资负债。</p></div></section>')


def main():
    data = json.loads(HOLDINGS.read_text())
    quotes = json.loads(QUOTES.read_text())
    debt_data = json.loads(DEBT.read_text())
    debts = {name: Decimal(value) for name, value in debt_data["accounts"].items()}
    total_debt = sum(debts.values(), Decimal(0))
    fx = quotes.get("fx")
    rate = Decimal(str(fx["rate"])) if fx else None
    lots = []
    for lot in data["lots"]:
        quote = quotes["prices"].get(lot["code"])
        p = Decimal(str(quote["price"])) if quote else None
        previous = Decimal(str(quote["previous_close"])) if quote and quote.get("previous_close") is not None else None
        c = Decimal(lot["cost"])
        q = lot["quantity"]
        factor = rate if lot["currency"] == "HKD" else Decimal(1)
        valid = p is not None and factor is not None
        cost = q * c * factor if valid else None
        market = q * p * factor if valid else None
        pnl = market - cost if valid else None
        day_base = Decimal(lot["trade_price"]) if lot.get("trade_date") == quotes["as_of"][:10] else previous
        day_pnl = q * (p - day_base) * factor if valid and day_base is not None else None
        lots.append({**lot, "quote": quote, "p": p, "cost_cny": cost,
                     "market_cny": market, "pnl_cny": pnl, "day_pnl_cny": day_pnl})

    groups = defaultdict(list)
    accounts = defaultdict(list)
    for lot in lots:
        groups[lot["code"]].append(lot)
        accounts[lot["account"]].append(lot)
    historical = debt_data.get("historical_accounts", {})
    history_net = sum((Decimal(v["net_assets"]) for v in historical.values()), Decimal(0))

    def account_stock_rows(items):
        """Combine repeated lots of one stock within one account."""
        by_code = defaultdict(list)
        for item in items:
            by_code[item["code"]].append(item)
        for code, group in by_code.items():
            shares = sum(item["quantity"] for item in group)
            average_cost = sum(Decimal(item["cost"]) * item["quantity"] for item in group) / shares
            yield code, group[0]["name"], shares, average_cost, group

    def warning_limit(code, currency):
        if currency == "HKD" or code.startswith(("3", "688")):
            return Decimal("0.20")
        return Decimal("0.10")

    def warning_price(value):
        return f'{value:.4f}'.rstrip('0').rstrip('.')

    warnings = []
    for account, items in accounts.items():
        for code, name, _shares, average_cost, group in account_stock_rows(items):
            current = group[0]["p"]
            if current is None or current <= 0 or current >= average_cost:
                continue
            rise = average_cost / current - 1
            limit = warning_limit(code, group[0]["currency"])
            if rise <= limit:
                currency = '港元/股' if group[0]["currency"] == 'HKD' else '元/股'
                warnings.append((rise, account, code, name, current, average_cost, currency))
    warnings.sort()

    def totals(items):
        return tuple(sum((x[key] for x in items), Decimal(0))
                     if all(x[key] is not None for x in items) else None
                     for key in ("cost_cny", "market_cny", "pnl_cny", "day_pnl_cny"))

    total_cost, total_market, total_pnl, total_day_pnl = totals(lots)
    estimated_net_assets = total_market - total_debt if total_market is not None else None
    stock_rows = []
    for code, items in groups.items():
        stock_rows.append((code, items, totals(items)))
    stock_rows.sort(key=lambda x: (x[2][2] is None, x[2][2] or Decimal(0)))

    html = []
    html.append('''<div id="portfolio-report" aria-label="股票持仓盈亏交互报告">
<style>
#portfolio-report { --bg:#18212f; --panel:#222e3e; --ink:#eef3f8; --muted:#a9b5c3; --line:#374659; --gain:#ee7777; --loss:#69c49c; --warn:#534323; --warn-ink:#f6d99d; color-scheme:dark; color:var(--ink); background:var(--bg); font-family:"PingFang SC","Microsoft YaHei","Noto Sans CJK SC",sans-serif; border:1px solid var(--line); border-radius:18px; overflow:hidden; }
#portfolio-report * { box-sizing:border-box; }
#portfolio-report .head { background:#101a29; color:#f7fbff; padding:22px 68px 22px 24px; position:relative; }
#portfolio-report h1 { color:inherit; font-size:23px; font-weight:600; margin:0; }
#portfolio-report .head p { color:#b9c9d9; font-size:13px; margin:8px 0 0; }
#portfolio-report .body { padding:20px 24px 24px; display:grid; grid-template-columns:minmax(0,1fr); gap:22px; }
#portfolio-report .body > * { min-width:0; }
#portfolio-report .status { display:flex; gap:8px; flex-wrap:wrap; align-items:center; }
#portfolio-report .badge { background:var(--panel); color:var(--muted); border-radius:999px; padding:5px 9px; font-size:12px; }
#portfolio-report .badge.warn { background:var(--warn); color:var(--warn-ink); }
#portfolio-report .alert-panel { background:var(--warn); color:var(--warn-ink); border-radius:12px; padding:14px 16px; min-width:0; }
#portfolio-report .alert-panel h2 { color:inherit; margin:0 0 5px; }
#portfolio-report .alert-panel p { margin:0; font-size:12px; line-height:1.5; }
#portfolio-report .alert-table { width:100%; min-width:0; table-layout:fixed; color:inherit; font-size:12px; }
#portfolio-report .alert-table th,#portfolio-report .alert-table td { padding:9px 5px; border-bottom:1px solid rgba(246,217,157,.25); white-space:normal; vertical-align:top; }
#portfolio-report .alert-table th { color:inherit; opacity:.8; }
#portfolio-report .alert-table th:nth-child(1) { width:20%; }
#portfolio-report .alert-table th:nth-child(2) { width:21%; }
#portfolio-report .alert-table th:nth-child(3) { width:19%; }
#portfolio-report .alert-table th:nth-child(4) { width:21%; }
#portfolio-report .alert-table th:nth-child(5) { width:19%; }
#portfolio-report .alert-table td small { display:block; font-size:10px; opacity:.8; line-height:1.3; }
#portfolio-report .alert-table td:nth-child(n+3) { font-variant-numeric:tabular-nums; }
#portfolio-report .stats { display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; }
#portfolio-report .metric { background:var(--panel); border-radius:12px; padding:13px 14px; }
#portfolio-report .metric.today { grid-column:1/-1; background:#213b50; }
#portfolio-report .metric em { display:block; color:var(--muted); font-size:13px; font-style:normal; margin-top:5px; }
#portfolio-report .metric span { display:block; color:var(--muted); font-size:14px; }
#portfolio-report .metric strong { display:block; margin-top:11px; font-size:20px; font-weight:600; font-variant-numeric:tabular-nums; }
#portfolio-report h2 { color:var(--ink); font-size:17px; font-weight:600; margin:0 0 12px; }
#portfolio-report .pie-card { background:var(--panel); border-radius:12px; padding:16px; }
#portfolio-report .pie-layout { display:grid; grid-template-columns:240px minmax(0,1fr); align-items:center; gap:18px; }
#portfolio-report .pie-svg { display:block; width:100%; max-width:240px; height:auto; margin:auto; }
#portfolio-report .pie-legend { display:grid; gap:7px; }
#portfolio-report .pie-legend-item { display:grid; grid-template-columns:10px minmax(0,1fr) auto; align-items:center; gap:8px; font-size:13px; }
#portfolio-report .pie-dot { width:10px; height:10px; border-radius:50%; }
#portfolio-report .pie-name { overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
#portfolio-report .pie-amount { font-variant-numeric:tabular-nums; white-space:nowrap; }
#portfolio-report .pie-note { margin:12px 0 0; color:var(--muted); font-size:12px; line-height:1.5; }
#portfolio-report .gain { color:var(--gain); }
#portfolio-report .loss { color:var(--loss); }
#portfolio-report .missing { color:var(--muted); }
#portfolio-report .note { color:var(--muted); font-size:14px; line-height:1.55; }
#portfolio-report details { border:1px solid var(--line); border-radius:11px; overflow:hidden; }
#portfolio-report summary { display:flex; gap:12px; align-items:center; padding:12px 14px; list-style:none; cursor:pointer; font-size:14px; }
#portfolio-report summary::-webkit-details-marker { display:none; }
#portfolio-report summary::after { content:"⌄"; margin-left:auto; color:var(--muted); transition:transform .2s; }
#portfolio-report details[open] summary::after { transform:rotate(180deg); }
#portfolio-report .break-even { white-space:nowrap; font-weight:600; }
#portfolio-report .break-even.near { color:var(--warn-ink); background:var(--warn); padding:4px 7px; border-radius:6px; }
#portfolio-report .table-wrap { display:block; width:100%; max-width:100%; min-width:0; overflow-x:auto; overflow-y:hidden; -webkit-overflow-scrolling:touch; touch-action:pan-x pan-y; border:1px solid var(--line); border-radius:11px; }
#portfolio-report table { border-collapse:collapse; width:100%; min-width:600px; font-size:12px; font-variant-numeric:tabular-nums; }
#portfolio-report th,#portfolio-report td { border-bottom:1px solid var(--line); padding:10px 9px; text-align:right; white-space:nowrap; }
#portfolio-report th { color:var(--muted); font-weight:500; }
#portfolio-report th:first-child,#portfolio-report td:first-child { text-align:left; }
#portfolio-report .summary-table { min-width:930px; }
#portfolio-report .summary-table thead { background:var(--panel); }
#portfolio-report .summary-table tbody tr:last-child td { border-bottom:0; }
#portfolio-report .summary-table > tbody > tr:not(.account-detail) > th:first-child { position:sticky; left:0; background:var(--bg); z-index:1; }
#portfolio-report .summary-table > thead > tr > th:first-child { position:sticky; left:0; background:var(--panel); z-index:2; }
#portfolio-report .account-toggle { border:0; background:none; color:var(--ink); cursor:pointer; font:inherit; font-weight:600; padding:0; white-space:nowrap; }
#portfolio-report .account-toggle::before { content:'▸'; display:inline-block; margin-right:6px; color:var(--muted); }
#portfolio-report .account-toggle[aria-expanded="true"]::before { transform:rotate(90deg); }
#portfolio-report .account-detail[hidden] { display:none; }
#portfolio-report .account-detail > td { padding:0 10px 12px; background:var(--panel); }
#portfolio-report .account-detail .table-wrap { margin-top:10px; background:var(--bg); }
#portfolio-report .account-detail .note { margin:12px 4px 0; white-space:normal; }
#portfolio-report .table-hint { color:var(--muted); font-size:12px; margin:7px 0 0; }
#portfolio-report .foot { border-top:1px solid var(--line); padding-top:13px; color:var(--muted); font-size:12px; line-height:1.6; }
#portfolio-report .foot a { color:inherit; text-decoration:underline; }
#portfolio-report .more { position:absolute; right:16px; top:14px; border:0; overflow:visible; z-index:3; }
#portfolio-report .more summary { display:grid; place-items:center; width:44px; height:44px; padding:0; color:#fff; font-size:26px; border-radius:8px; }
#portfolio-report .more summary::after { content:none; }
#portfolio-report .more[open] summary { background:rgba(255,255,255,.16); }
#portfolio-report .more-panel { position:absolute; right:0; top:48px; width:min(320px,calc(100vw - 32px)); padding:14px; background:var(--bg); color:var(--ink); border:1px solid var(--line); border-radius:11px; box-shadow:0 12px 28px rgba(0,0,0,.16); font-size:13px; line-height:1.5; }
#portfolio-report .more-panel { max-height:70vh; overflow-y:auto; }
#portfolio-report .history-row { border-top:1px solid var(--line); padding:5px 0; }
#portfolio-report .history-row span { display:block; color:var(--muted); font-size:12px; }
#portfolio-report .head .more-panel p { margin:0 0 9px; color:var(--ink); font-size:13px; }
#portfolio-report .more-panel p:last-child { margin-bottom:0; }
#portfolio-report .more-panel b { display:block; font-size:14px; }
#portfolio-report .more-panel a { color:inherit; }
@media(max-width:900px) { #portfolio-report .stats { grid-template-columns:repeat(2,minmax(0,1fr)); } }
@media(max-width:540px) { #portfolio-report .head { padding:18px 68px 18px 18px; } #portfolio-report .body { padding:18px; } #portfolio-report .stats { grid-template-columns:1fr; } #portfolio-report .pie-layout { grid-template-columns:1fr; } #portfolio-report .pie-legend-item { grid-template-columns:10px minmax(0,1fr); } #portfolio-report .pie-amount { grid-column:2; } #portfolio-report .alert-panel { padding:12px 9px; } #portfolio-report .alert-table { font-size:11px; } #portfolio-report .alert-table th,#portfolio-report .alert-table td { padding:7px 2px; } }
</style>''')
    html.append(f'<div class="head"><h1>持仓汇总</h1><p>交易日 15:00 开始更新 · 本次报价 {escape(quotes["as_of"])} · 人民币</p>')
    html.append('<details class="more"><summary aria-label="查看计算口径、日期和来源">⋯</summary><div class="more-panel">')
    html.append(f'<p><b>计算口径</b>净资产估算＝本次股票参考市值－11 月 19 日总负债，未计入账户现金等其他资产及此后新增息费；各账户按相同方法计算。个股平均成本＝各账户该股成本金额合计÷总股数。回本预警按各账户股票平均成本判断：300、301、688 开头的 A 股按距回本需上涨不超过 20%，其他 A 股按 10%；港股没有涨停板，按设定的 20% 接近回本线。此处按代码划分常规板块，不反映新股等特殊交易规则和涨停价取整。累计盈亏按每个账户自己的成本价与股数计算。今日盈亏反映现持仓的价格变动，通常按股数 ×（本次价格－上一交易日收盘价）计算；今日新买入部分从成交价起算，今日已卖出股票的盈亏未计入。港股今昨股价和成本价都用本次汇率折成人民币，只看股价变化，不代表买入当日的实际人民币成本。股票总成本 ¥ {amount(total_cost)}。</p>')
    html.append(f'<p><b>数据日期</b>股价：{escape(quotes["as_of"])}；负债：{escape(debt_data["as_of"])}。负债可能随息费和还款变化。</p>')
    html.append(f'<p><b>数据来源</b>账户负债和原始持仓来自 11 月 19 日账户明细；中信普通原持仓及 12 月 2 日成交来自用户截图。股价：{escape(quotes["stock_source"])}。上一交易日收盘价：{escape(quotes.get("previous_close_source", "待核实"))}。港股已折算成人民币。</p>')
    refs = [(code, group[0]['name'], quotes['prices'][code].get('previous_close_url'))
            for code, group in groups.items() if quotes['prices'].get(code, {}).get('previous_close_url')]
    if refs:
        links = '、'.join(f'<a href="{escape(url)}" target="_blank" rel="noopener noreferrer">{escape(name)}</a>'
                         for _, name, url in refs)
        html.append(f'<p><b>昨收核对</b>{links}的 {escape(quotes.get("previous_close_date", "上一交易日"))} 收盘价。</p>')
    history_cash = sum((Decimal(v['available_funds']) for v in historical.values()), Decimal(0))
    html.append(f'<p><b>11 月 19 日历史账户资料</b>PDF 账户净资产合计 ¥ {amount(history_net)}，可用资金合计 ¥ {amount(history_cash)}。这不是今天的余额；PDF 未列中信普通和光大普通的这些数值。</p>')
    for account, values in historical.items():
        html.append(f'<div class="history-row">{escape(account)}<span>净资产 ¥ {amount(Decimal(values["net_assets"]))} · 可用资金 ¥ {amount(Decimal(values["available_funds"]))}</span></div>')
    html.append('</div></details></div>')
    hk_quote_time = quotes["prices"].get("06067", {}).get("time", "")
    hk_closed = hk_quote_time.startswith(quotes["as_of"][:10]) and "港股已收盘" in hk_quote_time
    if "港股休市" in hk_quote_time:
        hk_badge = '<span class="badge">港股休市 · ' + escape(hk_quote_time[:10]) + ' 收盘价</span>'
    else:
        hk_badge = '<span class="badge">港股已收盘</span>' if hk_closed else '<span class="badge warn">港股盘中参考价</span>'
    html.append('<div class="body"><div class="status"><span class="badge">A 股收盘后报价</span>' + hk_badge + '</div>')
    html.append(f'<section class="alert-panel" aria-label="回本预警"><h2>回本预警 · {len(warnings)} 笔</h2>')
    if warnings:
        html.append('<table class="alert-table"><thead><tr><th scope="col">账户</th><th scope="col">股票名称</th><th scope="col">需上涨比例</th><th scope="col">回本价格</th><th scope="col">现价</th></tr></thead><tbody>')
        for rise, account, code, name, current, target, currency in warnings:
            html.append(f'<tr><th scope="row">{escape(account)}</th><td>{escape(name)}<small>{code}</small></td><td>{rise * 100:.2f}%</td><td>{warning_price(target)}<small>{currency}</small></td><td>{warning_price(current)}<small>{currency}</small></td></tr>')
        html.append('</tbody></table>')
    else:
        html.append('<p>目前没有进入回本预警区间的持仓。</p>')
    html.append('</section>')
    coverage = sum(items[0]["quote"] is not None for _, items, _ in stock_rows)
    html.append('<div class="stats">')
    hint = '较上个交易日持仓市值增加' if total_day_pnl is not None and total_day_pnl > 0 else '较上个交易日持仓市值减少' if total_day_pnl is not None and total_day_pnl < 0 else '与上个交易日持平' if total_day_pnl is not None else '等待上一交易日收盘价'
    html.append(f'<div class="metric today"><span>今日盈亏</span><strong class="{tag(total_day_pnl)}">¥ {money(total_day_pnl)}</strong><em>{hint}</em></div>')
    html.append(f'<div class="metric"><span>净资产估算</span><strong>¥ {amount(estimated_net_assets)}</strong><em>本次股票市值－11 月 19 日总负债；未计入现金等其他资产</em></div>')
    for label, val in (("股票参考市值", total_market), ("股票浮动盈亏", total_pnl), ("11 月 19 日总负债", total_debt)):
        css = f' class="{tag(val)}"' if label == "股票浮动盈亏" else ''
        html.append(f'<div class="metric"><span>{label}</span><strong{css}>¥ {money(val) if label == "股票浮动盈亏" else amount(val)}</strong></div>')
    html.append('</div>')
    html.append('<section><h2>个股盈亏与总市值 · 跨账户汇总</h2><div class="table-wrap" role="region" aria-label="个股汇总表，可左右滑动" tabindex="0"><table class="summary-table"><thead><tr><th scope="col">股票</th><th scope="col">总股数</th><th scope="col">平均成本 ¥/股</th><th scope="col">参考价 ¥/股</th><th scope="col">总市值 ¥</th><th scope="col">累计盈亏 ¥</th><th scope="col">成本回报</th><th scope="col">今日盈亏 ¥</th></tr></thead><tbody>')
    for code, items, (cost, market, pnl, day_pnl) in stock_rows:
        label = escape(items[0]["name"])
        shares = sum(item["quantity"] for item in items)
        average_cost = f'{cost / shares:.4f}' if cost is not None and shares else '待核实'
        quote = items[0]["p"]
        factor = rate if items[0]["currency"] == "HKD" else Decimal(1)
        reference = f'{quote * factor:.4f}' if quote is not None and factor is not None else '待核实'
        html.append('<tr>' + ''.join([
            f'<th scope="row">{label} <small>({code})</small></th>',
            f'<td>{shares:,}</td>',
            f'<td>{average_cost}</td>',
            f'<td>{reference}</td>',
            f'<td>{amount(market)}</td>',
            f'<td class="{tag(pnl)}">{money(pnl)}</td>',
            f'<td class="{tag(pnl)}">{percent(pnl, cost)}</td>',
            f'<td class="{tag(day_pnl)}">{money(day_pnl)}</td>',
        ]) + '</tr>')
    html.append('</tbody></table></div><p class="table-hint">手机上可左右滑动表格查看全部列。</p></section>')
    html.append(pie_chart('个股市值占比', [(items[0]['name'], result[1]) for _, items, result in stock_rows]))
    html.append('<section><h2>按账户查看 · 点击账户展开</h2><div class="table-wrap" role="region" aria-label="账户汇总表，可左右滑动" tabindex="0"><table class="summary-table account-summary-table"><thead><tr><th scope="col">账户</th><th scope="col">净资产估算 ¥</th><th scope="col">持仓市值 ¥</th><th scope="col">今日盈亏 ¥</th><th scope="col">累计盈亏 ¥</th><th scope="col">11/19负债 ¥</th></tr></thead><tbody>')
    for index, (account, items) in enumerate(accounts.items()):
        _, account_market, account_pnl, account_day_pnl = totals(items)
        debt = debts.get(account, Decimal(0))
        detail_id = f'account-detail-{index}'
        account_label = escape(account)
        account_net = account_market - debt if account_market is not None else None
        html.append('<tr>' + ''.join([
            f'<th scope="row"><button class="account-toggle" type="button" aria-expanded="false" aria-controls="{detail_id}">{account_label}</button></th>',
            f'<td>{amount(account_net)}</td>',
            f'<td>{amount(account_market)}</td>',
            f'<td class="{tag(account_day_pnl)}">{money(account_day_pnl)}</td>',
            f'<td class="{tag(account_pnl)}">{money(account_pnl)}</td>',
            f'<td>{amount(debt)}</td>',
        ]) + '</tr>')
        html.append(f'<tr class="account-detail" id="{detail_id}" hidden><td colspan="6"><div class="table-wrap" role="region" aria-label="{account_label}持仓明细，可左右滑动" tabindex="0"><table><thead><tr><th>股票</th><th>股数</th><th>平均成本 ¥/股</th><th>参考价 ¥/股</th><th>回本状态</th><th>市值 ¥</th><th>累计盈亏 ¥</th><th>今日盈亏 ¥</th></tr></thead><tbody>')
        for code, name, shares, average_cost, group in account_stock_rows(items):
            lot = group[0]
            p = lot["p"]
            is_hk = lot["currency"] == "HKD"
            cost_display = f'{average_cost * rate:.4f}' if is_hk and rate is not None else f'{average_cost:.4f}' if not is_hk else '待核实'
            price_display = f'{p * rate:.4f}' if is_hk and p is not None and rate is not None else price(p) if not is_hk else '待核实'
            if p is None or p <= 0 or (is_hk and rate is None):
                alert, alert_class = '待核实', 'missing'
            elif p >= average_cost:
                alert, alert_class = '已回本', 'gain'
            else:
                rise = average_cost / p - 1
                alert = f'距回本还需上涨 {rise * 100:.2f}%'
                limit = warning_limit(code, lot["currency"])
                alert_class = 'break-even near' if rise <= limit else 'break-even'
                if rise <= limit:
                    alert = '回本预警 · ' + alert
            group_market = sum((x["market_cny"] for x in group), Decimal(0)) if all(x["market_cny"] is not None for x in group) else None
            group_pnl = sum((x["pnl_cny"] for x in group), Decimal(0)) if all(x["pnl_cny"] is not None for x in group) else None
            group_day_pnl = sum((x["day_pnl_cny"] for x in group), Decimal(0)) if all(x["day_pnl_cny"] is not None for x in group) else None
            html.append('<tr>' + ''.join([
                f'<td>{escape(name)} ({code})</td>',
                f'<td>{shares:,}</td>',
                f'<td>¥ {cost_display}</td>',
                f'<td>¥ {price_display}</td>',
                f'<td class="{alert_class}">{alert}</td>',
                f'<td>{amount(group_market)}</td>',
                f'<td class="{tag(group_pnl)}">{money(group_pnl)}</td>',
                f'<td class="{tag(group_day_pnl)}">{money(group_day_pnl)}</td>',
            ]) + '</tr>')
        html.append('</tbody></table></div></td></tr>')
    html.append('</tbody></table></div><p class="table-hint">手机上可左右滑动表格；点击账户名称展开持仓。</p></section>')
    html.append(pie_chart('账户持仓市值占比', [(account, totals(items)[1]) for account, items in accounts.items() if items]))
    html.append('<div class="foot">净资产按股票市值减 11 月 19 日历史负债估算；未计入现金等其他资产。港股金额和每股价格均折算成人民币。右上角 ⋯ 可查看历史净资产、口径和来源。</div></div></div>')
    html.append('''<script>document.querySelectorAll('#portfolio-report .account-toggle').forEach(function(button){button.addEventListener('click',function(){var detail=document.getElementById(button.getAttribute('aria-controls'));var expanded=button.getAttribute('aria-expanded')==='true';button.setAttribute('aria-expanded',String(!expanded));detail.hidden=expanded;});});</script>''')
    fragment = ''.join(html)
    wrapper = ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
               '<meta name="viewport" content="width=device-width, initial-scale=1">'
               '<meta name="color-scheme" content="dark">'
               '<meta name="robots" content="noindex,nofollow">'
               '<title>持仓汇总</title>'
               '<style>:root{color-scheme:dark}body{margin:0;padding:16px;'
               'background:#101722;font-family:"PingFang SC","Microsoft YaHei",'
               '"Noto Sans CJK SC",sans-serif}'
               '@media(max-width:540px){body{padding:8px}}</style></head><body>')
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(wrapper + fragment + '</body></html>')
    print(f"wrote {OUTPUT}, {len(lots)} lots, {coverage}/{len(stock_rows)} quotes")


if __name__ == "__main__":
    main()
