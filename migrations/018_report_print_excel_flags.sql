-- =============================================================================
-- Migration 018: allow_print / allow_excel flags on base_data.report_type + USAGE_LIST
-- =============================================================================

BEGIN;

ALTER TABLE IF EXISTS base_data.report_type
    ADD COLUMN IF NOT EXISTS allow_print boolean NOT NULL DEFAULT true,
    ADD COLUMN IF NOT EXISTS allow_excel boolean NOT NULL DEFAULT true;

INSERT INTO base_data.report_type (code, name, name_kh, description, day_start_time, record_order, allow_print, allow_excel) VALUES
    ('USAGE_LIST', 'Medicine Usage History', 'បញ្ជីការប្រើប្រាស់ឱសថ', 'Printable & exportable usage history list', '00:00', 7, true, true)
ON CONFLICT (code) DO NOTHING;

COMMIT;
