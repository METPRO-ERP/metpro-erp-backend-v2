-- Rollback for 2026-11-28_inventory_lot_patch.sql. Turn INVENTORY_ENABLED off first.
-- Refuses while any issue or adjustment line names a lot: from then the switch is the rollback.
-- With no such line it restores the Step 1 constraint and changes nothing else.
BEGIN;
DO $$
BEGIN
    IF to_regclass('public.inv_movement_lines') IS NOT NULL AND EXISTS (
        SELECT 1 FROM public.inv_movement_lines WHERE lot_id IS NOT NULL AND kind IN ('issue_job', 'adjustment') LIMIT 1) THEN
        RAISE EXCEPTION 'a lot-named issue or adjustment exists; the INVENTORY_ENABLED switch is the rollback now';
    END IF;
END $$;
ALTER TABLE public.inv_movement_lines DROP CONSTRAINT IF EXISTS inv_lines_lot_kind_check;
ALTER TABLE public.inv_movement_lines ADD CONSTRAINT inv_lines_lot_kind_check
    CHECK (lot_id IS NULL OR kind IN ('opening', 'receipt', 'void'));
COMMIT;
