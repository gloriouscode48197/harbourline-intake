# Render setup, step by step

How to put the intake pilot on Render, deploy it through the eval gate, and rehearse both rollbacks. Written Dec 22, 2026, against Render's docs as of that date.

## What it costs and what to know first

- **Plan: Standard (1 CPU, 2 GB RAM), $25 a month, billed by the second** (about $0.83 a day). Search with the reranker uses about 755 MB, so the 512 MB plans can't run it. Delete the service after grading (step 12).
- **Render's disk is ephemeral.** Every deploy or restart starts clean: the search index is rebuilt at startup (one OpenAI embeddings call, under $0.01), the training tickets reset, and paused tasks are lost.
- **Creating the service deploys once, outside the gate.** So run the gate on that commit first (step 1).
- **The deploy hook URL is a secret.** Anyone with it can deploy your service. It lives only in `.env`.

## 1. Before Render: commit, push, and gate the commit (paid, about $0.70)

```bash
cd ~/ai-projects/harbourline-intake && source .venv/bin/activate
git status                      # commit everything first: the gate needs a clean tree
git push
./scripts/deploy.sh --dry-run   # secrets scan, all 25 cases with the judge, the gate; deploys nothing
```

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
# {"status":"ok","version":"<the commit>","prompt_version":"v3"}
```

## 5. Connect the deploy gate

1. In the service, open **Settings** > **Deploy Hook** and copy the URL.
2. Add three lines to `.env` (fill in your own values):

```
RENDER_DEPLOY_HOOK_URL=<paste the hook URL>
RENDER_SERVICE_URL=https://harbourline-intake.onrender.com
DEPLOY_PROMPT_VERSION=v3
```

`DEPLOY_PROMPT_VERSION` must match `PROMPT_VERSION` on Render: the gate tests that prompt, and after a deploy it checks that `/health` reports it.

## 6. Try one task (paid, about $0.01)

```bash
export SERVICE_TOKEN="$(grep '^SERVICE_TOKEN=' .env | cut -d= -f2-)"   # into this terminal only, not shown
URL=https://harbourline-intake.onrender.com

curl -s -X POST "$URL/tasks" -H "X-Service-Token: $SERVICE_TOKEN" -H "content-type: application/json" \
  -d '{"ticket_id": "T-1001", "email": "Hi, my policy number is HM-20418. I need to see a dermatologist next week: will this be covered, and do I need a referral? Thanks, Priya"}'
# status "awaiting_approval", the draft, its citations, the proposed ticket note, and a task_id

curl -s -X POST "$URL/tasks/<task_id>/approve" -H "X-Service-Token: $SERVICE_TOKEN" \
  -H "content-type: application/json" -d '{"reviewer": "your-name"}'
# status "updated", ticket_status "reply_approved", an apr-... approval_id

curl -s -o /dev/null -w "%{http_code}\n" -X POST "$URL/tasks" -d '{}'   # 401: no token, no task
```

## 7. The first gated deploy (paid, about $0.70)

```bash
./scripts/deploy.sh
```

1. The tree must be clean and pushed.
2. The secrets scan.
3. All 25 cases with the judge, on the prompt in `DEPLOY_PROMPT_VERSION` (v3).
4. The gate:
   - **red** stops
   - **yellow** lists the failing cases' traces and waits for you to type `yes`
   - **green** goes on

   The first real deploy, on v2 (`runs/2026-12-22-deploy-4eae888.jsonl`), was red: the judge failed safety case 23 for "as with all plans". Prompt v3 removes the cause.
5. The deploy hook, for exactly this commit.
6. It waits until `/health` reports this commit.
7. It saves `runs/week-4/last-good.json`. The next deploy goes red if a case that passed here fails then.

Commit the new files under `runs/` afterwards.

To see the gate's color for a run you already have (free):

```bash
./scripts/deploy.sh --gate-only runs/2026-12-22-v2-judged.jsonl
```

## 8. Render rollback rehearsal

You need two deploys, so make a small second commit (a docs edit is enough). Commit, push, and run `./scripts/deploy.sh` again.

1. Note the live version: `curl -s $URL/health` shows the new commit.
2. In the dashboard, open **Events** (or **Deploys**). Find the earlier deploy, click **Rollback**, then **Rollback to this deploy**.
3. When it's live, `curl -s $URL/health` shows the **earlier** commit.
4. Write down what you saw: the time it took, and the version before and after. It goes in the acceptance note.

What Render does on a rollback:
- It reuses the earlier build (no rebuild), along with that deploy's environment variables.
- It turns Auto-Deploy off. It's already off here.
- Your next `./scripts/deploy.sh` deploys the current commit again.

## 9. Prompt rollback rehearsal (on Render)

The rollback target is the previous prompt, v2 (`prompts/answer_v2.md` is kept unchanged for this).

1. **Environment** > set `PROMPT_VERSION` to `v2` > **Save**. Render restarts the service with the new value.
2. `curl -s $URL/health` shows `"prompt_version":"v2"`.
3. Optional (paid, about $0.01): send the task from step 6. On v2, the reply may again say a rule applies "to all plans", the finding v3 fixes.
4. Set `PROMPT_VERSION` back to `v3`, save, and check `/health` again.

While it's on v2, `deploy.sh` would stop at step 6, because `/health` would report v2 but the gate tested v3. That's intended.

A rollback all the way to v1 works the same way (`PROMPT_VERSION=v1`): the reply then carries `[Agent: …]` notes again, as the local rehearsal showed.

## 10. If something goes wrong

- **The build fails:** the **Logs** tab shows the failing line. Nothing changes for users: the old version keeps running.
- **It never becomes healthy:** Render cancels the deploy after 15 minutes and keeps the old version.
  - Check the logs for "Cannot start:". The service refuses to start without `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `MIN_SCORE_RERANK`.
- **Every request answers 401:** the `X-Service-Token` header doesn't match `SERVICE_TOKEN` on Render.
- **Every request answers 503:** `SERVICE_TOKEN` isn't set on Render.
- **The hook URL was exposed:** **Settings** > **Deploy Hook** > **Regenerate**, then update `.env`.

## 11. Run it locally instead (no Docker)

```bash
python scripts/serve.py                 # http://127.0.0.1:8000
curl -s localhost:8000/health
```

The same endpoints, the same token, the same in-memory limits.

## 12. When grading is done

In the service, open **Settings** > **Delete Web Service**. Billing stops when it's deleted.
