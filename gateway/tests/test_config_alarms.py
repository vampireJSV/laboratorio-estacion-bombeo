"""El motor de alarmas con la CONFIGURACIÓN REAL de config.py (no con reglas de juguete).

Las pruebas de test_alarms.py comprueban la lógica con reglas inventadas. Estas comprueban que los valores reales del
laboratorio (umbrales, histéresis, retardos, qué fuentes tienen regla "sin datos") hacen lo que la documentación dice.
Las cifras esperadas están escritas a propósito aquí, a mano: si alguien cambia config.py, esta prueba falla y obliga
a actualizar también docs/fase3-alarmas.md.
"""

import unittest
from datetime import datetime, timedelta, timezone

from gateway import config
from gateway.alarms import COMM_LOSS, STALE, AlarmEngine
from gateway.model import AlarmTransition, Quality, Sample

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)
DEV = config.MODBUS_DEVICE


def at(s: float) -> datetime:
    return T0 + timedelta(seconds=s)


def engine():
    out = []
    eng = AlarmEngine(config.alarm_config(), out.append)
    eng.on_source_state(DEV, "up", at(0))
    return eng, out


def raised(out):
    return [(e.rule, e.severity) for e in out if isinstance(e, AlarmTransition) and e.kind == "raise"]


def cleared(out):
    return [e.rule for e in out if isinstance(e, AlarmTransition) and e.kind == "clear"]


NEUTRAL = {"level": 50.0, "pressure": 1.0, "temperature": 20.0, "flow_in": 40.0}  # valores normales: no alarman


def feed(eng, variable, values, start=0.0, step=1.0, device=DEV):
    for i, v in enumerate(values):
        eng.on_sample(Sample(device, variable, v, Quality.GOOD, at(start + i * step)))


# variable, dirección, límite, histéresis, severidad, retardo, valor que debe alarmar, valor dentro de la banda, valor que cierra
EXPECTED = {
    "level_high":       ("level", "high", 90.0, 5.0, "critical", 3.0, 91.0, 87.0, 84.9),
    "level_low":        ("level", "low", 15.0, 5.0, "warning", 3.0, 14.0, 18.0, 20.1),
    "pressure_high":    ("pressure", "high", 6.0, 0.5, "critical", 3.0, 6.2, 5.8, 5.4),
    "temperature_high": ("temperature", "high", 30.0, 2.0, "warning", 10.0, 31.0, 29.0, 27.9),
}


class ConfiguredThresholds(unittest.TestCase):
    def test_config_matches_the_documented_values(self):
        actual = {t.id: (t.variable, t.direction, t.limit, t.hysteresis, t.severity, t.on_delay_s) for t in config.THRESHOLDS}
        self.assertEqual(actual, {k: v[:6] for k, v in EXPECTED.items()})

    def test_each_rule_raises_holds_in_the_band_and_clears(self):
        for rule_id, (var, _dir, limit, hyst, severity, delay, bad, in_band, ok) in EXPECTED.items():
            with self.subTest(rule=rule_id):
                eng, out = engine()
                feed(eng, var, [bad] * int(delay), start=0)                       # menos que el retardo: nada
                self.assertEqual(raised(out), [], "no debe alarmar antes del retardo")
                eng.on_sample(Sample(DEV, var, bad, Quality.GOOD, at(delay)))     # cumple el retardo: alarma
                self.assertEqual(raised(out), [(rule_id, severity)])
                eng.on_sample(Sample(DEV, var, in_band, Quality.GOOD, at(delay + 1)))
                self.assertEqual(cleared(out), [], "dentro de la banda de histéresis sigue activa")
                eng.on_sample(Sample(DEV, var, ok, Quality.GOOD, at(delay + 2)))
                self.assertEqual(cleared(out), [rule_id], "fuera de la banda se cierra")

    def test_a_blip_shorter_than_the_delay_never_alarms(self):
        for rule_id, (var, _d, _l, _h, _s, delay, bad, _b, ok) in EXPECTED.items():
            with self.subTest(rule=rule_id):
                eng, out = engine()
                eng.on_sample(Sample(DEV, var, bad, Quality.GOOD, at(0)))
                eng.on_sample(Sample(DEV, var, ok, Quality.GOOD, at(delay - 0.5)))
                eng.on_sample(Sample(DEV, var, bad, Quality.GOOD, at(delay)))
                eng.on_sample(Sample(DEV, var, bad, Quality.GOOD, at(delay + delay - 0.5)))
                self.assertEqual(raised(out), [])

    def test_normal_operation_range_never_alarms(self):
        """Rango normal del simulador (ver config.py): nivel 30–70 %, presión 0,8–4,6 bar, temperatura 16–23 °C."""
        eng, out = engine()
        for i in range(600):
            eng.on_sample(Sample(DEV, "level", 30 + (i % 41), Quality.GOOD, at(i)))
            eng.on_sample(Sample(DEV, "pressure", 0.8 if i % 2 else 4.6, Quality.GOOD, at(i)))
            eng.on_sample(Sample(DEV, "temperature", 16 + (i % 8), Quality.GOOD, at(i)))
        self.assertEqual(out, [])


class ConfiguredStaleAndCommLoss(unittest.TestCase):
    def test_modbus_variables_go_stale_after_5_s_without_valid_data_even_if_the_device_is_up(self):
        """Es el caso real de un unit id mal configurado: el PLC responde (device up) pero con excepción (muestras bad)."""
        eng, out = engine()
        names = [v.name for v in config.MODBUS_VARS]
        for n in names:
            eng.on_sample(Sample(DEV, n, NEUTRAL.get(n, 1.0), Quality.GOOD, at(0)))
        for t in range(1, 8):
            for n in names:
                eng.on_sample(Sample(DEV, n, None, Quality.BAD, at(t)))
            eng.tick(at(t))
            if t < 5:
                self.assertEqual(raised(out), [], f"a los {t} s todavía no")
        self.assertEqual(sorted(r for r, _ in raised(out)), [STALE] * len(names))
        self.assertEqual(len({e.variable for e in out if e.rule == STALE}), len(names))

    def test_mqtt_waits_10_s_and_opcua_is_never_stale(self):
        out = []
        eng = AlarmEngine(config.alarm_config(), out.append)  # sin Modbus: solo MQTT y OPC UA
        for device in (config.MQTT_DEVICE, config.OPCUA_DEVICE):
            eng.on_source_state(device, "up", at(0))
        for var in config.MQTT_TOPICS.values():
            eng.on_sample(Sample(config.MQTT_DEVICE, var, NEUTRAL.get(var, 1.0), Quality.GOOD, at(0)))
        for var in config.OPCUA_NODES:
            eng.on_sample(Sample(config.OPCUA_DEVICE, var, NEUTRAL.get(var, 1.0), Quality.GOOD, at(0)))
        eng.tick(at(10.0))                      # «más de 10 s»: exactamente 10 s todavía no
        self.assertEqual(raised(out), [])
        eng.tick(at(10.1))
        self.assertEqual({e.device for e in out}, {config.MQTT_DEVICE})
        self.assertEqual(len(out), len(config.MQTT_TOPICS))
        eng.tick(at(3600))  # OPC UA nunca avisa de "sin datos": solo avisa de cambios
        self.assertNotIn(config.OPCUA_DEVICE, {e.device for e in out})

    def test_comm_loss_opens_after_exactly_the_configured_delay_and_is_critical(self):
        eng, out = engine()
        eng.on_source_state(DEV, "down", at(10))
        eng.tick(at(14.9))
        self.assertEqual(raised(out), [])
        eng.tick(at(15.0))
        self.assertEqual(raised(out), [(COMM_LOSS, "critical")])
        eng.on_source_state(DEV, "up", at(20))
        self.assertEqual(cleared(out), [COMM_LOSS])


class ConfigConsistency(unittest.TestCase):
    def test_every_threshold_variable_is_known_and_published(self):
        published = {v for vs in config.catalog().values() for v in vs}
        for t in config.THRESHOLDS:
            self.assertIn(t.variable, config.VARIABLES, t.id)
            self.assertIn(t.variable, published, t.id)
        self.assertEqual(len({t.id for t in config.THRESHOLDS}), len(config.THRESHOLDS), "ids de regla repetidos")

    def test_stale_config_refers_to_published_variables(self):
        cat = config.catalog()
        for device, variables in config.STALE_AFTER_S.items():
            self.assertIn(device, cat)
            for v in variables:
                self.assertIn(v, cat[device], f"{device}/{v}")
        self.assertNotIn(config.OPCUA_DEVICE, config.STALE_AFTER_S)

    def test_catalog_matches_each_source_definition(self):
        cat = config.catalog()
        self.assertEqual(cat[config.MODBUS_DEVICE], [v.name for v in config.MODBUS_VARS])
        self.assertEqual(cat[config.OPCUA_DEVICE], list(config.OPCUA_NODES))
        self.assertEqual(cat[config.MQTT_DEVICE], list(config.MQTT_TOPICS.values()))
        for variables in cat.values():
            for v in variables:
                self.assertIn(v, config.VARIABLES)


if __name__ == "__main__":
    unittest.main()
