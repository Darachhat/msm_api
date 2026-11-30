-- =============================================================================
-- Migration 013: Medicine type management
--   - base_data.medicine_category becomes the single source of the medicine type/tab:
--     adds color, is_narcotic, requires_doctor, default_form_code, is_system
--   - base_data.medicine_form: adds is_system
--   - adds the NARCOTIC category and moves existing narcotic medicines into it
--   - medicine.is_narcotic is kept (kept in sync with the category by the API)
-- =============================================================================

BEGIN;

ALTER TABLE IF EXISTS base_data.medicine_category
    ADD COLUMN IF NOT EXISTS color             varchar(20),
    ADD COLUMN IF NOT EXISTS is_narcotic       boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS requires_doctor   boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS default_form_code varchar(50) REFERENCES base_data.medicine_form(code),
    ADD COLUMN IF NOT EXISTS is_system         boolean NOT NULL DEFAULT false;

ALTER TABLE IF EXISTS base_data.medicine_form
    ADD COLUMN IF NOT EXISTS is_system boolean NOT NULL DEFAULT false;

-- Existing categories
UPDATE base_data.medicine_category
   SET name = 'Pills', color = '#eb6834', default_form_code = 'TABLET', is_system = true
 WHERE code = 'TABLET';

UPDATE base_data.medicine_category
   SET name = 'Injection', color = '#2a78d6', default_form_code = 'AMP', is_system = true
 WHERE code = 'INJECTION';

-- New narcotic category
INSERT INTO base_data.medicine_category
    (code, name, name_kh, record_order, color, is_narcotic, requires_doctor, default_form_code, is_system)
VALUES
    ('NARCOTIC', 'Narcotic pain killer', 'ឱសថមានសារធាតុញៀន (បំបាត់ការឈឺចាប់)', 3, '#1baf7a', true, true, 'AMP', true)
ON CONFLICT (code) DO NOTHING;

-- Move narcotic medicines into the NARCOTIC category
UPDATE base_data.medicine
   SET category_code = 'NARCOTIC'
 WHERE is_narcotic = true
   AND category_code <> 'NARCOTIC';

-- Seeded forms cannot be deleted
UPDATE base_data.medicine_form
   SET is_system = true
 WHERE code IN ('TABLET', 'AMP', 'FL', 'SOLUTION', 'GEL', 'AEROSOL');

COMMIT;
