"""Renders the high-level architecture diagram to ``architecture_diagram.jpg``.

Usage (dev dependencies required):
    python -m tools.generate_diagram [--output PATH]

The output path used to be hardcoded to one developer's home directory; it
now defaults to the repository root.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from pathlib import Path
from typing import Final

import matplotlib

matplotlib.use("Agg")  # Headless backend: works in CI and containers.
import matplotlib.pyplot as plt  # pylint: disable=wrong-import-position
import networkx as nx  # pylint: disable=wrong-import-position

REPO_ROOT: Final = Path(__file__).resolve().parent.parent
NODES: Final = {
    "GCS": "Cloud Storage\n(Raw Logs)",
    "Lead": "Forensic\nOrchestrator",
    "Ingest": "Log Ingestion\nAgent",
    "Runner": "Model Runner\nAgent",
    "Diag": "Diagnostic\nAgent",
    "Eval": "Deterministic\nGrader",
    "UI": "A2UI & Reports",
}
EDGES: Final = (
    ("GCS", "Lead"), ("Lead", "Ingest"), ("Lead", "Runner"), ("Lead", "Diag"),
    ("Runner", "Eval"), ("Diag", "UI"), ("Eval", "UI"),
)
POSITIONS: Final = {
    "GCS": (0, 0), "Lead": (2, 0), "Ingest": (4, 1.2), "Runner": (4, -1.2),
    "Diag": (6, 1.2), "Eval": (6, -1.2), "UI": (8, 0),
}
NODE_SIZE: Final = 7000  # Large enough for two-line labels; edges stop at the node border.


def generate_architecture_diagram(output_path: Path) -> Path:
    """Draws the agent topology and saves it as a JPEG."""
    graph = nx.DiGraph()
    for node_id, label in NODES.items():
        graph.add_node(node_id, label=label)
    graph.add_edges_from(EDGES)

    fig, ax = plt.subplots(figsize=(14, 6))
    ax.set_title("Log Analysis Benchmarking Architecture", fontsize=16, fontweight="bold", pad=20)
    nx.draw_networkx_nodes(graph, POSITIONS, node_color="#38bdf8", node_size=NODE_SIZE,
                           node_shape="s", linewidths=2, edgecolors="#0f172a", ax=ax)
    nx.draw_networkx_edges(graph, POSITIONS, edge_color="#334155", arrows=True, arrowsize=22,
                           arrowstyle="-|>", width=2, node_size=NODE_SIZE, node_shape="s",
                           connectionstyle="arc3,rad=0.08", ax=ax)
    nx.draw_networkx_labels(graph, POSITIONS, nx.get_node_attributes(graph, "label"),
                            font_size=9.5, font_weight="bold", font_color="#0f172a", ax=ax)
    ax.margins(0.2)
    ax.axis("off")
    fig.savefig(output_path, format="jpeg", dpi=300, bbox_inches="tight", facecolor="#f8fafc")
    plt.close(fig)
    return output_path


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point."""
    parser = argparse.ArgumentParser(description="Render the architecture diagram.")
    parser.add_argument("--output", type=Path, default=REPO_ROOT / "architecture_diagram.jpg")
    args = parser.parse_args(argv)
    print(f"Diagram saved to {generate_architecture_diagram(args.output)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
