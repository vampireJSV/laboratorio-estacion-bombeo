import json
import unittest
from datetime import datetime, timedelta, timezone

from gateway.model import Quality
from gateway.normalize import coerce_value, parse_iso_timestamp, parse_mqtt_payload, quality_from_opcua_status

NOW = datetime(2026, 12, 13, 17, 0, 0, tzinfo=timezone.utc)


def payload(**kw):
    return json.dumps(kw).encode()


class OpcUaQuality(unittest.TestCase):
    def test_good_uncertain_bad(self):
        self.assertEqual(quality_from_opcua_status(0x00000000), Quality.GOOD)
        self.assertEqual(quality_from_opcua_status(0x40000000), Quality.UNCERTAIN)  # UncertainInitialValue family
        self.assertEqual(quality_from_opcua_status(0x80000000), Quality.BAD)        # Bad
        self.assertEqual(quality_from_opcua_status(0x80340000), Quality.BAD)        # BadNodeIdUnknown family
        self.assertEqual(quality_from_opcua_status(0xC0000000), Quality.BAD)

    def test_info_bits_in_low_half_do_not_change_severity(self):
        self.assertEqual(quality_from_opcua_status(0x00000400), Quality.GOOD)


class Coerce(unittest.TestCase):
    def test_values(self):
        self.assertEqual(coerce_value(True), 1.0)
        self.assertEqual(coerce_value(False), 0.0)
        self.assertEqual(coerce_value(3), 3.0)
        self.assertEqual(coerce_value(2.5), 2.5)

    def test_rejects(self):
        for bad in ("12", None, [1], float("nan"), float("inf")):
            self.assertIsNone(coerce_value(bad))


class IsoTimestamp(unittest.TestCase):
    def test_with_zone_converts_to_utc(self):
        ts = parse_iso_timestamp("2026-12-13T18:00:00+01:00")
        self.assertEqual(ts, datetime(2026, 12, 13, 17, 0, tzinfo=timezone.utc))

    def test_without_zone_is_not_guessed(self):
        self.assertIsNone(parse_iso_timestamp("2026-12-13T17:00:00"))

    def test_garbage(self):
        for bad in ("ayer", "", None, 5):
            self.assertIsNone(parse_iso_timestamp(bad))


class MqttPayload(unittest.TestCase):
    def test_normal(self):
        ts = (NOW - timedelta(seconds=1)).isoformat()
        value, source_ts, q = parse_mqtt_payload(payload(value=55.3, unit="%", ts=ts), False, NOW)
        self.assertEqual((value, q), (55.3, Quality.GOOD))
        self.assertEqual(source_ts, NOW - timedelta(seconds=1))

    def test_boolean_value(self):
        value, _, q = parse_mqtt_payload(payload(value=True, ts=NOW.isoformat()), False, NOW)
        self.assertEqual((value, q), (1.0, Quality.GOOD))

    def test_retained_is_uncertain_even_if_otherwise_fine(self):
        value, _, q = parse_mqtt_payload(payload(value=1.0, ts=NOW.isoformat()), True, NOW)
        self.assertEqual((value, q), (1.0, Quality.UNCERTAIN))

    def test_future_source_time_is_dropped_and_uncertain(self):
        ts = (NOW + timedelta(minutes=10)).isoformat()
        value, source_ts, q = parse_mqtt_payload(payload(value=2.0, ts=ts), False, NOW)
        self.assertEqual((value, source_ts, q), (2.0, None, Quality.UNCERTAIN))

    def test_small_clock_skew_is_tolerated(self):
        ts = (NOW + timedelta(seconds=2)).isoformat()
        _, source_ts, q = parse_mqtt_payload(payload(value=2.0, ts=ts), False, NOW)
        self.assertEqual(q, Quality.GOOD)
        self.assertIsNotNone(source_ts)

    def test_missing_ts_keeps_value(self):
        value, source_ts, q = parse_mqtt_payload(payload(value=7.0), False, NOW)
        self.assertEqual((value, source_ts, q), (7.0, None, Quality.GOOD))

    def test_unreadable_payloads_are_bad(self):
        for raw in (b"not json", b"\xff\xfe", b"[1,2]", b'{"value": "abc"}', b'{"unit": "%"}', b"null"):
            self.assertEqual(parse_mqtt_payload(raw, False, NOW), (None, None, Quality.BAD), raw)

    def test_nan_in_json_is_bad(self):
        self.assertEqual(parse_mqtt_payload(b'{"value": NaN}', False, NOW), (None, None, Quality.BAD))


if __name__ == "__main__":
    unittest.main()
