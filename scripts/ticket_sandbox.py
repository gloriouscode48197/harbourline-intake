"""Start the local ticket sandbox on its own, to look at it.

  python scripts/ticket_sandbox.py                 # http://127.0.0.1:8765, docs at /docs
  python scripts/ticket_sandbox.py --fail 503      # every ticket update fails with 503
  python scripts/ticket_sandbox.py --fail 503 --fail-count 1   # only the first one fails
  python scripts/ticket_sandbox.py --delay 10      # updates answer after 10 seconds

TICKET_TOKEN from .env (make it with python scripts/make_token.py) only
issues task tokens; a task token reaches one customer's tickets in the
training project. No token is ever printed. Tickets are reset
from data/sandbox/tickets.json each time it starts. Ctrl+C stops it.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import uvicorn  # noqa: E402

from ticket_sandbox import Faults, create_app  # noqa: E402
from tools import AgentConfig  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Local Harbourline ticket sandbox")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--fail", type=int, choices=(400, 503), help="make ticket updates fail with this status")
    parser.add_argument("--fail-count", type=int, help="how many updates fail (default: all)")
    parser.add_argument("--delay", type=float, default=0.0, help="seconds to wait before each update")
    args = parser.parse_args()

    config = AgentConfig()
    if config.ticket_token is None:
        print("TICKET_TOKEN is not set in .env. Run: python scripts/make_token.py", file=sys.stderr)
        return 2
    faults = Faults(status=args.fail, remaining=args.fail_count, delay_seconds=args.delay)
    app = create_app(config.ticket_token.get_secret_value(), faults=faults)
    switch = f"; test switch: updates fail with {args.fail}" if args.fail else ""
    print(f"Ticket sandbox on http://127.0.0.1:{args.port} (docs at /docs; token from .env, not shown{switch}). "
          "Ctrl+C to stop.", flush=True)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", access_log=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
