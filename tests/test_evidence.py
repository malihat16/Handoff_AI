"""Evidence: where each extracted value comes from in the source document."""
import pytest

from conftest import make_client, sample, submit
from app.evidence import build_evidence, find_amount, find_date, find_text
from app.llm import HeuristicLLM

INVOICE = sample("invoices", "02_cloud_hosting.txt")


def evidence(text, **invoice):
    return build_evidence(text, {"invoice": invoice})


def by_key(ev):
    return {f["key"]: f for f in ev["fields"]}


def quoted(text, field):
    return [text[a:b] for a, b in field["spans"]]


# ----------------------------------------------------------------- invoices
def test_every_value_the_rules_engine_extracts_is_found_in_its_source():
    for name in ("01_office_supplies.txt", "02_cloud_hosting.txt", "05_usd_software.txt"):
        text = sample("invoices", name)
        ev = build_evidence(text, {"invoice": HeuristicLLM().extract_invoice(text)})
        assert ev["counts"]["not_found"] == 0, name
        for f in ev["fields"]:
            if f["status"] == "found":
                assert f["spans"], (name, f["key"])


def test_spans_point_at_the_exact_text_that_supports_each_value():
    ev = build_evidence(INVOICE, {"invoice": HeuristicLLM().extract_invoice(INVOICE)})
    f = by_key(ev)
    assert quoted(INVOICE, f["vendor"]) == ["Skyline Cloud Hosting FZ-LLC"]
    assert quoted(INVOICE, f["invoice_number"]) == ["SCH-2026-0917"]
    assert quoted(INVOICE, f["issue_date"]) == ["17 September 2026"]
    assert quoted(INVOICE, f["total"]) == ["12,600.00"]
    assert quoted(INVOICE, f["tax"]) == ["600.00"]


def test_a_value_that_is_not_in_the_document_is_flagged_not_hidden():
    """The point of the feature: a plausible but invented value must stand out."""
    ev = evidence(INVOICE, vendor="Acme Corporation", invoice_number="INV-99999", issue_date="2026-01-01",
                  due_date=None, currency="AED", subtotal=12000.0, tax=600.0, total=13999.0)
    f = by_key(ev)
    assert f["vendor"]["status"] == "not_found"
    assert f["invoice_number"]["status"] == "not_found"
    assert f["issue_date"]["status"] == "not_found"
    assert f["total"]["status"] == "not_found" and f["total"]["spans"] == []
    assert f["subtotal"]["status"] == "found"
    assert f["due_date"]["status"] == "missing"
    assert ev["counts"]["not_found"] == 4 and ev["counts"]["missing"] == 1


def test_matching_ignores_case_spacing_and_punctuation():
    text = "Billed by SKYLINE CLOUD HOSTING FZ LLC today"
    assert find_text(text, "Skyline Cloud Hosting FZ-LLC") == [(10, 38)]


def test_names_with_accents_are_found_like_any_other():
    text = "Müller & Söhne Maschinenbau GmbH\nInvoice No: 1"
    assert find_text(text, "Müller & Söhne Maschinenbau GmbH") == [(0, 32)]
    assert find_text("Café Zürich AG", "Zürich") == [(5, 11)]
    assert find_text("Zürichsee", "Zürich") == []        # still a whole word


def test_a_currency_written_as_an_abbreviation_is_inferred_not_flagged():
    text = "Brake pads Dhs 900.00\nTotal: Dhs 900.00"
    f = by_key(evidence(text, vendor="X", currency="AED", total=900.0))
    assert f["currency"]["status"] == "inferred"
    assert f["total"]["status"] == "found"


def test_an_identifier_is_not_found_inside_a_longer_one():
    text = "Ref INV-1234-B and INV-1234"
    assert find_text(text, "INV-1234") == [(19, 27)]
    assert find_text("Ref X-INV-1234", "INV-1234") == []


def test_amounts_are_not_matched_inside_identifiers_or_dates():
    text = "Invoice SCH-2026-0917 dated 2026-09-17, total 2026.00"
    spans = find_amount(text, 2026.0)
    assert [text[a:b] for a, b in spans] == ["2026.00"]


def test_amounts_are_found_in_european_notation_too():
    text = "Subtotal: EUR 8.550,00\nVAT 19%: EUR 1.624,50\nTotal: EUR 10.174,50\nShipping EUR 150,00"
    for value, written in ((8550.0, "8.550,00"), (1624.5, "1.624,50"), (10174.5, "10.174,50"), (150.0, "150,00")):
        assert [text[a:b] for a, b in find_amount(text, value)] == [written]
    # a US-notation figure is not misread as a European one
    assert find_amount("Total: 12,600.00", 12.6) == []
    assert find_amount("Total: 12,600.00", 12600.0) == [(7, 16)]
    assert find_amount("Total: 10.174,50", 10.1745) == []


def test_an_amount_is_not_cut_out_of_a_longer_number():
    assert find_amount("Ref 12,600.00AED", 12600.0) == []
    assert find_amount("Paid 1,200.5 and 1,200", 1200.0) == [(17, 22)]


def test_ordinal_dates_are_recognised():
    text = "Dated: 5th October 2026, due October 19th, 2026, ref 5th of October 2026"
    spans = find_date(text, "2026-10-05")
    assert [text[a:b] for a, b in spans] == ["5th October 2026", "5th of October 2026"]
    assert [text[a:b] for a, b in find_date(text, "2026-10-19")] == ["October 19th, 2026"]


def test_company_names_with_an_ampersand_are_found():
    text = "Regards\nKarim\nCompany: Saleh & Sons"
    assert find_text(text, "Saleh & Sons", strict=True) == [(23, 35)]
    assert find_text("mail saleh.sons@x.com", "Saleh Sons", strict=True) == []


def test_a_repeated_amount_is_pinned_to_the_line_that_labels_it():
    text = "Subtotal: 100.00\nVAT: 5.00\nTotal: 105.00\nPaid so far: 100.00"
    sub = find_amount(text, 100.0, "subtotal")
    assert [text[a:b] for a, b in sub] == ["100.00"] and text[:sub[0][0]].endswith("Subtotal: ")
    total = find_amount(text, 105.0, "total")
    assert len(total) == 1


def test_total_does_not_latch_onto_the_subtotal_line():
    text = "Subtotal: 500.00\nTotal: 500.00"
    (a, b), = find_amount(text, 500.0, "total")
    assert text[:a].endswith("Total: ") and not text[:a].endswith("Subtotal: ")


def test_dates_match_whatever_format_the_document_used():
    text = "Issued 05/10/2026 and again 5 October 2026"
    spans = find_date(text, "2026-10-05")
    assert [text[a:b] for a, b in spans] == ["05/10/2026", "5 October 2026"]


def test_totals_that_do_not_add_up_are_called_out():
    text = sample("invoices", "04_bad_totals.txt")
    ev = build_evidence(text, {"invoice": HeuristicLLM().extract_invoice(text)})
    (check,) = ev["checks"]
    assert check["ok"] is False and "1,500.00" in check["note"]
    assert check["name"] == "Totals don't add up"
    good = build_evidence(INVOICE, {"invoice": HeuristicLLM().extract_invoice(INVOICE)})
    assert good["checks"][0]["ok"] is True and good["checks"][0]["name"] == "Totals add up"


def test_arithmetic_on_amounts_that_are_not_in_the_document_is_not_a_reassurance():
    """0 + 50 = 50 adds up, but those numbers were never in the invoice (a misread 10.174,50)."""
    ev = evidence(INVOICE, vendor="Skyline Cloud Hosting FZ-LLC", subtotal=0.0, tax=50.0, total=50.0)
    (check,) = ev["checks"]
    assert check["ok"] is False and check["name"] == "Totals not checked"
    assert "Subtotal, Tax and Total are not in the document" in check["note"]
    one = evidence(INVOICE, vendor="Skyline Cloud Hosting FZ-LLC", subtotal=12000.0, tax=600.0, total=12345.0)
    assert one["checks"][0]["name"] == "Totals not checked" and "Total is not in the document" in one["checks"][0]["note"]


def test_no_arithmetic_check_when_a_figure_is_missing():
    ev = evidence(INVOICE, vendor="Skyline Cloud Hosting FZ-LLC", subtotal=None, tax=600.0, total=12600.0)
    assert ev["checks"] == []


def test_a_non_numeric_amount_is_flagged_instead_of_crashing():
    ev = evidence(INVOICE, total="twelve thousand")
    assert by_key(ev)["total"]["status"] == "not_found"


def test_offsets_are_in_utf16_units_so_the_browser_highlights_the_right_text():
    text = "Invoice 🧾🧾 from Acme Ltd total 10.00"
    ev = evidence(text, vendor="Acme Ltd", total=10.0)
    f = by_key(ev)["vendor"]["spans"][0]
    utf16 = text.encode("utf-16-le")
    assert utf16[f[0] * 2:f[1] * 2].decode("utf-16-le") == "Acme Ltd"


def test_nothing_extracted_means_no_evidence():
    assert build_evidence("hello", {}) is None


# ----------------------------------------------------------------- emails
def email_ev(name):
    text = sample("emails", name)
    return text, by_key(build_evidence(text, {"classification": HeuristicLLM().classify_email(text)}))


def test_email_intent_is_backed_by_wording_in_the_message():
    text, f = email_ev("02_support_urgent.txt")
    assert f["intent"]["status"] == "supported"
    assert {w.lower() for w in quoted(text, f["intent"])} >= {"not working"}
    assert f["priority"]["status"] == "supported"
    assert "URGENT" in quoted(text, f["priority"])


def test_a_sender_name_is_not_found_inside_the_email_address():
    """'Rania Khalil' must be located in the signature, not inside rania.khalil@..."""
    text, f = email_ev("03_complaint.txt")
    spans = quoted(text, f["sender_name"])
    assert spans and all(s == "Rania Khalil" for s in spans)


def test_a_name_that_only_exists_as_an_address_is_marked_inferred():
    text = "Hi,\nplease call me back.\nfrom: jdoe@acme.com"
    ev = build_evidence(text, {"classification": {
        "intent": "other", "priority": "normal", "summary": "Call back", "sender_name": "J Doe",
        "sender_email": "jdoe@acme.com", "company": "Acme"}})
    f = by_key(ev)
    assert f["sender_name"]["status"] == "inferred"
    assert f["company"]["status"] == "inferred"
    assert f["sender_email"]["status"] == "found"


def test_an_email_address_that_is_not_in_the_message_is_flagged():
    ev = build_evidence("Hello there", {"classification": {
        "intent": "other", "priority": "normal", "summary": "Hello", "sender_email": "ceo@bigcorp.com"}})
    assert by_key(ev)["sender_email"]["status"] == "not_found"


# ----------------------------------------------------------------- API
def test_run_detail_includes_evidence_whose_spans_index_the_original_text():
    with make_client() as c:
        run = submit(c, "invoice_to_approval", INVOICE)["run"]
        detail = c.get(f"/api/runs/{run['id']}").json()
        ev = detail["evidence"]
        assert ev["kind"] == "invoice"
        total = next(f for f in ev["fields"] if f["key"] == "total")
        a, b = total["spans"][0]
        assert detail["input_text"][a:b] == "12,600.00"
        # the list endpoint stays light
        assert "evidence" not in c.get("/api/runs").json()[0]


def test_email_runs_get_email_evidence():
    with make_client() as c:
        run = submit(c, "email_to_crm", sample("emails", "01_sales_inquiry.txt"))["run"]
        ev = c.get(f"/api/runs/{run['id']}").json()["evidence"]
        assert ev["kind"] == "email" and {f["key"] for f in ev["fields"]} >= {"intent", "sender_email"}


@pytest.mark.parametrize("name", ["01_sales_inquiry.txt", "03_complaint.txt", "05_billing_refund.txt"])
def test_spans_never_run_past_the_text(name):
    text = sample("emails", name)
    ev = build_evidence(text, {"classification": HeuristicLLM().classify_email(text)})
    for f in ev["fields"]:
        for a, b in f["spans"]:
            assert 0 <= a < b <= len(text)
