-- Esquema del gateway. Idempotente: se ejecuta en cada arranque.

CREATE EXTENSION IF NOT EXISTS timescaledb;

-- Catálogo de variables por dispositivo (lo consumirá la interfaz).
CREATE TABLE IF NOT EXISTS variables (
    device      text NOT NULL,
    variable    text NOT NULL,
    unit        text NOT NULL DEFAULT '',
    description text NOT NULL DEFAULT '',
    PRIMARY KEY (device, variable)
);

-- Serie temporal normalizada.
--   ts         cuándo lo registró el gateway (UTC)
--   source_ts  cuándo dice la fuente que lo midió (NULL en Modbus)
--   value      NULL cuando no hay valor utilizable (quality = bad / no_comm)
CREATE TABLE IF NOT EXISTS measurements (
    ts        timestamptz      NOT NULL,
    device    text             NOT NULL,
    variable  text             NOT NULL,
    value     double precision,
    quality   text             NOT NULL CHECK (quality IN ('good', 'uncertain', 'bad', 'no_comm')),
    source_ts timestamptz
);

SELECT create_hypertable('measurements', 'ts', if_not_exists => TRUE);

CREATE INDEX IF NOT EXISTS measurements_device_variable_ts
    ON measurements (device, variable, ts DESC);

-- Cambios de estado de comunicación de cada dispositivo.
CREATE TABLE IF NOT EXISTS source_events (
    ts     timestamptz NOT NULL,
    device text        NOT NULL,
    state  text        NOT NULL CHECK (state IN ('up', 'down')),
    detail text        NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS source_events_device_ts ON source_events (device, ts DESC);
