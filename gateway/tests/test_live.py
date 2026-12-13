import asyncio
import json
import unittest
from datetime import datetime, timezone

from gateway.hub import Hub
from gateway.live import QUEUE_SIZE, LiveState, frame
from gateway.model import AlarmTransition, ProcessEvent, Quality, Sample

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)


def parse(msg: str) -> tuple[str, dict]:
    lines = msg.strip().split("\n")
    assert lines[0].startswith("event: ") and lines[1].startswith("data: ") and len(lines) == 2, msg
    return lines[0][7:], json.loads(lines[1][6:])


class Framing(unittest.TestCase):
    def test_frame_is_one_event_one_data_line(self):
        event, data = parse(frame("sample", {"detail": "línea1\nlínea2", "v": 1.5}))
        self.assertEqual(event, "sample")
        self.assertEqual(data["detail"], "línea1\nlínea2")  # el salto de línea va escapado dentro del JSON


class Fanout(unittest.IsolatedAsyncioTestCase):
    async def test_subscribers_get_events_and_latest_is_kept(self):
        live = LiveState()
        sub = live.subscribe()
        live.on_sample(Sample("plc", "level", 55.5, Quality.GOOD, T0))
        event, data = parse(sub.queue.get_nowait())
        self.assertEqual((event, data["device"], data["variable"], data["value"], data["quality"]), ("sample", "plc", "level", 55.5, "good"))
        self.assertEqual(live.latest[("plc", "level")]["value"], 55.5)

    async def test_latest_keeps_only_the_newest_per_variable(self):
        live = LiveState()
        live.on_sample(Sample("plc", "level", 50.0, Quality.GOOD, T0))
        live.on_sample(Sample("plc", "level", None, Quality.NO_COMM, T0))
        self.assertEqual(len(live.latest), 1)
        self.assertEqual(live.latest[("plc", "level")]["quality"], "no_comm")
        self.assertIsNone(live.latest[("plc", "level")]["value"])

    async def test_no_subscribers_costs_nothing_and_does_not_fail(self):
        live = LiveState()
        live.on_transition(AlarmTransition(T0, "raise", "plc", "level", "level_high", "critical", 91.0))
        self.assertEqual(len(live), 0)

    async def test_unsubscribe_stops_delivery(self):
        live = LiveState()
        sub = live.subscribe()
        live.unsubscribe(sub)
        live.on_device("plc", "down", T0.isoformat())
        self.assertTrue(sub.queue.empty())

    async def test_slow_client_is_evicted_without_affecting_others(self):
        live = LiveState()
        slow, fast = live.subscribe(), live.subscribe()
        for i in range(QUEUE_SIZE + 5):
            live.on_sample(Sample("plc", "level", float(i), Quality.GOOD, T0))
            while not fast.queue.empty():  # el cliente rápido consume al instante
                fast.queue.get_nowait()
        self.assertTrue(slow.evicted)
        self.assertIsNone(slow.queue.get_nowait())  # lo único que le queda es la señal de cierre
        self.assertEqual(len(live), 1)
        self.assertEqual(live.evictions, 1)
        live.on_sample(Sample("plc", "level", 1.0, Quality.GOOD, T0))  # el rápido sigue recibiendo
        self.assertFalse(fast.queue.empty())

    async def test_alarm_and_process_payloads(self):
        live = LiveState()
        sub = live.subscribe()
        live.on_transition(AlarmTransition(T0, "raise", "plc", "level", "level_high", "critical", 91.0, "x"))
        live.on_process(ProcessEvent(T0, "plc", "pump_running", 0.0, 1.0))
        self.assertEqual(parse(sub.queue.get_nowait())[1]["rule"], "level_high")
        event, data = parse(sub.queue.get_nowait())
        self.assertEqual((event, data["old"], data["new"]), ("process", 0.0, 1.0))


class HubIntegration(unittest.IsolatedAsyncioTestCase):
    async def test_hub_feeds_live_including_no_comm_samples(self):
        hub = Hub({"plc": ["level", "pressure"]})
        live = LiveState()
        hub.attach_live(live)
        sub = live.subscribe()
        hub.emit(Sample("plc", "level", 40.0, Quality.GOOD, T0))
        hub.source_down("plc", T0, "caída")
        kinds = []
        while not sub.queue.empty():
            kinds.append(parse(sub.queue.get_nowait())[0])
        self.assertEqual(kinds, ["sample", "device", "sample", "sample"])  # muestra, caída, NO_COMM x2
        self.assertEqual(live.latest[("plc", "pressure")]["quality"], "no_comm")

    async def test_a_failing_live_never_breaks_acquisition(self):
        class Broken:
            def __getattr__(self, name):
                def boom(*a):
                    raise RuntimeError("fallo de la interfaz")
                return boom

        hub = Hub({"plc": ["level"]})
        hub.attach_live(Broken())
        with self.assertLogs("gateway.hub", level="ERROR"):
            hub.emit(Sample("plc", "level", 40.0, Quality.GOOD, T0))
            hub.source_down("plc", T0)
        self.assertEqual(len(hub.samples), 2)  # la muestra y la NO_COMM se guardaron igualmente


if __name__ == "__main__":
    unittest.main()
