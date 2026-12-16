from app.evaluation.runner import run_suite


def test_core_evaluation_suite_passes():
    r = run_suite("core")
    failed = [(x["case_id"], [c for c in x["checks"] if not c["passed"]], x.get("error")) for x in r["results"]
              if not x["passed"]]
    assert not failed, failed
    assert r["summary"]["mean_field_accuracy"] == 1.0
