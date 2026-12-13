import unittest
from datetime import datetime, timedelta, timezone

from gateway.alarms import AlarmConfig, AlarmEngine, ThresholdRule
from gateway.hub import Hub
from gateway.model import AlarmTransition, Quality, Sample

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)


class HubEngineWiring(unittest.TestCase):
    def make(self):
        hub = Hub({"plc": ["level"]})
        cfg = AlarmConfig(
            thresholds=(ThresholdRule("level_high", "level", "high", 90, 5, "critical", on_delay_s=0),),
            comm_loss_delay_s=5,
        )
        hub.attach_engine(AlarmEngine(cfg, hub.record))
        return hub

    def test_samples_reach_the_engine_and_transitions_are_queued(self):
        hub = self.make()
        hub.emit(Sample("plc", "level", 95.0, Quality.GOOD, T0))
        self.assertEqual([(t.kind, t.rule) for t in hub.transitions], [("raise", "level_high")])
        self.assertEqual(len(hub.samples), 1)             # y la muestra se sigue guardando

    def test_source_down_and_up_reach_the_engine(self):
        hub = self.make()
        hub.source_down("plc", T0, "x")
        hub.tick(T0 + timedelta(seconds=6))
        self.assertEqual([(t.kind, t.rule) for t in hub.transitions], [("raise", "comm_loss")])
        hub.source_up("plc", T0 + timedelta(seconds=9))
        self.assertEqual([t.kind for t in hub.transitions], ["raise", "clear"])

    def test_engine_failure_never_interrupts_acquisition(self):
        hub = Hub({"plc": ["level"]})

        class Broken:
            active = frozenset()

            def on_sample(self, _): raise RuntimeError("bug en las reglas")
            def on_source_state(self, *_): raise RuntimeError("bug")
            def tick(self, _): raise RuntimeError("bug")

        hub.attach_engine(Broken())
        hub.emit(Sample("plc", "level", 50.0, Quality.GOOD, T0))   # no debe propagar
        hub.source_down("plc", T0, "x")
        hub.source_up("plc", T0)
        hub.tick(T0)
        # 1 muestra emitida + 1 NO_COMM (la única variable del dispositivo) al caer: no se perdió nada
        self.assertEqual(len(hub.samples), 2)
        self.assertEqual([e.state for e in hub.events], ["down", "up"])

    def test_hub_works_without_engine(self):
        hub = Hub({"plc": ["level"]})
        hub.emit(Sample("plc", "level", 1.0, Quality.GOOD, T0))
        hub.tick(T0)
        self.assertEqual(len(hub.samples), 1)


if __name__ == "__main__":
    unittest.main()
