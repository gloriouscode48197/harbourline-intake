"""Print the week 3 graph's shape: its steps and every edge between them.

  python scripts/show_graph.py            # plain list of edges
  python scripts/show_graph.py --mermaid  # a Mermaid drawing (paste into https://mermaid.live)

Nothing runs: no Claude call, no search, no ticket service, no token needed.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from graph import build_graph  # noqa: E402
from tools import AgentConfig, Toolbox  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="Show the week 3 graph")
    parser.add_argument("--mermaid", action="store_true", help="print a Mermaid drawing instead")
    args = parser.parse_args()

    tools = Toolbox(AgentConfig(_env_file=None))  # shape only: nothing is called
    drawing = build_graph(tools).get_graph()
    tools.close()
    if args.mermaid:
        print(drawing.draw_mermaid())
        return 0
    name = {"__start__": "START", "__end__": "END"}
    print("Steps:", ", ".join(n for n in drawing.nodes if not n.startswith("__")))
    print("Edges (dotted = a decision the step makes):")
    order = {node: i for i, node in enumerate(drawing.nodes)}
    for edge in sorted(drawing.edges, key=lambda e: (order.get(e.source, 99), order.get(e.target, 99))):
        arrow = "..>" if edge.conditional else "-->"
        print(f"  {name.get(edge.source, edge.source):15} {arrow} {name.get(edge.target, edge.target)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
