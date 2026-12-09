from __future__ import annotations

import csv
import html
import json
from dataclasses import asdict
from pathlib import Path
from typing import Iterable

from pc_scraper.catalog import CATEGORY_LABELS
from pc_scraper.models import ComponentComparison, SiteOfferComparison
from pc_scraper.storage import utc_now_iso

SITE_LABELS = {
    "emag": "eMAG",
    "altex": "Altex",
    "evomag": "evoMAG",
    "vexio": "Vexio",
    "forit": "ForIT",
}


def export_all_reports(
    comparisons: list[ComponentComparison],
    out_dir: Path,
    sites: Iterable[str] = ("emag", "altex", "evomag", "vexio", "forit"),
) -> dict[str, Path]:
    """Write CSV comparison, CSV price-change alerts, JSON summary, and interactive HTML dashboard."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    site_list = list(sites)

    comp_csv = out_dir / "latest_comparison.csv"
    changes_csv = out_dir / "price_changes.csv"
    comp_json = out_dir / "latest_comparison.json"
    html_report = out_dir / "report.html"

    export_comparison_csv(comparisons, comp_csv, site_list)
    export_price_changes_csv(comparisons, changes_csv, site_list)
    export_comparison_json(comparisons, comp_json, site_list)
    export_html_dashboard(comparisons, html_report, site_list)

    return {
        "comparison_csv": comp_csv,
        "price_changes_csv": changes_csv,
        "comparison_json": comp_json,
        "html_dashboard": html_report,
    }


def export_comparison_csv(
    comparisons: Iterable[ComponentComparison],
    csv_path: Path,
    sites: list[str],
) -> None:
    fieldnames = [
        "component_id",
        "category",
        "component_name",
        "cheapest_site",
        "lowest_price_ron",
        "most_expensive_site",
        "highest_price_ron",
        "average_price_ron",
        "max_savings_ron",
        "max_savings_pct",
        "best_trend",
        "best_price_change_ron",
        "best_price_change_pct",
    ]
    for site in sites:
        fieldnames.extend(
            [
                f"{site}_status",
                f"{site}_price_ron",
                f"{site}_in_stock",
                f"{site}_trend",
                f"{site}_change_ron",
                f"{site}_change_pct",
                f"{site}_url",
            ]
        )

    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for comp in comparisons:
            row: dict[str, object] = {
                "component_id": comp.component_id,
                "category": comp.category,
                "component_name": comp.component_name,
                "cheapest_site": comp.cheapest_site or "",
                "lowest_price_ron": _fmt_num(comp.lowest_price_ron),
                "most_expensive_site": comp.most_expensive_site or "",
                "highest_price_ron": _fmt_num(comp.highest_price_ron),
                "average_price_ron": _fmt_num(comp.average_price_ron),
                "max_savings_ron": _fmt_num(comp.max_savings_ron),
                "max_savings_pct": _fmt_num(comp.max_savings_pct),
                "best_trend": comp.best_trend,
                "best_price_change_ron": _fmt_num(comp.best_price_change_ron),
                "best_price_change_pct": _fmt_num(comp.best_price_change_pct),
            }
            for site in sites:
                off = comp.offers.get(site)
                if off is None:
                    continue
                row[f"{site}_status"] = off.status
                row[f"{site}_price_ron"] = _fmt_num(off.price_ron)
                row[f"{site}_in_stock"] = "" if off.in_stock is None else str(off.in_stock)
                row[f"{site}_trend"] = off.trend
                row[f"{site}_change_ron"] = _fmt_num(off.price_change_ron)
                row[f"{site}_change_pct"] = _fmt_num(off.price_change_pct)
                row[f"{site}_url"] = off.product_url or off.search_url or ""
            writer.writerow(row)


def export_price_changes_csv(
    comparisons: Iterable[ComponentComparison],
    csv_path: Path,
    sites: list[str],
) -> None:
    """Export all detected UP / DOWN store price movements sorted by largest drops first."""
    events: list[dict[str, object]] = []
    for comp in comparisons:
        for site in sites:
            off = comp.offers.get(site)
            if off is None or off.trend not in ("DOWN", "UP"):
                continue
            events.append(
                {
                    "component_id": comp.component_id,
                    "category": comp.category,
                    "component_name": comp.component_name,
                    "site": site,
                    "trend": off.trend,
                    "prev_price_ron": off.prev_price_ron,
                    "current_price_ron": off.price_ron,
                    "price_change_ron": off.price_change_ron or 0.0,
                    "price_change_pct": off.price_change_pct or 0.0,
                    "historical_low_ron": off.historical_low_ron,
                    "historical_high_ron": off.historical_high_ron,
                    "in_stock": off.in_stock,
                    "product_url": off.product_url or "",
                }
            )

    events.sort(key=lambda e: float(e["price_change_ron"]))  # type: ignore[arg-type]

    fieldnames = [
        "component_id",
        "category",
        "component_name",
        "site",
        "trend",
        "prev_price_ron",
        "current_price_ron",
        "price_change_ron",
        "price_change_pct",
        "historical_low_ron",
        "historical_high_ron",
        "in_stock",
        "product_url",
    ]
    with csv_path.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        for ev in events:
            writer.writerow(ev)


def compute_summary_metrics(
    comparisons: list[ComponentComparison],
    sites: list[str],
) -> dict[str, object]:
    cheapest_wins = {s: 0 for s in sites}
    price_drops = 0
    price_increases = 0
    total_lowest_basket = 0.0
    total_potential_savings = 0.0
    priced_components = 0

    for comp in comparisons:
        if comp.cheapest_site in cheapest_wins:
            cheapest_wins[comp.cheapest_site] += 1
        if comp.lowest_price_ron is not None:
            priced_components += 1
            total_lowest_basket += comp.lowest_price_ron
        if comp.max_savings_ron is not None:
            total_potential_savings += comp.max_savings_ron
        for site in sites:
            off = comp.offers.get(site)
            if off:
                if off.trend == "DOWN":
                    price_drops += 1
                elif off.trend == "UP":
                    price_increases += 1

    return {
        "generated_at": utc_now_iso(),
        "total_components": len(comparisons),
        "priced_components": priced_components,
        "cheapest_store_wins": cheapest_wins,
        "price_drops_detected": price_drops,
        "price_increases_detected": price_increases,
        "optimal_basket_total_ron": round(total_lowest_basket, 2),
        "total_cross_store_savings_ron": round(total_potential_savings, 2),
    }


def export_comparison_json(
    comparisons: list[ComponentComparison],
    json_path: Path,
    sites: list[str],
) -> None:
    payload = {
        "summary": compute_summary_metrics(comparisons, sites),
        "components": [asdict(c) for c in comparisons],
    }
    json_path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def export_html_dashboard(
    comparisons: list[ComponentComparison],
    html_path: Path,
    sites: list[str],
) -> None:
    summary = compute_summary_metrics(comparisons, sites)
    wins: dict[str, int] = summary["cheapest_store_wins"]  # type: ignore[assignment]
    wins_html = " &bull; ".join(
        f"<strong>{html.escape(SITE_LABELS.get(s, s))}:</strong> {wins.get(s, 0)}"
        for s in sites
    )

    site_headers_html = "".join(
        f"<th>{html.escape(SITE_LABELS.get(s, s))}</th>" for s in sites
    )

    rows_html: list[str] = []
    for comp in comparisons:
        cat_label = CATEGORY_LABELS.get(comp.category, comp.category)
        has_drop = any(comp.offers.get(s) and comp.offers[s].trend == "DOWN" for s in sites)
        has_up = any(comp.offers.get(s) and comp.offers[s].trend == "UP" for s in sites)
        trend_attr = "down" if has_drop else ("up" if has_up else "flat")

        cells_html: list[str] = []
        for s in sites:
            off = comp.offers.get(s)
            is_cheapest = (
                comp.cheapest_site == s
                and off is not None
                and off.price_ron is not None
            )
            cells_html.append(_render_offer_cell(off, is_cheapest))

        cheapest_badge = (
            f"<span class='badge badge-best'>{html.escape(SITE_LABELS.get(comp.cheapest_site, comp.cheapest_site))}</span>"
            if comp.cheapest_site
            else "<span class='muted'>—</span>"
        )
        savings_str = (
            f"{comp.max_savings_ron:,.2f} RON <small>({comp.max_savings_pct:.1f}%)</small>"
            if comp.max_savings_ron and comp.max_savings_ron > 0
            else "<span class='muted'>0.00 RON</span>"
        )

        rows_html.append(
            f"<tr data-category='{html.escape(comp.category)}' data-trend='{trend_attr}'>"
            f"<td><span class='cat-pill'>{html.escape(cat_label)}</span></td>"
            f"<td class='comp-name'>{html.escape(comp.component_name)}</td>"
            f"{''.join(cells_html)}"
            f"<td>{cheapest_badge}</td>"
            f"<td>{savings_str}</td>"
            f"</tr>"
        )

    cat_buttons = ["<button class='filter-btn active' data-cat='all'>All (50)</button>"]
    seen_cats: dict[str, int] = {}
    for c in comparisons:
        seen_cats[c.category] = seen_cats.get(c.category, 0) + 1
    for cat_key, cnt in seen_cats.items():
        label = CATEGORY_LABELS.get(cat_key, cat_key)
        cat_buttons.append(
            f"<button class='filter-btn' data-cat='{html.escape(cat_key)}'>"
            f"{html.escape(label)} ({cnt})</button>"
        )

    page = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PC Component Price Comparison &amp; Monitor (eMAG, Altex, evoMAG, Vexio, ForIT)</title>
<style>
  :root {{
    --bg: #0f172a;
    --panel: #1e293b;
    --border: #334155;
    --text: #f1f5f9;
    --muted: #94a3b8;
    --green: #10b981;
    --green-bg: rgba(16, 185, 129, 0.14);
    --red: #f43f5e;
    --red-bg: rgba(244, 63, 94, 0.14);
    --amber: #f59e0b;
    --accent: #38bdf8;
  }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    padding: 24px;
    font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
    background: var(--bg);
    color: var(--text);
  }}
  h1 {{ margin: 0 0 6px; font-size: 1.5rem; }}
  .subtitle {{ color: var(--muted); font-size: 0.9rem; margin-bottom: 20px; }}
  .kpis {{
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
    gap: 14px;
    margin-bottom: 20px;
  }}
  .kpi {{
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 14px 16px;
  }}
  .kpi-label {{ color: var(--muted); font-size: 0.78rem; text-transform: uppercase; letter-spacing: 0.04em; }}
  .kpi-val {{ font-size: 1.35rem; font-weight: 700; margin-top: 6px; }}
  .controls {{
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: center;
    margin-bottom: 16px;
  }}
  .filter-btn {{
    background: var(--panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 7px 12px;
    cursor: pointer;
    font-size: 0.85rem;
  }}
  .filter-btn.active {{
    background: var(--accent);
    color: #0f172a;
    border-color: var(--accent);
    font-weight: 600;
  }}
  .search-input {{
    margin-left: auto;
    background: var(--panel);
    color: var(--text);
    border: 1px solid var(--border);
    border-radius: 6px;
    padding: 7px 12px;
    min-width: 240px;
    font-size: 0.88rem;
  }}
  .table-wrap {{
    overflow-x: auto;
    background: var(--panel);
    border: 1px solid var(--border);
    border-radius: 10px;
  }}
  table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
  th, td {{ padding: 11px 13px; text-align: left; border-bottom: 1px solid var(--border); vertical-align: top; }}
  th {{ background: rgba(15, 23, 42, 0.55); color: var(--muted); font-weight: 600; white-space: nowrap; }}
  tr:hover {{ background: rgba(255, 255, 255, 0.02); }}
  .comp-name {{ font-weight: 600; }}
  .cat-pill {{
    display: inline-block;
    padding: 2px 8px;
    border-radius: 999px;
    background: rgba(56, 189, 248, 0.14);
    color: var(--accent);
    font-size: 0.75rem;
    white-space: nowrap;
  }}
  .cell-best {{ background: var(--green-bg); }}
  .price-link {{ color: var(--text); text-decoration: none; font-weight: 700; font-size: 0.95rem; }}
  .price-link:hover {{ color: var(--accent); text-decoration: underline; }}
  .badge {{
    display: inline-block;
    padding: 2px 6px;
    border-radius: 4px;
    font-size: 0.73rem;
    font-weight: 600;
    margin-top: 4px;
  }}
  .badge-best {{ background: var(--green-bg); color: var(--green); }}
  .badge-down {{ background: var(--green-bg); color: var(--green); }}
  .badge-up {{ background: var(--red-bg); color: var(--red); }}
  .badge-oos {{ background: rgba(245, 158, 11, 0.16); color: var(--amber); }}
  .badge-blocked {{ background: var(--red-bg); color: var(--red); }}
  .muted {{ color: var(--muted); font-size: 0.82rem; }}
</style>
</head>
<body>
  <h1>PC Component Price Comparison &amp; Change Monitor</h1>
  <div class="subtitle">
    Compiled across <strong>eMAG.ro</strong>, <strong>Altex.ro</strong>, <strong>evoMAG.ro</strong>, <strong>Vexio.ro</strong> &amp; <strong>ForIT.ro</strong> &bull;
    Generated at {html.escape(str(summary["generated_at"]))}
  </div>

  <div class="kpis">
    <div class="kpi">
      <div class="kpi-label">Components Priced</div>
      <div class="kpi-val">{summary["priced_components"]} / {summary["total_components"]}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Cheapest Store Wins</div>
      <div class="kpi-val" style="font-size:0.98rem;font-weight:500;">{wins_html}</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Cross-Store Max Savings</div>
      <div class="kpi-val" style="color:var(--green);">{summary["total_cross_store_savings_ron"]:,.2f} RON</div>
    </div>
    <div class="kpi">
      <div class="kpi-label">Price Changes vs Last Run</div>
      <div class="kpi-val" style="font-size:1.05rem;">
        <span style="color:var(--green);">&#9660; {summary["price_drops_detected"]} drops</span> &nbsp;
        <span style="color:var(--red);">&#9650; {summary["price_increases_detected"]} hikes</span>
      </div>
    </div>
  </div>

  <div class="controls">
    {''.join(cat_buttons)}
    <button class="filter-btn" data-trend-filter="down">&#9660; Price Drops Only</button>
    <input type="search" id="searchBox" class="search-input" placeholder="Filter component model...">
  </div>

  <div class="table-wrap">
    <table id="compTable">
      <thead>
        <tr>
          <th>Category</th>
          <th>Component</th>
          {site_headers_html}
          <th>Cheapest</th>
          <th>Max Spread</th>
        </tr>
      </thead>
      <tbody>
        {''.join(rows_html)}
      </tbody>
    </table>
  </div>

<script>
  const buttons = document.querySelectorAll('.filter-btn[data-cat]');
  const dropBtn = document.querySelector('.filter-btn[data-trend-filter]');
  const searchBox = document.getElementById('searchBox');
  const rows = document.querySelectorAll('#compTable tbody tr');
  let activeCat = 'all';
  let onlyDrops = false;

  function applyFilters() {{
    const q = searchBox.value.trim().toLowerCase();
    rows.forEach(row => {{
      const catOk = activeCat === 'all' || row.dataset.category === activeCat;
      const dropOk = !onlyDrops || row.dataset.trend === 'down';
      const textOk = !q || row.innerText.toLowerCase().includes(q);
      row.style.display = (catOk && dropOk && textOk) ? '' : 'none';
    }});
  }}

  buttons.forEach(btn => {{
    btn.addEventListener('click', () => {{
      buttons.forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      activeCat = btn.dataset.cat;
      applyFilters();
    }});
  }});

  dropBtn.addEventListener('click', () => {{
    onlyDrops = !onlyDrops;
    dropBtn.classList.toggle('active', onlyDrops);
    applyFilters();
  }});

  searchBox.addEventListener('input', applyFilters);
</script>
</body>
</html>
"""
    html_path.write_text(page, encoding="utf-8")


def _render_offer_cell(off: SiteOfferComparison | None, is_cheapest: bool) -> str:
    if off is None or off.status == "not_scraped":
        return "<td><span class='muted'>Not scraped</span></td>"
    if off.status == "blocked":
        link = html.escape(off.search_url or "#")
        return (
            f"<td><span class='badge badge-blocked'>Blocked / CAPTCHA</span><br>"
            f"<a class='muted' href='{link}' target='_blank' rel='noopener'>Open search</a></td>"
        )
    if off.status != "ok" or off.price_ron is None:
        return "<td><span class='muted'>Not found</span></td>"

    cls = " class='cell-best'" if is_cheapest else ""
    href = html.escape(off.product_url or off.search_url or "#")
    title_tip = html.escape(off.matched_title or "")
    parts = [
        f"<a class='price-link' href='{href}' title='{title_tip}' target='_blank' rel='noopener'>"
        f"{off.price_ron:,.2f} RON</a>"
    ]
    if off.in_stock is False:
        parts.append("<br><span class='badge badge-oos'>Out of stock</span>")
    if off.trend == "DOWN" and off.price_change_ron is not None and off.price_change_pct is not None:
        parts.append(
            f"<br><span class='badge badge-down'>&#9660; {off.price_change_ron:+.2f} RON ({off.price_change_pct:+.1f}%)</span>"
        )
    elif off.trend == "UP" and off.price_change_ron is not None and off.price_change_pct is not None:
        parts.append(
            f"<br><span class='badge badge-up'>&#9650; {off.price_change_ron:+.2f} RON ({off.price_change_pct:+.1f}%)</span>"
        )

    return f"<td{cls}>{''.join(parts)}</td>"


def print_console_summary(
    comparisons: list[ComponentComparison],
    sites: list[str],
) -> None:
    header = (
        f"{'Category':<13} | {'Component':<42} | "
        + " | ".join(f"{SITE_LABELS.get(s, s):>13}" for s in sites)
        + f" | {'Cheapest':<10} | {'Spread':>10}"
    )
    sep = "-" * len(header)
    print("\n" + sep)
    print(header)
    print(sep)

    for comp in comparisons:
        cat = CATEGORY_LABELS.get(comp.category, comp.category)[:13]
        name = comp.component_name[:42]
        site_cols: list[str] = []
        for s in sites:
            off = comp.offers.get(s)
            if off is None or off.status == "not_scraped":
                site_cols.append(f"{'—':>13}")
            elif off.status == "blocked":
                site_cols.append(f"{'BLOCKED':>13}")
            elif off.price_ron is None:
                site_cols.append(f"{'N/A':>13}")
            else:
                arrow = "v" if off.trend == "DOWN" else ("^" if off.trend == "UP" else " ")
                oos = "*" if off.in_stock is False else ""
                cell = f"{off.price_ron:,.2f}{oos}{arrow}"
                site_cols.append(f"{cell:>13}")

        best = SITE_LABELS.get(comp.cheapest_site or "", comp.cheapest_site or "—")[:10]
        spread = f"{comp.max_savings_ron:,.2f}" if comp.max_savings_ron is not None else "—"
        print(
            f"{cat:<13} | {name:<42} | "
            + " | ".join(site_cols)
            + f" | {best:<10} | {spread:>10}"
        )

    print(sep)
    summary = compute_summary_metrics(comparisons, sites)
    print(
        f"Priced: {summary['priced_components']}/{summary['total_components']} | "
        f"Optimal Basket: {summary['optimal_basket_total_ron']:,.2f} RON | "
        f"Cross-Store Max Savings: {summary['total_cross_store_savings_ron']:,.2f} RON | "
        f"Price Drops: {summary['price_drops_detected']} | Price Hikes: {summary['price_increases_detected']}"
    )
    print("(* = out of stock, v = price dropped vs last run, ^ = price increased vs last run)\n")


def _fmt_num(val: float | None) -> str:
    return f"{val:.2f}" if val is not None else ""
