# openrouter-tools

A Python tool that scrapes the [OpenRouter Rankings](https://openrouter.ai/rankings) for the most used LLMs (programming, and everyday IT-maintenance tasks), fetches their pricing from the OpenRouter API, adds a benchmark score, and calculates the cost per task — outputting value-for-money tables.

## What it does

Two lists, shown as two tabs in the HTML output (and two sections in the Markdown file):

| Tab | Source on openrouter.ai/rankings | Token assumption |
|-----|----------------------------------|------------------|
| **Programming** | LLM Leaderboard (top models by usage) | 2,000 in + 4,000 out, no caching |
| **Every day tasks** | "Top models by task", ranked by combined share of spend over IT-maintenance tasks (infrastructure/devops, debugging, workflow control, issue resolution) | 20,000 in + 2,000 out, 80% of the input cached (agents re-read lots of logs and command output, and resend the same context every step) |

For each tab the script:

1. **Scrapes** the rankings page with Playwright (the leaderboard is expanded via "Show more"; the task data and the benchmark scores are read from the JSON embedded in the page)
2. **Fetches** current pricing (input, cached input, output per million tokens) and tool-calling support from the OpenRouter API
3. **Selects** 20 models:
   - always the latest Claude Haiku and Sonnet, the latest GPT-6 Luna / Terra / Sol / Astra (no `-pro`), and Mistral 5 Nano / Flash — taken from the ranking if present, otherwise from the API
   - plus the best-ranked others
   - only the newest model per tier (e.g. GPT-6.3 Astra, not also 6.2; Claude Fable and Opus likewise)
   - on the *Every day tasks* tab only models with tool calling (an agent that runs commands needs it)
4. **Calculates** the cost per task (cached input is billed at the cached price when the model has one) and sorts ascending (free first, N/A last)
5. **Adds quality**: the Artificial Analysis Intelligence Index shown in OpenRouter's Benchmarks section, and the cost per index point
6. **Outputs** a console table, `prices.md`, and `prices.html` (dark theme, CSS-only tabs)

The *Every day tasks* tab can have fewer than 20 models: the task rankings only publish the top 10 per task.

## Quick start

### Run locally with [uv](https://docs.astral.sh/uv/)

```bash
uv run prices.py
```

This installs dependencies automatically and runs the script. Output files (`prices.html`, `prices.md`) are written to the current directory.

### Run with Docker

```bash
docker build -t openrouter-prices .
docker run --rm -v "${PWD}:/app/output" openrouter-prices
```

Or use the helper scripts:

```powershell
.\run.ps1          # PowerShell (Windows)
```

```bash
./run.sh           # Bash (Linux / WSL / macOS)
```

This builds the Docker image, runs the container with a volume mount, and copies `prices.html` and `prices.md` to the current directory.

## Configuration

At the top of `prices.py` you can adjust:

| Variable | Default | Description |
|----------|---------|-------------|
| `TOP_N` | `20` | Number of models per tab |
| `FAMILIES` | haiku, sonnet, opus, fable, GPT-6 tiers, Mistral 5 nano/flash | Regexes for model families: only the newest per tier is kept; `must: True` ones are always listed |
| `EVERYDAY_TASKS` | infrastructure_devops, debugging, workflow_control, service_issue_resolution | Task tags used for the "Every day tasks" tab |
| `TABS` | see above | Per tab: title, source, `input_tokens`, `output_tokens`, `cache_hit` (share of input served from cache), `require_tools`, `show_share` |
| `RANKINGS_URL` | OpenRouter Rankings URL | Page to scrape |
| `HTML_FILE` | `prices.html` | Output HTML file |
| `MD_FILE` | `prices.md` | Output Markdown file |

## Output format

Columns per tab: model, author, input / cached input / output price per 1M tokens, cost per task, spend share (*Every day tasks* only), AA Index, cost per index point, and the original rank on openrouter.ai. Cached input is only shown on tabs that assume caching. `-` means not available (e.g. an unranked always-included model has no original rank or spend share, a model without a benchmark has no index).

### Console (terminal)

```
### Every day tasks
#  | Model             | Author    | Input / 1M | Cached input / 1M | Output / 1M | Cost per task (20k in + 2k out, 80% cached) | Spend share | AA Index | Cost / index pt | Orig Rank
1  | Mistral 5 Nano    | mistralai | $0.04      | $0.005            | $0.12       | $0.000488                                   | -           | 33       | $0.000015       | -
3  | GPT-6 Luna        | openai    | $0.10      | $0.010            | $0.50       | $0.001560                                   | 0.4%        | 24       | $0.000065       | 17
15 | Claude Opus 5.5   | anthropic | $4.00      | $0.200            | $20.00      | $0.059200                                   | 18.4%       | 55       | $0.001076       | 1
```

### Markdown (`prices.md`)

One `##` section per tab with the same columns as a Markdown table, plus the cost formula and a note explaining the AA Index.

### HTML (`prices.html`)

A dark-themed page with a tab per list (pure CSS, no JavaScript):
- Same columns as above, free models highlighted in green
- Width constrained to 1300px

## Project structure

```
openrouter-tools/
├── prices.py          # Main script (Python)
├── requirements.txt   # Dependency mirror for Dependabot
├── .github/           # Dependabot config (dependabot.yml)
├── Dockerfile         # Docker container (Python 3.15, Playwright)
├── run.ps1            # PowerShell helper: build → run → copy output
├── .dockerignore      # Docker build context exclusions
├── .gitignore         # Git exclusions
├── README.md          # This file
├── prices.html        # Generated HTML output
├── prices.md          # Generated Markdown output
└── output/            # Temporary Docker volume mount directory
```

## Dependencies

- **Python** ≥ 3.15
- **requests** — for fetching OpenRouter API data
- **playwright** — for scraping the rankings page
- **tzdata** — for timezone support (used for timestamps in output)

These are declared in the PEP 723 script metadata at the top of `prices.py` and are installed automatically by `uv run`. They are mirrored in `requirements.txt` so [Dependabot](https://docs.github.com/en/code-security/dependabot) can track updates (its `pip` ecosystem does not read PEP 723 metadata).

To update the version constraints in `requirements.txt` to the latest releases on PyPI:

```bash
uvx pur -r requirements.txt
```

## Docker details

The Dockerfile uses:
- `python:3.15-slim` base image
- Playwright browsers installed with system dependencies
- Output directory (`/app/output/`) for volume mount
- Entrypoint: `python prices.py`

Layer caching: dependencies are installed before the script is copied, so editing `prices.py` doesn't rebuild the expensive dependency layers.

## License

No license specified.
