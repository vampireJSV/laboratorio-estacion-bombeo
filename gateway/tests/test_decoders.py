import struct
import unittest

from gateway.decoders import ModbusVar, decode, plan_reads


def v(name, table="input", address=0, kind="u16", scale=1.0, order="big"):
    return ModbusVar(name, table, address, kind, scale, order)


class Decode(unittest.TestCase):
    def test_u16_scale(self):
        self.assertAlmostEqual(decode(v("level", scale=10), [553]), 55.3)

    def test_i16_negative_twos_complement(self):
        self.assertAlmostEqual(decode(v("t", kind="i16", scale=10), [0xFFCE]), -5.0)

    def test_i16_read_as_u16_is_the_classic_bug(self):
        self.assertNotAlmostEqual(decode(v("t", kind="u16", scale=10), [0xFFCE]), -5.0)

    def test_i16_boundaries(self):
        self.assertEqual(decode(v("x", kind="i16"), [0x7FFF]), 32767)
        self.assertEqual(decode(v("x", kind="i16"), [0x8000]), -32768)

    def test_f32_known_vector_both_orders(self):
        self.assertAlmostEqual(decode(v("f", kind="f32"), [0x4222, 0x0000]), 40.5)
        self.assertAlmostEqual(decode(v("f", kind="f32", order="little"), [0x0000, 0x4222]), 40.5)

    def test_f32_wrong_order_does_not_match(self):
        regs = list(struct.unpack(">HH", struct.pack(">f", 44.95)))
        right = decode(v("f", kind="f32"), regs)
        wrong = decode(v("f", kind="f32", order="little"), regs)
        self.assertAlmostEqual(right, 44.95, places=2)
        self.assertNotAlmostEqual(wrong, 44.95, places=2)

    def test_f32_non_finite_is_rejected(self):
        # 0x7FC00000 = NaN
        with self.assertRaises(ValueError):
            decode(v("f", kind="f32"), [0x7FC0, 0x0000])

    def test_bool(self):
        self.assertEqual(decode(v("b", table="coil", kind="bool"), [True]), 1.0)
        self.assertEqual(decode(v("b", table="coil", kind="bool"), [False]), 0.0)

    def test_wrong_length_rejected(self):
        with self.assertRaises(ValueError):
            decode(v("f", kind="f32"), [1])

    def test_unknown_kind(self):
        with self.assertRaises(ValueError):
            decode(v("x", kind="u64"), [1])


class PlanReads(unittest.TestCase):
    def test_contiguous_variables_share_one_read(self):
        vars_ = [v("level", address=0), v("pressure", address=1), v("temp", address=2, kind="i16"),
                 v("flow", address=3, kind="f32")]
        blocks = plan_reads(vars_)
        self.assertEqual(len(blocks), 1)
        self.assertEqual((blocks[0].table, blocks[0].start, blocks[0].count), ("input", 0, 5))

    def test_different_tables_are_separate_reads(self):
        vars_ = [v("level"), v("sp", table="holding"), v("pump", table="discrete", kind="bool")]
        self.assertEqual(sorted(b.table for b in plan_reads(vars_)), ["discrete", "holding", "input"])

    def test_gap_splits_the_read(self):
        blocks = plan_reads([v("a", address=0), v("b", address=10)])
        self.assertEqual([(b.start, b.count) for b in blocks], [(0, 1), (10, 1)])

    def test_gap_allowed_merges(self):
        blocks = plan_reads([v("a", address=0), v("b", address=3)], max_gap=2)
        self.assertEqual([(b.start, b.count) for b in blocks], [(0, 4)])

    def test_slice_for_extracts_each_variable(self):
        vars_ = [v("level", address=0), v("flow", address=3, kind="f32")]
        block = plan_reads(vars_)[0]
        data = [10, 11, 12, 0x4222, 0]
        self.assertEqual(block.slice_for(vars_[0], data), [10])
        self.assertEqual(block.slice_for(vars_[1], data), [0x4222, 0])

    def test_unsorted_input_and_single_variable(self):
        blocks = plan_reads([v("b", address=1), v("a", address=0)])
        self.assertEqual([(b.start, b.count) for b in blocks], [(0, 2)])
        self.assertEqual([(b.start, b.count) for b in plan_reads([v("only", address=7)])], [(7, 1)])


if __name__ == "__main__":
    unittest.main()
