# -*- coding: utf-8 -*-
"""协议/组帧单元测试：python -m unittest discover -s tests -v"""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import protocol  # noqa: E402
import frame_parser as fp  # noqa: E402
import frames  # noqa: E402

XLSX = os.path.join(ROOT, "FRAME_INFO.xlsx")


class TestProtocol(unittest.TestCase):
    def test_crc_mpeg2_check_value(self):
        # CRC-32/MPEG-2（init=0xFFFFFFFF, 无结果异或）标准校验值
        self.assertEqual(protocol.crc32_ccitt(b"123456789", 0xFFFFFFFF), 0x0376E6E7)

    def test_crc_init_zero(self):
        # 初值 0：与 init=0xFFFFFFFF 的实现共用同一算法，仅初值不同
        self.assertEqual(protocol.crc32_ccitt(b""), 0)
        self.assertNotEqual(protocol.crc32_ccitt(b"123456789"), 0)

    def test_frame_roundtrip(self):
        info = bytes(range(20))
        f = protocol.build_frame(0x10, 0x6553F100, 0x3C01, 7, info)
        self.assertEqual(f[0], 0xAA)
        self.assertEqual(f[-1], 0x55)
        self.assertEqual(len(f), 19 + len(info))
        self.assertEqual(int.from_bytes(f[1:3], "big"), 15 + len(info))
        p = protocol.parse_frame(f)
        self.assertTrue(p.ok)
        self.assertEqual((p.msg_id, p.stamp, p.sys_id, p.sn), (0x10, 0x6553F100, 0x3C01, 7))
        self.assertEqual(p.frame_info, info)

    def test_frame_tamper_detected(self):
        f = bytearray(protocol.build_frame(0x50, 1, 0x3C01, 1, b"\x00\x09\x00"))
        f[15] ^= 0xFF
        self.assertFalse(protocol.parse_frame(bytes(f)).crc_ok)

    def test_ack_parse(self):
        body = bytes([0x10]) + (1700000000).to_bytes(4, "big") + (5).to_bytes(4, "big")
        length = (len(body) + 4).to_bytes(2, "big")
        crc = protocol.crc32_ccitt(length + body).to_bytes(4, "big")
        raw = b"\xAA" + length + body + crc + b"\x55"
        self.assertEqual(len(raw), 17)
        ack = protocol.parse_ack(raw)
        self.assertTrue(ack.ok)
        self.assertEqual((ack.msg_id, ack.sn, ack.stamp), (0x10, 5, 1700000000))
        bad = bytearray(raw)
        bad[12] ^= 0x01
        self.assertFalse(protocol.parse_ack(bytes(bad)).crc_ok)

    def test_sn_manager(self):
        m = protocol.SnManager()
        self.assertEqual(m.next(0x10), 1)
        self.assertEqual(m.next(0x10), 2)
        self.assertEqual(m.next(0x50), 1)          # 不同帧独立
        m.set(0x10, 0xFFFFFFFF)
        self.assertEqual(m.next(0x10), 1)          # 到 0xFFFFFFFF 后回 1
        self.assertEqual(m.peek(0x50), 2)


class TestFrameDefs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.defs = fp.parse_all(XLSX)
        cls.d10 = cls.defs[0x10]
        cls.d50 = cls.defs[0x50]

    # ---------- 0x10 ----------
    def test_0x10_structure(self):
        names = [g.name for g in self.d10.groups]
        self.assertEqual(names, [
            "PUB1_CPU1_STATUS", "PUB1_CPU2_STATUS", "PUB2_CPU1_STATUS", "PUB2_CPU2_STATUS",
            "CCU1_STATUS", "CCU2_STATUS", "SEB_QTY", "SEB1_STATUS", "SEB2_STATUS", "AIM_STATUS",
        ])
        self.assertEqual(len(self.d10.all_fields()), 394)

    def test_0x10_lengths(self):
        self.assertEqual(frames.info_length_0x10(self.d10, {}), 985)          # SEB_QTY=0：不发 SEB1/SEB2
        self.assertEqual(frames.info_length_0x10(self.d10, {"r310": 1}), 1077)
        self.assertEqual(frames.info_length_0x10(self.d10, {"r310": 2}), 1169)
        self.assertEqual(len(frames.build_0x10(self.d10, {"r310": 2})), 1169)

    def test_0x10_special_rows(self):
        # 行 40-43：1 字节位字段（bit0-3）
        f40 = self.d10.field_by_key("r40")
        self.assertEqual((f40.kind, f40.size), ("bits", 1))
        bits = {b[0] for b in f40.bits}
        self.assertEqual(bits, set(range(8)))
        self.assertTrue(all(d for i, d in f40.bits[:4]))
        # 行 47：4*5 → 5 个 4 字节字段
        for k in range(1, 6):
            f = self.d10.field_by_key(f"r47#{k}")
            self.assertIsNotNone(f)
            self.assertEqual(f.size, 4)
            self.assertIn("APP", f.label)

    def test_0x10_offsets_and_cond(self):
        rows = frames.layout_0x10(self.d10, {"r310": 2})
        off = {key: o for _g, _f, o, key in rows}
        self.assertEqual(off["r2"], 0)
        self.assertEqual(off["r310"], 924)          # 前 6 组 167+191+167+191+104+104
        self.assertEqual(off["r311"], 925)          # SEB1
        self.assertEqual(off["r340"], 1017)         # SEB2
        self.assertEqual(off["r369"], 1109)         # AIM_STATUS
        self.assertEqual(off["r391"], 1167)         # 最后一个字段（2B）→ 1167+2=1169
        self.assertEqual(max(off.values()), 1167)
        rows0 = frames.layout_0x10(self.d10, {"r310": 0})
        off0 = {key: o for _g, _f, o, key in rows0}
        self.assertNotIn("r311", off0)
        self.assertEqual(off0["r369"], 925)

    def test_0x10_build_bytes(self):
        vals = {"r310": 1, "r2": 0x11223344, "r4": 3, "r40": 0x05, "r47#1": 0xAABBCCDD}
        b = frames.build_0x10(self.d10, vals)
        self.assertEqual(len(b), 1077)
        self.assertEqual(b[0:4], bytes.fromhex("11223344"))
        self.assertEqual(b[8], 3)
        # SEB1 起始 925 处是平台周期号（未赋值 → 0）
        self.assertEqual(b[925:929], b"\x00\x00\x00\x00")
        # AIM_STATUS 在 SEB_QTY=1 时被挤到 1017
        self.assertEqual(len(b), 1017 + 60)

    # ---------- 0x50 ----------
    def test_0x50_structure(self):
        reps = [g for g in self.d50.groups if g.kind == "repeat"]
        self.assertEqual(len(reps), 7)
        self.assertEqual([len(g.fields) for g in reps], [3, 2, 3, 3, 3, 3, 3])
        self.assertEqual([g.qty.name for g in reps], [
            "INDCAT_QTY", "COMM_TRAIN_QTY", "COMM_SYS_QTY", "COMM_OC_QTY",
            "COMM_PSC_QTY", "COMM_PSC_QTY", "COMM_ZC_QTY",
        ])

    def test_0x50_lengths(self):
        self.assertEqual(frames.info_length_0x50(self.d50, {}), 11)   # 3 固定 + 7 个数量字段(2+6×1)
        vals = {"r4": 2, "r12": 1, "r18": 1, "r26": 1, "r34": 1, "r42": 1, "r50": 1}
        self.assertEqual(frames.info_length_0x50(self.d50, vals), 34)

    def test_0x50_build(self):
        b = frames.build_0x50(self.d50, {})
        self.assertEqual(len(b), 11)
        self.assertEqual(b[0:2], (11 - 2).to_bytes(2, "big"))   # INFO_LEN 不含自身
        vals = {"r4": 1, "r3": 0xAA, "r5[0]": 0x01, "r6[0]": 0x02, "r7[0]": 0x55}
        b = frames.build_0x50(self.d50, vals)
        self.assertEqual(len(b), 14)
        self.assertEqual(b[0:2], (14 - 2).to_bytes(2, "big"))
        self.assertEqual(b[2], 0xAA)
        self.assertEqual(b[3:5], (1).to_bytes(2, "big"))
        self.assertEqual(b[5:8], bytes([0x01, 0x02, 0x55]))
        self.assertEqual(b[8:10], b"\x00\x00")                  # COMM_TRAIN_QTY(1B)+COMM_SYS_QTY(1B)

    def test_0x50_offsets(self):
        vals = {"r4": 2, "r12": 1}
        rows = frames.layout_0x50(self.d50, vals)
        off = {key: o for _g, _f, o, key in rows}
        self.assertEqual(off["r2"], 0)
        self.assertEqual(off["r4"], 3)
        self.assertEqual(off["r5[0]"], 5)
        self.assertEqual(off["r7[1]"], 5 + 3 + 2)
        self.assertEqual(off["r12"], 5 + 6)
        self.assertEqual(off["r13[0]"], 5 + 6 + 1)
        self.assertEqual(off["r14[0]"], 5 + 6 + 1 + 1)

    def test_0x50_sheet_quirks(self):
        # 行 15 是垃圾行，不能产生字段；r16/r17 是第 n 条示意行，不能进模板
        keys = {f.key for f in self.d50.all_fields()}
        self.assertNotIn("r15", keys)
        self.assertNotIn("r16", keys)
        self.assertNotIn("r17", keys)


class TestFormatAndOptions(unittest.TestCase):
    """字段进制（dec/hex）与枚举下拉解析。"""

    @classmethod
    def setUpClass(cls):
        cls.defs = fp.parse_all(XLSX)
        cls.d10 = cls.defs[0x10]
        cls.d50 = cls.defs[0x50]

    def test_0x10_numeric_fields_are_decimal(self):
        for r in (2, 7, 12, 243, 244, 278, 314, 343):
            f = self.d10.field_by_key(f"r{r}")
            self.assertEqual(f.fmt, "dec", f"r{r} {f.name} 应为十进制")
        self.assertEqual(self.d10.field_by_key("r2").options, [])
        self.assertEqual(self.d10.field_by_key("r243").options, [])

    def test_0x10_status_fields_are_hex_with_options(self):
        f27 = self.d10.field_by_key("r27")     # 运行状态指示灯
        self.assertEqual(f27.fmt, "hex")
        vals = [v for v, _ in f27.options]
        self.assertIn(0x55, vals)
        self.assertIn(0xAA, vals)
        self.assertIn(0x00, vals)
        # 通过枚举值能取出对应含义
        m27 = dict(f27.options)
        self.assertEqual(m27[0x55], "正常")
        self.assertEqual(m27[0xAA], "故障")

        f29 = self.d10.field_by_key("r29")     # 主备状态指示灯（desc:0xNN 写法）
        self.assertEqual(f29.fmt, "hex")
        self.assertEqual([v for v, _ in f29.options], [0x55, 0xAA, 0xFF, 0x00])
        self.assertEqual(dict(f29.options)[0xAA], "备")

        f6 = self.d10.field_by_key("r6")       # 板卡ID
        self.assertEqual(f6.fmt, "hex")
        m6 = dict(f6.options)
        self.assertEqual(m6[0x43], "CI A系CPU1")
        self.assertEqual(len(m6), 4)

        f23 = self.d10.field_by_key("r23")     # 与通信控制器通信状态（混合写法）
        self.assertEqual(f23.fmt, "hex")
        self.assertEqual([v for v, _ in f23.options], [0x55, 0xAA, 0x00])
        # 0x10 位字段保持不变
        f40 = self.d10.field_by_key("r40")
        self.assertEqual((f40.kind, f40.fmt), ("bits", "hex"))

    def test_0x50_formats_and_options(self):
        self.assertEqual(self.d50.field_by_key("r3").fmt, "hex")
        self.assertEqual(self.d50.field_by_key("r3").options, [(0x55, "RC"), (0xAA, "CI")])
        st21 = self.d50.field_by_key("r21")
        self.assertEqual(st21.fmt, "hex")
        self.assertEqual(st21.options, [(0x55, "正常"), (0xAA, "异常"), (0x5A, "单网通信故障")])
        for r in (4, 6, 12, 13, 14, 18, 19, 20, 26, 50, 51, 52):
            self.assertEqual(self.d50.field_by_key(f"r{r}").fmt, "dec", f"0x50 r{r} 应为十进制")
        self.assertEqual(self.d50.field_by_key("r5").fmt, "hex")    # INDCAT_TYPE
        self.assertEqual(self.d50.field_by_key("r7").fmt, "hex")    # INDCAT_STATUS
        self.assertEqual(self.d50.field_by_key("r6").fmt, "dec")    # NC_ID


class TestIndicatorList(unittest.TestCase):
    """「表示灯列表」sheet 解析。"""

    @classmethod
    def setUpClass(cls):
        cls.inds = fp.parse_indicator_list(XLSX)
        cls.by_code = {i.code: i for i in cls.inds}

    def test_count_and_unique(self):
        self.assertEqual(len(self.inds), 69)
        self.assertEqual(len(self.by_code), len(self.inds))
        codes = [i.code for i in self.inds]
        self.assertEqual(codes, sorted(codes))

    def test_basic_entries(self):
        ind = self.by_code[0x01]
        self.assertEqual(ind.desc, "灯丝断丝信息")
        self.assertEqual(ind.states, [(0x55, "未断丝"), (0xAA, "断丝(报警)")])

        ind = self.by_code[0x11]          # 多行状态合并
        self.assertEqual(ind.desc, "LEU通信状态")
        self.assertIn((0x00, "无LEU"), ind.states)
        self.assertIn(0x01, [v for v, _ in ind.states])
        self.assertIn(0x03, [v for v, _ in ind.states])

        ind = self.by_code[0x50]          # “1、0x55站控 2、0xaa中控 …” 写法
        self.assertEqual([v for v, _ in ind.states], [0x55, 0xAA, 0xFF, 0x71])
        self.assertEqual(dict(ind.states)[0x55], "站控")
        self.assertEqual(dict(ind.states)[0xAA], "中控")

    def test_range_expanded_and_merge(self):
        for code in (0x17, 0x18, 0x19, 0x1A):     # 0x17~0x1A 展开
            self.assertIn(code, self.by_code)
            self.assertEqual(self.by_code[code].desc, "相邻站联锁通信状态")
        self.assertEqual(self.by_code[0x27].desc, "相邻联锁继电接口确认状态指示灯")
        self.assertEqual(dict(self.by_code[0x27].states)[0x55], "无效")

    def test_all_entries_have_desc_and_states(self):
        for ind in self.inds:
            self.assertTrue(ind.desc, f"0x{ind.code:02X} 缺描述")
            self.assertGreaterEqual(len(ind.states), 1, f"0x{ind.code:02X} 无状态枚举")
            for v, d in ind.states:
                self.assertTrue(d and not d.startswith(("0", ":")), f"0x{ind.code:02X} 状态描述异常 {d!r}")
                self.assertTrue(0 <= v <= 0xFF)


class Test0x53(unittest.TestCase):
    """0x53 RCOCI_TO_BDMS_DEVC_STATUS（设备状态帧）。"""

    @classmethod
    def setUpClass(cls):
        cls.d53 = fp.parse_0x53(XLSX)
        cls.groups = cls.d53.groups

    def test_structure(self):
        self.assertEqual([g.kind for g in self.groups], ["repeat"] * 9 + ["fixed", "cond", "repeat"])
        self.assertEqual([g.qty.name for g in self.groups[:9]], [
            "SWITCH_QTY", "ANN_QTY", "PSD_QTY", "ESB_QTY", "SPKS_QTY",
            "PHYSEC_QTY", "WASHMACH_QTY", "GARADOOR_QTY", "FLOODGATE_QTY",
        ])
        self.assertEqual([len(g.fields) for g in self.groups[:9]], [7, 7, 22, 5, 3, 4, 18, 14, 11])
        self.assertEqual([sum(f.size for f in g.fields) for g in self.groups[:9]],
                         [8, 8, 25, 6, 4, 5, 20, 27, 15])
        self.assertEqual(len(self.d53.all_fields()), 106)
        # 倒切开关段
        self.assertEqual([f.name for f in self.groups[9].fields], ["NUMBER_OF_TRANSFER_SWITCHES"])
        self.assertEqual([f.name for f in self.groups[10].fields],
                         ["TRANSFER_SWITCH_ID", "TRANSFER_SWITCH_STATUS"])
        self.assertEqual(self.groups[10].cond_key, "r201")
        self.assertEqual(self.groups[-1].qty.name, "NUMBWE_OF_BOARDS_ASSOCIATED_WITH_THE_TRANSFER_SWITCH")
        self.assertEqual([f.name for f in self.groups[-1].fields],
                         ["TRANSFER_BOARD_ID", "TRANSFER_BOARD_STATUS"])
        self.assertEqual(sum(f.size for f in self.groups[-1].fields), 3)
        self.assertEqual(self.groups[-1].cond_key, "r201")

    def test_lengths(self):
        self.assertEqual(frames.info_length_0x53(self.d53, {}), 19)   # 9 个数量(18B)+倒切开关(1B)
        q1 = {"r2": 1, "r18": 1, "r34": 1, "r80": 1, "r92": 1, "r100": 1,
              "r110": 1, "r147": 1, "r177": 1}
        self.assertEqual(frames.info_length_0x53(self.d53, q1), 137)
        self.assertEqual(frames.info_length_0x53(self.d53, dict(q1, r201=1)), 142)
        self.assertEqual(frames.info_length_0x53(self.d53, dict(q1, r201=1, r204=2)), 148)

    def test_offsets(self):
        vals = {"r2": 1, "r18": 1, "r34": 1, "r80": 1, "r92": 1, "r100": 1,
                "r110": 1, "r147": 1, "r177": 1, "r201": 1, "r204": 2}
        off = {k: o for _g, _f, o, k in frames.layout_0x53(self.d53, vals)}
        self.assertEqual(off["r2"], 0)
        self.assertEqual(off["r3[0]"], 2)
        self.assertEqual(off["r18"], 10)
        self.assertEqual(off["r25[0]"], 19)
        self.assertEqual(off["r34"], 20)
        self.assertEqual(off["r35[0]"], 22)
        self.assertEqual(off["r150[0]"], 95)
        self.assertEqual(off["r201"], 136)
        self.assertEqual(off["r202"], 137)
        self.assertEqual(off["r203"], 139)
        self.assertEqual(off["r204"], 140)
        self.assertEqual(off["r205[0]"], 142)
        self.assertEqual(off["r205[1]"], 145)
        self.assertEqual(off["r206[1]"], 147)
        self.assertEqual(max(off.values()), 147)

        # 倒切开关 0：开关 ID/状态与板卡字段不出现且不占偏移
        off0 = {k: o for _g, _f, o, k in frames.layout_0x53(
            self.d53, {"r201": 0, "r204": 2, "r205[0]": 0x11, "r206[0]": 0x55})}
        self.assertNotIn("r202", off0)
        self.assertNotIn("r204", off0)
        self.assertNotIn("r205[0]", off0)
        self.assertEqual(off0["r201"], 18)

    def test_build_bytes(self):
        # 全零：只有 10 个控制/数量字段
        self.assertEqual(frames.build_0x53(self.d53, {}), b"\x00" * 19)

        # 道岔 1 条：数量(0001)+ID(1234)+6×1B
        vals = {"r2": 1, "r3[0]": 0x1234, "r4[0]": 0x01, "r5[0]": 0xAA,
                "r6[0]": 0x02, "r7[0]": 0x55, "r8[0]": 0xAA, "r9[0]": 0xFF}
        b = frames.build_0x53(self.d53, vals)
        self.assertEqual(len(b), 27)
        self.assertEqual(b[:10], bytes.fromhex("0001123401aa0255aaff"))
        self.assertEqual(b[10:], b"\x00" * 17)

        # 倒切开关 1 + 1 块板卡
        vals = {"r201": 1, "r202": 0x0102, "r203": 0xAA, "r204": 1,
                "r205[0]": 0xBEEF, "r206[0]": 0x55}
        b = frames.build_0x53(self.d53, vals)
        self.assertEqual(len(b), 27)
        self.assertEqual(b, b"\x00" * 18 + bytes.fromhex("010102aa0001beef55"))

        # 倒切开关 0：即使填了板卡数量/字段也不发送
        b0 = frames.build_0x53(self.d53, {"r201": 0, "r204": 2, "r205[0]": 0xBE, "r206[0]": 0x55})
        self.assertEqual(b0, b"\x00" * 19)

    def test_parse_quirks(self):
        keys = {f.key for f in self.d53.all_fields()}
        # 洗车机段没有 "……" 分隔行，r129~r146 是第 n 条示意行，不能进模板
        for r in range(129, 147):
            self.assertNotIn(f"r{r}", keys, f"0x53 r{r} 应跳过")
        self.assertIn("r111", keys)
        self.assertIn("r128", keys)
        # 车库门 CLOSE_REQST_STATUS：按表保留 1 字节（备注仅说明 V3.0 删除历史）
        f150 = self.d53.field_by_key("r150")
        self.assertEqual((f150.name, f150.size), ("CLOSE_REQST_STATUS", 1))
        self.assertIn("V3.0删除", f150.note)
        self.assertEqual(len(self.d53.groups[7].fields), 14)
        # 倒切板卡模板字段去掉 _1 后缀
        self.assertEqual(self.d53.field_by_key("r205").name, "TRANSFER_BOARD_ID")
        self.assertEqual(self.d53.field_by_key("r206").name, "TRANSFER_BOARD_STATUS")
        # 倒切段的第 n 行（r207 分隔 / r208 n 版）不进模板
        self.assertNotIn("r207", keys)
        self.assertNotIn("r208", keys)

    def test_bits_and_formats(self):
        f25 = self.d53.field_by_key("r25")
        self.assertEqual((f25.kind, f25.size, f25.fmt), ("bits", 1, "hex"))
        self.assertEqual(f25.options, [])
        bits = dict(f25.bits)
        self.assertEqual(set(bits), set(range(8)))
        self.assertIn("红灯断丝", bits[7])
        self.assertIn("蓝灯断丝", bits[6])
        self.assertIn("绿灯断丝", bits[5])
        self.assertIn("bit5~bit4", bits[5])
        self.assertIn("绿灯断丝", bits[4])
        self.assertIn("黄灯断丝", bits[3])
        self.assertIn("bit3~bit2", bits[2])
        self.assertIn("白灯断丝", bits[1])
        self.assertIn("bit1~bit0", bits[0])

        self.assertEqual((self.d53.field_by_key("r2").kind, self.d53.field_by_key("r2").fmt), ("qty", "dec"))
        self.assertEqual(self.d53.field_by_key("r3").fmt, "dec")
        f4 = self.d53.field_by_key("r4")
        self.assertEqual((f4.fmt, f4.options), ("hex", [
            (0x01, "定位"), (0x02, "反位"), (0x04, "四开"),
            (0x08, "移动中"), (0x20, "驱动失表"), (0x40, "采集失表"),
        ]))
        self.assertEqual(self.d53.field_by_key("r5").options, [(0x55, "定位"), (0xAA, "反位"), (0xFF, "无效")])
        f45 = self.d53.field_by_key("r45")
        self.assertEqual((f45.name, f45.fmt, f45.options), ("VOBC_ID", "dec", []))
        f158 = self.d53.field_by_key("r158")
        self.assertEqual((f158.size, f158.fmt), (4, "dec"))
        f185 = self.d53.field_by_key("r185")
        self.assertEqual((f185.size, f185.fmt), (4, "dec"))
        # 枚举笔误 0x55U：有效 → 描述清洗
        self.assertEqual(self.d53.field_by_key("r56").options,
                         [(0x55, "有效"), (0xAA, "无效"), (0xFF, "按钮故障")])

        self.assertEqual((self.d53.field_by_key("r201").kind, self.d53.field_by_key("r201").fmt), ("qty", "dec"))
        f203 = self.d53.field_by_key("r203")
        self.assertEqual((f203.fmt, f203.options), ("hex", [
            (0xAA, "新设系统"), (0x55, "既有系统"), (0xFF, "异常状态"),
        ]))
        self.assertEqual(self.d53.field_by_key("r202").fmt, "dec")
        self.assertEqual(self.d53.field_by_key("r204").kind, "qty")


if __name__ == "__main__":
    unittest.main(verbosity=2)
