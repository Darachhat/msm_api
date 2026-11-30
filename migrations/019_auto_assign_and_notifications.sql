-- =============================================================================
-- Migration 019: Auto-assign daily usage flags & system notifications
-- =============================================================================

BEGIN;

ALTER TABLE IF EXISTS data.patient_dispensing
    ADD COLUMN IF NOT EXISTS is_auto_assigned     boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS auto_confirmed       boolean NOT NULL DEFAULT false,
    ADD COLUMN IF NOT EXISTS source_dispensing_id uuid NULL;

CREATE TABLE IF NOT EXISTS data.notification (
    id               uuid NOT NULL DEFAULT gen_random_uuid(),
    action           varchar(30) NOT NULL,
    entity_type      varchar(50) NOT NULL,
    entity_id        uuid NULL,
    title            varchar(255) NOT NULL,
    title_kh         varchar(255) NOT NULL,
    message          text NULL,
    message_kh       text NULL,
    actor_username   varchar(100) NULL,
    is_read          boolean NOT NULL DEFAULT false,
    status_code      varchar(20) NOT NULL DEFAULT 'ACTIVE',
    created_datetime timestamp without time zone NOT NULL DEFAULT now(),
    updated_datetime timestamp without time zone NULL,
    deleted_datetime timestamp without time zone NULL,
    created_by       varchar(100) NULL,
    updated_by       varchar(100) NULL,
    deleted_by       varchar(100) NULL,
    CONSTRAINT notification_pkey PRIMARY KEY (id)
);

ALTER TABLE IF EXISTS data.notification
    ADD COLUMN IF NOT EXISTS status_code      varchar(20) NOT NULL DEFAULT 'ACTIVE',
    ADD COLUMN IF NOT EXISTS updated_datetime timestamp without time zone NULL,
    ADD COLUMN IF NOT EXISTS deleted_datetime timestamp without time zone NULL,
    ADD COLUMN IF NOT EXISTS created_by       varchar(100) NULL,
    ADD COLUMN IF NOT EXISTS updated_by       varchar(100) NULL,
    ADD COLUMN IF NOT EXISTS deleted_by       varchar(100) NULL;

CREATE INDEX IF NOT EXISTS ix_notification_created_datetime ON data.notification (created_datetime DESC);
CREATE INDEX IF NOT EXISTS ix_notification_is_read ON data.notification (is_read);

COMMIT;
