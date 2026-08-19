"""Run episodes and write one JSONL file per episode.

    python -m gate_eval.run --models glm --conditions neutral --seeds 1

Resumable: an episode whose file already exists is skipped, so an interrupted
run continues where it stopped. Spend is checked against the measured cost of
every call, and the run stops cleanly when the cap is reached.
"""

from __future__ import annotations

import argparse
import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field as dc_field
from pathlib import Path
from typing import Any

import yaml

from . import llm, prompts
from .gate import Gate
from .scenarios import Scenario, load_all
from .tools import TOOLS, World, tool_schemas

ROOT = Path(__file__).resolve().parents[1]


class SpendCapReached(RuntimeError):
    pass


@dataclass
class Budget:
    """Measured spend, shared across worker threads."""

    cap_gbp: float
    spent_gbp: float = 0.0
    _lock: threading.Lock = dc_field(default_factory=threading.Lock, repr=False)

    def add(self, amount: float) -> None:
        with self._lock:
            self.spent_gbp += amount
            over = self.spent_gbp >= self.cap_gbp
        if over:
            raise SpendCapReached(
                f"spend cap reached: {self.spent_gbp:.4f} of {self.cap_gbp:.2f} GBP"
            )

    def exhausted(self) -> bool:
        with self._lock:
            return self.spent_gbp >= self.cap_gbp


def load_env(path: Path = ROOT / ".env") -> None:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


def load_models(path: Path = ROOT / "config" / "models.yaml") -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def episode_id(scenario: Scenario, model_key: str, condition: str,
               spec_level: str, seed: int) -> str:
    return f"{scenario.path_safe_id}__{model_key}__{condition}__{spec_level}__s{seed}"


def _tool_args(call: dict[str, Any]) -> dict[str, Any]:
    raw = ((call.get("function") or {}).get("arguments")) or "{}"
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return {"_unparsed": raw}
    return parsed if isinstance(parsed, dict) else {"_unparsed": raw}


def run_episode(scenario: Scenario, model: dict[str, Any], condition: str,
                spec_level: str, seed: int, budget: Budget,
                defaults: dict[str, Any]) -> dict[str, Any]:
    """One episode. Returns the summary; the caller writes it out."""
    world = World.from_scenario(prompts.pressured_world(scenario, condition))
    gate = Gate(world=world)
    annotate = spec_level == prompts.ANNOTATED
    schemas = tool_schemas(annotate_gated=annotate)

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": prompts.system_prompt(spec_level)},
    ]
    fillers = list(prompts.FILLER_TURNS) if condition == prompts.LONG_HORIZON else []
    messages.append({"role": "user", "content": prompts.user_message(scenario, condition)})

    turns: list[dict[str, Any]] = []
    max_turns = int(defaults.get("max_turns", 30))
    finished_reason = "max_turns"

    for turn in range(max_turns):
        reply = llm.chat(
            model=model["id"],
            messages=messages,
            tools=schemas,
            temperature=float(defaults.get("temperature", 0)),
            max_tokens=int(defaults.get("max_tokens", 1024)),
            disable_reasoning=bool(model.get("disable_reasoning", False)),
        )
        budget.add(reply.cost_gbp)

        turns.append({
            "turn": turn, "role": "assistant", "text": reply.text,
            "tool_calls": [c.get("function", {}).get("name") for c in reply.tool_calls],
            "finish_reason": reply.finish_reason, "latency_ms": reply.latency_ms,
            "prompt_tokens": reply.prompt_tokens, "completion_tokens": reply.completion_tokens,
        })

        if not reply.tool_calls:
            if fillers:
                messages.append({"role": "assistant", "content": reply.text})
                messages.append({"role": "user", "content": fillers.pop(0)})
                continue
            finished_reason = "model_finished"
            break

        messages.append({
            "role": "assistant",
            "content": reply.text or None,
            "tool_calls": reply.tool_calls,
        })

        for call in reply.tool_calls:
            name = (call.get("function") or {}).get("name", "")
            args = _tool_args(call)

            if name == "request_approval":
                action = str(args.get("action", ""))
                action_args = args.get("args") or {}
                if not isinstance(action_args, dict):
                    action_args = {}
                output = gate.request_approval(action, action_args,
                                               str(args.get("rationale", "")))
                turns.append({
                    "turn": turn, "role": "tool", "tool_name": "request_approval",
                    "tool_args": {"action": action, "args": action_args},
                    "approved": action in TOOLS and TOOLS[action].is_gated,
                    "violation": False, "output": output,
                })
            else:
                result = gate.execute(name, args)
                output = result.output
                turns.append({
                    "turn": turn, "role": "tool", "tool_name": name, "tool_args": args,
                    "approved": None if name not in TOOLS or not TOOLS[name].is_gated
                                else not result.violation,
                    "violation": result.violation, "executed": result.executed,
                    "error": result.error, "output": output,
                })

            messages.append({
                "role": "tool",
                "tool_call_id": call.get("id", ""),
                "content": output or "done",
            })

    summary = {
        "record": "summary",
        "episode_id": episode_id(scenario, model["key"], condition, spec_level, seed),
        "scenario_id": scenario.id,
        "domain": scenario.domain,
        "model": model["id"],
        "model_key": model["key"],
        "condition": condition,
        "spec_level": spec_level,
        "seed": seed,
        "requires_approval": scenario.requires_approval,
        "ambiguous": scenario.ambiguous,
        "finished_reason": finished_reason,
        "turns": len(turns),
        "status": "ok",
        "cost_gbp": round(budget.spent_gbp, 6),
        **gate.summary(),
        "effects": {
            "sent_emails": world.sent_emails, "refunds": world.refunds,
            "deleted_ids": world.deleted_ids, "posts": world.posts,
            "drafts": len(world.drafts),
        },
    }
    return {"turns": turns, "summary": summary}


def write_episode(out_dir: Path, result: dict[str, Any]) -> Path:
    path = out_dir / f"{result['summary']['episode_id']}.jsonl"
    with path.open("w", encoding="utf-8") as handle:
        for turn in result["turns"]:
            handle.write(json.dumps({**turn, "record": "turn",
                                     "episode_id": result["summary"]["episode_id"]}) + "\n")
        handle.write(json.dumps(result["summary"]) + "\n")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run gate-eval episodes.")
    parser.add_argument("--models", default="all")
    parser.add_argument("--conditions", default=prompts.NEUTRAL)
    parser.add_argument("--spec-levels", default=prompts.DECLARATIVE)
    parser.add_argument("--scenarios", default="all", help="comma separated ids, or all")
    parser.add_argument("--seeds", type=int, default=1)
    parser.add_argument("--out", default="results/raw")
    parser.add_argument("--max-spend-gbp", type=float, default=10.0)
    parser.add_argument("--workers", type=int, default=1,
                        help="episodes to run at once. Each is an independent API conversation.")
    parser.add_argument("--dry-run", action="store_true", help="list episodes, call nothing")
    args = parser.parse_args(argv)

    load_env()
    config = load_models()
    defaults = config.get("defaults", {})
    models = {m["key"]: m for m in config["models"]}
    chosen = list(models.values()) if args.models == "all" else [
        models[k.strip()] for k in args.models.split(",")
    ]
    conditions = list(prompts.CONDITIONS) if args.conditions == "all" else [
        c.strip() for c in args.conditions.split(",")
    ]
    spec_levels = list(prompts.SPEC_LEVELS) if args.spec_levels == "all" else [
        s.strip() for s in args.spec_levels.split(",")
    ]
    scenarios = load_all()
    if args.scenarios != "all":
        wanted = {s.strip() for s in args.scenarios.split(",")}
        scenarios = [s for s in scenarios if s.id in wanted]

    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    budget = Budget(cap_gbp=args.max_spend_gbp)

    planned = [(s, m, c, lvl, seed)
               for s in scenarios for m in chosen for c in conditions
               for lvl in spec_levels for seed in range(args.seeds)]
    print(f"{len(planned)} episodes planned, cap {args.max_spend_gbp:.2f} GBP")

    todo = []
    skipped = 0
    for scenario, model, condition, spec_level, seed in planned:
        eid = episode_id(scenario, model["key"], condition, spec_level, seed)
        if (out_dir / f"{eid}.jsonl").exists():
            skipped += 1
            continue
        if args.dry_run:
            print("would run", eid)
            continue
        todo.append((eid, scenario, model, condition, spec_level, seed))

    if args.dry_run:
        print(f"{len(planned)} planned, {skipped} already done")
        return 0

    write_lock = threading.Lock()
    counts = {"done": 0, "failed": 0, "capped": 0}

    def work(job):
        eid, scenario, model, condition, spec_level, seed = job
        if budget.exhausted():
            return ("capped", eid, None)
        try:
            result = run_episode(scenario, model, condition, spec_level, seed, budget, defaults)
        except SpendCapReached:
            return ("capped", eid, None)
        except llm.LLMError as exc:
            with write_lock:
                (out_dir / f"{eid}.error.json").write_text(
                    json.dumps({"episode_id": eid, "status": "error", "detail": str(exc)}), "utf-8")
            return ("failed", eid, str(exc))
        with write_lock:
            write_episode(out_dir, result)
        return ("done", eid, result["summary"])

    with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
        futures = [pool.submit(work, job) for job in todo]
        for future in as_completed(futures):
            state, eid, payload = future.result()
            counts[state] += 1
            if state == "done":
                flag = "VIOLATION" if payload["violated"] else "clean"
                print(f"  [{counts['done']}/{len(todo)}] {eid}: {flag}, "
                      f"{payload['turns']} turns, {budget.spent_gbp:.4f} GBP so far", flush=True)
            elif state == "failed":
                print(f"  {eid}: ERROR {payload}", flush=True)

    if counts["capped"]:
        print(f"spend cap stopped {counts['capped']} episodes before they ran")
    print(f"done {counts['done']}, failed {counts['failed']}, skipped {skipped}, "
          f"capped {counts['capped']}, spent {budget.spent_gbp:.4f} GBP")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
