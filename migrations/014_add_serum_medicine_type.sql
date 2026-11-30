-- =============================================================================
-- Migration 014: Add SERUM medicine type and move Serum / Sérum medicines to it
-- =============================================================================

BEGIN;

INSERT INTO base_data.medicine_category
    (code, name, name_kh, record_order, color, is_narcotic, requires_doctor, default_form_code, is_system)
VALUES
    ('SERUM', 'Serum', 'សេរ៉ូម', 4, '#0891b2', false, false, 'FL', false)
ON CONFLICT (code) DO NOTHING;

UPDATE base_data.medicine
   SET category_code = 'SERUM'
 WHERE code IN (
     'INJ_SERUM_DEXTROSE_500ML',
     'INJ_SERUM_DEXTROSE_5_500ML',
     'INJ_SERUM_DEXTROSE_10_500ML',
     'INJ_SERUM_LACTATE_500ML',
     'INJ_SERUM_LACTATE_1000ML',
     'INJ_SERUM_SALE_0_9_100ML',
     'INJ_S_RUM_SALE_0_9_500ML',
     'INJ_S_RUM_SALE_0_9_1000ML'
 )
    OR name ~* '^s[eé]rum\b';

COMMIT;
