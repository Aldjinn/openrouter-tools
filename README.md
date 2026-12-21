# openrouter-tools

A Python tool that scrapes the [OpenRouter Rankings — Programming](https://openrouter.ai/rankings#programming-languages) section for the most popular LLM coding models, fetches their pricing data via the OpenRouter API, and calculates the cost per task — outputting a single value-for-money ranked table.

## What it does

Two lists, shown as two tabs in the HTML output (and two sections in the Markdown file):

| Tab | Source on openrouter.ai/rankings | Token assumption |
|-----|----------------------------------|------------------|
| **Programming** | LLM Leaderboard (top models by usage) | 2,000 in + 4,000 out |
| **Every day tasks** | "Top models by task", ranked by combined share of spend over IT-maintenance tasks (infrastructure/devops, debugging, workflow control, issue resolution) | 20,000 in + 2,000 out (agents re-read lots of logs and command output) |

For each tab the script:

1. **Scrapes** the rankings page with Playwright (the leaderboard is expanded via "Show more"; the task data is read from the JSON embedded in the page)
2. **Fetches** current pricing (per million tokens) from the OpenRouter API
3. **Selects** 20 models: always the latest Claude Haiku and Sonnet, the latest GPT-6 Luna / Terra / Sol / Astra, and Mistral 5 Nano / Flash (taken from the ranking if present, otherwise from the API), plus the best-ranked others
4. **Calculates** the cost per task and sorts ascending (free first, N/A last)
5. **Outputs** a console table, `prices.md`, and `prices.html` (dark theme, CSS-only tabs)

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
| `MUST_INCLUDE` | haiku, sonnet, GPT-6 tiers, Mistral 5 nano/flash | Regexes for models that are always listed (newest per tier) |
| `EVERYDAY_TASKS` | infrastructure_devops, debugging, workflow_control, service_issue_resolution | Task tags used for the "Every day tasks" tab |
| `TABS` | see above | Titles, sources and input/output tokens per tab |
| `RANKINGS_URL` | OpenRouter Rankings URL | Page to scrape |
| `HTML_FILE` | `prices.html` | Output HTML file |
| `MD_FILE` | `prices.md` | Output Markdown file |

## Output format

### Console (terminal)

```
========================================================================================================================
#    | Model                        | Author       | Input / 1M   | Output / 1M  | Cost (2k in + 4k out)  | Orig Rank
========================================================================================================================
1    | Hy3 (free)                   | tencent      | N/A          | N/A          | Free                   | 2
2    | Nemotron 3 Ultra (free)      | nvidia       | Free         | Free         | Free                   | 7
3    | DeepSeek V4 Flash            | deepseek     | $0.10        | $0.20        | $0.000980              | 3
...
```

### Markdown (`prices.md`)

```markdown
# OpenRouter Programming Models — Value for Money

*Generated: 2026-07-24 07:14:27 CEST*

*Data scraped from the [OpenRouter Rankings — Programming](https://openrouter.ai/rankings#programming-languages) section. Cost calculated for 2,000 input + 4,000 output tokens per task.*

## Rankings (sorted by value)

| # | Model | Author | Input / 1M | Output / 1M | Cost per task | Orig Rank |
|---|-------|--------|------------|-------------|---------------|-----------|
| 1 | Hy3 (free) | tencent | N/A | N/A | Free | 2 |
...
```

### HTML (`prices.html`)

A dark-themed HTML table with:
- Model name, author, input/output prices, per-task cost, and original rank
- Free models highlighted in green
- Width constrained to 1100px, responsive

## Project structure

```
openrouter-tools/
├── prices.py          # Main script (Python, ~280 lines)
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
