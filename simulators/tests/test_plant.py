import unittest

from common import plant as p


def run(plant: p.Plant, seconds: float, dt: float = 10.0) -> list[p.Snapshot]:
    return [plant.step(dt) for _ in range(int(seconds / dt))]


class PumpControl(unittest.TestCase):
    def test_hysteresis_pump_starts_at_setpoint_and_stops_at_stop_level(self):
        plant = p.Plant(seed=1, setpoint=70.0, level=69.9)
        started = stopped = None
        for i in range(20000):
            snap = plant.step(10.0)
            if started is None and snap.pump_running:
                started = snap.level
            if started is not None and not snap.pump_running:
                stopped = snap.level
                break
        self.assertIsNotNone(started, "la bomba nunca arrancó")
        self.assertIsNotNone(stopped, "la bomba nunca paró")
        self.assertGreaterEqual(started, 69.9)
        self.assertLessEqual(stopped, p.STOP_LEVEL + 0.5)

    def test_pump_holds_state_inside_hysteresis_band(self):
        plant = p.Plant(seed=2, setpoint=70.0, level=50.0)
        plant.pump_running = True  # estaba en marcha y estamos entre 30 y 70
        plant.step(1.0)
        self.assertTrue(plant.pump_running)
        plant.pump_running = False
        plant.step(1.0)
        self.assertFalse(plant.pump_running)

    def test_manual_mode_follows_command(self):
        plant = p.Plant(seed=3, level=50.0)
        plant.auto_mode = False
        plant.manual_pump_cmd = True
        self.assertTrue(plant.step(1.0).pump_running)
        plant.manual_pump_cmd = False
        self.assertFalse(plant.step(1.0).pump_running)

    def test_dry_run_protection_overrides_manual_command(self):
        plant = p.Plant(seed=4, level=3.0)
        plant.auto_mode = False
        plant.manual_pump_cmd = True
        self.assertFalse(plant.step(1.0).pump_running)


class Limits(unittest.TestCase):
    def test_level_stays_in_range_over_long_run(self):
        plant = p.Plant(seed=5)
        for snap in run(plant, 3 * 86400, dt=30.0):
            self.assertGreaterEqual(snap.level, 0.0)
            self.assertLessEqual(snap.level, 100.0)

    def test_setpoint_is_clamped(self):
        plant = p.Plant(seed=6)
        self.assertEqual(plant.set_setpoint(10.0), p.MIN_SETPOINT)
        self.assertEqual(plant.set_setpoint(500.0), p.MAX_SETPOINT)
        self.assertEqual(plant.set_setpoint(75.0), 75.0)

    def test_pressure_higher_with_pump_on(self):
        plant = p.Plant(seed=7, level=50.0)
        off = run(plant, 600)[-1].pressure
        plant.auto_mode = False
        plant.manual_pump_cmd = True
        on = run(plant, 600)[-1].pressure
        self.assertGreater(on, off + 2.0)

    def test_rejects_non_positive_dt(self):
        with self.assertRaises(ValueError):
            p.Plant(seed=8).step(0)


class Determinism(unittest.TestCase):
    def test_same_seed_same_trace(self):
        a = [s.level for s in run(p.Plant(seed=42), 3600)]
        b = [s.level for s in run(p.Plant(seed=42), 3600)]
        self.assertEqual(a, b)

    def test_different_seed_different_trace(self):
        a = [s.flow_in for s in run(p.Plant(seed=1), 3600)]
        b = [s.flow_in for s in run(p.Plant(seed=2), 3600)]
        self.assertNotEqual(a, b)


if __name__ == "__main__":
    unittest.main()
