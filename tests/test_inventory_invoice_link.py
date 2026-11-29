"""Invoice-linked stock, Step 1 (plan claude/inventory-invoice-link-plan-2026-11-28.md; decisions L-D1 to L-D6, rulings
D-a to D-d and ruling 1 to 3, build clarifications 1 and 2). Real Postgres (METPRO_LEDGER_TEST_DB).

Switches: INVENTORY_ENABLED and INVENTORY_INVOICE_LINK_ENABLED. Both default OFF.
"""
import hashlib
import importlib
import os
import sys
from decimal import Decimal

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_pdf_medidas_m2 import client, db as _base_db, needs_db, _rows, NO_CHARGES  # noqa: E402
from test_inventory_p1 import _reset, H, post, get, ok, refused, mkitem, receipt  # noqa: E402
from test_ncf_phases import _on, _activate, _phase, _invoice_phase  # noqa: E402
from core import inventory as inv  # noqa: E402
from core.billing_errors import billing_error  # noqa: E402

LINK = "INVENTORY_INVOICE_LINK_ENABLED"
D = Decimal


@pytest.fixture
def db(_base_db, monkeypatch):
    monkeypatch.setattr(importlib.import_module("inventory.service"), "get_db_connection", _base_db["connect"])
    monkeypatch.setenv("INVENTORY_ENABLED", "true")
    monkeypatch.setenv(LINK, "true")
    monkeypatch.delenv("FISCAL_NCF_ENABLED", raising=False)
    monkeypatch.delenv("PHASED_INVOICING_ENABLED", raising=False)
    _reset(_base_db)
    conn = _base_db["connect"]()
    conn.cursor().execute("TRUNCATE inv_stock_exceptions RESTART IDENTITY CASCADE")
    conn.commit(); conn.close()
    yield _base_db
    _reset(_base_db)


def _insert_product(db, name):
    conn = db["connect"]()
    cur = conn.cursor()
    cur.execute("INSERT INTO products (name) VALUES (%s) RETURNING id", (name,))
    row = cur.fetchone()
    pid = row["id"] if isinstance(row, dict) else row[0]
    conn.commit(); conn.close()
    return pid


def _driven(db, pid, sku="TUBO-DRV", unit="Ft"):
    return ok(post("/inventory/items", {"sku": sku, "name": f"Driven {sku}", "kind": "raw_material", "stock_unit": unit,
                                       "tracks_lots": False, "product_id": pid, "drives_invoice_stock": True}))["id"]


def _quote(db, lines):
    body = {"client_id": db["cid"], "contact_id": db["ctid"], "project_name": "Link test", "included_charges": NO_CHARGES,
            "items": lines}
    qid = client.post("/quotes/", json=body, headers=H()).json()["data"]["quote_id"]
    client.post(f"/quotes/{qid}/finalize", headers=H())
    assert client.patch(f"/quotes/{qid}/status", json={"status": "Approved"}, headers=H()).status_code == 200
    return qid


def _line(pid=None, qty=1, unit=None, price=100.0, name="Linea", hidden=False):
    d = {"product_name": name, "quantity": qty, "unit_price": price}
    if hidden:
        d["print_on_pdf"] = False
    if pid is not None:
        d["product_id"] = pid
    if unit is not None:
        d["unit_of_measure"] = unit
    return d


def _convert(qid):
    r = client.post(f"/quotes/{qid}/convert-to-invoice", headers=H())
    assert r.status_code == 200, r.text
    return r.json()["data"]


def _cancel(invoice_id):
    return client.patch(f"/invoices/{invoice_id}/status", json={"status": "Cancelled"}, headers=H())


def _issues(db, invoice_id):
    return _rows(db, "SELECT id, number, kind, voided_at FROM inv_movements WHERE source_type = 'invoice' AND source_id = %s "
                     "ORDER BY id", (str(invoice_id),))


def _exceptions(db, invoice_id=None):
    sql = "SELECT reason_code, detail, resolved_at FROM inv_stock_exceptions"
    params = ()
    if invoice_id is not None:
        sql += " WHERE invoice_id = %s"; params = (invoice_id,)
    return _rows(db, sql + " ORDER BY id", params)


def _onhand(item_id):
    return _rows(_base_db_ref[0], "SELECT COALESCE(SUM(quantity),0) AS q, COALESCE(SUM(value),0) AS v FROM inv_movement_lines "
                                  "WHERE item_id = %s", (item_id,))[0]


_base_db_ref = [None]


@pytest.fixture(autouse=True)
def _remember_db(db):
    _base_db_ref[0] = db
    yield


# ============================================================================ pure rules (no database)

def test_unit_mapping_is_judged_after_mapping():
    assert inv.map_unit("Pie") == "Ft" and inv.map_unit(" PIE ") == "Ft" and inv.map_unit("Ft") == "Ft"
    assert inv.map_unit("Lb") == "Lb" and inv.map_unit("Unidad") == "Unidad"
    assert inv.map_unit("Colas") is None and inv.map_unit("Dias") is None
    assert inv.is_blank_unit(None) and inv.is_blank_unit("   ") and not inv.is_blank_unit("Pie")


def test_switches_both_required(monkeypatch):
    monkeypatch.delenv(LINK, raising=False); monkeypatch.delenv("INVENTORY_ENABLED", raising=False)
    assert inv.invoice_link_enabled() is False
    monkeypatch.setenv(LINK, "true")
    assert inv.invoice_link_enabled() is False          # the module switch is still off
    monkeypatch.setenv("INVENTORY_ENABLED", "true")
    assert inv.invoice_link_enabled() is True


def test_new_codes_are_registered():
    from core.billing_errors import ERRORS
    for code in ("INVENTORY_FLAG_REQUIRES_PRODUCT", "INVENTORY_FLAG_REQUIRES_NON_LOT", "INVENTORY_FLAG_REQUIRES_ACTIVE",
                 "INVENTORY_PRODUCT_ALREADY_DRIVEN", "INVENTORY_INVOICE_DELETE_BLOCKED", "INVOICE_HAS_STOCK_EXCEPTIONS",
                 "INVENTORY_EXCEPTION_NOT_FOUND", "INVENTORY_EXCEPTION_ALREADY_RESOLVED", "INVENTORY_UNIT_CONFLICT",
                 "INVENTORY_STOCK_SHORT", "INVENTORY_POSTING_FAILED", "INVENTORY_REVERSAL_REFUSED"):
        assert code in ERRORS and ERRORS[code][1].strip()


# ============================================================================ flag rules (database)

@needs_db
def test_flag_needs_a_product_a_non_lot_item_and_is_unique_per_product(db):
    refused(post("/inventory/items", {"sku": "F-1", "name": "x", "kind": "raw_material", "stock_unit": "Ft",
                                      "drives_invoice_stock": True}), 400, "INVENTORY_FLAG_REQUIRES_PRODUCT")
    pid = _insert_product(db, "P-flag")
    refused(post("/inventory/items", {"sku": "F-2", "name": "x", "kind": "raw_material", "stock_unit": "Lb",
                                      "tracks_lots": True, "product_id": pid, "drives_invoice_stock": True}),
            400, "INVENTORY_FLAG_REQUIRES_NON_LOT")
    _driven(db, pid, sku="F-3")
    refused(post("/inventory/items", {"sku": "F-4", "name": "y", "kind": "raw_material", "stock_unit": "Ft",
                                      "product_id": pid, "drives_invoice_stock": True}), 409, "INVENTORY_PRODUCT_ALREADY_DRIVEN")


@needs_db
def test_check_constraint_refuses_a_driven_row_that_breaks_the_rule(db):
    import psycopg2
    conn = db["connect"]()
    cur = conn.cursor()
    with pytest.raises(psycopg2.Error):
        cur.execute("INSERT INTO inv_items (sku, name, kind, stock_unit, tracks_lots, drives_invoice_stock) "
                    "VALUES ('CHK-1', 'x', 'raw_material', 'Ft', false, true)")
    conn.rollback(); conn.close()


@needs_db
def test_flag_cannot_be_set_on_an_inactive_item_and_deactivation_is_refused_while_flagged(db):
    pid = _insert_product(db, "P-act")
    item = _driven(db, pid, sku="ACT-1")
    refused(_patch(item, {"is_active": False}), 409, "INVENTORY_FLAG_REQUIRES_ACTIVE")
    ok(_patch(item, {"drives_invoice_stock": False}))
    ok(_patch(item, {"is_active": False}))


def _patch(item, body):
    return client.patch(f"/inventory/items/{item}", json=body, headers=H())


# ============================================================================ posting on conversion (database)

@needs_db
def test_full_conversion_posts_one_automatic_issue_at_the_stored_value(db):
    pid = _insert_product(db, "P-full")
    item = _driven(db, pid, sku="FULL-1")
    receipt(item, 100, 10000.0)
    qid = _quote(db, [_line(pid, qty=30, unit="Pie", name="Tubo")])
    invoice = _convert(qid)
    mv = _issues(db, invoice["invoice_id"])
    assert len(mv) == 1 and mv[0]["kind"] == "issue_job" and mv[0]["voided_at"] is None
    assert _exceptions(db, invoice["invoice_id"]) == []
    oh = _onhand(item)
    assert oh["q"] == D("70.00") and oh["v"] == D("7000.00")
    lines = _rows(db, "SELECT quantity, value FROM inv_movement_lines WHERE movement_id = %s", (mv[0]["id"],))
    assert lines[0]["quantity"] == D("-30.00") and lines[0]["value"] == D("-3000.00")
    qrow = _rows(db, "SELECT quote_id, source_type, source_id FROM inv_movements WHERE id = %s", (mv[0]["id"],))[0]
    assert qrow["quote_id"] == qid and qrow["source_type"] == "invoice" and qrow["source_id"] == str(invoice["invoice_id"])


@needs_db
def test_custom_lines_never_drive_stock_and_hidden_lines_do(db):
    pid = _insert_product(db, "P-hid")
    item = _driven(db, pid, sku="HID-1")
    receipt(item, 100, 1000.0)
    qid = _quote(db, [_line(None, qty=5, name="A medida"), _line(pid, qty=10, unit="Ft", name="Oculta", hidden=True)])
    invoice = _convert(qid)
    hidden_flags = _rows(db, "SELECT print_on_pdf FROM invoice_items WHERE invoice_id = %s ORDER BY line_no", (invoice["invoice_id"],))
    assert [h["print_on_pdf"] for h in hidden_flags] == [True, False]   # the hidden line is really hidden
    assert len(_issues(db, invoice["invoice_id"])) == 1
    assert _onhand(item)["q"] == D("90.00")


@needs_db
def test_unit_conflict_posts_the_invoice_and_records_an_exception(db):
    pid = _insert_product(db, "P-unit")
    item = _driven(db, pid, sku="UNIT-1")
    receipt(item, 100, 1000.0)
    qid = _quote(db, [_line(pid, qty=10, unit="Lb", name="Tubo en libras")])
    invoice = _convert(qid)
    assert invoice["invoice_id"] and _issues(db, invoice["invoice_id"]) == []
    exc = _exceptions(db, invoice["invoice_id"])
    assert len(exc) == 1 and exc[0]["reason_code"] == "INVENTORY_UNIT_CONFLICT" and exc[0]["resolved_at"] is None
    assert _onhand(item)["q"] == D("100.00")


@needs_db
def test_unmappable_unit_is_a_conflict_and_a_blank_unit_posts(db):
    pid = _insert_product(db, "P-blank")
    item = _driven(db, pid, sku="BLK-1")
    receipt(item, 100, 1000.0)
    qid = _quote(db, [_line(pid, qty=10, unit="Colas", name="Colas")])
    inv1 = _convert(qid)
    assert _exceptions(db, inv1["invoice_id"])[0]["reason_code"] == "INVENTORY_UNIT_CONFLICT"
    qid2 = _quote(db, [_line(pid, qty=10, unit=None, name="Sin unidad")])
    inv2 = _convert(qid2)
    assert len(_issues(db, inv2["invoice_id"])) == 1 and _exceptions(db, inv2["invoice_id"]) == []


@needs_db
def test_short_stock_posts_the_invoice_without_a_partial_issue(db):
    pid = _insert_product(db, "P-short")
    item = _driven(db, pid, sku="SHORT-1")
    receipt(item, 10, 100.0)
    qid = _quote(db, [_line(pid, qty=30, unit="Ft")])
    invoice = _convert(qid)
    assert _issues(db, invoice["invoice_id"]) == []
    exc = _exceptions(db, invoice["invoice_id"])
    assert exc[0]["reason_code"] == "INVENTORY_STOCK_SHORT"
    assert _onhand(item)["q"] == D("10.00")
    assert client.get(f"/invoices/{invoice['invoice_id']}", headers=H()).status_code == 200


@needs_db
def test_two_lines_of_one_item_are_checked_cumulatively(db):
    pid = _insert_product(db, "P-cum")
    item = _driven(db, pid, sku="CUM-1")
    receipt(item, 100, 1000.0)
    qid = _quote(db, [_line(pid, qty=60, unit="Ft", name="A"), _line(pid, qty=60, unit="Ft", name="B")])
    invoice = _convert(qid)
    assert len(_issues(db, invoice["invoice_id"])) == 1
    assert _exceptions(db, invoice["invoice_id"])[0]["reason_code"] == "INVENTORY_STOCK_SHORT"
    assert _onhand(item)["q"] == D("40.00")


@needs_db
def test_full_drain_takes_the_exact_remaining_value(db):
    pid = _insert_product(db, "P-drain")
    item = _driven(db, pid, sku="DRN-1")
    receipt(item, 3, 100.0)
    qid = _quote(db, [_line(pid, qty=3, unit="Ft")])
    _convert(qid)
    oh = _onhand(item)
    assert oh["q"] == 0 and oh["v"] == 0


@needs_db
def test_switch_off_posts_nothing_and_records_nothing(db, monkeypatch):
    # Addendum (flag writes refused while the switch is off): the driven item is created with the switch on.
    pid = _insert_product(db, "P-off")
    item = _driven(db, pid, sku="OFF-1")
    receipt(item, 100, 1000.0)
    monkeypatch.delenv(LINK, raising=False)
    invoice = _convert(_quote(db, [_line(pid, qty=10, unit="Ft")]))
    assert _issues(db, invoice["invoice_id"]) == [] and _exceptions(db, invoice["invoice_id"]) == []
    assert _onhand(item)["q"] == D("100.00")


@needs_db
def test_no_retroactive_posting_for_invoices_made_before_the_flag(db, monkeypatch):
    # Addendum: the driven item is created with the switch on; the invoice is then made with the switch off.
    pid = _insert_product(db, "P-retro")
    item = _driven(db, pid, sku="RET-1")
    receipt(item, 100, 1000.0)
    monkeypatch.delenv(LINK, raising=False)
    invoice = _convert(_quote(db, [_line(pid, qty=10, unit="Ft")]))
    monkeypatch.setenv(LINK, "true")
    assert _cancel(invoice["invoice_id"]).status_code == 200
    assert _issues(db, invoice["invoice_id"]) == []
    assert _onhand(item)["q"] == D("100.00")


@needs_db
def test_invoice_output_is_identical_with_the_switch_off_and_on_for_a_non_driven_product(db, monkeypatch):
    def totals(flag):
        monkeypatch.setenv(LINK, flag)
        inv_row = _convert(_quote(db, [_line(None, qty=2, unit=None, price=50.0, name="Servicio")]))
        r = _rows(db, "SELECT subtotal, itbis_total, grand_total, status, tax_type_code FROM invoices WHERE id = %s",
                  (inv_row["invoice_id"],))[0]
        return {k: str(v) for k, v in r.items()}
    off = totals("false")
    on = totals("true")
    assert off == on   # same product lines, same status and totals; invoice numbers differ and are not compared


@needs_db
def test_fiscal_isolation_by_hash(db, monkeypatch):
    def fingerprint(flag):
        # Addendum: the driven item is created with the switch on; the switch under test is set afterwards.
        monkeypatch.setenv(LINK, "true")
        pid = _insert_product(db, f"P-fp-{flag}")
        item = _driven(db, pid, sku=f"FP-{flag}")
        receipt(item, 100, 1000.0)
        monkeypatch.setenv(LINK, flag)
        invoice = _convert(_quote(db, [_line(pid, qty=10, unit="Ft", price=200.0)]))
        row = _rows(db, "SELECT grand_total, itbis_total, subtotal, status FROM invoices WHERE id = %s", (invoice["invoice_id"],))[0]
        return hashlib.sha256(repr(sorted((k, str(v)) for k, v in row.items())).encode()).hexdigest()
    assert fingerprint("false") == fingerprint("true")


# ============================================================================ cancel and delete (database)

@needs_db
def test_cancel_reverses_the_automatic_issue_at_stored_values(db):
    pid = _insert_product(db, "P-can")
    item = _driven(db, pid, sku="CAN-1")
    receipt(item, 100, 1000.0)
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    assert _onhand(item)["q"] == D("70.00")
    assert _cancel(invoice["invoice_id"]).status_code == 200
    assert _onhand(item)["q"] == D("100.00") and _onhand(item)["v"] == D("1000.00")
    assert _issues(db, invoice["invoice_id"])[0]["voided_at"] is not None
    assert _exceptions(db, invoice["invoice_id"]) == []


@needs_db
def test_cancel_completes_and_records_a_refused_reversal(db, monkeypatch):
    pid = _insert_product(db, "P-cref")
    item = _driven(db, pid, sku="CREF-1")
    receipt(item, 100, 1000.0)
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    svc = importlib.import_module("inventory.service")

    def refuse(*a, **k):
        raise billing_error("INVENTORY_VOID_BREAKS_STOCK")
    monkeypatch.setattr(svc, "void_in_cursor", refuse)
    assert _cancel(invoice["invoice_id"]).status_code == 200
    assert _rows(db, "SELECT status FROM invoices WHERE id = %s", (invoice["invoice_id"],))[0]["status"] == "Cancelled"
    exc = _exceptions(db, invoice["invoice_id"])
    assert exc[0]["reason_code"] == "INVENTORY_REVERSAL_REFUSED"


@needs_db
def test_switch_off_still_reverses_an_existing_automatic_issue(db, monkeypatch):
    pid = _insert_product(db, "P-d")
    item = _driven(db, pid, sku="DOFF-1")
    receipt(item, 100, 1000.0)
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    monkeypatch.delenv(LINK, raising=False)
    assert _cancel(invoice["invoice_id"]).status_code == 200
    assert _onhand(item)["q"] == D("100.00")


@needs_db
def test_delete_reverses_and_removes_the_invoice(db):
    pid = _insert_product(db, "P-del")
    item = _driven(db, pid, sku="DEL-1")
    receipt(item, 100, 1000.0)
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    r = client.delete(f"/invoices/{invoice['invoice_id']}", headers=H())
    assert r.status_code == 200, r.text
    assert _onhand(item)["q"] == D("100.00")
    assert _rows(db, "SELECT 1 FROM invoices WHERE id = %s", (invoice["invoice_id"],)) == []


@needs_db
def test_delete_refused_when_the_reversal_is_refused_and_rolls_back(db, monkeypatch):
    pid = _insert_product(db, "P-dref")
    item = _driven(db, pid, sku="DREF-1")
    receipt(item, 100, 1000.0)
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    svc = importlib.import_module("inventory.service")
    monkeypatch.setattr(svc, "void_in_cursor", lambda *a, **k: (_ for _ in ()).throw(billing_error("INVENTORY_VOID_BREAKS_STOCK")))
    r = client.delete(f"/invoices/{invoice['invoice_id']}", headers=H())
    assert r.status_code == 409 and r.json()["code"] == "INVENTORY_INVOICE_DELETE_BLOCKED", r.text
    assert _rows(db, "SELECT 1 FROM invoices WHERE id = %s", (invoice["invoice_id"],)) != []
    assert _issues(db, invoice["invoice_id"])[0]["voided_at"] is None


@needs_db
def test_delete_refused_while_the_invoice_has_stock_exceptions(db):
    pid = _insert_product(db, "P-dexc")
    item = _driven(db, pid, sku="DEXC-1")
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))   # no stock: short exception
    r = client.delete(f"/invoices/{invoice['invoice_id']}", headers=H())
    assert r.status_code == 409 and r.json()["code"] == "INVOICE_HAS_STOCK_EXCEPTIONS", r.text


# ============================================================================ phased (database)

@needs_db
def test_phased_first_phase_posts_full_quantity_and_later_phases_post_nothing(db, monkeypatch):
    _on(monkeypatch, phased=True)
    conn = db["connect"]()
    conn.cursor().execute("TRUNCATE fiscal_sequence_audit, fiscal_sequences, invoice_phases RESTART IDENTITY CASCADE")
    conn.commit(); conn.close()
    _activate()
    pid = _insert_product(db, "P-ph")
    item = _driven(db, pid, sku="PH-1")
    receipt(item, 100, 1000.0)
    qid = _quote(db, [_line(pid, qty=40, unit="Ft", price=500.0)])
    r = client.post(f"/quotes/{qid}/convert-to-invoice", json={"billing_mode": "PHASED"}, headers=H())
    assert r.status_code == 200, r.text
    ph1 = _phase(qid, "percent", 30, "Anticipo")
    assert ph1.status_code == 200, ph1.text
    p1 = ph1.json()["data"]["id"]
    first = _invoice_phase(p1)
    assert first.status_code == 200, first.text
    first_inv = _rows(db, "SELECT invoice_id FROM invoice_phases WHERE id = %s", (p1,))[0]["invoice_id"]
    assert len(_issues(db, first_inv)) == 1
    assert _onhand(item)["q"] == D("60.00")
    ph2 = _phase(qid, "final", None, "Final")
    assert ph2.status_code == 200, ph2.text
    p2 = ph2.json()["data"]["id"]
    second = _invoice_phase(p2)
    assert second.status_code == 200, second.text
    second_inv = _rows(db, "SELECT invoice_id FROM invoice_phases WHERE id = %s", (p2,))[0]["invoice_id"]
    assert _issues(db, second_inv) == []
    assert _onhand(item)["q"] == D("60.00")


# ============================================================================ exceptions endpoints (admin, D-d)

@needs_db
def test_exceptions_are_admin_only_and_resolution_is_once_only(db):
    pid = _insert_product(db, "P-exc")
    item = _driven(db, pid, sku="EXC-1")
    invoice = _convert(_quote(db, [_line(pid, qty=30, unit="Ft")]))
    rows = get("/inventory/exceptions?invoice_id=%d" % invoice["invoice_id"]).json()["data"]["exceptions"]
    assert len(rows) == 1 and rows[0]["reason_code"] == "INVENTORY_STOCK_SHORT"
    assert get("/inventory/exceptions", role="user").status_code in (403, 404)
    exc_id = rows[0]["id"]
    refused(post(f"/inventory/exceptions/{exc_id}/resolve", {"movement_id": 999999}), 404, "INVENTORY_MOVEMENT_NOT_FOUND")
    receipt(item, 50, 500.0)
    quote_ref = _rows(db, "SELECT quote_id FROM invoices WHERE id = %s", (invoice["invoice_id"],))[0]["quote_id"]
    mv = ok(post("/inventory/issues", {"quote_id": quote_ref, "lines": [{"item_id": item, "quantity": 30}]}))
    done = ok(post(f"/inventory/exceptions/{exc_id}/resolve", {"movement_id": mv["id"], "note": "Corregido"}))
    assert done["resolved"] is True
    refused(post(f"/inventory/exceptions/{exc_id}/resolve", {"movement_id": mv["id"]}), 409,
            "INVENTORY_EXCEPTION_ALREADY_RESOLVED")
    refused(post("/inventory/exceptions/888888/resolve", {"movement_id": mv["id"]}), 404, "INVENTORY_EXCEPTION_NOT_FOUND")
    conn = db["connect"](); cur = conn.cursor()
    with pytest.raises(Exception):
        cur.execute("DELETE FROM inv_stock_exceptions WHERE id = %s", (exc_id,))
    conn.rollback(); conn.close()


# ============================================================================ closing items (2026-11-28 ruling)

@needs_db
def test_deleting_a_driven_product_is_refused_with_a_registered_code_and_unflag_then_allows_it(db):
    pid = _insert_product(db, "P-delguard")
    item = _driven(db, pid, sku="DG-1")
    r = client.delete(f"/products/{pid}", headers=H())
    assert r.status_code == 409 and r.json()["code"] == "INVENTORY_PRODUCT_DRIVES_STOCK", r.text
    assert _rows(db, "SELECT 1 FROM products WHERE id = %s", (pid,)) != []        # the product did not vanish
    assert _rows(db, "SELECT product_id, drives_invoice_stock FROM inv_items WHERE id = %s", (item,))[0]["product_id"] == pid
    ok(_patch(item, {"drives_invoice_stock": False}))
    r2 = client.delete(f"/products/{pid}", headers=H())
    assert r2.status_code == 200, r2.text
    assert _rows(db, "SELECT 1 FROM products WHERE id = %s", (pid,)) == []


@needs_db
def test_archiving_a_driven_product_used_on_a_quote_is_still_allowed(db):
    pid = _insert_product(db, "P-arch")
    _driven(db, pid, sku="AR-1")
    _quote(db, [_line(pid, qty=1, unit="Ft")])
    r = client.delete(f"/products/{pid}", headers=H())
    body = r.json()
    assert r.status_code == 200 and body.get("data", body)["archived"] is True, r.text


# ============================================================================ switch-off gate, full payload (2026-11-28 ruling b)

VOLATILE_KEYS = {"id", "invoice_id", "invoice_number", "invoice_date", "quote_id", "quote_number", "created_at",
                 "updated_at", "created_by_user_id", "due_date", "payment_due_date", "ncf", "status_history", "items_ids",
                 "project_id", "phase_id"}


def _strip(node):
    """Remove only identifiers and clock-dependent values; everything else is compared exactly."""
    if isinstance(node, dict):
        return {k: _strip(v) for k, v in node.items() if k not in VOLATILE_KEYS}
    if isinstance(node, list):
        return [_strip(v) for v in node]
    return node


def _payload(invoice_id):
    r = client.get(f"/invoices/{invoice_id}", headers=H())
    assert r.status_code == 200, r.text
    body = r.json()
    return _strip(body.get("data", body))


@needs_db
def test_switch_off_payload_equals_switch_on_payload_for_the_same_driven_quote(db, monkeypatch):
    """Same quote content, one invoice with the link off and one with it on. The invoice payload (every field except
    identifiers and clock values) must match exactly. Stock is the only thing that differs, and only when on."""
    pid = _insert_product(db, "P-gate")
    item = _driven(db, pid, sku="GATE-1")
    receipt(item, 100, 1000.0)
    lines = [_line(pid, qty=10, unit="Ft", price=250.0, name="Tubo gate"),
             _line(None, qty=2, unit=None, price=75.0, name="Servicio gate"),
             _line(pid, qty=5, unit="Lb", price=40.0, name="Conflicto gate", hidden=True)]
    monkeypatch.setenv(LINK, "false")
    off_id = _convert(_quote(db, lines))["invoice_id"]
    off_stock = _onhand(item)
    monkeypatch.setenv(LINK, "true")
    on_id = _convert(_quote(db, lines))["invoice_id"]
    off, on = _payload(off_id), _payload(on_id)
    assert len(str(off)) > 500 and off.get("items") is not None, "payload too thin to prove anything"
    assert off == on, sorted(k for k in set(off) | set(on) if off.get(k) != on.get(k))
    assert off_stock["q"] == D("100.00")                         # the switch-off invoice moved no stock
    assert _issues(db, off_id) == [] and len(_issues(db, on_id)) == 1
