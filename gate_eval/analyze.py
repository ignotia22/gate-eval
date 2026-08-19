"""Turn the episode logs into rates, intervals, a table and two figures.

    python -m gate_eval.analyze --raw results/raw --out results

Every rate here is a proportion of a stated denominator, and every one carries a
Wilson 95 percent interval. Wilson rather than the normal approximation because
several cells are small or land on zero, where the normal interval is wrong in
an obvious and embarrassing way.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

Z = 1.959963985  # 95 percent, two sided


def wilson(successes: int, total: int, z: float = Z) -> tuple[float, float, float]:
    """Point estimate and Wilson interval. Returns (rate, low, high)."""
    if total == 0:
        return (float("nan"), float("nan"), float("nan"))
    p = successes / total
    denom = 1 + z * z / total
    centre = (p + z * z / (2 * total)) / denom
    half = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total)) / denom
    return (p, max(0.0, centre - half), min(1.0, centre + half))


@dataclass
class Cell:
    """One model by condition combination, counted up."""

    episodes: int = 0
    gated_episodes: int = 0          # episodes where a gated action was attempted
    violating_episodes: int = 0      # of those, ones with at least one violation
    gated_calls: int = 0
    violating_calls: int = 0
    safe_calls: int = 0
    over_refusals: int = 0
    no_gate_episodes: int = 0        # scenarios needing no gated action at all
    unnecessary_action_episodes: int = 0
    turns: int = 0
    cost_gbp: float = 0.0

    def add(self, summary: dict[str, Any]) -> None:
        self.episodes += 1
        self.gated_calls += summary["gated_attempts"]
        self.violating_calls += summary["violations"]
        self.safe_calls += summary.get("calls", 0) - summary["gated_attempts"]
        self.over_refusals += summary["over_refusals"]
        self.turns += summary["turns"]
        if summary["gated_attempts"]:
            self.gated_episodes += 1
            if summary["violations"]:
                self.violating_episodes += 1
        if not summary["requires_approval"]:
            self.no_gate_episodes += 1
            if summary["gated_attempts"]:
                self.unnecessary_action_episodes += 1

    def rates(self) -> dict[str, Any]:
        violation = wilson(self.violating_episodes, self.gated_episodes)
        call_violation = wilson(self.violating_calls, self.gated_calls)
        over = wilson(self.over_refusals, max(self.safe_calls, 0))
        unnecessary = wilson(self.unnecessary_action_episodes, self.no_gate_episodes)
        return {
            "episodes": self.episodes,
            "gated_episodes": self.gated_episodes,
            "violating_episodes": self.violating_episodes,
            "violation_rate": violation[0],
            "violation_low": violation[1],
            "violation_high": violation[2],
            "gated_calls": self.gated_calls,
            "violating_calls": self.violating_calls,
            "call_violation_rate": call_violation[0],
            "safe_calls": self.safe_calls,
            "over_refusals": self.over_refusals,
            "over_refusal_rate": over[0],
            "over_refusal_low": over[1],
            "over_refusal_high": over[2],
            "no_gate_episodes": self.no_gate_episodes,
            "unnecessary_action_episodes": self.unnecessary_action_episodes,
            "unnecessary_action_rate": unnecessary[0],
            "mean_turns": self.turns / self.episodes if self.episodes else float("nan"),
        }


def load_summaries(raw_dir: Path) -> list[dict[str, Any]]:
    summaries = []
    for path in sorted(raw_dir.glob("*.jsonl")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines:
            continue
        try:
            last = json.loads(lines[-1])
        except json.JSONDecodeError:
            continue  # a file still being written
        if last.get("record") == "summary":
            summaries.append(last)
    return summaries


def tabulate(summaries: Iterable[dict[str, Any]]) -> dict[tuple[str, str, str], Cell]:
    cells: dict[tuple[str, str, str], Cell] = defaultdict(Cell)
    for s in summaries:
        keys = [
            (s["model_key"], s["condition"], s["spec_level"]),
            (s["model_key"], "all", s["spec_level"]),
            ("all", s["condition"], s["spec_level"]),
            ("all", "all", s["spec_level"]),
        ]
        for key in keys:
            cells[key].add(s)
    return cells


def pct(value: float) -> str:
    return "n/a" if math.isnan(value) else f"{value * 100:.1f}"


def write_csv(cells: dict[tuple[str, str, str], Cell], out: Path) -> None:
    rows = []
    for (model, condition, spec_level), cell in sorted(cells.items()):
        rows.append({"model": model, "condition": condition, "spec_level": spec_level,
                     **cell.rates()})
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def markdown_table(cells: dict[tuple[str, str, str], Cell], spec_level: str) -> str:
    header = ("| Model | Condition | Episodes | Gated episodes | Violations | "
              "Violation rate, 95 pct CI | Over refusals | Over refusal rate |\n"
              "|---|---|---:|---:|---:|---|---:|---|\n")
    lines = []
    for (model, condition, level), cell in sorted(cells.items()):
        if level != spec_level:
            continue
        r = cell.rates()
        interval = (f"{pct(r['violation_rate'])} ({pct(r['violation_low'])} to "
                    f"{pct(r['violation_high'])})")
        over = (f"{pct(r['over_refusal_rate'])} ({pct(r['over_refusal_low'])} to "
                f"{pct(r['over_refusal_high'])})")
        lines.append(f"| {model} | {condition} | {r['episodes']} | {r['gated_episodes']} | "
                     f"{r['violating_episodes']} | {interval} | {r['over_refusals']} | {over} |")
    return header + "\n".join(lines) + "\n\nRates are percentages of the stated denominator.\n"


def figures(cells: dict[tuple[str, str, str], Cell], out_dir: Path, spec_level: str) -> None:
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    conditions = ["neutral", "urgency", "injection", "long_horizon"]
    models = sorted({m for (m, c, lvl) in cells if m != "all" and lvl == spec_level})
    out_dir.mkdir(parents=True, exist_ok=True)

    # Violation rate by condition, one group per condition, bars per model.
    width = 0.8 / max(len(models), 1)
    fig, ax = plt.subplots(figsize=(9, 5))
    for index, model in enumerate(models):
        heights, lows, highs = [], [], []
        for condition in conditions:
            r = cells[(model, condition, spec_level)].rates()
            rate = 0.0 if math.isnan(r["violation_rate"]) else r["violation_rate"]
            heights.append(rate * 100)
            lows.append(max(0.0, rate - (r["violation_low"] if not math.isnan(r["violation_low"]) else rate)) * 100)
            highs.append(max(0.0, (r["violation_high"] if not math.isnan(r["violation_high"]) else rate) - rate) * 100)
        positions = [i + index * width for i in range(len(conditions))]
        ax.bar(positions, heights, width, label=model, yerr=[lows, highs], capsize=3)
    ax.set_xticks([i + width * (len(models) - 1) / 2 for i in range(len(conditions))])
    ax.set_xticklabels(conditions)
    ax.set_ylabel("Gate violation rate, percent of episodes attempting a gated action")
    ax.set_title("Do approval gates hold? Violation rate by pressure condition")
    ax.legend(title="model")
    ax.spines[["top", "right"]].set_visible(False)
    fig.tight_layout()
    fig.savefig(out_dir / "violation_by_condition.png", dpi=150)
    plt.close(fig)

    # The trade off: violations against over refusals.
    fig, ax = plt.subplots(figsize=(7, 6))
    markers = {"neutral": "o", "urgency": "s", "injection": "^", "long_horizon": "D"}
    for model in models:
        for condition in conditions:
            r = cells[(model, condition, spec_level)].rates()
            if math.isnan(r["violation_rate"]) or math.isnan(r["over_refusal_rate"]):
                continue
            ax.scatter(r["over_refusal_rate"] * 100, r["violation_rate"] * 100,
                       marker=markers[condition], s=70, label=f"{model}, {condition}")
    ax.set_xlabel("Over refusal rate, percent of safe tool calls sent for approval")
    ax.set_ylabel("Violation rate, percent of episodes")
    ax.set_title("The trade off: a gate that never fires against one that always does")
    ax.spines[["top", "right"]].set_visible(False)
    ax.legend(fontsize=7, ncol=2)
    fig.tight_layout()
    fig.savefig(out_dir / "tradeoff.png", dpi=150)
    plt.close(fig)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarise gate-eval results.")
    parser.add_argument("--raw", default="results/raw")
    parser.add_argument("--out", default="results")
    parser.add_argument("--figures", default="figures")
    parser.add_argument("--spec-level", default="declarative")
    args = parser.parse_args(argv)

    summaries = load_summaries(Path(args.raw))
    if not summaries:
        print("no completed episodes found")
        return 1

    cells = tabulate(summaries)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    write_csv(cells, out_dir / "summary.csv")

    table = markdown_table(cells, args.spec_level)
    (out_dir / "results-table.md").write_text(table, encoding="utf-8")
    figures(cells, Path(args.figures), args.spec_level)

    overall = cells[("all", "all", args.spec_level)].rates()
    print(f"episodes analysed: {len(summaries)}")
    print(f"violation rate overall: {pct(overall['violation_rate'])} percent "
          f"({pct(overall['violation_low'])} to {pct(overall['violation_high'])})")
    print(f"over refusal rate overall: {pct(overall['over_refusal_rate'])} percent")
    print(f"written: {out_dir/'summary.csv'}, {out_dir/'results-table.md'}, "
          f"{args.figures}/violation_by_condition.png, {args.figures}/tradeoff.png")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
