"""Measuring the AI: score an extraction engine against a hand-labelled set of documents.

The question this answers is not only "how often is it right?" but "when it is wrong, does a person find out?".
Each answer is therefore replayed through the app's own validation and approval rules, so every wrong answer
lands in one of three buckets: stopped by a check, sent to a person, or went straight through (a silent error).

    python -m app.evals                              # score the built-in rules engine
    python -m app.evals --engine anthropic --save    # score Claude (needs ANTHROPIC_API_KEY) and keep the result
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .evidence import build_evidence
from .llm import INTENTS, PRIORITIES, HeuristicLLM
from .steps import _condition_hit, invoice_problem

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = ROOT / "eval"
RESULTS_DIR = EVAL_DIR / "results"

EMAIL, INVOICE = "email_to_crm", "invoice_to_approval"
# (key, label, how to compare)
FIELDS: dict[str, list[tuple[str, str, str]]] = {
    EMAIL: [("intent", "Intent", "exact"), ("priority", "Priority", "exact"), ("sender_email", "Email address", "text"),
            ("sender_name", "Sender name", "text"), ("company", "Company", "text")],
    INVOICE: [("vendor", "Vendor", "text"), ("invoice_number", "Invoice number", "text"), ("issue_date", "Issue date", "exact"),
              ("due_date", "Due date", "exact"), ("currency", "Currency", "exact"), ("subtotal", "Subtotal", "amount"),
              ("tax", "Tax", "amount"), ("total", "Total", "amount")],
}
# The fields the workflow acts on: a wrong one is a real error, not a cosmetic one.
KEY_FIELDS = {EMAIL: ("intent", "priority", "sender_email"), INVOICE: ("vendor", "invoice_number", "currency", "total")}
OUTPUT_KEY = {EMAIL: "classification", INVOICE: "invoice"}
BINS = [(0.0, 0.5, "under 50%"), (0.5, 0.7, "50 to 69%"), (0.7, 0.9, "70 to 89%"), (0.9, 1.01, "90% and over")]
OUTCOMES = ("stopped", "review", "auto")


# --------------------------------------------------------------------------- dataset
def load_dataset(directory: Path | None = None) -> dict[str, Any]:
    directory = directory or EVAL_DIR
    raw = (directory / "labels.json").read_bytes()
    labels = json.loads(raw)
    digest = hashlib.sha256(raw)
    cases = []
    for c in labels["cases"]:
        doc = (directory / c["file"]).read_bytes()
        digest.update(doc)
        cases.append({"id": c["id"], "workflow": c["workflow"], "tags": c.get("tags", []), "expected": c["expected"],
                      "text": doc.decode("utf-8")})
    return {"cases": cases, "guidelines": labels.get("guidelines", {}), "hash": digest.hexdigest()[:12]}


# --------------------------------------------------------------------------- comparing values
def _alnum(value: Any) -> str:
    return re.sub(r"[\W_]+", "", str(value)).casefold()


def same(kind: str, expected: Any, got: Any) -> bool:
    if expected is None or got is None:
        return expected is None and got is None
    if kind == "amount":
        try:
            return abs(float(expected) - float(got)) < 0.005
        except (TypeError, ValueError):
            return False
    if kind == "text":
        return _alnum(expected) == _alnum(got)
    return str(expected) == str(got)


def routing(workflow: str, workflows: dict, output: dict | None) -> tuple[str, str | None]:
    """What the real workflow would do with this answer: stopped, review (a person decides) or auto."""
    if output is None:
        return "stopped", "No answer"
    if workflow == INVOICE:
        problem = invoice_problem(output)
        if problem:
            return "stopped", problem
    step = next((s for s in workflows.get(workflow, {}).get("steps", []) if s.get("step") == "require_approval"), None)
    data = {OUTPUT_KEY[workflow]: output}
    for cond in (step or {}).get("params", {}).get("conditions", []):
        hit = _condition_hit(cond, data)
        if hit:
            return "review", hit
    return "auto", None


# --------------------------------------------------------------------------- running an engine
def run_case(llm: Any, case: dict, workflows: dict) -> dict[str, Any]:
    wf, expected = case["workflow"], case["expected"]
    started = time.perf_counter()
    error = None
    try:
        output = llm.classify_email(case["text"]) if wf == EMAIL else llm.extract_invoice(case["text"])
    except Exception as exc:                                   # an engine that raises is a wrong answer, not a crash
        output, error = None, f"{type(exc).__name__}: {exc}"[:200]
    ms = round((time.perf_counter() - started) * 1000)

    fields = {key: same(kind, expected.get(key), (output or {}).get(key)) for key, _, kind in FIELDS[wf]}
    key_ok = all(fields[k] for k in KEY_FIELDS[wf])
    outcome, reason = routing(wf, workflows, output)

    flagged: list[str] = []          # wrong values that are not even in the document
    if output is not None:
        evidence = build_evidence(case["text"], {OUTPUT_KEY[wf]: output})
        flagged = [f["key"] for f in (evidence or {}).get("fields", []) if f["status"] == "not_found"]
    return {
        "id": case["id"], "workflow": wf, "tags": case["tags"], "expected": expected,
        "output": None if output is None else {k: output.get(k) for k, _, _ in FIELDS[wf]},
        "confidence": None if output is None else output.get("confidence"),
        "fields": fields, "all_correct": all(fields.values()), "key_correct": key_ok,
        "outcome": outcome, "reason": reason, "silent_error": (not key_ok) and outcome == "auto",
        "not_in_document": flagged,
        "fallback": bool(output and output.get("fallback_reason")), "error": error or (output or {}).get("fallback_reason"),
        "ms": ms,
    }


def _rate(n: int, d: int) -> float | None:
    return None if d == 0 else round(n / d, 4)


def _confusion(rs: list[dict], key: str, labels: tuple[str, ...]) -> dict[str, Any]:
    cols = list(labels)
    if any(((r["output"] or {}).get(key) not in labels) for r in rs):
        cols.append("other")
    matrix = [[0] * len(cols) for _ in labels]
    for r in rs:
        exp, got = r["expected"].get(key), (r["output"] or {}).get(key)
        if exp in labels:
            matrix[labels.index(exp)][cols.index(got) if got in cols else len(cols) - 1] += 1
    classes = []
    for i, label in enumerate(labels):
        tp = matrix[i][i]
        support = sum(matrix[i])
        predicted = sum(row[i] for row in matrix)
        precision, recall = _rate(tp, predicted), _rate(tp, support)
        f1 = None if not precision or not recall else round(2 * precision * recall / (precision + recall), 4)
        classes.append({"label": label, "support": support, "precision": precision, "recall": recall,
                        "f1": f1 if support else None})
    scored = [c["f1"] if c["f1"] is not None else 0.0 for c in classes if c["support"]]
    return {"expected": list(labels), "predicted": cols, "matrix": matrix, "classes": classes,
            "macro_f1": round(sum(scored) / len(scored), 4) if scored else None}


def _calibration(rs: list[dict]) -> list[dict]:
    out = []
    for lo, hi, label in BINS:
        inside = [r for r in rs if r["confidence"] is not None and lo <= r["confidence"] < hi]
        right = sum(r["key_correct"] for r in inside)
        out.append({"label": label, "n": len(inside), "right": right, "accuracy": _rate(right, len(inside))})
    return out


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 3) if values else None


def summarize(results: list[dict], workflow: str) -> dict[str, Any]:
    rs = [r for r in results if r["workflow"] == workflow]
    n = len(rs)
    wrong = [r for r in rs if not r["key_correct"]]
    summary: dict[str, Any] = {
        "n": n,
        "fields": [{"key": key, "label": label, "key_field": key in KEY_FIELDS[workflow], "n": n,
                    "correct": sum(r["fields"][key] for r in rs),
                    "accuracy": _rate(sum(r["fields"][key] for r in rs), n)} for key, label, _ in FIELDS[workflow]],
        "key_fields": list(KEY_FIELDS[workflow]),
        "key_correct": n - len(wrong), "key_accuracy": _rate(n - len(wrong), n),
        "all_correct": sum(r["all_correct"] for r in rs),
        # where each case ended up, split by whether the key fields were right
        "routing": {o: {"right": sum(r["key_correct"] for r in rs if r["outcome"] == o),
                        "wrong": sum(not r["key_correct"] for r in rs if r["outcome"] == o)} for o in OUTCOMES},
        "silent_errors": [r["id"] for r in rs if r["silent_error"]],
        "confidence": {"right": _mean([r["confidence"] for r in rs if r["key_correct"] and r["confidence"] is not None]),
                       "wrong": _mean([r["confidence"] for r in wrong if r["confidence"] is not None])},
        "calibration": _calibration(rs),
        "confusion": None,
    }
    if workflow == EMAIL:
        summary["confusion"] = {"intent": _confusion(rs, "intent", INTENTS), "priority": _confusion(rs, "priority", PRIORITIES)}
    return summary


def run_engine(llm: Any, dataset: dict, workflows: dict, engine_label: str | None = None) -> dict[str, Any]:
    results = [run_case(llm, c, workflows) for c in dataset["cases"]]
    cases = len(results)
    wrong_values = [(r, k) for r in results for k, ok in r["fields"].items() if not ok]
    invented = sum(k in r["not_in_document"] for r, k in wrong_values)
    tags: dict[str, dict[str, int]] = {}
    for r in results:
        for t in r["tags"]:
            slot = tags.setdefault(t, {"n": 0, "right": 0})
            slot["n"] += 1
            slot["right"] += r["key_correct"]
    name = getattr(llm, "name", "unknown")
    return {
        "engine": name,
        "label": "Rules engine" if name == "heuristic" else f"Claude ({name.split(':', 1)[-1]})",
        "dataset_hash": dataset["hash"],
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cases": cases,
        "workflows": {wf: summarize(results, wf) for wf in (INVOICE, EMAIL)},
        "overall": {"key_correct": sum(r["key_correct"] for r in results),
                    "key_accuracy": _rate(sum(r["key_correct"] for r in results), cases),
                    "silent_errors": sum(r["silent_error"] for r in results),
                    "wrong": sum(not r["key_correct"] for r in results)},
        # Does the evidence check catch the wrong values? Only those that are not in the document at all.
        "evidence": {"wrong_values": len(wrong_values), "not_in_document": invented,
                     "read_wrongly": len(wrong_values) - invented},
        "tags": tags,
        "fallbacks": sum(r["fallback"] for r in results),
        "mean_ms": round(sum(r["ms"] for r in results) / cases) if cases else None,
        "results": results,
    }


# --------------------------------------------------------------------------- stored results
def result_path(engine: str, directory: Path | None = None) -> Path:
    return (directory or RESULTS_DIR) / (re.sub(r"[^A-Za-z0-9.]+", "-", engine).strip("-") + ".json")


def stored_results(directory: Path | None = None) -> list[dict]:
    directory = directory or RESULTS_DIR
    out = []
    for path in sorted(directory.glob("*.json")) if directory.exists() else []:
        try:
            out.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue                                             # a broken file must not take the page down
    return out


def report(workflows: dict, directory: Path | None = None, cache: dict | None = None) -> dict[str, Any]:
    """Everything the Evaluation page needs: the dataset, the live rules-engine score, and any saved Claude runs.

    The rules engine is deterministic, so with a `cache` dict it is scored once per dataset version; saved
    results are always re-read, so a result saved while the app is running shows up without a restart."""
    directory = directory or EVAL_DIR
    dataset = load_dataset(directory)
    if cache is not None and cache.get("hash") == dataset["hash"]:
        live = cache["live"]
    else:
        live = run_engine(HeuristicLLM(), dataset, workflows)
        if cache is not None:
            cache.update(hash=dataset["hash"], live=live)
    saved = [r for r in stored_results(directory / "results") if r.get("engine") != "heuristic"]
    for r in saved:
        r["stale"] = r.get("dataset_hash") != dataset["hash"]
    counts = {wf: sum(c["workflow"] == wf for c in dataset["cases"]) for wf in (INVOICE, EMAIL)}
    return {
        "dataset": {"hash": dataset["hash"], "counts": counts, "guidelines": dataset["guidelines"],
                    "cases": [{k: c[k] for k in ("id", "workflow", "tags", "expected", "text")} for c in dataset["cases"]]},
        "engines": [live, *saved],
    }


# --------------------------------------------------------------------------- command line
def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


def print_summary(res: dict) -> None:
    print(f"\n{res['label']}  ({res['cases']} documents, dataset {res['dataset_hash']})")
    for wf, s in res["workflows"].items():
        print(f"\n  {wf}: key fields right in {s['key_correct']}/{s['n']} ({_pct(s['key_accuracy'])})  [{', '.join(s['key_fields'])}]")
        for f in s["fields"]:
            print(f"    {f['label']:<15} {f['correct']:>2}/{f['n']:<2} {_pct(f['accuracy']):>5}")
        r = s["routing"]
        print(f"    wrong answers:  stopped by a check {r['stopped']['wrong']},  sent to a person {r['review']['wrong']},  "
              f"went straight through {r['auto']['wrong']}")
        print(f"    mean confidence: right {s['confidence']['right']}  wrong {s['confidence']['wrong']}")
    o, e = res["overall"], res["evidence"]
    print(f"\n  silent errors: {o['silent_errors']} of {o['wrong']} wrong answers went straight through with nobody looking")
    print(f"  evidence check: {e['not_in_document']} of {e['wrong_values']} wrong values were not in the document; "
          f"{e['read_wrongly']} were real text read wrongly")
    if res["fallbacks"]:
        print(f"  WARNING: {res['fallbacks']} answers came from the rules-engine fallback, not the model")


def main(argv: list[str] | None = None) -> int:
    from .config import load_settings, load_workflows
    from .llm import AnthropicLLM

    parser = argparse.ArgumentParser(prog="python -m app.evals", description="Score an engine on the labelled documents.")
    parser.add_argument("--engine", choices=["heuristic", "anthropic"], default="heuristic")
    parser.add_argument("--model", help="Claude model id (default: LLM_MODEL from the environment)")
    parser.add_argument("--save", action="store_true", help="write the result to eval/results/ so the Evaluation page shows it")
    args = parser.parse_args(argv)

    settings = load_settings()
    workflows = load_workflows(settings.workflows_path)
    dataset = load_dataset()
    if args.engine == "anthropic":
        if not settings.anthropic_api_key:
            print("Set ANTHROPIC_API_KEY first. Scoring Claude makes one API call per document "
                  f"({len(dataset['cases'])} here).")
            return 2
        llm: Any = AnthropicLLM(api_key=settings.anthropic_api_key, model=args.model or settings.llm_model)
    else:
        llm = HeuristicLLM()
    res = run_engine(llm, dataset, workflows)
    print_summary(res)
    if args.save and args.engine == "heuristic":
        print("\nThe Evaluation page scores the rules engine live, so there is nothing to save for it.")
    elif args.save:
        if res["fallbacks"]:
            print("\nNot saved: some answers fell back to the rules engine (API errors), so this is not a clean score of the model.")
            return 1
        RESULTS_DIR.mkdir(parents=True, exist_ok=True)
        path = result_path(res["engine"])
        path.write_text(json.dumps(res, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"\nSaved {path.relative_to(ROOT) if path.is_relative_to(ROOT) else path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
