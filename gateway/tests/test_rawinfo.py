import json
import unittest
from datetime import datetime, timezone

from gateway.decoders import ModbusVar, ReadBlock, decode
from gateway.hub import Hub
from gateway.model import Quality, Sample
from gateway.rawinfo import (event_raw, json_safe, modbus_decode_error_raw, modbus_exception_raw, modbus_raw, modbus_rule,
                             mqtt_decision, mqtt_raw, opcua_decision, opcua_raw)

T0 = datetime(2026, 12, 13, 18, 0, 0, tzinfo=timezone.utc)
LEVEL = ModbusVar("level", "input", 0, "u16", scale=10)
TEMP = ModbusVar("temperature", "input", 2, "i16", scale=10)
FLOW = ModbusVar("flow_in", "input", 3, "f32", word_order="big")
PUMP = ModbusVar("pump_running", "discrete", 0, "bool")
BLOCK = ReadBlock("input", 0, 5, (LEVEL, TEMP, FLOW))
BITS = ReadBlock("discrete", 0, 1, (PUMP,))


class JsonSafe(unittest.TestCase):
    def test_result_is_always_valid_for_postgres_jsonb(self):
        nasty = {"nan": float("nan"), "inf": float("inf"), "nul": "a\x00b", "long": "x" * 5000, "obj": object(),
                 "nested": [[[[1, 2]]]], "when": T0, "k\x00ey": 1}
        safe = json_safe(nasty)
        text = json.dumps(safe, allow_nan=False)  # allow_nan=False: lanzaría si quedase un NaN
        self.assertNotIn("\\u0000", text)
        self.assertEqual(safe["nan"], "nan")
        self.assertLessEqual(len(safe["long"]), 300)
        self.assertEqual(safe["when"], T0.isoformat())

    def test_plain_values_pass_through(self):
        self.assertEqual(json_safe({"a": 1, "b": 2.5, "c": True, "d": None, "e": "ok"}), {"a": 1, "b": 2.5, "c": True, "d": None, "e": "ok"})

    def test_huge_lists_are_truncated(self):
        self.assertEqual(len(json_safe(list(range(1000)))), 64)


class Modbus(unittest.TestCase):
    def test_rules_are_human_readable(self):
        self.assertEqual(modbus_rule(LEVEL), "u16 ÷ 10")
        self.assertEqual(modbus_rule(TEMP), "i16 (complemento a dos) ÷ 10")
        self.assertIn("ABCD", modbus_rule(FLOW))
        self.assertIn("CDAB", modbus_rule(ModbusVar("f", "input", 3, "f32", word_order="little")))
        self.assertEqual(modbus_rule(PUMP), "bit → 0/1")

    def test_raw_matches_what_decode_used(self):
        data = [632, 450, 0xFFE2, 0x4222, 0x3333]  # level 63.2, temp -3.0, flow ≈ 40.55
        for var in (LEVEL, TEMP, FLOW):
            piece = BLOCK.slice_for(var, data)
            raw = modbus_raw(BLOCK, var, piece)
            self.assertEqual(raw["raw"], piece)
            self.assertEqual(raw["address"], var.address)
            self.assertEqual(raw["read"], "FC04 inicio=0 cantidad=5")
        self.assertEqual(modbus_raw(BLOCK, TEMP, [0xFFE2])["hex"], "FFE2")
        self.assertEqual(decode(TEMP, [0xFFE2]), -3.0)  # lo que el raw muestra y lo que se decodifica es coherente
        self.assertEqual(modbus_raw(BLOCK, FLOW, [0x4222, 0x3333])["hex"], "4222 3333")

    def test_bits_and_function_codes(self):
        raw = modbus_raw(BITS, PUMP, [True])
        self.assertEqual((raw["raw"], raw["hex"], raw["read"]), ([1], "1", "FC02 inicio=0 cantidad=1"))
        self.assertTrue(modbus_raw(ReadBlock("coil", 0, 1, ()), PUMP, [False])["read"].startswith("FC01"))
        self.assertTrue(modbus_raw(ReadBlock("holding", 0, 1, ()), LEVEL, [1])["read"].startswith("FC03"))

    def test_negative_or_oversized_register_values_are_masked_to_16_bits(self):
        self.assertEqual(modbus_raw(BLOCK, LEVEL, [-2])["raw"], [0xFFFE])

    def test_exception_and_decode_error_explain_why_there_is_no_value(self):
        exc = modbus_exception_raw(BLOCK, 2)
        self.assertEqual(exc["exception"], 2)
        self.assertIn("bad", exc["decision"])
        err = modbus_decode_error_raw(BLOCK, FLOW, [0x7FC0, 0], "no finito")
        self.assertEqual((err["error"], err["raw"]), ("no finito", [0x7FC0, 0]))


class OpcuaAndMqtt(unittest.TestCase):
    def test_opcua_raw_and_decision(self):
        raw = opcua_raw("ns=2;i=3", "PumpingStation/Level", 55.5, 0, "Good", T0, T0, Quality.GOOD, True)
        self.assertEqual((raw["status"], raw["type"], raw["path"]), ("0x00000000", "float", "PumpingStation/Level"))
        json.dumps(raw, allow_nan=False)
        self.assertIn("bueno", raw["decision"])
        self.assertIn("incierto", opcua_decision(Quality.UNCERTAIN, 1, True))
        self.assertIn("sin valor", opcua_decision(Quality.BAD, 2, True))
        self.assertIn("no es un número", opcua_decision(Quality.BAD, 0, False))
        self.assertEqual(opcua_raw("n", "p", 1.0, 0x80350000, None, None, None, Quality.BAD, True)["status"], "0x80350000")

    def test_opcua_nan_value_cannot_break_json(self):
        raw = opcua_raw("n", "p", float("nan"), 0, "Good", None, None, Quality.BAD, False)
        json.dumps(raw, allow_nan=False)

    def test_mqtt_raw_keeps_payload_text_and_flags(self):
        raw = mqtt_raw("lab/x/level", b'{"value": 41.2}', True, 1, Quality.UNCERTAIN)
        self.assertEqual((raw["payload"], raw["bytes"], raw["retain"], raw["qos"]), ('{"value": 41.2}', 15, True, 1))
        self.assertIn("retenido", raw["decision"])

    def test_mqtt_binary_and_nul_payloads_are_safe(self):
        raw = mqtt_raw("t", b"\xff\xfe\x00{", False, 0, Quality.BAD)
        json.dumps(raw, allow_nan=False)
        self.assertNotIn("\x00", raw["payload"])
        self.assertIn("ilegible", raw["decision"])

    def test_mqtt_decisions(self):
        self.assertIn("good", mqtt_decision(Quality.GOOD, False))
        self.assertIn("futuro", mqtt_decision(Quality.UNCERTAIN, False))


class InTheHub(unittest.TestCase):
    def test_raw_does_not_affect_sample_equality_or_hash(self):
        a = Sample("d", "v", 1.0, Quality.GOOD, T0, raw={"x": 1})
        b = Sample("d", "v", 1.0, Quality.GOOD, T0)
        self.assertEqual(a, b)
        self.assertEqual(hash(a), hash(b))

    def test_source_down_samples_carry_the_reason(self):
        hub = Hub({"plc": ["level", "pressure"]})
        hub.source_down("plc", T0, "ConnectionError: timeout")
        taken = hub.samples.take(10)
        self.assertEqual(len(taken), 2)
        for s in taken:
            self.assertEqual(s.quality, Quality.NO_COMM)
            self.assertEqual(s.raw["event"], "source_down")
            self.assertIn("timeout", s.raw["detail"])

    def test_counters_per_device_and_quality(self):
        hub = Hub({"plc": ["level", "pressure"]})
        hub.emit(Sample("plc", "level", 1.0, Quality.GOOD, T0))
        hub.emit(Sample("plc", "level", 2.0, Quality.GOOD, T0))
        hub.emit(Sample("plc", "level", None, Quality.BAD, T0))
        hub.source_down("plc", T0)
        self.assertEqual(dict(hub.counters["plc"]), {"good": 2, "bad": 1, "no_comm": 2})


if __name__ == "__main__":
    unittest.main()
