"""Unit tests for the Reconciler's deterministic checks (no LLM, no DB).   pytest -q tests/"""
from ledgerguard.checks import rate_on, reconcile, terms_on
from ledgerguard.checks import to_date as d

from tests.factories import extraction, terms


def names(findings, severities=("low", "medium", "high")):
    return sorted(f.check_name for f in findings if f.severity in severities)


def line(sku="PAP", ordered=50, received=50, qty=None, price=24.0, disc=0.0, **kw):
    return dict(sku=sku, ordered=ordered, received=received, qty=received if qty is None else qty, price=price,
                disc=disc, **kw)


# ---------------------------------------------------------------- dated contract lookups
def test_rate_and_terms_follow_po_date():
    T = terms()
    assert rate_on(T, "TON", d("2026-06-30")).unit_price == 58.5
    assert rate_on(T, "TON", d("2026-07-01")).unit_price == 52.65      # amendment applies from its date
    assert rate_on(T, "PAP", d("2026-09-01")).unit_price == 24.0       # unchanged SKU keeps base price
    assert terms_on(T, d("2026-03-01")).days == 30
    assert terms_on(T, d("2026-08-01")).days == 45
    assert rate_on(T, "NOPE", d("2026-03-01")) is None


# ---------------------------------------------------------------- clean
def test_clean_invoice_has_no_findings():
    x = extraction([line(), line("TON", 20, 20, price=58.5)])
    assert names(reconcile(x, terms())) == []


def test_clean_after_amendment_uses_new_price_and_terms():
    x = extraction([line("TON", 20, 20, price=52.65)], po_date="2026-08-01", inv_date="2026-08-10", terms_days=45)
    assert names(reconcile(x, terms())) == []


# ---------------------------------------------------------------- seeded problem types
def test_quantity_billed_above_received():
    f = reconcile(extraction([line(ordered=50, received=45, qty=50)]), terms())
    q = [x for x in f if x.check_name == "quantity"]
    assert len(q) == 1 and q[0].expected == "45" and q[0].actual == "50"
    assert q[0].amount_impact == 5 * 24.0
    assert {e.doc for e in q[0].evidence} == {"invoice", "goods_receipt"}


def test_unit_price_overbilling():
    f = reconcile(extraction([line(price=26.5, po_price=24.0)]), terms())
    assert names(f) == ["unit_price"]
    assert f[0].severity == "high" and f[0].amount_impact == round(2.5 * 50, 2)


def test_underbilling_is_low_severity():
    f = reconcile(extraction([line(price=23.0)]), terms())
    assert [(x.check_name, x.severity) for x in f] == [("unit_price", "low")]


def test_rate_validity_superseded_price_after_amendment():
    x = extraction([line("TON", 20, 20, price=58.5)], po_date="2026-08-01", inv_date="2026-08-10", terms_days=45)
    f = reconcile(x, terms())
    assert names(f) == ["rate_validity"]
    assert f[0].expected == "52.65" and f[0].actual == "58.50"
    assert {e.doc for e in f[0].evidence} == {"invoice", "C-VX", "C-VX-A1"}


def test_old_price_before_amendment_is_fine():
    x = extraction([line("TON", 20, 20, price=58.5)], po_date="2026-06-30", inv_date="2026-07-05")
    assert names(reconcile(x, terms())) == []                   # PO date decides, not invoice date


def test_missed_volume_discount():
    f = reconcile(extraction([line(ordered=120, received=120, disc=0.0)]), terms())
    assert names(f) == ["volume_discount"]
    assert f[0].amount_impact == round(120 * 24.0 * 0.05, 2)


def test_discount_applied_correctly_at_threshold():
    assert names(reconcile(extraction([line(ordered=100, received=100, disc=5.0)]), terms())) == []


def test_wrong_payment_terms():
    f = reconcile(extraction([line()], terms_days=60), terms())
    assert names(f) == ["payment_terms"] and f[0].expected == "Net 30" and f[0].actual == "Net 60"


def test_amended_payment_terms_required_after_amendment():
    x = extraction([line()], po_date="2026-08-01", inv_date="2026-08-10", terms_days=30)
    assert names(reconcile(x, terms())) == ["payment_terms"]


# ---------------------------------------------------------------- extra integrity checks
def test_arithmetic_errors():
    x = extraction([line(line_total=1300.0)], total=1300.0)
    assert names(reconcile(x, terms())) == ["line_arithmetic"]
    x = extraction([line()], total=9999.0)
    assert names(reconcile(x, terms())) == ["total_arithmetic"]


def test_due_date_inconsistent():
    assert names(reconcile(extraction([line()], due="2026-05-01"), terms())) == ["due_date"]


def test_unordered_and_unknown_sku():
    x = extraction([line()])
    x.invoice.lines.append(x.invoice.lines[0].model_copy(update={"sku": "XYZ", "line_total": 0.0,
                                                                  "quantity": 0}))
    f = reconcile(x, terms())
    assert "unordered_item" in names(f) and "unit_price" in names(f)


def test_po_reference_mismatch():
    x = extraction([line()])
    x.invoice.po_reference.value = "PO-999"
    assert names(reconcile(x, terms())) == ["references"]


def test_po_outside_contract_term():
    x = extraction([line()], po_date="2027-02-01", inv_date="2027-02-05")
    assert "contract_term" in names(reconcile(x, terms()))
