"""Entry point so the runner can be called as `python -m gate_eval.run`."""

from .runner import main

if __name__ == "__main__":
    raise SystemExit(main())
