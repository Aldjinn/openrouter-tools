# /// script
# requires-python = ">=3.15"
# dependencies = ["requests", "playwright", "tzdata"]
# ///
import asyncio
import json
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo
import requests
from playwright.async_api import async_playwright


TOP_N = 20
SCRAPE_LIMIT = 100  # scrape more than TOP_N so small models further down can be picked
RANKINGS_URL = "https://openrouter.ai/rankings#programming-languages"

# Models that are always part of both lists. Each regex is matched against the
# OpenRouter model ID (no :variants); group 1 names the "tier", and the newest
# model per tier is used (e.g. GPT-6 Luna / Terra / Sol / Astra, latest version
# of each, without the -pro variants).
MUST_INCLUDE = [
    r"^anthropic/claude-(haiku)-[\d.]+$",
    r"^anthropic/claude-(sonnet)-[\d.]+$",
    r"^openai/gpt-6(?:\.\d+)?-(luna|terra|sol|astra)$",
    r"^mistralai/mistral-5-(nano|flash)$",
]

# "Every day tasks" tab: IT maintenance done by an AI agent (ssh to a server,
# debugging apps, upgrades, ...). Models are taken from the "Top models by task"
# section of the rankings page and ranked by their combined share of spend
# across these tasks.
EVERYDAY_TASKS = [
    "software.infrastructure_devops",
    "software.debugging",
    "assistance.workflow_control",
    "assistance.service_issue_resolution",
]

# Token assumptions for the cost comparison, per tab.
#   programming: input = 2,000 (short prompt with code context),
#                output = 4,000 (extended code generation / explanation)
#   everyday:    agentic ops work re-reads lots of logs / command output,
#                so input is much larger than output.
# Adjust these to match your actual usage pattern.
TABS = [
    {
        "key": "programming",
        "label": "Programming",
        "title": "OpenRouter Programming Models — Value for Money",
        "source": "OpenRouter Rankings — Programming",
        "source_url": "https://openrouter.ai/rankings#programming-languages",
        "input_tokens": 2_000,
        "output_tokens": 4_000,
    },
    {
        "key": "everyday",
        "label": "Every day tasks",
        "title": "OpenRouter Every Day Task Models (IT maintenance) — Value for Money",
        "source": "OpenRouter Rankings — Top models by task (infrastructure/devops, "
                  "debugging, workflow control, issue resolution)",
        "source_url": "https://openrouter.ai/rankings#task-spend",
        "input_tokens": 20_000,
        "output_tokens": 2_000,
    },
]

HTML_FILE = os.environ.get("OUTPUT_DIR", "") + "prices.html"
MD_FILE = os.environ.get("OUTPUT_DIR", "") + "prices.md"

TZ = ZoneInfo("Europe/Berlin")

# Scrape the LLM Leaderboard: top models by overall usage/spend.
SCRAPE_JS = """
() => {
    const results = [];
    const seen = new Set();
    const headings = Array.from(document.querySelectorAll('h2'));
    const heading = headings.find(h => h.textContent.trim() === 'LLM Leaderboard');
    if (!heading) return results;
    let container = heading.parentElement;
    for (let i = 0; i < 6; i++) container = container.parentElement;
    const links = Array.from(container.querySelectorAll('a[href]'));
    for (const link of links) {
        const href = link.getAttribute('href') || '';
        const parts = href.split('/').filter(Boolean);
        if (parts.length !== 2 || href.startsWith('http')) continue;
        const author = parts[0];
        const slug = parts[1];
        const key = author + '/' + slug;
        if (seen.has(key)) continue;
        seen.add(key);
        const name = link.textContent.trim();
        if (!name) continue;
        results.push({ model_id: key, name: name, author: author });
    }
    return results.slice(0, %d);
}
""" % SCRAPE_LIMIT


# Click "Show more" in the LLM Leaderboard section; returns True if a click happened.
SHOW_MORE_JS = """
() => {
    const heading = Array.from(document.querySelectorAll('h2'))
        .find(h => h.textContent.trim() === 'LLM Leaderboard');
    if (!heading) return false;
    let container = heading.parentElement;
    for (let i = 0; i < 6; i++) container = container.parentElement;
    const btn = Array.from(container.querySelectorAll('button'))
        .find(b => b.textContent.trim() === 'Show more');
    if (!btn) return false;
    btn.click();
    return true;
}
"""


def get_timestamp():
    """Return the current timestamp in Europe/Berlin timezone."""
    return datetime.now(TZ).strftime("%Y-%m-%d %H:%M:%S %Z")


def fetch_openrouter_prices():
    """Fetch all current pricing data from the official OpenRouter API."""
    response = requests.get("https://openrouter.ai/api/v1/models")
    if response.status_code == 200:
        return response.json().get("data", [])
    return []


def build_pricing_lookup(models_api_data):
    """Build a dict mapping model ID -> (id, prompt $/1M, completion $/1M, name)."""
    lookup = {}
    for m in models_api_data:
        pricing = m.get("pricing", {})
        prompt_p = float(pricing.get("prompt", 0)) * 1_000_000
        comp_p = float(pricing.get("completion", 0)) * 1_000_000
        lookup[m["id"].lower()] = (m["id"], prompt_p, comp_p, m.get("name", m["id"]))
    return lookup


def find_pricing(lookup, model_id):
    """Find pricing with fallback: exact match -> without date suffix -> without :free -> partial match.

    For :free models, only fall back to the base model if it's also free.
    If the base model has paid pricing, return None (the free variant is a
    separate offering rather than the paid model).
    """
    mid = model_id.lower()

    # 1) Exact lookup
    if mid in lookup:
        return lookup[mid]

    # 2) Dated slug as used by the task rankings (e.g. "anthropic/claude-opus-5.5-20260921")
    undated = re.sub(r"-\d{8}$", "", mid)
    if undated != mid and undated in lookup:
        return lookup[undated]

    # 3) Try without :free suffix (e.g. "tencent/hy3:free" -> "tencent/hy3")
    base, _, suffix = mid.rpartition(":")
    matched = lookup.get(base)
    if matched:
        # Only use the base model if it's free (prompt and completion price are both 0)
        if suffix == "free" and (matched[1] > 0 or matched[2] > 0):
            return None
        return matched

    # 4) Try partial match: model ID starts with an existing key
    for key, val in lookup.items():
        if key.startswith(mid):
            return val

    return None


def must_include_models(api_models):
    """Newest API model per tier for every MUST_INCLUDE pattern."""
    chosen = []
    for pattern in MUST_INCLUDE:
        newest = {}
        for m in api_models:
            hit = re.match(pattern, m["id"])
            if hit and (hit.group(1) not in newest
                        or m.get("created", 0) > newest[hit.group(1)].get("created", 0)):
                newest[hit.group(1)] = m
        chosen += newest.values()
    return chosen


def select_models(items, api_models, pricing_lookup):
    """Pick TOP_N models: all MUST_INCLUDE models plus the best-ranked others."""
    def canonical(model_id):
        matched = find_pricing(pricing_lookup, model_id)
        return matched[0].lower() if matched else model_id.lower()

    items = [dict(i, rank=rank) for rank, i in enumerate(items, start=1)]
    by_id = {canonical(i["model_id"]): i for i in items}

    musts = []
    for m in must_include_models(api_models):
        # Keep the page's name and rank if the model is in the ranking ...
        musts.append(by_id.get(m["id"].lower()) or
                     # ... otherwise take it from the API (unranked).
                     {"model_id": m["id"], "name": m.get("name", m["id"]).split(": ", 1)[-1],
                      "author": m["id"].split("/", 1)[0], "rank": None})

    must_ids = {canonical(i["model_id"]) for i in musts}
    rest = [i for i in items if canonical(i["model_id"]) not in must_ids]
    return rest[:TOP_N - len(musts)] + musts


def parse_task_items(page_html, pricing_lookup):
    """Rank models by combined spend share over EVERYDAY_TASKS.

    The rankings page embeds the "Top models by task" data as JSON:
    "tasks":[{"tag": ..., "spendShareOfTotal": ..., "models": [{"model", "share"}, ...]}].
    The first occurrence is the one the page shows by default.
    """
    text = page_html.replace('\\"', '"')
    start = text.find('"tasks":[{"tag"')
    if start < 0:
        return []
    tasks, _ = json.JSONDecoder().raw_decode(text[text.index("[", start):])

    scores = {}
    for task in tasks:
        if task["tag"] not in EVERYDAY_TASKS:
            continue
        for m in task["models"]:
            # share within the task x the task's share of all spend = share of total spend
            scores[m["model"]] = scores.get(m["model"], 0) + m["share"] * task["spendShareOfTotal"]

    items = []
    for model_id, _ in sorted(scores.items(), key=lambda kv: kv[1], reverse=True):
        matched = find_pricing(pricing_lookup, model_id)
        # Name from the API (without the "Vendor: " prefix); fall back to the slug.
        name = matched[3].split(": ", 1)[-1] if matched else model_id.split("/", 1)[-1]
        items.append({"model_id": model_id, "name": name, "author": model_id.split("/", 1)[0]})
    return items


def build_rows(items, pricing_lookup, input_tokens, output_tokens):
    """Attach pricing and cost per task to each model, sorted by cost ascending."""
    rows = []
    for item in items:
        matched = find_pricing(pricing_lookup, item["model_id"])

        if matched:
            _, prompt_price, comp_price, _ = matched
            if prompt_price == 0 and comp_price == 0:
                prompt_str = comp_str = "Free"
                cost = 0
            else:
                prompt_str = f"${prompt_price:.2f}"
                comp_str = f"${comp_price:.2f}"
                cost = (prompt_price * input_tokens / 1_000_000
                        + comp_price * output_tokens / 1_000_000)
        else:
            prompt_str = comp_str = "N/A"
            cost = 0

        rows.append({
            "cost_value": cost if matched else float("inf"),
            "name": item["name"],
            "author": item["author"],
            "input": prompt_str,
            "output": comp_str,
            "cost": f"${cost:.6f}" if cost > 0 else ("Free" if matched else "N/A"),
            "rank": item["rank"],
        })

    # Sort by cost per task ASC (free first, then increasing cost, N/A at the end)
    rows.sort(key=lambda r: (r["cost_value"], r["rank"] or 999))
    for r in rows:
        r["rank"] = r["rank"] or "-"
    return rows


def print_table(tab, rows):
    """Print one tab's results to the console."""
    input_tokens, output_tokens = tab["input_tokens"], tab["output_tokens"]
    cost_hdr = f"Cost ({input_tokens // 1000}k in + {output_tokens // 1000}k out)"
    sep = "=" * 120
    print(f"\n### {tab['label']}")
    print(sep)
    print(f"{'#':<4} | {'Model':<28} | {'Author':<12} "
          f"| {'Input / 1M':<12} | {'Output / 1M':<12} "
          f"| {cost_hdr:<22} | {'Orig Rank'}")
    print(sep)
    for i, r in enumerate(rows, start=1):
        print(
            f"{i:<4} | {r['name']:<28} | {r['author']:<12} "
            f"| {r['input']:<12} | {r['output']:<12} "
            f"| {r['cost']:<22} | {r['rank']}"
        )
    print(sep)
    matched_count = sum(1 for r in rows if r["cost"] not in ("N/A", "Free"))
    print(f"(*) Cost calculated for {input_tokens:,} input tokens + {output_tokens:,} output tokens. "
          f"Prices are per 1M tokens on OpenRouter.")
    print(f"    {matched_count} models with full pricing, "
          f"{sum(1 for r in rows if r['input'] == 'Free')} free, "
          f"{sum(1 for r in rows if r['input'] == 'N/A')} with no pricing data.")


async def main():
    print("1. Launching browser and loading rankings...")
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        page = await browser.new_page()
        await page.goto(RANKINGS_URL, wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass  # page keeps polling; continue with what has rendered
        await page.wait_for_timeout(5000)
        for _ in range(10):  # expand the leaderboard until enough entries are listed
            if len(await page.evaluate(SCRAPE_JS)) >= TOP_N:
                break
            if not await page.evaluate(SHOW_MORE_JS):
                break
            await page.wait_for_timeout(1500)
        programming_items = await page.evaluate(SCRAPE_JS)
        page_html = await page.content()
        await browser.close()

    print(f"2. Found {len(programming_items)} models on the leaderboard.\n")

    print("3. Fetching pricing data from OpenRouter API...\n")
    api_models = fetch_openrouter_prices()
    pricing_lookup = build_pricing_lookup(api_models)

    everyday_items = parse_task_items(page_html, pricing_lookup)
    print(f"   Found {len(everyday_items)} models for the everyday tasks.\n")

    source_items = {"programming": programming_items, "everyday": everyday_items}
    results = []  # (tab, rows)
    for tab in TABS:
        items = source_items[tab["key"]]
        if not items:
            print(f"ERROR: No models found for '{tab['label']}'. The page structure may have changed.")
            print(f"  {RANKINGS_URL}")
            print("Output files were NOT overwritten. Check the logs above.")
            raise SystemExit(1)
        rows = build_rows(select_models(items, api_models, pricing_lookup), pricing_lookup,
                          tab["input_tokens"], tab["output_tokens"])

        # --- Guardrail: warn if pricing coverage is too low ---
        matched_count = sum(1 for r in rows if r["cost"] not in ("N/A", "Free"))
        if matched_count == 0:
            print(f"\nERROR: Could not resolve pricing for ANY model in '{tab['label']}'.")
            print("This usually means the OpenRouter API returned no pricing data")
            print("or the page structure has changed. Please check manually at:")
            print(f"  {RANKINGS_URL}")
            print(f"  https://openrouter.ai/api/v1/models")
            print("\nOutput files were NOT overwritten. Check the logs above.")
            raise SystemExit(1)
        elif matched_count < len(rows) // 3:
            print(f"\nWARNING: Only {matched_count} of {len(rows)} models in '{tab['label']}' have pricing data.")
            print("The OpenRouter API may have changed. Verify at:")
            print(f"  https://openrouter.ai/api/v1/models")

        results.append((tab, rows))
        print_table(tab, rows)

    generate_markdown(results)
    generate_html(results)


def cost_summary(tab):
    return f"{tab['input_tokens']:,} input + {tab['output_tokens']:,} output"


def generate_markdown(results):
    """Write results as one Markdown section per tab."""
    ts = get_timestamp()
    lines = [
        "# OpenRouter Models — Value for Money\n",
        f"*Generated: {ts}*\n",
    ]

    for tab, rows in results:
        lines += [
            f"## {tab['label']}\n",
            f"*Data from [{tab['source']}]({tab['source_url']}). "
            f"Cost calculated for {cost_summary(tab)} tokens per task.*\n",
            "| # | Model | Author | Input / 1M | Output / 1M | Cost per task | Orig Rank |",
            "|---|-------|--------|------------|-------------|---------------|-----------|",
        ]
        for i, r in enumerate(rows, start=1):
            lines.append(
                f"| {i} | {r['name']} | {r['author']} | {r['input']} | {r['output']} | {r['cost']} | {r['rank']} |"
            )
        lines.append(f"\n*Prices are per 1M tokens on OpenRouter. "
                     f"Cost = ({tab['input_tokens']:,} × input/1M) + ({tab['output_tokens']:,} × output/1M).*\n")

    with open(MD_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\n3a. Markdown written to {MD_FILE}")


def generate_html(results):
    """Write results as a styled HTML page with one (CSS-only) tab per list."""
    ts = get_timestamp()

    inputs = labels = panels = tab_css = ""
    for n, (tab, rows) in enumerate(results):
        key = tab["key"]
        cost_short = f"{tab['input_tokens'] // 1_000}k in + {tab['output_tokens'] // 1_000}k out"
        html_rows = ""
        for i, r in enumerate(rows, start=1):
            css_class = "free" if r["cost"] == "Free" else ""
            html_rows += f"""        <tr class="{css_class}">
          <td>{i}</td>
          <td>{r['name']}</td>
          <td>{r['author']}</td>
          <td>{r['input']}</td>
          <td>{r['output']}</td>
          <td>{r['cost']}</td>
          <td>{r['rank']}</td>
        </tr>
"""
        checked = " checked" if n == 0 else ""
        inputs += f'  <input type="radio" name="tab" id="tab-{key}"{checked}>\n'
        labels += f'<label for="tab-{key}">{tab["label"]}</label>'
        tab_css += (f"  #tab-{key}:checked ~ .tabs label[for=tab-{key}] "
                    f"{{ color: #58a6ff; border-bottom-color: #58a6ff; }}\n"
                    f"  #tab-{key}:checked ~ #panel-{key} {{ display: block; }}\n")
        panels += f"""  <div class="panel" id="panel-{key}">
    <h1>{tab['title']}</h1>
    <p class="subtitle">Data from
      <a href="{tab['source_url']}" style="color:#58a6ff">{tab['source']}</a>.
      Cost calculated for {cost_summary(tab)} tokens per task.
    </p>
    <table>
      <thead>
        <tr>
          <th>#</th>
          <th>Model</th>
          <th>Author</th>
          <th>Input / 1M</th>
          <th>Output / 1M</th>
          <th>Cost per task ({cost_short})</th>
          <th>Orig Rank</th>
        </tr>
      </thead>
      <tbody>
{html_rows}      </tbody>
    </table>
    <p class="note">Prices are per 1M tokens on OpenRouter.
      Cost = ({tab['input_tokens']:,} × input/1M) + ({tab['output_tokens']:,} × output/1M).
    </p>
  </div>
"""

    html = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>OpenRouter Models — Value for Money</title>
<link rel="icon" href="money.png" type="image/png">
<style>
  body {{
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
    max-width: 1100px;
    margin: 2rem auto;
    padding: 0 1rem;
    background: #0d1117;
    color: #c9d1d9;
  }}
  h1 {{ color: #58a6ff; margin-bottom: 0.5rem; }}
  .subtitle {{ color: #8b949e; margin-bottom: 1.5rem; font-size: 0.95rem; }}
  input[name=tab] {{ display: none; }}
  .tabs {{ display: flex; gap: 0.5rem; border-bottom: 1px solid #30363d; margin-bottom: 1.5rem; }}
  .tabs label {{
    padding: 10px 16px;
    cursor: pointer;
    color: #8b949e;
    border-bottom: 2px solid transparent;
    margin-bottom: -1px;
  }}
  .tabs label:hover {{ color: #c9d1d9; }}
  .panel {{ display: none; }}
{tab_css}  table {{
    width: 100%;
    border-collapse: collapse;
    font-size: 0.9rem;
  }}
  th {{
    background: #161b22;
    color: #58a6ff;
    text-align: left;
    padding: 10px 12px;
    border-bottom: 2px solid #30363d;
    white-space: nowrap;
  }}
  td {{
    padding: 8px 12px;
    border-bottom: 1px solid #21262d;
  }}
  tr:hover td {{ background: #161b22; }}
  tr.free td {{ color: #3fb950; }}
  tr.free td:first-child {{ font-weight: bold; color: #3fb950; }}
  .note {{
    margin-top: 1rem;
    font-size: 0.85rem;
    color: #8b949e;
  }}
  .note a {{ color: #58a6ff; text-decoration: none; }}
  .note a:hover {{ text-decoration: underline; }}
  td:nth-child(6) {{ font-family: monospace; }}
</style>
</head>
<body>
{inputs}  <nav class="tabs">{labels}</nav>
{panels}  <p class="subtitle">Generated: {ts}</p>
</body>
</html>
"""

    with open(HTML_FILE, "w", encoding="utf-8") as f:
        f.write(html)
    print(f"3b. HTML written to {HTML_FILE}")


if __name__ == "__main__":
    asyncio.run(main())
