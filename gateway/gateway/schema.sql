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

-- Alarmas con ciclo de vida: se abren, quedan activas y se cierran. Una fila por aparición.
--   variable = '*' cuando afecta al dispositivo entero (rule = 'comm_loss').
CREATE TABLE IF NOT EXISTS alarms (
    id            bigserial PRIMARY KEY,
    device        text        NOT NULL,
    variable      text        NOT NULL,
    rule          text        NOT NULL,
    severity      text        NOT NULL CHECK (severity IN ('warning', 'critical')),
    state         text        NOT NULL CHECK (state IN ('active', 'cleared')),
    opened_ts     timestamptz NOT NULL,
    cleared_ts    timestamptz,
    opened_value  double precision,
    cleared_value double precision,
    detail        text        NOT NULL DEFAULT ''
);

-- Como máximo UNA alarma activa por (dispositivo, variable, regla): hace idempotente la apertura.
CREATE UNIQUE INDEX IF NOT EXISTS alarms_one_active ON alarms (device, variable, rule) WHERE state = 'active';
CREATE INDEX IF NOT EXISTS alarms_opened_ts ON alarms (opened_ts DESC);

-- Cambios de estado del proceso (bomba en marcha / parada, modo automático / manual…). No son alarmas.
CREATE TABLE IF NOT EXISTS process_events (
    ts        timestamptz NOT NULL,
    device    text        NOT NULL,
    variable  text        NOT NULL,
    old_value double precision NOT NULL,
    new_value double precision NOT NULL,
    detail    text        NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS process_events_device_ts ON process_events (device, variable, ts DESC);

-- Evidencia para auditoría: lo que entregó la fuente ANTES de decodificar (registros Modbus, DataValue de OPC UA,
-- topic y payload MQTT) y la regla aplicada. Se enlaza con measurements por (ts, device, variable): son el mismo
-- instante porque proceden de la misma muestra. Retención de 24 h (chunks de 1 h) para que no crezca sin límite.
CREATE TABLE IF NOT EXISTS raw_log (
    ts       timestamptz NOT NULL,
    device   text        NOT NULL,
    variable text        NOT NULL,
    raw      jsonb       NOT NULL
);

SELECT create_hypertable('raw_log', 'ts', chunk_time_interval => INTERVAL '1 hour', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS raw_log_device_variable_ts ON raw_log (device, variable, ts DESC);
SELECT add_retention_policy('raw_log', INTERVAL '24 hours', if_not_exists => TRUE);
