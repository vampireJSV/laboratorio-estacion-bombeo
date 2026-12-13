import unittest
from datetime import datetime, timedelta, timezone

from gateway.alarms import COMM_LOSS, DEVICE_WIDE, STALE, AlarmConfig, AlarmEngine, ThresholdRule
from gateway.model import AlarmTransition, ProcessEvent, Quality, Sample

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)
DEV = "plc"


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def sample(var, value, t, quality=Quality.GOOD, device=DEV):
    return Sample(device, var, value, quality, at(t))


HIGH = ThresholdRule("level_high", "level", "high", limit=90, hysteresis=5, severity="critical", on_delay_s=3)
LOW = ThresholdRule("level_low", "level", "low", limit=15, hysteresis=5, severity="warning", on_delay_s=3)


def make(**kw):
    out = []
    cfg = AlarmConfig(**{"thresholds": (HIGH, LOW), **kw})
    return AlarmEngine(cfg, out.append), out


def kinds(out):
    return [(e.kind, e.rule) for e in out if isinstance(e, AlarmTransition)]


class ThresholdHigh(unittest.TestCase):
    def test_raises_only_after_on_delay(self):
        eng, out = make()
        eng.on_sample(sample("level", 91, 0))
        eng.on_sample(sample("level", 92, 2))
        self.assertEqual(kinds(out), [])                 # 2 s < 3 s: aún no
        eng.on_sample(sample("level", 92, 3))
        self.assertEqual(kinds(out), [("raise", "level_high")])
        self.assertEqual((out[0].value, out[0].severity), (92, "critical"))

    def test_a_spike_shorter_than_delay_never_alarms(self):
        eng, out = make()
        eng.on_sample(sample("level", 95, 0))
        eng.on_sample(sample("level", 80, 1))            # vuelve a normal: el retardo se reinicia
        eng.on_sample(sample("level", 95, 2))
        eng.on_sample(sample("level", 95, 4))            # solo 2 s desde el reinicio
        self.assertEqual(kinds(out), [])

    def test_hysteresis_does_not_clear_inside_the_band(self):
        eng, out = make()
        for t, v in [(0, 91), (3, 91)]:
            eng.on_sample(sample("level", v, t))
        for t, v in [(4, 89), (5, 87), (6, 86), (7, 90.5), (8, 85.1)]:   # dentro de la banda (85, 90)
            eng.on_sample(sample("level", v, t))
        self.assertEqual(kinds(out), [("raise", "level_high")])          # sigue activa, no parpadea
        eng.on_sample(sample("level", 85, 9))                            # <= 90 - 5: se cierra
        self.assertEqual(kinds(out), [("raise", "level_high"), ("clear", "level_high")])
        self.assertEqual(out[-1].value, 85)

    def test_no_duplicate_raise_while_active(self):
        eng, out = make()
        for t in range(0, 20):
            eng.on_sample(sample("level", 95, t))
        self.assertEqual(kinds(out), [("raise", "level_high")])

    def test_can_raise_again_after_clearing(self):
        eng, out = make()
        for t, v in [(0, 95), (3, 95), (4, 80), (5, 95), (8, 95)]:
            eng.on_sample(sample("level", v, t))
        self.assertEqual(kinds(out), [("raise", "level_high"), ("clear", "level_high"), ("raise", "level_high")])

    def test_exactly_at_limit_counts_as_breach(self):
        eng, out = make()
        eng.on_sample(sample("level", 90, 0))
        eng.on_sample(sample("level", 90, 3))
        self.assertEqual(kinds(out), [("raise", "level_high")])


class ThresholdLow(unittest.TestCase):
    def test_low_raises_and_clears_with_hysteresis(self):
        eng, out = make()
        for t, v in [(0, 14), (3, 14), (4, 18), (5, 19.9)]:
            eng.on_sample(sample("level", v, t))
        self.assertEqual(kinds(out), [("raise", "level_low")])
        eng.on_sample(sample("level", 20, 6))                            # >= 15 + 5
        self.assertEqual(kinds(out), [("raise", "level_low"), ("clear", "level_low")])


class OnlyTrustedData(unittest.TestCase):
    def test_non_good_samples_do_not_trigger_or_clear(self):
        eng, out = make()
        for t in (0, 3):
            eng.on_sample(sample("level", 99, t, Quality.UNCERTAIN))
        self.assertEqual(kinds(out), [])
        eng.on_sample(sample("level", None, 5, Quality.NO_COMM))
        eng.on_sample(sample("level", None, 6, Quality.BAD))
        self.assertEqual(kinds(out), [])

    def test_active_alarm_is_kept_when_data_turns_bad(self):
        eng, out = make()
        eng.on_sample(sample("level", 95, 0)); eng.on_sample(sample("level", 95, 3))
        eng.on_sample(sample("level", None, 5, Quality.BAD))
        self.assertEqual(kinds(out), [("raise", "level_high")])          # no se cierra por falta de datos fiables

    def test_devices_are_independent(self):
        eng, out = make()
        for t in (0, 3):
            eng.on_sample(sample("level", 95, t, device="a"))
        eng.on_sample(sample("level", 50, 3, device="b"))
        self.assertEqual([(e.device, e.kind) for e in out], [("a", "raise")])


class TickCoversSilentSources(unittest.TestCase):
    def test_pending_threshold_fires_on_tick_without_new_samples(self):
        # OPC UA solo avisa de cambios: un valor alto y estable no genera más muestras.
        eng, out = make()
        eng.on_sample(sample("level", 95, 0))
        self.assertEqual(kinds(out), [])
        eng.tick(at(2))
        self.assertEqual(kinds(out), [])
        eng.tick(at(3.5))
        self.assertEqual(kinds(out), [("raise", "level_high")])

    def test_pending_is_dropped_when_device_goes_down(self):
        eng, out = make()
        eng.on_sample(sample("level", 95, 0))
        eng.on_source_state(DEV, "down", at(1))
        eng.tick(at(10))
        self.assertNotIn(("raise", "level_high"), kinds(out))


class CommLoss(unittest.TestCase):
    def test_alarm_only_after_delay_and_clears_on_up(self):
        eng, out = make(comm_loss_delay_s=5)
        eng.on_source_state(DEV, "up", at(0))
        eng.on_source_state(DEV, "down", at(10))
        eng.tick(at(12)); eng.tick(at(14.9))
        self.assertEqual(kinds(out), [])
        eng.tick(at(15))
        self.assertEqual(kinds(out), [("raise", COMM_LOSS)])
        self.assertEqual(out[0].variable, DEVICE_WIDE)
        eng.on_source_state(DEV, "up", at(40))
        self.assertEqual(kinds(out), [("raise", COMM_LOSS), ("clear", COMM_LOSS)])

    def test_micro_outage_never_alarms(self):
        eng, out = make(comm_loss_delay_s=5)
        eng.on_source_state(DEV, "down", at(10))
        eng.tick(at(12))
        eng.on_source_state(DEV, "up", at(13))
        eng.tick(at(30))
        self.assertEqual(kinds(out), [])

    def test_repeated_ticks_do_not_duplicate(self):
        eng, out = make(comm_loss_delay_s=5)
        eng.on_source_state(DEV, "down", at(0))
        for t in range(5, 30):
            eng.tick(at(t))
        self.assertEqual(kinds(out), [("raise", COMM_LOSS)])


class Stale(unittest.TestCase):
    def cfg(self):
        return {"stale_after_s": {DEV: {"level": 5.0}}}

    def test_stale_when_device_up_but_variable_silent(self):
        eng, out = make(**self.cfg())
        eng.on_source_state(DEV, "up", at(0))
        eng.on_sample(sample("level", 50, 1))
        eng.tick(at(5)); eng.tick(at(6))                  # 5 s desde el último dato: aún no (> 5)
        self.assertEqual(kinds(out), [])
        eng.tick(at(6.5))
        self.assertEqual(kinds(out), [("raise", STALE)])
        self.assertEqual(out[0].variable, "level")

    def test_stale_clears_when_valid_data_returns(self):
        eng, out = make(**self.cfg())
        eng.on_source_state(DEV, "up", at(0))
        eng.tick(at(7))
        eng.on_sample(sample("level", 50, 8))
        self.assertEqual(kinds(out), [("raise", STALE), ("clear", STALE)])

    def test_bad_samples_do_not_count_as_fresh(self):
        eng, out = make(**self.cfg())
        eng.on_source_state(DEV, "up", at(0))
        for t in range(1, 8):
            eng.on_sample(sample("level", None, t, Quality.BAD))
        eng.tick(at(8))
        self.assertEqual(kinds(out), [("raise", STALE)])

    def test_stale_is_superseded_by_comm_loss_and_not_raised_while_down(self):
        eng, out = make(**self.cfg(), comm_loss_delay_s=5)
        eng.on_source_state(DEV, "up", at(0))
        eng.tick(at(7))                                    # stale activa
        eng.on_source_state(DEV, "down", at(8))
        self.assertEqual(kinds(out), [("raise", STALE), ("clear", STALE)])
        self.assertIn("superada", out[-1].detail)
        eng.tick(at(30))                                   # con el dispositivo caído solo debe subir comm_loss
        self.assertEqual(kinds(out)[2:], [("raise", COMM_LOSS)])

    def test_grace_period_after_reconnect(self):
        eng, out = make(**self.cfg())
        eng.on_source_state(DEV, "up", at(0))
        eng.on_source_state(DEV, "down", at(1))
        eng.on_source_state(DEV, "up", at(100))            # no debe saltar stale por el tiempo que estuvo caído
        eng.tick(at(103))
        self.assertEqual(kinds(out), [])

    def test_variable_not_configured_is_never_stale(self):
        eng, out = make(**self.cfg())                      # OPC UA no se configura: "sin datos" es normal
        eng.on_source_state("opcua", "up", at(0))
        eng.on_sample(sample("pump_running", 1, 0, device="opcua"))
        eng.tick(at(3600))
        self.assertEqual(kinds(out), [])


class StateChanges(unittest.TestCase):
    def cfg(self):
        return {"state_variables": frozenset({"pump_running"})}

    def test_first_value_is_not_an_event_changes_are(self):
        eng, out = make(**self.cfg())
        eng.on_sample(sample("pump_running", 0, 0))
        eng.on_sample(sample("pump_running", 0, 1))
        self.assertEqual(out, [])
        eng.on_sample(sample("pump_running", 1, 2))
        eng.on_sample(sample("pump_running", 0, 5))
        self.assertEqual([(e.old_value, e.new_value) for e in out], [(0, 1), (1, 0)])
        self.assertTrue(all(isinstance(e, ProcessEvent) for e in out))

    def test_change_seen_after_outage_is_flagged(self):
        eng, out = make(**self.cfg())
        eng.on_sample(sample("pump_running", 0, 0))
        eng.on_source_state(DEV, "down", at(1))
        eng.on_source_state(DEV, "up", at(20))
        eng.on_sample(sample("pump_running", 1, 21))
        self.assertEqual(len(out), 1)
        self.assertIn("pérdida de comunicación", out[0].detail)
        eng.on_sample(sample("pump_running", 0, 22))       # un cambio posterior ya no lleva la anotación
        self.assertEqual(out[1].detail, "")

    def test_unchanged_value_after_outage_is_silent(self):
        eng, out = make(**self.cfg())
        eng.on_sample(sample("pump_running", 1, 0))
        eng.on_source_state(DEV, "down", at(1)); eng.on_source_state(DEV, "up", at(5))
        eng.on_sample(sample("pump_running", 1, 6))
        self.assertEqual(out, [])

    def test_uncertain_sample_does_not_count_as_state(self):
        eng, out = make(**self.cfg())
        eng.on_sample(sample("pump_running", 0, 0))
        eng.on_sample(sample("pump_running", 1, 1, Quality.UNCERTAIN))   # p. ej. mensaje MQTT retenido
        self.assertEqual(out, [])

    def test_other_variables_do_not_generate_events(self):
        eng, out = make(**self.cfg())
        eng.on_sample(sample("level", 50, 0)); eng.on_sample(sample("level", 60, 1))
        self.assertEqual(out, [])


class Restore(unittest.TestCase):
    def test_restored_alarm_can_be_cleared_and_is_not_raised_twice(self):
        eng, out = make()
        eng.restore([(DEV, "level", "level_high")])
        for t in (0, 3):
            eng.on_sample(sample("level", 95, t))
        self.assertEqual(kinds(out), [])                   # ya estaba activa: no se vuelve a abrir
        eng.on_sample(sample("level", 80, 4))
        self.assertEqual(kinds(out), [("clear", "level_high")])

    def test_restored_comm_loss_clears_when_device_is_up(self):
        eng, out = make()
        eng.restore([(DEV, DEVICE_WIDE, COMM_LOSS)])
        eng.on_source_state(DEV, "up", at(0))
        self.assertEqual(kinds(out), [("clear", COMM_LOSS)])


class RestoreRace(unittest.TestCase):
    """Al arrancar, fuentes y base de datos se conectan en paralelo: el orden no debe importar."""

    def test_device_already_up_when_restore_arrives_clears_stale_comm_loss(self):
        eng, out = make()
        eng.on_source_state(DEV, "up", at(0))             # la fuente conecta ANTES de que se restaure la BD
        eng.restore([(DEV, DEVICE_WIDE, COMM_LOSS)], now=at(1))
        self.assertEqual(kinds(out), [("clear", COMM_LOSS)])
        self.assertNotIn((DEV, DEVICE_WIDE, COMM_LOSS), eng.active)

    def test_device_still_down_when_restore_arrives_keeps_the_alarm(self):
        eng, out = make()
        eng.on_source_state(DEV, "down", at(0))
        eng.restore([(DEV, DEVICE_WIDE, COMM_LOSS)], now=at(1))
        self.assertEqual(kinds(out), [])
        self.assertIn((DEV, DEVICE_WIDE, COMM_LOSS), eng.active)

    def test_restore_before_up_still_works(self):
        eng, out = make()
        eng.restore([(DEV, DEVICE_WIDE, COMM_LOSS)], now=at(0))
        eng.on_source_state(DEV, "up", at(1))
        self.assertEqual(kinds(out), [("clear", COMM_LOSS)])


class RuleValidation(unittest.TestCase):
    def test_bad_direction(self):
        with self.assertRaises(ValueError):
            ThresholdRule("x", "level", "middle", 1, 0)

    def test_negative_hysteresis(self):
        with self.assertRaises(ValueError):
            ThresholdRule("x", "level", "high", 1, -1)


if __name__ == "__main__":
    unittest.main()
