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

# Model families. Each regex is matched against the OpenRouter model ID (no
# :variants); group 1 names the "tier". Only the newest model per tier is kept,
# so e.g. GPT-6.2 Astra and GPT-6.3 Astra never both show up.
#   must=True : the newest model of every tier is ALWAYS listed (taken from the
#               ranking if it is there, otherwise from the API). The GPT-6 pattern
#               skips the -pro variants.
#   must=False: only de-duplicated (newest one among those that are ranked).
FAMILIES = [
    {"pattern": r"^anthropic/claude-(haiku)-[\d.]+$", "must": True},
    {"pattern": r"^anthropic/claude-(sonnet)-[\d.]+$", "must": True},
    {"pattern": r"^anthropic/claude-(opus)-[\d.]+$", "must": False},
    {"pattern": r"^anthropic/claude-(fable)-[\d.]+$", "must": False},
    {"pattern": r"^openai/gpt-6(?:\.\d+)?-(luna|terra|sol|astra)$", "must": True},
    {"pattern": r"^mistralai/mistral-5-(nano|flash)$", "must": True},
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

# Per tab:
#   input_tokens / output_tokens: token assumptions for the cost per task.
#       programming: short prompt with code context, extended code generation.
#       everyday:    agentic ops work re-reads lots of logs / command output,
#                    so input is much larger than output.
#   cache_hit: share of the input tokens served from the prompt cache (billed at
#       the model's cached-input price if it has one). Agent loops resend the
#       same context every step, so most input is cached there.
#   require_tools: drop models that don't support tool calling (an agent that
#       runs commands needs it). Models whose capabilities are unknown are kept.
#   show_share: show the share of spend (only available for the task ranking).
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
        "cache_hit": 0.0,
        "require_tools": False,
        "show_share": False,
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
        "cache_hit": 0.8,
        "require_tools": True,
        "show_share": True,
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


def per_million(value):
    """OpenRouter prices are per token strings; return $ per 1M tokens (or None)."""
    try:
        return float(value) * 1_000_000
    except (TypeError, ValueError):
        return None


def build_pricing_lookup(models_api_data):
    """Build a dict mapping lower-case model ID -> info dict from the API."""
    lookup = {}
    for m in models_api_data:
        pricing = m.get("pricing", {})
        lookup[m["id"].lower()] = {
            "id": m["id"],
            "name": m.get("name", m["id"]),
            "prompt": per_million(pricing.get("prompt")) or 0.0,
            "completion": per_million(pricing.get("completion")) or 0.0,
            "cache_read": per_million(pricing.get("input_cache_read")),  # None = no caching price
            "created": m.get("created", 0),
            # None = the API doesn't say; otherwise whether tool calling is supported
            "tools": ("tools" in m["supported_parameters"]) if m.get("supported_parameters") else None,
        }
    return lookup


def find_pricing(lookup, model_id):
    """Find a model with fallback: exact match -> without date suffix -> without :free -> partial match.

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
        if suffix == "free" and (matched["prompt"] > 0 or matched["completion"] > 0):
            return None
        return matched

    # 4) Try partial match: model ID starts with an existing key
    for key, val in lookup.items():
        if key.startswith(mid):
            return val

    return None


def unescape_page(page_html):
    """The rankings page embeds its data as JSON inside escaped script strings."""
    return page_html.replace('\\"', '"')


def embedded_json(text, key, starts_with=""):
    """Decode the JSON value after `"key":` in the page (the one that starts with `starts_with`)."""
    prefix = f'"{key}":'
    start = text.find(prefix + starts_with)
    if start < 0:
        return None
    value, _ = json.JSONDecoder().raw_decode(text[start + len(prefix):])
    return value


def parse_scores(text):
    """Artificial Analysis Intelligence Index per model, as shown in the Benchmarks section."""
    data = embedded_json(text, "aaData") or {}
    scores = {}
    for m in data.get("intelligenceIndex", []):
        for key in (m.get("permaslug"), m.get("openrouter_slug")):
            if key:
                scores[key.lower()] = m["score"]
                scores[re.sub(r"-\d{8}$", "", key.lower())] = m["score"]
    return scores


def score_for(scores, model_id, matched):
    keys = [model_id.lower(), re.sub(r"-\d{8}$", "", model_id.lower())]
    if matched:
        keys.append(matched["id"].lower())
    return next((scores[k] for k in keys if k in scores), None)


def parse_task_items(text, pricing_lookup):
    """Rank models by combined spend share over EVERYDAY_TASKS.

    The rankings page embeds the "Top models by task" data as JSON:
    "tasks":[{"tag": ..., "spendShareOfTotal": ..., "models": [{"model", "share"}, ...]}].
    The first occurrence is the one the page shows by default.
    """
    tasks = embedded_json(text, "tasks", '[{"tag"')
    if not tasks:
        return []
    tasks = [t for t in tasks if t["tag"] in EVERYDAY_TASKS]

    scores = {}
    for task in tasks:
        for m in task["models"]:
            # share within the task x the task's share of all spend = share of total spend
            scores[m["model"]] = scores.get(m["model"], 0) + m["share"] * task["spendShareOfTotal"]
    total = sum(t["spendShareOfTotal"] for t in tasks) or 1

    items = []
    for model_id, score in sorted(scores.items(), key=lambda kv: kv[1], reverse=True):
        matched = find_pricing(pricing_lookup, model_id)
        # Name from the API (without the "Vendor: " prefix); fall back to the slug.
        name = matched["name"].split(": ", 1)[-1] if matched else model_id.split("/", 1)[-1]
        items.append({"model_id": model_id, "name": name,
                      "author": model_id.split("/", 1)[0],
                      "share": score / total * 100})  # % of the combined spend of these tasks
    return items


def family_key(model_id):
    """(family index, tier) if the model belongs to one of the FAMILIES, else None."""
    for idx, family in enumerate(FAMILIES):
        hit = re.match(family["pattern"], model_id)
        if hit:
            return idx, hit.group(1)
    return None


def select_models(items, api_models, pricing_lookup, require_tools=False):
    """Pick TOP_N models: the must-include ones plus the best-ranked others.

    Only the newest model per family tier is kept (see FAMILIES), and with
    `require_tools` models known to lack tool calling are dropped.
    """
    def canonical(model_id):
        matched = find_pricing(pricing_lookup, model_id)
        return matched["id"].lower() if matched else model_id.lower()

    items = [dict(i, rank=rank, canon=canonical(i["model_id"]))
             for rank, i in enumerate(items, start=1)]
    by_canon = {i["canon"]: i for i in items}

    # Newest API model per family tier (must-include candidates).
    newest = {}
    for m in api_models:
        key = family_key(m["id"])
        if key and (key not in newest or m.get("created", 0) > newest[key].get("created", 0)):
            newest[key] = m

    musts = []
    for key, m in newest.items():
        if FAMILIES[key[0]]["must"]:
            # Keep the page's name, rank and share if the model is in the ranking ...
            musts.append(by_canon.get(m["id"].lower()) or
                         # ... otherwise take it from the API (unranked).
                         {"model_id": m["id"], "name": m.get("name", m["id"]).split(": ", 1)[-1],
                          "author": m["id"].split("/", 1)[0], "rank": None, "canon": m["id"].lower()})

    def created(i):
        return pricing_lookup.get(i["canon"], {}).get("created", 0)

    # Everything else: one model per family tier (newest), optionally only with tool support.
    best = {}
    for i in items:
        key = family_key(i["canon"])
        if key is None:
            continue
        if FAMILIES[key[0]]["must"]:
            i["dropped"] = True  # covered by the must-include entry
        elif key not in best or created(i) > created(best[key]):
            best[key] = i
    for i in items:
        key = family_key(i["canon"])
        if key and not FAMILIES[key[0]]["must"] and best[key] is not i:
            i["dropped"] = True
        info = pricing_lookup.get(i["canon"])
        if require_tools and info and info["tools"] is False:
            i["dropped"] = True

    must_ids = {m["canon"] for m in musts}
    rest = [i for i in items if not i.get("dropped") and i["canon"] not in must_ids]
    return rest[:TOP_N - len(musts)] + musts


def build_rows(items, pricing_lookup, scores, tab):
    """Attach pricing, cost per task and benchmark score to each model, sorted by cost."""
    in_tok, out_tok, hit = tab["input_tokens"], tab["output_tokens"], tab["cache_hit"]
    rows = []
    for item in items:
        matched = find_pricing(pricing_lookup, item["model_id"])
        score = score_for(scores, item["model_id"], matched)
        cached_str = "-"

        if matched:
            prompt, comp = matched["prompt"], matched["completion"]
            cache = matched["cache_read"]
            if prompt == 0 and comp == 0:
                prompt_str = comp_str = "Free"
                cost = 0
            else:
                prompt_str = f"${prompt:.2f}"
                comp_str = f"${comp:.2f}"
                if cache is not None:
                    cached_str = f"${cache:.3f}"
                # cached share of the input is billed at the cache-read price (if any)
                cached_price = cache if cache is not None else prompt
                cost = ((in_tok * (1 - hit) * prompt + in_tok * hit * cached_price
                         + out_tok * comp) / 1_000_000)
        else:
            prompt_str = comp_str = "N/A"
            cost = 0

        if not matched:
            per_point = "-"
        elif cost == 0:
            per_point = "Free"
        elif score:
            per_point = f"${cost / score:.6f}"
        else:
            per_point = "-"

        rows.append({
            "cost_value": cost if matched else float("inf"),
            "name": item["name"],
            "author": item["author"],
            "input": prompt_str,
            "cached": cached_str,
            "output": comp_str,
            "cost": f"${cost:.6f}" if cost > 0 else ("Free" if matched else "N/A"),
            "share": f"{item['share']:.1f}%" if item.get("share") is not None else "-",
            "score": str(score) if score is not None else "-",
            "per_point": per_point,
            "rank": item["rank"],
        })

    # Sort by cost per task ASC (free first, then increasing cost, N/A at the end)
    rows.sort(key=lambda r: (r["cost_value"], r["rank"] or 999))
    for r in rows:
        r["rank"] = r["rank"] or "-"
    return rows


def cost_summary(tab):
    text = f"{tab['input_tokens']:,} input + {tab['output_tokens']:,} output tokens"
    if tab["cache_hit"]:
        text += f" ({tab['cache_hit']:.0%} of the input cached)"
    return text


def tab_columns(tab):
    """(header, row key) for each column of a tab's table."""
    cost_short = f"{tab['input_tokens'] // 1_000}k in + {tab['output_tokens'] // 1_000}k out"
    cols = [("Model", "name"), ("Author", "author"), ("Input / 1M", "input")]
    if tab["cache_hit"]:
        cols.append(("Cached / 1M", "cached"))
    cols += [("Output / 1M", "output"), (f"Cost per task ({cost_short})", "cost")]
    if tab["show_share"]:
        cols.append(("Spend share", "share"))
    cols += [("AA Index", "score"), ("Cost / index pt", "per_point"), ("Orig Rank", "rank")]
    return cols


def cost_formula(tab):
    if tab["cache_hit"]:
        return (f"Cost = {tab['input_tokens']:,} × ({1 - tab['cache_hit']:.0%} × input/1M + "
                f"{tab['cache_hit']:.0%} × cached input/1M) + {tab['output_tokens']:,} × output/1M "
                f"(models without a cached price pay the normal input price).")
    return f"Cost = ({tab['input_tokens']:,} × input/1M) + ({tab['output_tokens']:,} × output/1M)."


NOTE_INDEX = ("AA Index = Artificial Analysis Intelligence Index (higher is better, as listed in "
              "the Benchmarks section of OpenRouter's rankings); Cost / index pt = cost per task "
              "divided by that score.")


def print_table(tab, rows):
    """Print one tab's results to the console."""
    cols = tab_columns(tab)
    cells = [[str(i)] + [str(r[k]) for _, k in cols] for i, r in enumerate(rows, start=1)]
    headers = ["#"] + [h for h, _ in cols]
    widths = [max(len(h), *(len(c[n]) for c in cells)) for n, h in enumerate(headers)]
    line = lambda vals: " | ".join(v.ljust(w) for v, w in zip(vals, widths))
    sep = "=" * len(line(headers))

    print(f"\n### {tab['label']}")
    print(sep)
    print(line(headers))
    print(sep)
    for c in cells:
        print(line(c))
    print(sep)
    matched_count = sum(1 for r in rows if r["cost"] not in ("N/A", "Free"))
    print(f"(*) Cost calculated for {cost_summary(tab)}. Prices are per 1M tokens on OpenRouter.")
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
        page_text = unescape_page(await page.content())
        await browser.close()

    print(f"2. Found {len(programming_items)} models on the leaderboard.\n")

    print("3. Fetching pricing data from OpenRouter API...\n")
    api_models = fetch_openrouter_prices()
    pricing_lookup = build_pricing_lookup(api_models)

    everyday_items = parse_task_items(page_text, pricing_lookup)
    print(f"   Found {len(everyday_items)} models for the everyday tasks.")
    scores = parse_scores(page_text)
    print(f"   Found {len(scores) // 2} benchmark scores.\n")
    if not scores:
        print("WARNING: No Artificial Analysis scores found; the AA Index columns will be empty.")

    source_items = {"programming": programming_items, "everyday": everyday_items}
    results = []  # (tab, rows)
    for tab in TABS:
        items = source_items[tab["key"]]
        if not items:
            print(f"ERROR: No models found for '{tab['label']}'. The page structure may have changed.")
            print(f"  {RANKINGS_URL}")
            print("Output files were NOT overwritten. Check the logs above.")
            raise SystemExit(1)
        if tab["require_tools"]:
            dropped = [i["name"] for i in items
                       if (find_pricing(pricing_lookup, i["model_id"]) or {}).get("tools") is False]
            if dropped:
                print(f"   Without tool calling, skipped in '{tab['label']}': {', '.join(dropped)}")
        selected = select_models(items, api_models, pricing_lookup, tab["require_tools"])
        rows = build_rows(selected, pricing_lookup, scores, tab)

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

        if tab["require_tools"]:
            no_tools = [i["name"] for i in selected
                        if (pricing_lookup.get(i["canon"]) or {}).get("tools") is False]
            if no_tools:
                print(f"\nNOTE: models without tool calling in '{tab['label']}' "
                      "(always-included): " + ", ".join(no_tools))

        results.append((tab, rows))
        print_table(tab, rows)

    generate_markdown(results)
    generate_html(results)


def generate_markdown(results):
    """Write results as one Markdown section per tab."""
    ts = get_timestamp()
    lines = [
        "# OpenRouter Models — Value for Money\n",
        f"*Generated: {ts}*\n",
    ]

    for tab, rows in results:
        cols = tab_columns(tab)
        tools = " Only models with tool calling." if tab["require_tools"] else ""
        lines += [
            f"## {tab['label']}\n",
            f"*Data from [{tab['source']}]({tab['source_url']}). "
            f"Cost calculated for {cost_summary(tab)} per task.{tools}*\n",
            "| # | " + " | ".join(h for h, _ in cols) + " |",
            "|---|" + "|".join("---" for _ in cols) + "|",
        ]
        for i, r in enumerate(rows, start=1):
            lines.append(f"| {i} | " + " | ".join(str(r[k]) for _, k in cols) + " |")
        lines.append(f"\n*Prices are per 1M tokens on OpenRouter. {cost_formula(tab)} {NOTE_INDEX}*\n")

    with open(MD_FILE, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\n3a. Markdown written to {MD_FILE}")


def generate_html(results):
    """Write results as a styled HTML page with one (CSS-only) tab per list."""
    ts = get_timestamp()

    inputs = labels = panels = tab_css = ""
    for n, (tab, rows) in enumerate(results):
        key = tab["key"]
        cols = tab_columns(tab)
        head = "<th>#</th>" + "".join(f"<th>{h}</th>" for h, _ in cols)
        html_rows = ""
        for i, r in enumerate(rows, start=1):
            css_class = "free" if r["cost"] == "Free" else ""
            cells = "".join(
                f'<td class="{"mono" if k in ("cost", "per_point") else ""}">{r[k]}</td>' for _, k in cols)
            html_rows += f'        <tr class="{css_class}"><td>{i}</td>{cells}</tr>\n'
        tools = " Only models with tool calling are listed (plus the always-included ones)." \
            if tab["require_tools"] else ""
        checked = " checked" if n == 0 else ""
        inputs += f'  <input type="radio" name="tab" id="tab-{key}"{checked}>\n'
        labels += f'<label for="tab-{key}">{tab["label"]}</label>'
        tab_css += (f"  #tab-{key}:checked ~ .tabs label[for=tab-{key}] "
                    f"{{ color: #58a6ff; border-bottom-color: #58a6ff; }}\n"
                    f"  #tab-{key}:checked ~ #panel-{key} {{ display: block; }}\n")
        panels += f"""  <div class="panel" id="panel-{key}">
    <h1>{tab['title']}</h1>
    <div class="table-wrap"><table>
      <thead>
        <tr>{head}</tr>
      </thead>
      <tbody>
{html_rows}      </tbody>
    </table></div>
    <p class="note">Data from
      <a href="{tab['source_url']}">{tab['source']}</a>.
      Cost calculated for {cost_summary(tab)} per task.{tools}</p>
    <p class="note">Prices are per 1M tokens on OpenRouter. {cost_formula(tab)}<br>{NOTE_INDEX}</p>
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
    max-width: 1300px;
    margin: 2rem auto;
    padding: 0 1rem;
    background: #0d1117;
    color: #c9d1d9;
  }}
  h1 {{ color: #58a6ff; margin-bottom: 1.5rem; }}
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
{tab_css}  .table-wrap {{ overflow-x: auto; }}
  table {{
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
  td.mono {{ font-family: monospace; }}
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
