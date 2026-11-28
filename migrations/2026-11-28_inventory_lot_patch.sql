-- Inventory Phase 1, lot-named issues and adjustments (I-D5). Additive: widens one CHECK constraint only.
-- inv_movement_lines.lot_id already exists (Step 1, nullable, references inv_lots). This allows a lot on issue and
-- adjustment lines. No existing column, table, row or behaviour changes; lines of kinds without a lot are unaffected.
BEGIN;
ALTER TABLE public.inv_movement_lines DROP CONSTRAINT IF EXISTS inv_lines_lot_kind_check;
ALTER TABLE public.inv_movement_lines ADD CONSTRAINT inv_lines_lot_kind_check
    CHECK (lot_id IS NULL OR kind IN ('opening', 'receipt', 'void', 'issue_job', 'adjustment'));
COMMIT;
