-- Invoice-linked stock, Step 1 (2026-11-29). Plan: claude/inventory-invoice-link-plan-2026-11-28.md (decisions L-D1 to L-D6,
-- rulings D-a to D-d). Switch: INVENTORY_INVOICE_LINK_ENABLED (default OFF; also needs INVENTORY_ENABLED).
-- Applies to a scratch database only in Step 1. Production apply rides its own word.
--
-- Changes:
--   * inv_items.drives_invoice_stock: the flag. CHECK: a driven item is linked to a product, not lot-tracked, active (D-c).
--   * one driven item per product (partial unique index).
--   * inv_stock_exceptions: visible record of a stock problem on an invoice (L-D3, L-D4). Append-only except the one-time
--     resolution stamp.
-- No existing table gains a row or a trigger other than inv_items (one new column, one new CHECK).
BEGIN;

ALTER TABLE public.inv_items ADD COLUMN IF NOT EXISTS drives_invoice_stock boolean NOT NULL DEFAULT false;

ALTER TABLE public.inv_items DROP CONSTRAINT IF EXISTS inv_items_drives_invoice_stock_check;
ALTER TABLE public.inv_items ADD CONSTRAINT inv_items_drives_invoice_stock_check CHECK (
    NOT drives_invoice_stock OR (product_id IS NOT NULL AND tracks_lots = false AND is_active = true));

CREATE UNIQUE INDEX IF NOT EXISTS inv_items_one_driver_per_product ON public.inv_items (product_id)
    WHERE drives_invoice_stock;

CREATE TABLE IF NOT EXISTS public.inv_stock_exceptions (
    id                      bigserial   PRIMARY KEY,
    invoice_id              bigint      NOT NULL REFERENCES public.invoices(id) ON DELETE RESTRICT,
    invoice_line_id         text,                                                        -- soft reference to invoice_items.id (type differs across schemas)
    item_id                 bigint      REFERENCES public.inv_items(id) ON DELETE RESTRICT,
    reason_code             text        NOT NULL CHECK (reason_code IN (
                                 'INVENTORY_UNIT_CONFLICT', 'INVENTORY_STOCK_SHORT', 'INVENTORY_QUANTITY_INVALID',
                                 'INVENTORY_POSTING_FAILED', 'INVENTORY_REVERSAL_REFUSED')),
    detail                  text        NOT NULL CHECK (btrim(detail) <> ''),
    created_at              timestamptz NOT NULL DEFAULT now(),
    resolved_at             timestamptz,
    resolved_by             text,
    resolution_note         text,
    resolution_movement_id  bigint      REFERENCES public.inv_movements(id) ON DELETE RESTRICT,
    CONSTRAINT inv_stock_exc_resolution_chk CHECK (
        (resolved_at IS NULL AND resolved_by IS NULL AND resolution_movement_id IS NULL)
        OR (resolved_at IS NOT NULL AND resolved_by IS NOT NULL AND resolution_movement_id IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS inv_stock_exc_invoice_idx ON public.inv_stock_exceptions (invoice_id);
CREATE INDEX IF NOT EXISTS inv_stock_exc_open_idx ON public.inv_stock_exceptions (created_at) WHERE resolved_at IS NULL;

ALTER TABLE public.inv_stock_exceptions ENABLE ROW LEVEL SECURITY;

-- Exceptions are never deleted. The only change allowed is the one-time resolution stamp; nothing else moves.
CREATE OR REPLACE FUNCTION public.inv_stock_exceptions_guard() RETURNS trigger AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'stock exception % is a record; it cannot be deleted', OLD.id;
    END IF;
    IF OLD.resolved_at IS NOT NULL THEN
        RAISE EXCEPTION 'stock exception % is already resolved', OLD.id;
    END IF;
    IF NEW.resolved_at IS NULL THEN
        RAISE EXCEPTION 'stock exception % can only be resolved', OLD.id;
    END IF;
    IF NEW.invoice_id IS DISTINCT FROM OLD.invoice_id OR NEW.invoice_line_id IS DISTINCT FROM OLD.invoice_line_id
       OR NEW.item_id IS DISTINCT FROM OLD.item_id OR NEW.reason_code IS DISTINCT FROM OLD.reason_code
       OR NEW.detail IS DISTINCT FROM OLD.detail OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'stock exception % is a record; only its resolution can change', OLD.id;
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS inv_stock_exceptions_guard_trg ON public.inv_stock_exceptions;
CREATE TRIGGER inv_stock_exceptions_guard_trg BEFORE UPDATE OR DELETE ON public.inv_stock_exceptions
    FOR EACH ROW EXECUTE FUNCTION public.inv_stock_exceptions_guard();

COMMIT;
