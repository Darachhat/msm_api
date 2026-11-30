-- =============================================================================
-- Migration 017: base_data.shift (ព្រឹក / រសៀល / យប់) & FK from data.patient_dispensing
-- =============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS base_data.shift (
    id               uuid NOT NULL DEFAULT gen_random_uuid(),
    code             varchar(20) NOT NULL,
    name             varchar(100) NOT NULL,
    name_kh          varchar(100) NOT NULL,
    start_time       varchar(5),
    end_time         varchar(5),
    record_order     smallint NOT NULL DEFAULT 0,
    status_code      varchar(20) NOT NULL DEFAULT 'ACTIVE',
    created_datetime timestamp without time zone NOT NULL DEFAULT now(),
    updated_datetime timestamp without time zone,
    deleted_datetime timestamp without time zone,
    created_by       varchar(100),
    updated_by       varchar(100),
    deleted_by       varchar(100),
    CONSTRAINT shift_pkey PRIMARY KEY (id),
    CONSTRAINT shift_code_key UNIQUE (code)
);

INSERT INTO base_data.shift (code, name, name_kh, start_time, end_time, record_order) VALUES
    ('MORNING', 'Morning', 'ព្រឹក', '07:00', '12:00', 1),
    ('AFTERNOON', 'Afternoon', 'រសៀល', '12:00', '17:00', 2),
    ('NIGHT', 'Night', 'យប់', '17:00', '07:00', 3)
ON CONFLICT (code) DO UPDATE
   SET name         = EXCLUDED.name,
       name_kh      = EXCLUDED.name_kh,
       start_time   = EXCLUDED.start_time,
       end_time     = EXCLUDED.end_time,
       record_order = EXCLUDED.record_order;

DELETE FROM base_data.shift
 WHERE code = 'DAY'
   AND NOT EXISTS (SELECT 1 FROM data.patient_dispensing WHERE shift_code = 'DAY');

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1
          FROM pg_constraint
         WHERE conname = 'patient_dispensing_shift_code_fkey'
    ) THEN
        ALTER TABLE data.patient_dispensing
            ADD CONSTRAINT patient_dispensing_shift_code_fkey
            FOREIGN KEY (shift_code) REFERENCES base_data.shift(code);
    END IF;
END $$;

COMMIT;
