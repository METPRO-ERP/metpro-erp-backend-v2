-- Rollback for 2026-11-29_invoice_link.sql. Turn INVENTORY_INVOICE_LINK_ENABLED off first.
-- Refuses while any driven item, any automatic issue (source invoice) or any exception exists.
-- Once the first flag is set true, the switch is the rollback.
BEGIN;
DO $$
BEGIN
    IF to_regclass('public.inv_items') IS NOT NULL AND EXISTS (
        SELECT 1 FROM information_schema.columns WHERE table_schema = 'public' AND table_name = 'inv_items'
          AND column_name = 'drives_invoice_stock')
       AND EXISTS (SELECT 1 FROM public.inv_items WHERE drives_invoice_stock) THEN
        RAISE EXCEPTION 'a driven inventory item exists; the INVENTORY_INVOICE_LINK_ENABLED switch is the rollback now';
    END IF;
    IF to_regclass('public.inv_movements') IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.inv_movements WHERE source_type = 'invoice') THEN
        RAISE EXCEPTION 'an automatic invoice issue exists; the INVENTORY_INVOICE_LINK_ENABLED switch is the rollback now';
    END IF;
    IF to_regclass('public.inv_stock_exceptions') IS NOT NULL AND EXISTS (SELECT 1 FROM public.inv_stock_exceptions LIMIT 1) THEN
        RAISE EXCEPTION 'a stock exception exists; the INVENTORY_INVOICE_LINK_ENABLED switch is the rollback now';
    END IF;
END $$;
DROP TRIGGER IF EXISTS inv_stock_exceptions_guard_trg ON public.inv_stock_exceptions;
DROP FUNCTION IF EXISTS public.inv_stock_exceptions_guard();
DROP TABLE IF EXISTS public.inv_stock_exceptions;
DROP INDEX IF EXISTS public.inv_items_one_driver_per_product;
ALTER TABLE public.inv_items DROP CONSTRAINT IF EXISTS inv_items_drives_invoice_stock_check;
ALTER TABLE public.inv_items DROP COLUMN IF EXISTS drives_invoice_stock;
COMMIT;
