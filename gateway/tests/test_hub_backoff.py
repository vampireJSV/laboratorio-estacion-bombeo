import random
import unittest
from datetime import datetime, timezone

from gateway.backoff import Backoff
from gateway.hub import Hub, SampleBuffer
from gateway.model import Quality, Sample

T0 = datetime(2026, 12, 13, 17, 0, 0, tzinfo=timezone.utc)


def s(n: int) -> Sample:
    return Sample("dev", "level", float(n), Quality.GOOD, T0)


class BufferTests(unittest.TestCase):
    def test_fifo(self):
        b = SampleBuffer(10)
        for i in range(5):
            b.add(s(i))
        self.assertEqual([x.value for x in b.take(3)], [0.0, 1.0, 2.0])
        self.assertEqual(len(b), 2)

    def test_overflow_drops_oldest_and_counts(self):
        b = SampleBuffer(3)
        for i in range(5):
            b.add(s(i))
        self.assertEqual(b.dropped, 2)
        self.assertEqual([x.value for x in b.take(10)], [2.0, 3.0, 4.0])

    def test_requeue_front_keeps_order_before_newer_items(self):
        b = SampleBuffer(10)
        for i in range(5):
            b.add(s(i))
        failed = b.take(3)           # 0,1,2 no se pudieron escribir
        b.add(s(5))                  # llega uno nuevo mientras tanto
        b.requeue_front(failed)
        self.assertEqual([x.value for x in b.take(10)], [0.0, 1.0, 2.0, 3.0, 4.0, 5.0])

    def test_requeue_over_capacity_drops_oldest(self):
        b = SampleBuffer(4)
        for i in range(4):
            b.add(s(i))
        failed = b.take(2)           # quedan 2,3
        b.add(s(4)); b.add(s(5))     # lleno: 2,3,4,5
        b.requeue_front(failed)      # 0,1,2,3,4,5 -> recorta los 2 más antiguos
        self.assertEqual([x.value for x in b.take(10)], [2.0, 3.0, 4.0, 5.0])
        self.assertEqual(b.dropped, 2)

    def test_invalid_size(self):
        with self.assertRaises(ValueError):
            SampleBuffer(0)


class HubTests(unittest.TestCase):
    def make(self):
        return Hub({"plc": ["level", "pressure"], "mqtt": ["level"]})

    def test_down_emits_event_and_no_comm_for_every_variable_of_that_device_only(self):
        hub = self.make()
        hub.source_up("plc", T0)
        hub.source_down("plc", T0, "timeout")
        batch = hub.samples.take(10)
        self.assertEqual(sorted((x.device, x.variable) for x in batch), [("plc", "level"), ("plc", "pressure")])
        self.assertTrue(all(x.quality is Quality.NO_COMM and x.value is None for x in batch))
        self.assertEqual([(e.device, e.state) for e in hub.events], [("plc", "up"), ("plc", "down")])

    def test_down_is_idempotent(self):
        hub = self.make()
        hub.source_down("plc", T0, "a")
        hub.source_down("plc", T0, "b")
        hub.source_down("plc", T0, "c")
        self.assertEqual(len(hub.samples), 2)
        self.assertEqual(len(hub.events), 1)

    def test_up_is_idempotent_and_recovery_cycle(self):
        hub = self.make()
        hub.source_up("plc", T0); hub.source_up("plc", T0)
        hub.source_down("plc", T0); hub.source_up("plc", T0)
        self.assertEqual([e.state for e in hub.events], ["up", "down", "up"])

    def test_unknown_device_down_still_records_event(self):
        hub = self.make()
        hub.source_down("ghost", T0, "x")
        self.assertEqual(len(hub.samples), 0)
        self.assertEqual(len(hub.events), 1)


class BackoffTests(unittest.TestCase):
    def test_grows_exponentially_and_caps(self):
        b = Backoff(initial=1, maximum=10, factor=2, jitter=0)
        self.assertEqual([b.next_delay() for _ in range(6)], [1, 2, 4, 8, 10, 10])

    def test_reset(self):
        b = Backoff(initial=1, maximum=10, jitter=0)
        b.next_delay(); b.next_delay()
        b.reset()
        self.assertEqual(b.next_delay(), 1)

    def test_jitter_within_bounds_and_deterministic_with_seed(self):
        a = Backoff(initial=4, maximum=4, jitter=0.25, rng=random.Random(7))
        c = Backoff(initial=4, maximum=4, jitter=0.25, rng=random.Random(7))
        da = [a.next_delay() for _ in range(50)]
        self.assertEqual(da, [c.next_delay() for _ in range(50)])
        self.assertTrue(all(3.0 <= d <= 5.0 for d in da))
        self.assertGreater(len(set(da)), 1)

    def test_invalid_params(self):
        for kw in ({"initial": 0}, {"initial": 5, "maximum": 1}, {"factor": 0.5}, {"jitter": 1.0}):
            with self.assertRaises(ValueError):
                Backoff(**kw)


if __name__ == "__main__":
    unittest.main()
