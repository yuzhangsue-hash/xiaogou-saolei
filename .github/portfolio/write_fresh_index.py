#!/usr/bin/env python3
"""Keep the fixed Pages URL fresh while retaining its last rendered report.

Deployment refresh requested after the 2026-12-08 A-share close.

The browser reads only public report HTML; account source JSON stays in Actions.
"""

from html import escape
import os
from pathlib import Path
import re


source = Path(os.environ["PORTFOLIO_OUTPUT"])
site = Path(os.environ["PORTFOLIO_SITE_DIR"])
report = source.read_text()
# A-close updates start from yesterday's full report, which already has this
# marker. Remove it before adding today's marker so the browser sees one date.
report = re.sub(r'<meta name="report-as-of" content="[^"]*">', '', report)
match = re.search(r"本次报价 (\d{4}-\d{2}-\d{2} \d{2}:\d{2})", report)
if not match or '<div id="portfolio-report"' not in report:
    raise ValueError("Refusing to publish an incomplete portfolio report")

as_of = match.group(1).replace(" ", "T")
report = report.replace("</head>", f'<meta name="report-as-of" content="{escape(as_of)}"></head>', 1)
loader = r'''<script>
(function () {
  const current = document.querySelector('meta[name="report-as-of"]')?.content || '';
  const url = new URL('report.html', location.href);
  url.searchParams.set('fresh', String(Date.now()));
  fetch(url, {cache: 'no-store'}).then(function (response) {
    if (!response.ok) throw new Error('Report unavailable');
    return response.text();
  }).then(function (html) {
    const next = new DOMParser().parseFromString(html, 'text/html');
    const nextDate = next.querySelector('meta[name="report-as-of"]')?.content || '';
    if (nextDate > current && next.querySelector('#portfolio-report')) {
      document.open(); document.write(html); document.close();
    }
  }).catch(function () { /* Keep the last visible report. */ });
}());
</script>'''

site.mkdir(parents=True, exist_ok=True)
(site / "report.html").write_text(report)
(site / "index.html").write_text(report.replace("</body>", loader + "</body>", 1))
print(f"Published fixed URL with refresh check: {as_of}")
