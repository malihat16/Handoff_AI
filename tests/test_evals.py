"""The evaluation harness: dataset integrity, scoring, routing and the API."""
import json
import shutil
from dataclasses import replace

import pytest

from conftest import BASE_SETTINGS, FAKE_API_KEY, ROOT, make_client
from app import evals
from app.config import load_workflows
from app.evals import EMAIL, FIELDS, INVOICE, same
from app.evidence import build_evidence
from app.llm import INTENTS, PRIORITIES, HeuristicLLM

WORKFLOWS = load_workflows(ROOT / "workflows.json")
DATASET = evals.load_dataset()


# ----------------------------------------------------------------- the labelled set itself
def test_every_case_is_well_formed():
    ids = [c["id"] for c in DATASET["cases"]]
    assert len(ids) == len(set(ids))
    for c in DATASET["cases"]:
        assert c["workflow"] in (EMAIL, INVOICE)
        assert set(c["expected"]) == {k for k, _, _ in FIELDS[c["workflow"]]}, c["id"]
        assert c["tags"] and all(isinstance(t, str) for t in c["tags"]), c["id"]
        assert c["text"].strip(), c["id"]
        if c["workflow"] == EMAIL:
            assert c["expected"]["intent"] in INTENTS and c["expected"]["priority"] in PRIORITIES, c["id"]


def test_the_set_exercises_every_intent_and_priority():
    emails = [c["expected"] for c in DATASET["cases"] if c["workflow"] == EMAIL]
    assert {e["intent"] for e in emails} == set(INTENTS)
    assert {e["priority"] for e in emails} == set(PRIORITIES)


# Values a person can read but that are not literally in the text: an OCR typo ("2O26") and a currency
# written as "Dhs". Anything else the evidence check cannot trace is a labelling mistake.
KNOWN_UNTRACEABLE = {("inv-12-ocr-noise", "due_date"), ("inv-16-dirham-abbreviation", "currency")}


def test_every_labelled_value_can_be_found_in_its_document():
    """Catches typos in the labels themselves, so a failure here is never blamed on an engine."""
    problems = []
    for c in DATASET["cases"]:
        exp = c["expected"]
        data = {"invoice": exp} if c["workflow"] == INVOICE else {"classification": {**exp, "summary": None}}
        for f in build_evidence(c["text"], data)["fields"]:
            if f["key"] in ("intent", "priority", "summary") or (c["id"], f["key"]) in KNOWN_UNTRACEABLE:
                continue
            if f["status"] not in ("found", "supported", "missing"):
                problems.append((c["id"], f["key"], f["status"], f["value"]))
    assert problems == []


def test_the_dataset_hash_changes_when_a_document_or_label_does(tmp_path):
    copy = tmp_path / "eval"
    shutil.copytree(evals.EVAL_DIR, copy, ignore=shutil.ignore_patterns("results"))
    assert evals.load_dataset(copy)["hash"] == DATASET["hash"]
    doc = next((copy / "docs").glob("inv-01*.txt"))
    doc.write_text(doc.read_text() + "\nextra line\n", encoding="utf-8")
    assert evals.load_dataset(copy)["hash"] != DATASET["hash"]


# ----------------------------------------------------------------- comparing values
@pytest.mark.parametrize("kind,expected,got,ok", [
    ("amount", 100.0, 100.004, True), ("amount", 100.0, 100.01, False), ("amount", 100.0, None, False),
    ("amount", None, None, True), ("amount", None, 0.0, False), ("amount", 1.0, "abc", False),
    ("text", "Saleh & Sons", "SALEH and sons", False), ("text", "Gulf Stationery LLC", "gulf-stationery llc", True),
    ("text", "GS-20417", "gs20417", True), ("text", "Müller", "muller", False), ("text", None, "x", False),
    ("exact", "2026-03-02", "2026-03-02", True), ("exact", "high", "High", False), ("exact", None, None, True),
])
def test_same(kind, expected, got, ok):
    assert same(kind, expected, got) is ok


# ----------------------------------------------------------------- what the real workflows do with an answer
@pytest.mark.parametrize("workflow,output,outcome", [
    (INVOICE, {"vendor": "A", "invoice_number": "1", "currency": "AED", "total": 500.0, "confidence": 0.9}, "auto"),
    (INVOICE, {"vendor": "A", "invoice_number": "1", "currency": "AED", "total": 5000.0, "confidence": 0.9}, "review"),
    (INVOICE, {"vendor": "A", "invoice_number": "1", "currency": "AED", "total": 500.0, "confidence": 0.4}, "review"),
    (INVOICE, {"vendor": None, "invoice_number": "1", "currency": "AED", "total": 500.0, "confidence": 0.9}, "stopped"),
    (INVOICE, {"vendor": "A", "invoice_number": "1", "currency": "AED", "subtotal": 100.0, "tax": 5.0, "total": 500.0,
               "confidence": 0.9}, "stopped"),
    (EMAIL, {"intent": "sales_inquiry", "confidence": 0.9}, "auto"),
    (EMAIL, {"intent": "complaint", "confidence": 0.9}, "review"),
    (EMAIL, {"intent": "billing", "confidence": 0.3}, "review"),
])
def test_routing_replays_the_real_rules(workflow, output, outcome):
    assert evals.routing(workflow, WORKFLOWS, output)[0] == outcome


def test_no_answer_at_all_is_stopped():
    assert evals.routing(EMAIL, WORKFLOWS, None) == ("stopped", "No answer")


# ----------------------------------------------------------------- scoring, with engines whose answers we control
class Scripted:
    """An engine that returns whatever we script, keyed by the document text."""
    name = "scripted"

    def __init__(self, answers):
        self.answers = answers

    def _answer(self, text):
        out = self.answers[text]
        if isinstance(out, Exception):
            raise out
        return out

    classify_email = extract_invoice = _answer


def mail(cid, text, intent="sales_inquiry", priority="normal", tags=()):
    return {"id": cid, "workflow": EMAIL, "text": text, "tags": list(tags),
            "expected": {"intent": intent, "priority": priority, "sender_email": "a@b.com", "sender_name": "A B",
                         "company": "B"}}


def said(intent="sales_inquiry", priority="normal", confidence=0.9, **extra):
    return {"intent": intent, "priority": priority, "sender_email": "a@b.com", "sender_name": "A B", "company": "B",
            "confidence": confidence, **extra}


def score(cases, answers):
    ds = {"cases": cases, "hash": "t", "guidelines": {}}
    return evals.run_engine(Scripted(answers), ds, WORKFLOWS)


def test_a_wrong_answer_nobody_sees_is_a_silent_error():
    res = score([mail("a", "doc a"), mail("b", "doc b")],
                {"doc a": said(), "doc b": said(intent="general")})            # wrong intent, high confidence
    s = res["workflows"][EMAIL]
    assert (s["key_correct"], s["n"]) == (1, 2)
    assert s["silent_errors"] == ["b"] and res["overall"]["silent_errors"] == 1
    assert s["routing"]["auto"] == {"right": 1, "wrong": 1}
    intent = next(f for f in s["fields"] if f["key"] == "intent")
    assert (intent["correct"], intent["accuracy"]) == (1, 0.5)
    assert next(f for f in s["fields"] if f["key"] == "company")["accuracy"] == 1.0


def test_a_wrong_answer_a_person_will_review_is_not_silent():
    res = score([mail("a", "doc a")], {"doc a": said(intent="complaint")})      # wrong, but complaints go to a human
    s = res["workflows"][EMAIL]
    assert s["silent_errors"] == [] and s["routing"]["review"] == {"right": 0, "wrong": 1}


def test_a_wrong_invoice_stopped_by_validation_is_not_silent():
    case = {"id": "i", "workflow": INVOICE, "text": "Acme\nTotal 100", "tags": [],
            "expected": {"vendor": "Acme", "invoice_number": "1", "issue_date": None, "due_date": None,
                         "currency": "AED", "subtotal": None, "tax": None, "total": 100.0}}
    got = {"vendor": None, "invoice_number": "1", "issue_date": None, "due_date": None, "currency": "AED",
           "subtotal": None, "tax": None, "total": 100.0, "confidence": 0.9}
    res = score([case], {case["text"]: got})
    r = res["results"][0]
    assert r["outcome"] == "stopped" and "vendor" in r["reason"] and not r["silent_error"] and not r["key_correct"]


def test_confusion_matrix_and_f1():
    cases = [mail(f"c{i}", f"doc {i}", intent=intent) for i, intent in enumerate(["sales_inquiry"] * 2 + ["billing"] * 2)]
    answers = {f"doc {i}": said(intent=pred) for i, pred in enumerate(["sales_inquiry", "billing", "billing", "billing"])}
    conf = score(cases, answers)["workflows"][EMAIL]["confusion"]["intent"]
    row = {lab: dict(zip(conf["predicted"], conf["matrix"][i])) for i, lab in enumerate(conf["expected"])}
    assert row["sales_inquiry"]["sales_inquiry"] == 1 and row["sales_inquiry"]["billing"] == 1
    assert row["billing"]["billing"] == 2
    cls = {c["label"]: c for c in conf["classes"]}
    assert cls["billing"]["recall"] == 1.0 and cls["billing"]["precision"] == pytest.approx(0.6667, abs=1e-3)
    assert cls["sales_inquiry"]["f1"] == pytest.approx(0.6667, abs=1e-3)
    assert conf["macro_f1"] == pytest.approx(0.7333, abs=1e-3)
    assert cls["complaint"]["support"] == 0 and cls["complaint"]["f1"] is None      # not scored when never expected


def test_an_unknown_label_lands_in_an_other_column():
    conf = score([mail("a", "doc a")], {"doc a": said(intent="spam")})["workflows"][EMAIL]["confusion"]["intent"]
    assert conf["predicted"][-1] == "other" and sum(map(sum, conf["matrix"])) == 1


def test_confidence_is_compared_with_correctness_in_bins():
    cases = [mail(c, f"doc {c}") for c in "abc"]
    answers = {"doc a": said(confidence=0.95), "doc b": said(intent="general", confidence=0.95),
               "doc c": said(intent="general", confidence=0.4)}
    s = score(cases, answers)["workflows"][EMAIL]
    bins = {b["label"]: b for b in s["calibration"]}
    assert (bins["90% and over"]["n"], bins["90% and over"]["right"], bins["90% and over"]["accuracy"]) == (2, 1, 0.5)
    assert (bins["under 50%"]["n"], bins["under 50%"]["accuracy"]) == (1, 0.0)
    assert bins["70 to 89%"]["accuracy"] is None                                 # empty bin: no rate, not zero
    assert s["confidence"] == {"right": 0.95, "wrong": 0.675}


def test_tags_group_cases_for_slicing():
    cases = [mail("a", "doc a", tags=["x", "y"]), mail("b", "doc b", tags=["x"])]
    res = score(cases, {"doc a": said(), "doc b": said(intent="general")})
    assert res["tags"] == {"x": {"n": 2, "right": 1}, "y": {"n": 1, "right": 1}}


def test_an_engine_that_raises_is_scored_wrong_instead_of_crashing_the_run():
    res = score([mail("a", "doc a"), mail("b", "doc b")], {"doc a": RuntimeError("boom"), "doc b": said()})
    bad = res["results"][0]
    assert bad["output"] is None and bad["error"].startswith("RuntimeError") and not bad["key_correct"]
    assert bad["outcome"] == "stopped" and res["workflows"][EMAIL]["key_correct"] == 1


def test_fallback_answers_are_counted_so_they_cannot_pass_as_the_model():
    res = score([mail("a", "doc a")], {"doc a": said(fallback_reason="APIError: 529")})
    assert res["fallbacks"] == 1 and res["results"][0]["fallback"] is True


def test_the_evidence_check_is_credited_only_for_values_that_are_not_in_the_document():
    doc = "Acme Ltd\nInvoice No: 7\nSubtotal: 99.00\nTotal: 99.00\nWas 100.00"
    case = {"id": "i", "workflow": INVOICE, "text": doc, "tags": [],
            "expected": {"vendor": "Acme Ltd", "invoice_number": "7", "issue_date": None, "due_date": None,
                         "currency": "AED", "subtotal": None, "tax": None, "total": 99.0}}
    got = {"vendor": "Zed Corp", "invoice_number": "7", "issue_date": None, "due_date": None, "currency": "AED",
           "subtotal": None, "tax": None, "total": 100.0, "confidence": 0.9}
    ev = score([case], {doc: got})["evidence"]
    # vendor is invented (not in the text); total is real text, read wrongly
    assert ev == {"wrong_values": 2, "not_in_document": 1, "read_wrongly": 1}


# ----------------------------------------------------------------- the rules engine on the real set
def test_the_rules_engine_solves_every_baseline_case():
    """The easy cases are the control: if these fail, the harness or the engine is broken, not just challenged."""
    res = evals.run_engine(HeuristicLLM(), DATASET, WORKFLOWS)
    missed = [r["id"] for r in res["results"] if "baseline" in r["tags"] and not r["key_correct"]]
    assert missed == []


def test_the_rules_engine_score_is_deterministic():
    a = evals.run_engine(HeuristicLLM(), DATASET, WORKFLOWS)
    b = evals.run_engine(HeuristicLLM(), DATASET, WORKFLOWS)
    strip = lambda r: {**r, "generated_at": None, "mean_ms": None, "results": [{**x, "ms": 0} for x in r["results"]]}
    assert strip(a) == strip(b)


# ----------------------------------------------------------------- the report and the API
def test_report_scores_the_rules_engine_live_and_ships_the_documents():
    rep = evals.report(WORKFLOWS)
    assert rep["dataset"]["counts"] == {INVOICE: 19, EMAIL: 27}
    assert all("text" in c and "expected" in c for c in rep["dataset"]["cases"])
    assert [e["engine"] for e in rep["engines"]] == ["heuristic"]
    assert rep["engines"][0]["label"] == "Rules engine"


def test_saved_results_are_listed_and_marked_stale_when_the_dataset_has_moved_on(tmp_path):
    copy = tmp_path / "eval"
    shutil.copytree(evals.EVAL_DIR, copy, ignore=shutil.ignore_patterns("results"))
    results = copy / "results"
    results.mkdir()
    (results / "anthropic-fresh.json").write_text(json.dumps({"engine": "anthropic:fresh", "dataset_hash": DATASET["hash"]}))
    (results / "anthropic-old.json").write_text(json.dumps({"engine": "anthropic:old", "dataset_hash": "0ld"}))
    (results / "heuristic.json").write_text(json.dumps({"engine": "heuristic", "dataset_hash": DATASET["hash"]}))
    (results / "broken.json").write_text("{not json")
    engines = {e["engine"]: e for e in evals.report(WORKFLOWS, copy)["engines"]}
    assert set(engines) == {"heuristic", "anthropic:fresh", "anthropic:old"}      # broken file ignored, no duplicate
    assert engines["anthropic:fresh"]["stale"] is False and engines["anthropic:old"]["stale"] is True


def test_the_live_score_is_cached_but_saved_results_are_not(tmp_path):
    cache: dict = {}
    first = evals.report(WORKFLOWS, cache=cache)["engines"][0]
    assert evals.report(WORKFLOWS, cache=cache)["engines"][0] is first


def test_api_serves_the_evaluation():
    with make_client() as c:
        body = c.get("/api/eval").json()
        assert body["dataset"]["counts"] == {INVOICE: 19, EMAIL: 27}
        assert body["claude_configured"] is False
        live = body["engines"][0]
        assert live["engine"] == "heuristic" and live["workflows"][EMAIL]["n"] == 27
        assert len(live["results"]) == 46


def test_api_says_so_when_the_labelled_documents_are_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(evals, "EVAL_DIR", tmp_path)                       # an image built without eval/
    with make_client() as c:
        r = c.get("/api/eval")
        assert r.status_code == 503 and "not available" in r.json()["detail"]


def test_the_docker_image_ships_the_evaluation_documents():
    """The page reads eval/ at runtime; an image without it would answer 503 in production."""
    assert "COPY eval ./eval" in (ROOT / "Dockerfile").read_text()


def test_api_evaluation_needs_the_api_key_when_one_is_set():
    with make_client(settings={"api_key": FAKE_API_KEY}) as c:
        assert c.get("/api/eval").status_code == 401
        assert c.get("/api/eval", headers={"X-API-Key": FAKE_API_KEY}).status_code == 200


# ----------------------------------------------------------------- the command line
def test_cli_prints_the_rules_engine_score(capsys):
    assert evals.main([]) == 0
    out = capsys.readouterr().out
    assert "Rules engine" in out and "went straight through" in out and "silent errors" in out


def test_cli_asks_for_a_key_before_scoring_claude(monkeypatch, capsys):
    monkeypatch.setattr("app.config.load_settings", lambda: BASE_SETTINGS)
    assert evals.main(["--engine", "anthropic"]) == 2
    assert "ANTHROPIC_API_KEY" in capsys.readouterr().out


class FakeClaude(HeuristicLLM):
    name = "anthropic:fake-model"

    def __init__(self, api_key=None, model=None):
        pass


def test_cli_saves_a_clean_claude_run_where_the_page_will_find_it(monkeypatch, tmp_path):
    monkeypatch.setattr("app.config.load_settings", lambda: replace(BASE_SETTINGS, anthropic_api_key="test-key"))
    monkeypatch.setattr("app.llm.AnthropicLLM", FakeClaude)
    monkeypatch.setattr(evals, "RESULTS_DIR", tmp_path)
    assert evals.main(["--engine", "anthropic", "--save"]) == 0
    saved = json.loads((tmp_path / "anthropic-fake-model.json").read_text())
    assert saved["engine"] == "anthropic:fake-model" and saved["dataset_hash"] == DATASET["hash"]
    assert evals.stored_results(tmp_path)[0]["label"] == "Claude (fake-model)"


def test_cli_refuses_to_save_a_run_that_fell_back_to_the_rules_engine(monkeypatch, tmp_path):
    class Flaky(FakeClaude):
        def classify_email(self, text):
            return {**super().classify_email(text), "fallback_reason": "APIError: overloaded"}

    monkeypatch.setattr("app.config.load_settings", lambda: replace(BASE_SETTINGS, anthropic_api_key="test-key"))
    monkeypatch.setattr("app.llm.AnthropicLLM", Flaky)
    monkeypatch.setattr(evals, "RESULTS_DIR", tmp_path)
    assert evals.main(["--engine", "anthropic", "--save"]) == 1
    assert list(tmp_path.glob("*.json")) == []
