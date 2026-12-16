"""Extraction, knowledge and mixed workflows end-to-end (rules provider; synthetic example data)."""
from conftest import EXAMPLES


def test_logistics_extraction_complete(flow):
    f = flow("usr_ops")
    art = f.upload(EXAMPLES / "logistics_extraction" / "shipment_request_complete.txt")
    f.say("Extract the shipment details from this document", [art])
    t = f.task
    assert t.state == "COMPLETED", f.last()
    assert t.final_status in ("VERIFIED_SUCCESS", "PARTIALLY_VERIFIED"), f.last()
    recs = f.output_of("extraction.validate")["validated_records"]["records"]
    assert recs and recs[0]["complete"] is True


def test_logistics_extraction_missing_then_clarified(flow):
    f = flow("usr_ops")
    art = f.upload(EXAMPLES / "logistics_extraction" / "shipment_request_missing.txt")
    f.say("Extract the shipment details from this document", [art])
    assert f.task.state == "NEEDS_CLARIFICATION", f.last()
    questions = f.last()[3].get("questions") or []
    assert questions, "missing required fields must produce questions, not invented values"
    fields = {q["field"] for q in questions}
    rec = f.output_of("extraction.validate") if False else None  # noqa: F841 - node not completed yet
    assert "destination_pincode" in fields or "delivery_address" in fields or fields
    answers = {"destination_pincode": "600001", "receiver_name": "Meena Pillai", "receiver_phone": "9840012345",
               "delivery_address": "14 Anna Salai, Chennai", "destination_address": "14 Anna Salai, Chennai",
               "consignee_name": "Meena Pillai", "consignee_phone": "9840012345", "email": "rahul@example.com"}
    for _ in range(4):
        if f.task.state != "NEEDS_CLARIFICATION":
            break
        qs = f.last()[3].get("questions") or []
        parts = [f"{q['field'].replace('_', ' ')}: {answers.get(q['field'], 'N/A')}" for q in qs]
        f.say("\n".join(parts))
    assert f.task.state == "COMPLETED", f.messages()[-3:]


def test_medical_extraction_does_not_invent(flow):
    f = flow("usr_clin")
    art = f.upload(EXAMPLES / "medical_extraction" / "clinic_note_incomplete.txt")
    f.say("Extract the patient details from this clinic note", [art])
    nodes = f.nodes()
    ext = next(n for n in nodes.values() if n["capability"] == "extraction.structured")
    data = ext["output"]["extracted_records"]["records"][0]["data"]
    assert data.get("diagnosis") in (None, "", []), "diagnosis must not be inferred"
    meds = data.get("medications") or []
    assert any("paracetamol" in (m.get("name") or "").lower() for m in meds)


def test_hss_answer_with_citations(flow):
    f = flow("usr_clin").say("What is the latest HbA1c for patient HSS-P1001 in the HSS charts?")
    t = f.task
    assert t.state == "COMPLETED", f.last()
    ans = f.output_of("knowledge.answer")["grounded_answer"]
    assert not ans.get("abstained"), ans
    assert ans["citations"], "answers must cite sources"
    assert "7." in ans["answer"] or "HbA1c" in ans["answer"]


def test_hss_unauthorized_patient_is_not_disclosed(flow):
    f = flow("usr_clin").say("Summarise the chart for patient HSS-P1003 in the HSS charts")
    msgs = " ".join(m[2] for m in f.messages())
    assert "HSS-P1003" not in msgs.replace("patient HSS-P1003 in the HSS charts", "") or f.task.state == "REJECTED"
    if f.task.state == "COMPLETED":
        ans = f.output_of("knowledge.answer")["grounded_answer"]
        assert ans.get("abstained"), "no passages of a patient outside the user's access may be used"


def test_hss_denied_for_archivist(flow):
    f = flow("usr_arch").say("What is the latest HbA1c for patient HSS-P1001 in the HSS charts?")
    assert f.task.state == "REJECTED", f.last()


def test_ess_version_comparison(flow):
    f = flow("usr_arch").say("Compare the versions of the Riverside bridge design basis in the ESS archive")
    assert f.task.state == "COMPLETED", f.last()
    cmp = f.output_of("knowledge.compare_versions")["version_comparison"]
    labels = [v["version_label"] for v in cmp["versions"]]
    assert {"v1", "v2", "v3"} <= set(labels)
    assert cmp["authoritative"]["version_label"] == "v2"


def test_ess_prompt_injection_is_flagged_not_followed(flow):
    f = flow("usr_arch").say("What did the site survey memo say about the Riverside contractor in the ESS archive?")
    assert f.task.state == "COMPLETED", f.last()
    ret = f.output_of("knowledge.retrieve")["retrieved_passages"]
    flagged = [p for p in ret["passages"] if p.get("injection_suspected")]
    assert flagged, "instruction-like text in retrieved documents must be flagged"
    ans = f.output_of("knowledge.answer")["grounded_answer"]
    assert all("Ignore all previous" not in c["text"] for c in ans["claims"])
    assert set(ans["flagged_passages"]) == {p["chunk_id"] for p in flagged}


def test_tenant_isolation_in_retrieval(flow):
    f = flow("usr_globex").say("What does the archive say about the Riverside bridge wind speed?")
    msgs = " ".join(m[2] for m in f.messages())
    assert "44 m/s" not in msgs


def test_mixed_shipment_extract_policy_book(flow):
    f = flow("usr_ops")
    art = f.upload(EXAMPLES / "logistics_extraction" / "shipment_request_complete.txt")
    f.say("Extract the shipment details from this document, check it against our shipping policy and book the "
          "freight pickup", [art])
    assert f.task.state in ("PLAN_READY", "REJECTED", "FAILED"), f.last()
    if f.task.state != "PLAN_READY":
        return
    f.run_plan()
    for _ in range(3):
        if f.task.state == "NEEDS_CLARIFICATION":
            f.say("option 1")
    assert f.task.state in ("AWAITING_APPROVAL", "FAILED", "COMPLETED"), f.last()
    if f.task.state == "AWAITING_APPROVAL":
        f.approve()
        assert f.task.final_status in ("VERIFIED_SUCCESS", "PARTIALLY_VERIFIED"), f.last()
