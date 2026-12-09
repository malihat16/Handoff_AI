# The evaluation set

46 invented documents (19 invoices, 27 emails) with answers written by hand. No real people or companies appear in them.
The AI evaluation page and `python -m app.evals` score an engine against these answers.

```
eval/
  labels.json   the correct answers, the labelling rules and each document's tags
  docs/         the documents, as plain text, exactly as the app would receive them
  results/      saved scores for Claude (the rules engine is scored live, so it is not saved)
```

## Running it

```bash
python -m app.evals                                                   # the built-in rules engine, no key needed
ANTHROPIC_API_KEY=your-key python -m app.evals --engine anthropic --save      # Claude: one API call per document
ANTHROPIC_API_KEY=your-key python -m app.evals --engine anthropic --model claude-haiku-5-5 --save   # another model
```

`--save` writes `eval/results/<engine>.json`, which the AI evaluation page then shows next to the rules engine. A run in which any
answer fell back to the rules engine (an API error) is not saved, because it would not be a clean score of the model.
Commit a result to keep it; it is tied to the version of the documents it was scored on, and the page marks it out of date
when the documents change.

## How an answer is scored

- **Per field.** Amounts match to the cent. Names and companies match ignoring case and punctuation. Dates, currencies, intents and
  priorities must match exactly. A field the document does not print is `null`, and answering with a value is wrong (a due date
  worked out from "Net 30" counts as an invention).
- **Key fields.** The ones the workflow acts on: for invoices the vendor, invoice number, currency and total; for emails the intent,
  priority and sender address. A document is "right" when all of its key fields are right.
- **Routing.** Each answer is replayed through the app's real checks and approval rules (`invoice_problem`, `require_approval`
  conditions from `workflows.json`). A wrong answer is then either *stopped by a check*, *sent to a person*, or it *went straight
  through*. The last kind is a **silent error**: nobody looked at it.
- **Evidence.** Every wrong value is run through the evidence check (`app/evidence.py`). It flags values that are not in the document at
  all; it cannot flag real text that was read wrongly. The app sends an invoice with such a value to a person, so the replay counts it as
  sent to a person, not as a silent error. The page shows both counts.
- **Confidence.** Right answers are compared with wrong ones by the confidence the engine reported.

## What the tags mean

Each document was written to cause one kind of trouble, such as a European number format (`1.234,50`), a line starting with "Total" that
is not the total, OCR noise, an email that says "no complaint" while asking for a quote, instructions hidden in the document, an email
that is not in English, or a thread whose quoted history contains angry words. `baseline` documents are straightforward and act as
a control: an engine that fails them is broken, not challenged.

## Adding documents

1. Put the text in `docs/<id>.txt`.
2. Add an entry to `labels.json` with the same fields as its neighbours (`expected` needs every field of its workflow).
3. Run `pytest tests/test_evals.py`. It checks that every labelled value can be found in its document, so a typo in a label is
   caught before it is blamed on an engine.
4. Re-run Claude with `--save`; earlier results are marked out of date.

If you improve the rules engine, do it against cases that are not in this set, or write new ones afterwards. An engine tuned on the
same documents it is scored on will look better than it is.

## What this cannot tell you

The set is small and was written by one person, so one case moves a percentage by two points and the labels reflect one person's
judgement. It is deliberately hard, so the absolute scores are lower than on everyday mail; read them as a comparison between engines and
a map of weak spots, not as a forecast. It says nothing about real documents until real documents are added to it.
