-- =============================================================================
-- Migration 016: Report day cutoff setting (UTC+7) & UTC timestamps on usage/movements
-- =============================================================================

BEGIN;

ALTER TABLE IF EXISTS base_data.report_type
    ADD COLUMN IF NOT EXISTS day_start_time varchar(5) NOT NULL DEFAULT '00:00',
    ADD COLUMN IF NOT EXISTS record_order   smallint   NOT NULL DEFAULT 0;

INSERT INTO base_data.report_type (code, name, name_kh, description, day_start_time, record_order) VALUES
    ('WEEKLY_USAGE_REQUEST', 'Weekly Medicine Usage & Request', 'របាយការណ៍ចំណូលចំណាយ និងសំណើឱសថ', 'Multi-day usage breakdown with stock balance and request/supply', '00:00', 1),
    ('DAILY_STOCK', 'Daily Stock Income-Expense', 'របាយការណ៍ ចំណូល-ចំណាយ សម្ភារៈបរិក្ខាពេទ្យ-ឱសថប្រចាំថ្ងៃ', 'Daily opening, added, total, and remaining stock', '00:00', 2),
    ('DAILY_USAGE', 'Daily Patient Medicine Usage', 'របាយការណ៍ឱសថ បរិក្ខាពេទ្យ សំរាប់ឱសថយាម/ផ្នែកបច្ចេកទេស', 'Wide matrix of daily patient dispensing per medicine', '00:00', 3),
    ('NARCOTIC_USAGE', 'Narcotic Analgesic Usage', 'របាយការណ៍ប្រើប្រាស់ឱសថមានសារធាតុញៀន', 'Per-narcotic drug patient dispensing register with 3-role approval', '00:00', 4),
    ('MEDICINE_USAGE', 'Medicine Usage Report', 'របាយការណ៍ប្រើប្រាស់ឱសថតាមមុខថ្នាំ', 'Medicine usage summary by medicine', '00:00', 5),
    ('PATIENT_USAGE', 'Patient Usage Report', 'របាយការណ៍ប្រើប្រាស់ឱសថតាមអ្នកជំងឺ', 'Medicine usage summary by patient', '00:00', 6)
ON CONFLICT (code) DO UPDATE
   SET record_order = EXCLUDED.record_order;

ALTER TABLE IF EXISTS data.patient_dispensing
    ALTER COLUMN dispense_date TYPE timestamp without time zone USING dispense_date::timestamp;

ALTER TABLE IF EXISTS data.stock_movement
    ALTER COLUMN movement_date TYPE timestamp without time zone USING movement_date::timestamp;

COMMIT;
