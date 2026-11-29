"""Invoice-linked stock, Step 1 addendum (ruling: GAP 1 (a), GAP 2). Real Postgres (METPRO_LEDGER_TEST_DB).

1. Movement list carries source_type and source_id (the plan's payload; detail already carried them).
2. /inventory/options reports invoice_link from the switch, both ways.
3. Setting drives_invoice_stock true is refused with FEATURE_DISABLED while the switch is off, accepted while on.
   Clearing the flag while the switch is off is allowed (it writes nothing that posts).
"""
import importlib
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(__file__))
from test_pdf_medidas_m2 import client, db as _base_db, needs_db, _rows  # noqa: E402
from test_inventory_p1 import _reset, H, post, get, ok, refused, receipt  # noqa: E402

LINK = "INVENTORY_INVOICE_LINK_ENABLED"


def _data(r):
    body = r.json()
    return body.get("data", body)


@pytest.fixture
def db(_base_db, monkeypatch):
    monkeypatch.setattr(importlib.import_module("inventory.service"), "get_db_connection", _base_db["connect"])
    monkeypatch.setenv("INVENTORY_ENABLED", "true")
    monkeypatch.setenv(LINK, "true")
    _reset(_base_db)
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


def _item(sku, pid=None, flag=False):
    body = {"sku": sku, "name": f"Item {sku}", "kind": "raw_material", "stock_unit": "Ft", "tracks_lots": False}
    if pid is not None:
        body["product_id"] = pid
    if flag:
        body["drives_invoice_stock"] = True
    return ok(post("/inventory/items", body))


# ---------------------------------------------------------------- 1. list payload

@needs_db
def test_movement_list_carries_source_type_and_source_id(db):
    item = _item("LIST-1")["id"]
    receipt(item, 10, 100.0)
    rows = _data(get(f"/inventory/movements?item_id={item}&limit=50"))["movements"]
    assert rows, "the receipt must appear in the list"
    for row in rows:
        assert "source_type" in row and "source_id" in row
    receipt_row = next(r for r in rows if r["kind"] == "receipt")
    assert receipt_row["source_type"] == "manual" and receipt_row["source_id"] is None


@needs_db
def test_movement_list_source_matches_the_detail_response(db):
    item = _item("LIST-2")["id"]
    receipt(item, 5, 50.0)
    listed = _data(get(f"/inventory/movements?item_id={item}&limit=50"))["movements"][0]
    detail = _data(get(f"/inventory/movements/{listed['id']}"))
    assert listed["source_type"] == detail["source_type"] and listed["source_id"] == detail["source_id"]


# ---------------------------------------------------------------- 2. options

@needs_db
def test_options_reports_invoice_link_on(db):
    body = _data(get("/inventory/options"))
    assert body["enabled"] is True and body["invoice_link"] is True


@needs_db
def test_options_reports_invoice_link_off(db, monkeypatch):
    monkeypatch.delenv(LINK, raising=False)
    body = _data(get("/inventory/options"))
    assert body["enabled"] is True and body["invoice_link"] is False


@needs_db
def test_options_with_inventory_off_answers_enabled_false_only(db, monkeypatch):
    monkeypatch.delenv("INVENTORY_ENABLED", raising=False)
    body = _data(get("/inventory/options"))
    assert body == {"enabled": False}


# ---------------------------------------------------------------- 3. flag write gate

@needs_db
def test_create_with_flag_refused_while_switch_off(db, monkeypatch):
    monkeypatch.delenv(LINK, raising=False)
    pid = _insert_product(db, "P-gate-create-off")
    refused(post("/inventory/items", {"sku": "GATE-C-OFF", "name": "x", "kind": "raw_material", "stock_unit": "Ft",
                                      "tracks_lots": False, "product_id": pid, "drives_invoice_stock": True}),
            404, "FEATURE_DISABLED")
    assert _rows(db, "SELECT COUNT(*) AS n FROM inv_items WHERE sku = 'GATE-C-OFF'")[0]["n"] == 0


@needs_db
def test_create_with_flag_accepted_while_switch_on(db):
    pid = _insert_product(db, "P-gate-create-on")
    item = _item("GATE-C-ON", pid=pid, flag=True)
    assert item["drives_invoice_stock"] is True


@needs_db
def test_set_flag_refused_while_switch_off_and_nothing_written(db, monkeypatch):
    pid = _insert_product(db, "P-gate-set-off")
    item = _item("GATE-S-OFF", pid=pid)["id"]
    monkeypatch.delenv(LINK, raising=False)
    refused(client.patch(f"/inventory/items/{item}", json={"drives_invoice_stock": True}, headers=H()), 404, "FEATURE_DISABLED")
    assert _rows(db, "SELECT drives_invoice_stock FROM inv_items WHERE id = %s", (item,))[0]["drives_invoice_stock"] is False


@needs_db
def test_set_flag_accepted_while_switch_on(db):
    pid = _insert_product(db, "P-gate-set-on")
    item = _item("GATE-S-ON", pid=pid)["id"]
    r = client.patch(f"/inventory/items/{item}", json={"drives_invoice_stock": True}, headers=H())
    assert r.status_code == 200, r.text
    assert _rows(db, "SELECT drives_invoice_stock FROM inv_items WHERE id = %s", (item,))[0]["drives_invoice_stock"] is True


@needs_db
def test_clear_flag_allowed_while_switch_off(db, monkeypatch):
    pid = _insert_product(db, "P-gate-clear")
    item = _item("GATE-CLR", pid=pid, flag=True)["id"]
    monkeypatch.delenv(LINK, raising=False)
    r = client.patch(f"/inventory/items/{item}", json={"drives_invoice_stock": False}, headers=H())
    assert r.status_code == 200, r.text
    assert _rows(db, "SELECT drives_invoice_stock FROM inv_items WHERE id = %s", (item,))[0]["drives_invoice_stock"] is False
