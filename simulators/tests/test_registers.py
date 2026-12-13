import struct
import unittest

from modbus_sim import registers as r


class ScaledU16(unittest.TestCase):
    def test_roundtrip(self):
        self.assertEqual(r.encode_u16(55.3, r.SCALE_LEVEL), 553)
        self.assertAlmostEqual(r.decode_u16(553, r.SCALE_LEVEL), 55.3)

    def test_rounds_to_nearest_not_truncates(self):
        # 4.567 bar x100 = 456.7 -> 457 (truncar daría 456)
        self.assertEqual(r.encode_u16(4.567, r.SCALE_PRESSURE), 457)

    def test_saturates_instead_of_wrapping(self):
        self.assertEqual(r.encode_u16(-1.0, 10), 0)
        self.assertEqual(r.encode_u16(1e9, 10), 0xFFFF)


class SignedI16(unittest.TestCase):
    def test_positive(self):
        self.assertEqual(r.encode_i16(21.5, r.SCALE_TEMPERATURE), 215)
        self.assertAlmostEqual(r.decode_i16(215, r.SCALE_TEMPERATURE), 21.5)

    def test_negative_is_twos_complement(self):
        # -5.0 °C x10 = -50 -> 0xFFCE
        self.assertEqual(r.encode_i16(-5.0, r.SCALE_TEMPERATURE), 0xFFCE)
        self.assertAlmostEqual(r.decode_i16(0xFFCE, r.SCALE_TEMPERATURE), -5.0)

    def test_boundaries(self):
        self.assertEqual(r.decode_i16(0x7FFF, 1), 32767)
        self.assertEqual(r.decode_i16(0x8000, 1), -32768)
        self.assertEqual(r.encode_i16(1e9, 1), 0x7FFF)
        self.assertEqual(r.encode_i16(-1e9, 1), 0x8000)

    def test_reading_signed_as_unsigned_is_the_classic_bug(self):
        raw = r.encode_i16(-5.0, r.SCALE_TEMPERATURE)
        self.assertNotAlmostEqual(r.decode_u16(raw, r.SCALE_TEMPERATURE), -5.0)  # 6548.6, no -5.0


class Float32(unittest.TestCase):
    def test_known_vector_big_word_order(self):
        # 1.0 = 0x3F800000 -> [0x3F80, 0x0000]
        self.assertEqual(r.encode_float32(1.0), [0x3F80, 0x0000])
        # 40.5 = 0x42220000
        self.assertEqual(r.encode_float32(40.5), [0x4222, 0x0000])

    def test_little_word_order_swaps_words(self):
        self.assertEqual(r.encode_float32(40.5, "little"), [0x0000, 0x4222])

    def test_roundtrip_both_orders(self):
        for order in ("big", "little"):
            regs = r.encode_float32(123.456, order)
            self.assertAlmostEqual(r.decode_float32(regs, order), 123.456, places=3)

    def test_wrong_word_order_gives_garbage(self):
        regs = r.encode_float32(40.5, "big")
        self.assertNotAlmostEqual(r.decode_float32(regs, "little"), 40.5)

    def test_matches_struct_reference(self):
        value = 37.25
        high, low = struct.unpack(">HH", struct.pack(">f", value))
        self.assertEqual(r.encode_float32(value), [high, low])

    def test_needs_two_registers(self):
        with self.assertRaises(ValueError):
            r.decode_float32([1])


class InputRegisterBlock(unittest.TestCase):
    def test_layout_and_roundtrip(self):
        regs = r.encode_input_registers(level=62.4, pressure=4.52, temperature=-3.2, flow_in=41.75)
        self.assertEqual(len(regs), r.IR_COUNT)
        decoded = r.decode_input_registers(regs)
        self.assertAlmostEqual(decoded["level"], 62.4)
        self.assertAlmostEqual(decoded["pressure"], 4.52)
        self.assertAlmostEqual(decoded["temperature"], -3.2)
        self.assertAlmostEqual(decoded["flow_in"], 41.75)

    def test_wrong_length_rejected(self):
        with self.assertRaises(ValueError):
            r.decode_input_registers([0, 0, 0])


if __name__ == "__main__":
    unittest.main()
