"""A value the AI returns that is not in the document must reach a person, whichever engine answered."""
import copy

import pytest
from fastapi.testclient import TestClient

from conftest import BASE_SETTINGS, ROOT, make_client, submit
from app import evals
from app.config import load_workflows
from app.llm import HeuristicLLM
from app.main import create_app
from app.rules import apply_override, build_override
from app.steps import _condition_hit, flag_unsupported, unsupported_fields

INVOICE = "invoice_to_approval"
DOC = "Acme Parts Ltd\nInvoice No: AP-2001\nInvoice Date: 2026-05-01\nTotal: USD 250.00\n"
RULE = {"field": "invoice.not_in_document", "nonempty": True, "because": "Not found in the document"}


class Scripted(HeuristicLLM):
    """An engine that answers an invoice with whatever it is told, as a model that hallucinated would."""
    name = "scripted"

    def __init__(self, **answer):
        super().__init__()
        self.answer = answer

    def extract_invoice(self, text):
        base = {"vendor": "Acme Parts Ltd", "invoice_number": "AP-2001", "issue_date": "2026-05-01", "due_date": None,
                "currency": "USD", "subtotal": None, "tax": None, "total": 250.0, "confidence": 0.99, "provider": self.name}
        return {**base, **self.answer}


def run_with(llm, text=DOC):
    with TestClient(create_app(settings=BASE_SETTINGS, llm=llm, backoff=0)) as c:
        return submit(c, INVOICE, text)["run"]


# ----------------------------------------------------------------- the condition
def test_the_condition_fires_on_a_non_empty_list_and_says_what_is_missing():
    assert _condition_hit(RULE, {"invoice": {"not_in_document": ["Vendor", "Total"]}}) == "Not found in the document: Vendor, Total"


@pytest.mark.parametrize("data", [{"invoice": {"not_in_document": []}}, {"invoice": {}}, {}])
def test_the_condition_stays_quiet_when_everything_was_found_or_nothing_was_checked(data):
    assert _condition_hit(RULE, data) is None


def test_the_condition_can_be_switched_off_like_any_other():
    assert _condition_hit({**RULE, "enabled": False}, {"invoice": {"not_in_document": ["Vendor"]}}) is None


# ----------------------------------------------------------------- through the real workflow
def test_an_invented_vendor_is_sent_to_a_person_even_when_the_model_is_confident_and_the_total_is_small():
    run = run_with(Scripted(vendor="Globex Corporation"))
    assert run["status"] == "awaiting_approval"
    assert "Not found in the document: Vendor" in run["approval_reason"]
    assert "invoice.confidence" not in run["approval_reason"]          # this is not the confidence rule firing


def test_the_same_invoice_with_a_vendor_that_is_in_the_document_goes_straight_through():
    run = run_with(Scripted())
    assert run["status"] == "completed"


def test_every_invented_value_is_named_for_the_approver():
    run = run_with(Scripted(vendor="Globex Corporation", due_date="2031-01-01", subtotal=100.0, tax=150.0))
    assert run["status"] == "awaiting_approval"
    assert "Vendor" in run["approval_reason"] and "Due date" in run["approval_reason"]


def test_the_rules_engine_misreading_a_european_total_is_no_longer_silent():
    text = (ROOT / "eval" / "docs" / "inv-04-european-numbers.txt").read_text(encoding="utf-8")
    with make_client() as c:
        run = submit(c, INVOICE, text)["run"]
        assert run["status"] == "awaiting_approval"
        assert "Not found in the document" in run["approval_reason"]
        detail = c.get(f"/api/runs/{run['id']}").json()
        assert "Total" in detail["data"]["invoice"]["not_in_document"]
        assert {f["key"] for f in detail["evidence"]["fields"] if f["status"] == "not_found"} >= {"total"}


def test_a_log_line_explains_why_the_run_stopped_for_review():
    with make_client() as c:
        text = (ROOT / "eval" / "docs" / "inv-04-european-numbers.txt").read_text(encoding="utf-8")
        run = submit(c, INVOICE, text)["run"]
        logs = c.get(f"/api/runs/{run['id']}").json()["logs"]
        assert any("not found in the document" in l["message"] for l in logs)


def test_the_helpers_report_without_changing_the_answer_itself():
    inv = {"vendor": "Nobody Inc", "invoice_number": "AP-2001", "total": 250.0, "currency": "USD"}
    found = unsupported_fields(DOC, "invoice", inv)
    assert [f["key"] for f in found] == ["vendor"] and "not_in_document" not in inv
    assert [f["key"] for f in flag_unsupported(DOC, "invoice", inv)] == ["vendor"] and inv["not_in_document"] == ["Vendor"]


# ----------------------------------------------------------------- the rules editor
def test_the_rule_is_listed_in_plain_words_and_can_be_switched_off():
    with make_client() as c:
        wf = next(w for w in c.get("/api/rules").json()["workflows"] if w["workflow"] == INVOICE)
        rule = wf["conditions"][2]
        assert rule["kind"] == "other" and rule["enabled"] is True
        assert rule["label"] == "A value the AI read is not in the document"
        assert "original text" in rule["hint"]

        off = c.put(f"/api/rules/{INVOICE}", json={"conditions": [{"index": 2, "enabled": False}]})
        assert off.status_code == 200
        text = (ROOT / "eval" / "docs" / "inv-04-european-numbers.txt").read_text(encoding="utf-8")
        # With the rule off the person who owns the rules has chosen to let it through again.
        assert submit(c, INVOICE, text)["run"]["status"] == "completed"


def test_edits_saved_before_the_rule_existed_do_not_switch_it_off():
    wf = copy.deepcopy(load_workflows(ROOT / "workflows.json")[INVOICE])
    old = {"minutes_saved": 15, "reason": "Invoice needs manager approval",
           "conditions": [{"field": "invoice.total", "gt": 5000}, {"field": "invoice.confidence", "lt": 0.6}]}
    apply_override(wf, old)
    conds = wf["steps"][3]["params"]["conditions"]
    assert [c["field"] for c in conds] == ["invoice.total", "invoice.confidence", "invoice.not_in_document"]
    assert conds[0]["gt"] == 5000                                         # their edit survives
    again = build_override(wf, {"conditions": [{"index": 0, "value": 6000}]})
    assert len(again["conditions"]) == 3                                  # and saving keeps the rule


# ----------------------------------------------------------------- the evaluation harness
def test_the_harness_scores_the_inv_04_invoice_as_reviewed_not_silent():
    res = evals.run_engine(HeuristicLLM(), evals.load_dataset(), load_workflows(ROOT / "workflows.json"))
    case = next(r for r in res["results"] if r["id"] == "inv-04-european-numbers")
    assert case["outcome"] == "review" and not case["silent_error"]
    assert "Not found in the document" in case["reason"]
    assert {"subtotal", "tax", "total"} <= set(case["not_in_document"])


def test_the_rule_costs_very_little_a_perfect_engine_is_sent_to_a_person_only_where_text_is_unreadable():
    """The price of the rule: correct answers it would still send to review. Keep this list short and known."""
    flagged = {}
    for case in evals.load_dataset()["cases"]:
        found = unsupported_fields(case["text"], evals.OUTPUT_KEY[case["workflow"]], dict(case["expected"]))
        if found:
            flagged[case["id"]] = [f["key"] for f in found]
    assert flagged == {"inv-12-ocr-noise": ["due_date"]}
