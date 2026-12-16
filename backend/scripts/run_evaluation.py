"""Run an evaluation suite against the configured database: `python scripts/run_evaluation.py core`."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.evaluation.runner import run_suite  # noqa: E402

result = run_suite(sys.argv[1] if len(sys.argv) > 1 else "core")
print(json.dumps(result["summary"], indent=2))
for r in result["results"]:
    print(("PASS " if r["passed"] else "FAIL ") + r["case_id"])
sys.exit(0 if result["summary"]["passed"] == result["summary"]["cases"] else 1)
