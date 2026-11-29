"""Invoice-linked stock (plan claude/inventory-invoice-link-plan-2026-11-28.md, decisions L-D1 to L-D6, rulings D-a to D-d).

Posting: an invoice creation posts one automatic issue (kind issue_job, source invoice) for the product lines whose
product has a driven item. Stock never blocks an invoice (L-D3): a short line, a unit conflict or any posting failure
is recorded as a visible exception and the invoice commits.

Reversal: cancel and delete reverse the automatic issues of the invoice (L-D4, ruling 1, D-b). Cancel records a refusal
as an exception and completes. Delete refuses with INVENTORY_INVOICE_DELETE_BLOCKED and rolls back.

Every entry point takes the caller's cursor and writes nothing outside the caller's transaction. Savepoints keep a stock
failure from aborting the invoice. No function here backfills: only invoices created or cancelled after activation move stock
(ruling 3).
"""
import logging
from decimal import Decimal

from fastapi import HTTPException

from core import inventory as inv
from core.billing_errors import billing_error
from core.dates import business_today
from inventory import service as svc

logger = logging.getLogger(__name__)

SYSTEM_CANCEL = "system:invoice-cancel"
SYSTEM_DELETE = "system:invoice-delete"


def _table_exists(cur) -> bool:
    """True only when both inventory tables exist. A cursor that returns no row counts as absent (never raises)."""
    cur.execute("SELECT to_regclass('public.inv_movements') IS NOT NULL AS ok, "
                "to_regclass('public.inv_stock_exceptions') IS NOT NULL AS exc_ok")
    row = cur.fetchone()
    if not row:
        return False
    return bool(row["ok"]) and bool(row["exc_ok"])


def _record_exception(cur, invoice_id: int, line_ref, item_id, code: str, detail: str) -> None:
    """Visible record of a stock problem. Its own savepoint: a failure here never aborts the invoice (L-D3)."""
    cur.execute("SAVEPOINT inv_exception")
    try:
        cur.execute(
            "INSERT INTO inv_stock_exceptions (invoice_id, invoice_line_id, item_id, reason_code, detail) "
            "VALUES (%s, %s, %s, %s, %s)",
            (invoice_id, None if line_ref is None else str(line_ref), item_id, code, detail[:500]))
        cur.execute("RELEASE SAVEPOINT inv_exception")
    except Exception:
        cur.execute("ROLLBACK TO SAVEPOINT inv_exception")
        logger.exception("Could not record stock exception %s for invoice %s", code, invoice_id)


def _driven_items(cur, product_ids) -> dict:
    if not product_ids:
        return {}
    cur.execute("SELECT id, product_id, stock_unit, is_active FROM inv_items "
                "WHERE drives_invoice_stock AND product_id = ANY(%s)", (list(product_ids),))
    return {r["product_id"]: dict(r) for r in cur.fetchall()}


def _post_lines(cur, invoice_id: int, quote_id: str, lines: list, actor: str) -> None:
    """`lines`: dicts with product_id, quantity (number or text), unit (text or None), ref (quote line id for the record)."""
    driven = _driven_items(cur, {ln["product_id"] for ln in lines if ln.get("product_id") is not None})
    eligible = [ln for ln in lines if ln.get("product_id") in driven]
    if not eligible:
        return
    wh = svc._warehouse(cur, None)
    items = svc._lock_items(cur, [driven[ln["product_id"]]["id"] for ln in eligible])
    svc._require_active(items)
    state = svc._stock(cur, items.keys(), wh)
    out = []
    for ln in eligible:
        item = items[driven[ln["product_id"]]["id"]]
        label = f"{item['sku']}"
        qty = inv.parse_positive(ln.get("quantity"))
        if qty is None:
            _record_exception(cur, invoice_id, ln.get("ref"), item["id"], "INVENTORY_QUANTITY_INVALID",
                              f"Línea {ln.get('ref')}: cantidad no válida para {label}")
            continue
        if not inv.is_blank_unit(ln.get("unit")):
            mapped = inv.map_unit(ln.get("unit"))
            if mapped is None or mapped != item["stock_unit"]:
                _record_exception(cur, invoice_id, ln.get("ref"), item["id"], "INVENTORY_UNIT_CONFLICT",
                                  f"Línea {ln.get('ref')}: unidad '{str(ln.get('unit')).strip()}' no corresponde a "
                                  f"'{item['stock_unit']}' de {label}")
                continue
        q, _ = state[item["id"]]
        if qty > q:
            _record_exception(cur, invoice_id, ln.get("ref"), item["id"], "INVENTORY_STOCK_SHORT",
                              f"{label}: disponible {q}, factura {qty}")
            continue
        value = svc._take(item, state, qty)   # same valuation as a manual issue, full-drain rule included
        out.append({"item_id": item["id"], "lot_id": None, "quantity": -qty,
                    "unit_cost": inv.unit_cost(value, qty), "value": -value})
    if out:
        svc._insert_movement(cur, {"kind": "issue_job", "warehouse_id": wh, "occurred_on": business_today(),
                                   "quote_id": quote_id, "project_id": None, "source_type": "invoice",
                                   "source_id": str(invoice_id), "note": f"Factura {invoice_id}",
                                   "created_by": actor}, out)


def post_for_invoice(cur, invoice_id: int, quote_id: str, lines: list, actor: str) -> None:
    """Called inside the invoice's transaction, after its lines are written. Never raises (L-D3)."""
    if not inv.invoice_link_enabled():
        return
    cur.execute("SAVEPOINT inv_link_post")
    try:
        _post_lines(cur, invoice_id, quote_id, lines, actor)
        cur.execute("RELEASE SAVEPOINT inv_link_post")
    except Exception as e:
        cur.execute("ROLLBACK TO SAVEPOINT inv_link_post")
        logger.exception("Automatic stock issue failed for invoice %s", invoice_id)
        _record_exception(cur, invoice_id, None, None, "INVENTORY_POSTING_FAILED",
                          f"Descuento automático no registrado: {type(e).__name__}")


def _open_issues(cur, invoice_id: int) -> list:
    cur.execute("SELECT id, number FROM inv_movements WHERE source_type = 'invoice' AND source_id = %s "
                "AND kind = 'issue_job' AND voided_at IS NULL ORDER BY id", (str(invoice_id),))
    return [dict(r) for r in cur.fetchall()]


def refuse_product_delete_if_driver(cur, product_id: int) -> None:
    """Hard delete of a product that a driven item points to is refused with a registered code (before the FK would
    set the link NULL and fail on the CHECK). Archiving is not affected: the link stays. Works before the migration."""
    cur.execute("SELECT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' "
                "AND table_name = 'inv_items' AND column_name = 'drives_invoice_stock') AS present")
    row = cur.fetchone()
    if not row or not row["present"]:
        return
    cur.execute("SELECT EXISTS (SELECT 1 FROM inv_items WHERE product_id = %s AND drives_invoice_stock) AS driven",
                (product_id,))
    if cur.fetchone()["driven"]:
        raise billing_error("INVENTORY_PRODUCT_DRIVES_STOCK")


def refuse_delete_with_exceptions(cur, invoice_id: int) -> None:
    if not _table_exists(cur):
        return
    cur.execute("SELECT 1 FROM inv_stock_exceptions WHERE invoice_id = %s LIMIT 1", (invoice_id,))
    if cur.fetchone():
        raise billing_error("INVOICE_HAS_STOCK_EXCEPTIONS")


def reverse_issues(cur, invoice_id: int, actor: str, strict: bool) -> None:
    """Reverse each open automatic issue of the invoice (L-D4, D-b). strict (delete): any refusal raises
    INVENTORY_INVOICE_DELETE_BLOCKED and the caller rolls back. Not strict (cancel): a refusal is recorded and the
    cancel completes."""
    if not _table_exists(cur):
        return
    for m in _open_issues(cur, invoice_id):
        cur.execute("SAVEPOINT inv_reverse")
        try:
            svc.void_in_cursor(cur, m["id"], f"Anulación automática: factura {invoice_id}", actor)
            cur.execute("RELEASE SAVEPOINT inv_reverse")
        except HTTPException as e:
            cur.execute("ROLLBACK TO SAVEPOINT inv_reverse")
            if strict:
                raise billing_error("INVENTORY_INVOICE_DELETE_BLOCKED")
            _record_exception(cur, invoice_id, None, None, "INVENTORY_REVERSAL_REFUSED",
                              f"{inv.movement_label(m['number'])} no se devolvió: {getattr(e, 'detail', e)}")
        except Exception:
            cur.execute("ROLLBACK TO SAVEPOINT inv_reverse")
            logger.exception("Reversal of automatic issue %s failed for invoice %s", m["id"], invoice_id)
            if strict:
                raise billing_error("INVENTORY_INVOICE_DELETE_BLOCKED")
            _record_exception(cur, invoice_id, None, None, "INVENTORY_REVERSAL_REFUSED",
                              f"{inv.movement_label(m['number'])} no se devolvió por error interno")


# ----------------------------------------------------------------------------------------------- exceptions (admin, D-d)

def list_exceptions(invoice_id=None, open_only: bool = True) -> dict:
    def work(cur):
        if not _table_exists(cur):
            return {"exceptions": []}
        clauses, params = [], []
        if invoice_id is not None:
            clauses.append("e.invoice_id = %s"); params.append(invoice_id)
        if open_only:
            clauses.append("e.resolved_at IS NULL")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        cur.execute(f"SELECT e.*, i.sku FROM inv_stock_exceptions e LEFT JOIN inv_items i ON i.id = e.item_id "
                    f"{where} ORDER BY e.id", params)
        rows = []
        for r in cur.fetchall():
            rows.append({"id": r["id"], "invoice_id": r["invoice_id"], "invoice_line_ref": r["invoice_line_id"],
                         "item_id": r["item_id"], "sku": r["sku"], "reason_code": r["reason_code"], "detail": r["detail"],
                         "created_at": r["created_at"].isoformat() if r["created_at"] else None,
                         "resolved_at": r["resolved_at"].isoformat() if r["resolved_at"] else None,
                         "resolved_by": r["resolved_by"], "resolution_note": r["resolution_note"],
                         "resolution_movement_id": r["resolution_movement_id"]})
        return {"exceptions": rows}
    return svc._run("No se pudieron leer las excepciones de inventario", work, write=False)


def resolve_exception(exception_id: int, movement_id: int, note: str, actor: str) -> dict:
    def work(cur):
        cur.execute("SELECT * FROM inv_stock_exceptions WHERE id = %s FOR UPDATE", (exception_id,))
        exc = cur.fetchone()
        if not exc:
            raise billing_error("INVENTORY_EXCEPTION_NOT_FOUND")
        if exc["resolved_at"] is not None:
            raise billing_error("INVENTORY_EXCEPTION_ALREADY_RESOLVED")
        cur.execute("SELECT 1 FROM inv_movements WHERE id = %s", (movement_id,))
        if not cur.fetchone():
            raise billing_error("INVENTORY_MOVEMENT_NOT_FOUND")
        cur.execute("UPDATE inv_stock_exceptions SET resolved_at = now(), resolved_by = %s, resolution_note = %s, "
                    "resolution_movement_id = %s WHERE id = %s", (actor, note, movement_id, exception_id))
        return {"id": exception_id, "resolved": True, "resolution_movement_id": movement_id}
    return svc._run("No se pudo resolver la excepción", work)
