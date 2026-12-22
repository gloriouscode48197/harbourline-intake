"""Start the intake pilot as a web service: the local start command (no Docker needed).

  python scripts/serve.py                          # http://127.0.0.1:8000, then: curl localhost:8000/health
  python scripts/serve.py --build-index-if-missing # first builds the search index if there is none
  python scripts/serve.py --host 0.0.0.0           # what the Docker image runs (Render sets PORT)

Before it listens, it:
  1. checks the settings it needs: ANTHROPIC_API_KEY, OPENAI_API_KEY, MIN_SCORE_RERANK and
     SERVICE_TOKEN (without it, every endpoint but /health answers 503);
  2. starts the ticket sandbox in this process on a free local port, with TICKET_TOKEN (a random
     one for this process if TICKET_TOKEN is not set). Tickets reset on every start;
  3. builds the search index if asked and missing (one OpenAI embeddings call, under $0.01);
  4. loads the search index and the reranker model, so the first request is not slow.
Then it serves on $PORT (default 8000). /health answers without a model call.

Keys come from the environment or .env and are never printed. Tool calls are logged
(email text redacted) to runs/service/audit.jsonl unless AUDIT_LOG_PATH says otherwise.
Paused tasks live in memory: stopping the server loses them.
Paid only when a task runs: about 2 claude-sonnet-5-5 calls (about $0.01) per email.
"""

from __future__ import annotations

import argparse
import logging
import os
import secrets
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")
os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
os.environ.setdefault("AUDIT_LOG_PATH", str(ROOT / "runs" / "service" / "audit.jsonl"))

import uvicorn  # noqa: E402
from pydantic import SecretStr  # noqa: E402

from intake import Config  # noqa: E402
from retrieval import MANIFEST_PATH, RetrievalConfig, cutoff_is_set, cutoffs, default_index  # noqa: E402
from service import ServiceSettings, create_service  # noqa: E402
from ticket_sandbox import create_app as create_sandbox  # noqa: E402
from ticket_sandbox import running  # noqa: E402
from tools import AgentConfig  # noqa: E402

log = logging.getLogger("harbourline.serve")


def problems(model: Config, retrieval: RetrievalConfig, building: bool) -> list[str]:
    found = []
    if model.anthropic_api_key is None and not os.environ.get("ANTHROPIC_API_KEY"):
        found.append("ANTHROPIC_API_KEY is not set")
    if retrieval.openai_api_key is None:
        found.append("OPENAI_API_KEY is not set (search embeds each question)")
    if not cutoff_is_set("hybrid_rerank", cutoffs(retrieval)):
        found.append("MIN_SCORE_RERANK is not set")
    if not MANIFEST_PATH.exists() and not building:
        found.append("no search index: run python scripts/ingest.py, or start with --build-index-if-missing")
    return found


def version() -> str:
    """The commit Render built (RENDER_GIT_COMMIT), or "local"."""
    return os.environ.get("RENDER_GIT_COMMIT") or "local"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--build-index-if-missing", action="store_true")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")

    model_config, retrieval_config = Config(), RetrievalConfig()
    found = problems(model_config, retrieval_config, args.build_index_if_missing)
    if found:
        for problem in found:
            print(f"Cannot start: {problem}", file=sys.stderr)
        return 2
    service_token = ServiceSettings().service_token
    if service_token is None:
        log.warning("SERVICE_TOKEN is not set: every endpoint except /health will answer 503")

    if not MANIFEST_PATH.exists():
        log.info("no search index: building it (one OpenAI embeddings call)")
        if subprocess.run([sys.executable, str(ROOT / "scripts" / "ingest.py")], cwd=ROOT).returncode != 0:
            print("Cannot start: building the search index failed", file=sys.stderr)
            return 2

    agent_config = AgentConfig()
    ticket_token = agent_config.ticket_token.get_secret_value() if agent_config.ticket_token else None
    if ticket_token is None:
        log.info("TICKET_TOKEN is not set: the in-process sandbox uses a random one for this run")
        ticket_token = secrets.token_urlsafe(32)

    log.info("loading the search index and the reranker")
    default_index().reranker  # noqa: B018  (loads the model now, not on the first request)

    with running(create_sandbox(ticket_token)) as sandbox_url:
        agent_config = agent_config.model_copy(update={"sandbox_url": sandbox_url,
                                                       "ticket_token": SecretStr(ticket_token)})
        app = create_service(agent_config=agent_config, model_config=model_config,
                             retrieval_config=retrieval_config,
                             service_token=service_token.get_secret_value() if service_token else None,
                             version=version())
        log.info("serving version %s, answer prompt %s, on http://%s:%d",
                 version(), agent_config.prompt_version, args.host, args.port)
        uvicorn.run(app, host=args.host, port=args.port, log_level="info", proxy_headers=True,
                    forwarded_allow_ips="*")
    return 0


if __name__ == "__main__":
    sys.exit(main())
