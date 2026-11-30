-- =============================================================================
-- Migration 015: Patient date_in/date_out as timestamp & base_data.discharge_type
-- =============================================================================

BEGIN;

CREATE TABLE IF NOT EXISTS base_data.discharge_type (
    id               uuid NOT NULL DEFAULT gen_random_uuid(),
    code             varchar(50) NOT NULL,
    name             varchar(150) NOT NULL,
    name_kh          varchar(150) NOT NULL,
    record_order     smallint NOT NULL DEFAULT 0,
    status_code      varchar(20) NOT NULL DEFAULT 'ACTIVE',
    created_datetime timestamp without time zone NOT NULL DEFAULT now(),
    updated_datetime timestamp without time zone,
    deleted_datetime timestamp without time zone,
    created_by       varchar(100),
    updated_by       varchar(100),
    deleted_by       varchar(100),
    CONSTRAINT discharge_type_pkey PRIMARY KEY (id),
    CONSTRAINT discharge_type_code_key UNIQUE (code)
);

INSERT INTO base_data.discharge_type (code, name, name_kh, record_order) VALUES
    ('DEATH', 'Death', 'ស្លាប់', 1),
    ('TRANSFER', 'Transferred / Referred', 'បញ្ជូន', 2),
    ('REQUESTED', 'Requested discharge', 'សុំចេញ', 3)
ON CONFLICT (code) DO NOTHING;

ALTER TABLE IF EXISTS data.patient
    ALTER COLUMN date_in TYPE timestamp without time zone USING date_in::timestamp,
    ALTER COLUMN date_out TYPE timestamp without time zone USING date_out::timestamp,
    ADD COLUMN IF NOT EXISTS discharge_type_code varchar(50) REFERENCES base_data.discharge_type(code);

COMMIT;
