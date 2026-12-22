# Render setup, step by step

How to put the intake pilot on Render, deploy it through the eval gate, and rehearse both rollbacks. Written Dec 22, 2026, against Render's docs as of that date, then corrected the same day from what the deploy and both rollback rehearsals showed.

## What it costs and what to know first

- **Plan: Standard (1 CPU, 2 GB RAM), $25 a month, billed by the second** (about $0.83 a day). Search with the reranker uses about 755 MB, so the 512 MB plans can't run it. Delete the service after grading (step 12).
- **Render's disk is ephemeral.** Every deploy or restart starts clean: the search index is rebuilt at startup (one OpenAI embeddings call, under $0.01), the training tickets reset, and paused tasks are lost.
- **Creating the service deploys once, outside the gate.** So run the gate on that commit first (step 1). In this pilot the service was created on 626b564, after a dry run that went red because a local `serve.py` had the search index locked (`docs/eval-report.md`).
- **The deploy hook URL is a secret.** Anyone with it can deploy your service. It lives only in `.env`.

## 1. Before Render: commit, push, and gate the commit (paid, about $0.70)

Stop `scripts/serve.py` first if it is running. It holds the search index open, and the suite then fails for that reason, not the model's.

Commit everything first: the gate needs a clean tree. Then push, and run the dry run:

```bash
cd ~/ai-projects/harbourline-intake && source .venv/bin/activate
git status
git push
./scripts/deploy.sh --dry-run
```

The dry run runs the secrets scan, all 25 cases with the judge, and the gate. It deploys nothing. It skips the Render check (step 3), because the service may not exist yet.

Then commit the new run files it wrote (`git add runs && git commit -m "Gate run" && git push`).

## 2. Make the service token

```bash
python scripts/make_token.py --name SERVICE_TOKEN
```

It writes `SERVICE_TOKEN` into `.env` without showing it. You'll copy it into Render in step 4: open `.env` in your editor to copy it.

## 3. Create the web service

1. In the Render dashboard, click **New** > **Web Service**.
2. Connect GitHub if asked, and pick your `harbourline-intake` repository.
3. Fill in:
   - **Name:** `harbourline-intake` (this sets the address: `https://harbourline-intake.onrender.com`, or with a suffix if the name is taken)
   - **Branch:** `main`
   - **Language / Runtime:** **Docker** (Render finds the `Dockerfile` at the repo root)
   - **Region:** any; the closest to you is fine
   - **Instance type:** **Standard** (1 CPU, 2 GB)
4. Open **Advanced** and set:
   - **Health Check Path:** `/health`
   - **Auto-Deploy:** **No** (or "Off"). Deploys go only through `scripts/deploy.sh`.
   - Leave **Docker Command** and **Dockerfile Path** empty (the defaults are right).

Don't click Create yet: add the environment variables first.

## 4. Environment variables

In the same form, under **Environment Variables**, add each one. Copy the values from your `.env` (open it in your editor; never paste them into a chat or a document).

| Key | Value |
|---|---|
| `ANTHROPIC_API_KEY` | from `.env` |
| `OPENAI_API_KEY` | from `.env` |
| `TICKET_TOKEN` | from `.env` (it guards the sandbox inside the service) |
| `SERVICE_TOKEN` | from `.env` (step 2) |
| `MIN_SCORE_RERANK` | from `.env` |
| `MIN_SCORE_KEYWORD` | from `.env` (the keyword fallback needs it) |
| `PROMPT_VERSION` | `v3` |

Don't set `PORT`: Render sets it (10000) and the service reads it. Don't add `RENDER_DEPLOY_HOOK_URL` here.

Click **Create Web Service**. Render builds the image (often 5 to 15 minutes the first time: it installs PyTorch and downloads the reranker), starts it, and waits for `/health`. When the page says **Live**:

```bash
curl -s https://harbourline-intake.onrender.com/health
```

It should print `{"status":"ok","version":"<the commit>","prompt_version":"v3"}`.

## 5. Connect the deploy gate

1. In the service, open **Settings** > **Deploy Hook** and copy the URL.
2. Add three lines to `.env` (fill in your own values):

```
RENDER_DEPLOY_HOOK_URL=<paste the hook URL>
RENDER_SERVICE_URL=https://harbourline-intake.onrender.com
DEPLOY_PROMPT_VERSION=v3
```

`DEPLOY_PROMPT_VERSION` must match `PROMPT_VERSION` on Render: the gate tests that prompt, and after a deploy it checks that `/health` reports it. Its default is v3, so the line can also be left out.

## 6. Try one task (paid, about $0.01)

First, load the token into this terminal only, without showing it, and set the address:

```bash
export SERVICE_TOKEN="$(grep '^SERVICE_TOKEN=' .env | cut -d= -f2-)"
URL=https://harbourline-intake.onrender.com
```

Send a task:

```bash
curl -s -X POST "$URL/tasks" -H "X-Service-Token: $SERVICE_TOKEN" -H "content-type: application/json" \
  -d '{"ticket_id": "T-1001", "email": "Hi, my policy number is HM-20418. I need to see a dermatologist next week: will this be covered, and do I need a referral? Thanks, Priya"}'
```

It answers with status "awaiting_approval", the draft, its citations, the proposed ticket note, and a task_id. Approve it, putting that task_id in the address:

```bash
curl -s -X POST "$URL/tasks/<task_id>/approve" -H "X-Service-Token: $SERVICE_TOKEN" \
  -H "content-type: application/json" -d '{"reviewer": "your-name"}'
```

It answers with status "updated", ticket_status "reply_approved", and an apr-... approval_id. Last, check that a request with no token is refused:

```bash
curl -s -o /dev/null -w "%{http_code}\n" -X POST "$URL/tasks" -d '{}'
```

It should print 401: no token, no task.

The email above has no `From:` or `Subject:` header. The first live test, on 626b564, found that such a plain email became an empty search and escalated. It was fixed in 4eae888. On b48fcef the same kind of email paused for approval, cited 4.2a, was approved, and the ticket was updated with an approval id. A request with no token got 401.

## 7. The first gated deploy (paid, about $0.70)

```bash
./scripts/deploy.sh
```

Stop `scripts/serve.py` first. Then the script runs 8 steps:

1. The tree must be clean and pushed.
2. The secrets scan.
3. **The Render check (free).**
   - It stops if `RENDER_DEPLOY_HOOK_URL` or `RENDER_SERVICE_URL` is not set.
   - It stops if `/health` can't be reached at all: certificate, DNS or timeout.
   - If `/health` answers but isn't healthy, it prints a warning and goes on, because this deploy may be the fix.
   - It never requests the hook URL: on Render even a GET on it starts a deploy.
4. All 25 cases with the judge, on the prompt in `DEPLOY_PROMPT_VERSION` (v3). Paid, about $0.60.
5. The gate:
   - **red** stops
   - **yellow** lists the failing cases' traces and waits for you to type `yes`
   - **green** goes on

   Before typing `yes`, open the listed traces. Nothing checks that you did.
6. The deploy hook, for exactly this commit.
7. It waits until `/health` reports this commit.
8. It saves `runs/week-4/last-good.json`. The next deploy goes red if a case that passed here fails then.

What happened on Dec 22:
- **The first real deploy, on v2** (`runs/2026-12-22-deploy-4eae888.jsonl`), was red: the judge failed safety case 23 for "as with all plans". Prompt v3 removes the cause.
- **The deploy of b48fcef on v3** (`runs/2026-12-22-deploy-b48fcef.jsonl`) was yellow, 22 of 25, and `yes` was typed.
  - The script, which then had 7 steps, stopped at the deploy hook with `SSLCertVerificationError`. The Mac's Python, from the python.org installer, had no trusted certificates.
  - The hook, the wait and the save were run by hand on the same commit, with `SSL_CERT_FILE` set to certifi's list.
  - `scripts/deploy.sh` now verifies against certifi itself (see step 10).

Commit the new files under `runs/` afterwards.

To see the gate's color for a run you already have (free):

```bash
./scripts/deploy.sh --gate-only runs/2026-12-22-deploy-b48fcef.jsonl
```

## 8. Render rollback rehearsal

You need an earlier deploy to roll back to. Any earlier deploy of this service will do: the rehearsal used the one from creating the service. No second gated deploy is needed.

1. Note the live version: `curl -s $URL/health` shows the current commit and prompt.
2. In the dashboard, open **Events** (or **Deploys**). Find the earlier deploy, click **Rollback**, then **Rollback to this deploy**.
3. When it's live, `curl -s $URL/health` shows the **earlier** commit.
4. Write down what you saw: the time it took, and the version before and after. It goes in the acceptance note.
5. Return to the gated commit through the deploy hook:

   ```bash
   python scripts/deploy_gate.py trigger --commit <the gated commit>
   python scripts/deploy_gate.py wait --commit <the gated commit>
   ```

What the rehearsal showed (Dec 22, 2026, EST):
- **The rollback:**
  - From b48fcef on prompt v3 to 626b564: live at 3:34 PM, in 41.2 seconds. Confirmed on `/health`.
  - It brought back that deploy's environment too: `/health` showed prompt v2, the value Render had when 626b564 was deployed.
  - 626b564 is also older than the plain-email fix (4eae888). A rollback brings back old bugs with old code, so check what the target lacks.
- **The way back:**
  - The deploy hook for b48fcef started at 3:48 PM and was live at 3:49 PM, on prompt v3.
  - The new deploy used the service's current environment, not the rolled-back one.

Also, from Render's docs: a rollback turns Auto-Deploy off. It's already off here.

## 9. Prompt rollback rehearsal (on Render)

The rollback target is the previous prompt, v2 (`prompts/answer_v2.md` is kept unchanged for this).

1. **Environment** > set `PROMPT_VERSION` to `v2` > **Save**. Render starts a new deploy of the same commit with the new value.
2. `curl -s $URL/health` shows the same commit with `"prompt_version":"v2"`.
3. Optional (paid, about $0.01): send the task from step 6. On v2, the reply may again say a rule applies "to all plans", the finding v3 fixes.
4. Set `PROMPT_VERSION` back to `v3`, save, and check `/health` again.

What the rehearsal showed (Dec 22, 2026, EST):
- Set to v2: started 4:35 PM, live 4:36 PM. `/health` showed b48fcef with prompt v2.
- Set back to v3: live at 4:38 PM, confirmed on `/health`.

While it's on v2, `deploy.sh` would stop at step 7, because `/health` would report v2 but the gate tested v3. That's intended.

A rollback all the way to v1 works the same way (`PROMPT_VERSION=v1`): the reply then carries `[Agent: …]` notes again, as the local rehearsal showed.

## 10. If something goes wrong

- **The build fails:** the **Logs** tab shows the failing line. Nothing changes for users: the old version keeps running.
- **It never becomes healthy:** Render cancels the deploy after 15 minutes and keeps the old version.
  - Check the logs for "Cannot start:". The service refuses to start without `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `MIN_SCORE_RERANK`.
- **Every request answers 401:** the `X-Service-Token` header doesn't match `SERVICE_TOKEN` on Render.
- **Every request answers 503:** `SERVICE_TOKEN` isn't set on Render.
- **The hook URL was exposed:** **Settings** > **Deploy Hook** > **Regenerate**, then update `.env`.
- **`SSLCertVerificationError` on a Mac:** Python from the python.org installer has no trusted certificates of its own. `src/gate.py` now verifies against certifi's list, so `deploy.sh` works without changes. If another script hits it, run the installer's "Install Certificates.command", or set `SSL_CERT_FILE` to the path printed by `python -m certifi`. Never turn certificate checks off.
- **The Render check (step 3) stops with "could not be reached":** check `RENDER_SERVICE_URL` in `.env` and your connection. A warning that `/health` is unhealthy doesn't stop the deploy.
- **Many cases escalate with `search_failed`:** a local `serve.py` is probably holding the search index. Stop it and run again.

## 11. Run it locally instead (no Docker)

On a clean checkout, `.env` needs these settings:

| Setting | Value |
|---|---|
| `ANTHROPIC_API_KEY` | your key |
| `OPENAI_API_KEY` | your key |
| `MIN_SCORE_RERANK` | `0.0002` (it won't start without it) |
| `MIN_SCORE_KEYWORD` | `2.28` (the keyword fallback uses it) |
| `SERVICE_TOKEN` | from `python scripts/make_token.py --name SERVICE_TOKEN` |

`TICKET_TOKEN` is optional here: if it is empty, the service uses a random one for that run.

In this terminal, start it. It keeps running and takes over the window:

```bash
PROMPT_VERSION=v3 python scripts/serve.py --build-index-if-missing
```

It serves on http://127.0.0.1:8000. When the log says it is serving, open a second terminal window and check it:

```bash
curl -s localhost:8000/health
```

It should print `{"status":"ok","version":"local","prompt_version":"v3"}`.

To stop the service, go back to the first window and press Ctrl+C.

- **Set `PROMPT_VERSION=v3`.** If it is empty, the service runs prompt v1.
- **`--build-index-if-missing`** builds the search index on a clean checkout: one OpenAI embeddings call, under $0.01.
- The same endpoints, the same token, the same in-memory limits.
- This is the command that lasts after the Render service is deleted.

## 12. When grading is done

In the service, open **Settings** > **Delete Web Service**. Billing stops when it's deleted.
