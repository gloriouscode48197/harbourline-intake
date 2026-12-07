# Harbourline Mutual: support-email intake (week 1 pilot)

A Harbourline support agent receives free-text customer emails. For each one, this pilot decides:

- what kind of request it is: coverage, billing, claim, or other
- what information is missing
- what the agent should say next: a question to ask the customer, or a draft reply

**It only drafts.** It never sends email, updates tickets, or pays claims. A person reviews every message.

## Setup from a clean checkout

You need Python 3.10 or later and an Anthropic API key.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Then open `.env` and set `ANTHROPIC_API_KEY=`. Git ignores `.env`; never commit it.

## Run the samples

```bash
python scripts/run_samples.py
```

This runs every email in `data/emails/`. For each email it prints one JSON object to stdout, with logs going to stderr. It also writes:

| Path | What it holds |
|---|---|
| `runs/week-1/<name>.json` | The result for one email: `file`, `outcome`, `intake`. Overwritten on each run. |
| `runs/week-1/log.jsonl` | One line per email, appended on each run: `ts, file, outcome, stop_reason, model_calls, input_tokens, output_tokens, latency_ms, model, prompt_version, errors` |
| `runs/week-1/raw/` | The raw model response for every failed call. Each one is linked from `errors` in the log. |

`outcome` is `valid`, `invalid`, or `error`. `stop_reason` is one of:

- `valid_object`: the model returned a valid result
- `max_calls`: no valid result after `MAX_CALLS` model calls
- `refusal`: the model declined the request
- `api_error`: the API failed, even after the SDK's own retries

The script exits with code 1 if any email ended without a valid result.

To run the tests (offline, no key needed):

```bash
pytest
```

## How it works

- `src/intake.py` exposes `run(email: str) -> Intake`. `Intake` is a Pydantic model with five fields: `category`, `missing_fields`, `next_action`, `customer_message`, `confidence`.
- The model answers through one tool, `validate_intake`. The code validates its input with Pydantic. On a validation error, it does three things: logs the error, saves the raw response, and sends the error text back to the model. It stops at a valid object or after `MAX_CALLS` calls, whichever comes first, and logs which stop fired.
- `prompts/intake_v1.md` is the only prompt. It holds the schema and the category rules. Its file name is the `prompt_version` recorded in the log.

## Configuration

Settings are read from environment variables, or from `.env`.

| Variable | Default | Meaning |
|---|---|---|
| `ANTHROPIC_API_KEY` | (none) | Your API key |
| `MODEL` | `claude-sonnet-5-5` | Model ID |
| `MAX_TOKENS` | `16000` | Output cap per call. The model's thinking counts toward it. |
| `EFFORT` | `low` | `low`, `medium`, `high`, `xhigh`, or `max`: how much the model thinks before answering |
| `MAX_CALLS` | `3` | Model calls allowed per email |

## Design notes

- **`EFFORT` instead of `TEMPERATURE`.** The course suggested a `TEMPERATURE` setting, but `claude-sonnet-5-5` rejects it. The config uses `EFFORT=low` instead.
- **What the tests show.** `pytest` feeds the loop a deliberately invalid model response and checks two things:
  - the validation failure is logged and the raw response is saved
  - the loop stops at 3 calls when no valid result arrives

## Out of scope for week 1

Retrieval, tickets, a database, a web UI. `evals/cases.jsonl` is empty for now. `engagement/` is reserved for the project brief.
