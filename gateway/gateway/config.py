"""Configuración del gateway: qué se lee, de dónde y con qué codificación.

El mapa de variables es DATO, no código disperso: añadir una variable es añadir una línea aquí.
Los endpoints y tiempos se pueden cambiar por variables de entorno.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

from gateway.alarms import AlarmConfig, ThresholdRule
from gateway.decoders import ModbusVar

# Catálogo común: nombre normalizado -> (unidad, descripción). Es lo que verá la interfaz.
VARIABLES: dict[str, tuple[str, str]] = {
    "level": ("%", "Nivel del depósito"),
    "pressure": ("bar", "Presión de impulsión"),
    "temperature": ("°C", "Temperatura del agua"),
    "flow_in": ("m3/h", "Caudal de entrada"),
    "pump_running": ("", "Bomba en marcha (0/1)"),
    "setpoint": ("%", "Nivel de arranque de la bomba"),
    "auto_mode": ("", "Modo automático (0/1)"),
}


def _env(name: str, default: str) -> str:
    return os.getenv(name, default)


# --- Modbus TCP: dispositivo "modbus-plc" -------------------------------------------------
MODBUS_DEVICE = "modbus-plc"
MODBUS_VARS: list[ModbusVar] = [
    ModbusVar("level", "input", 0, "u16", scale=10),
    ModbusVar("pressure", "input", 1, "u16", scale=100),
    ModbusVar("temperature", "input", 2, "i16", scale=10),
    ModbusVar("flow_in", "input", 3, "f32", word_order="big"),
    ModbusVar("pump_running", "discrete", 0, "bool"),
    ModbusVar("auto_mode", "coil", 0, "bool"),
    ModbusVar("setpoint", "holding", 0, "u16", scale=10),
]

# --- OPC UA: dispositivo "opcua-station" ----------------------------------------------------
OPCUA_DEVICE = "opcua-station"
OPCUA_NAMESPACE_URI = "urn:lab:pumping-station"
OPCUA_OBJECT = "PumpingStation"
# variable normalizada -> nombre de navegación del nodo (se resuelve por RUTA, no por NodeId numérico)
OPCUA_NODES: dict[str, str] = {
    "level": "Level",
    "pressure": "Pressure",
    "temperature": "Temperature",
    "flow_in": "FlowIn",
    "pump_running": "PumpRunning",
    "setpoint": "Setpoint",
    "auto_mode": "AutoMode",
}

# --- MQTT: dispositivo "mqtt-sensors" ---------------------------------------------------------
MQTT_DEVICE = "mqtt-sensors"
MQTT_TOPIC_PREFIX = "lab/mqtt-sensors"
MQTT_TOPICS: dict[str, str] = {  # sufijo del topic -> variable normalizada
    "level": "level",
    "pressure": "pressure",
    "temperature": "temperature",
    "flow_in": "flow_in",
    "pump_running": "pump_running",
}


# --- Alarmas -----------------------------------------------------------------------------------
# Rango normal del simulador: nivel 30–70 %, presión ~0,8 bar (bomba parada) o ~4,5 bar (en marcha),
# temperatura 16–23 °C. Los límites se eligen fuera de ese rango normal.
THRESHOLDS: tuple[ThresholdRule, ...] = (
    ThresholdRule("level_high", "level", "high", limit=90.0, hysteresis=5.0, severity="critical", on_delay_s=3.0),
    ThresholdRule("level_low", "level", "low", limit=15.0, hysteresis=5.0, severity="warning", on_delay_s=3.0),
    ThresholdRule("pressure_high", "pressure", "high", limit=6.0, hysteresis=0.5, severity="critical", on_delay_s=3.0),
    ThresholdRule("temperature_high", "temperature", "high", limit=30.0, hysteresis=2.0, severity="warning", on_delay_s=10.0),
)

# Variables cuyo CAMBIO se registra como evento de proceso (no son alarmas).
STATE_VARIABLES = frozenset({"pump_running", "auto_mode"})

# Tiempo máximo sin dato válido, solo para fuentes que envían de forma PERIÓDICA:
#   Modbus: sondeo cada 1 s  -> 5 s.      MQTT: el sensor publica cada 2 s -> 10 s.
# OPC UA NO se incluye a propósito: solo avisa de cambios, y "sin datos" es normal (lo cubre comm_loss).
STALE_AFTER_S: dict[str, dict[str, float]] = {
    MODBUS_DEVICE: {v.name: 5.0 for v in MODBUS_VARS},
    MQTT_DEVICE: {name: 10.0 for name in MQTT_TOPICS.values()},
}

COMM_LOSS_DELAY_S = 5.0  # una caída más corta (microcorte) no genera alarma


def alarm_config() -> AlarmConfig:
    return AlarmConfig(
        thresholds=THRESHOLDS,
        stale_after_s=STALE_AFTER_S,
        comm_loss_delay_s=COMM_LOSS_DELAY_S,
        state_variables=STATE_VARIABLES,
    )


def catalog() -> dict[str, list[str]]:
    """{dispositivo: [variables]} para generar NO_COMM al caer una fuente."""
    return {
        MODBUS_DEVICE: [v.name for v in MODBUS_VARS],
        OPCUA_DEVICE: list(OPCUA_NODES),
        MQTT_DEVICE: list(MQTT_TOPICS.values()),
    }


@dataclass(frozen=True)
class Settings:
    db_dsn: str
    modbus_host: str
    modbus_port: int
    modbus_unit: int
    modbus_poll_s: float
    opcua_url: str
    opcua_publish_ms: int
    mqtt_host: str
    mqtt_port: int
    io_timeout_s: float
    flush_interval_s: float
    flush_batch: int
    buffer_size: int
    health_file: str
    web_host: str
    web_port: int

    @staticmethod
    def from_env() -> "Settings":
        password = _env("LAB_DB_PASSWORD", "lab_dev_only")
        return Settings(
            db_dsn=_env("DB_DSN", f"postgresql://lab:{password}@timescaledb:5432/lab"),
            modbus_host=_env("MODBUS_HOST", "modbus-plc"),
            modbus_port=int(_env("MODBUS_PORT", "502")),
            modbus_unit=int(_env("MODBUS_UNIT_ID", "1")),
            modbus_poll_s=float(_env("MODBUS_POLL_SECONDS", "1.0")),
            opcua_url=_env("OPCUA_URL", "opc.tcp://opcua-station:4840/lab/pumping-station"),
            opcua_publish_ms=int(_env("OPCUA_PUBLISH_MS", "500")),
            mqtt_host=_env("MQTT_HOST", "mosquitto"),
            mqtt_port=int(_env("MQTT_PORT", "1883")),
            io_timeout_s=float(_env("IO_TIMEOUT_SECONDS", "3")),
            flush_interval_s=float(_env("FLUSH_INTERVAL_SECONDS", "1.0")),
            flush_batch=int(_env("FLUSH_BATCH", "500")),
            buffer_size=int(_env("BUFFER_SIZE", "50000")),
            health_file=_env("HEALTH_FILE", "/tmp/gateway.alive"),
            web_host=_env("WEB_HOST", "0.0.0.0"),  # dentro del contenedor; en el host solo se publica en 127.0.0.1
            web_port=int(_env("WEB_PORT", "8080")),
        )
