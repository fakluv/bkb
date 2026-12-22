# -*- coding: utf-8 -*-
"""AIM -> BDMS 接口帧封装 / 解析。

整体帧结构（Big Endian）:
    HEADER(1)=0xAA | LEN(2) | MSG_ID(1) | STAMP(4) | SYS_ID(2) | SN(4)
    | FRAME_INFO(n) | CRC(4) | END(1)=0x55

LEN    : 从 MSG_ID 开始到 CRC 校验结束的字节数
CRC    : CRC32-CCITT，多项式 0x04c11db7，初值 0x00000000，不镜像
         校验范围 LEN ~ FRAME_INFO
SN     : 每个 MSG_ID 独立维护，初始 1，逐帧 +1，到 0xFFFFFFFF 后回 1
"""
from __future__ import annotations

import struct
import time
from dataclasses import dataclass
from typing import Dict, Optional

HEADER = 0xAA
END = 0x55
CRC_POLY = 0x04C11DB7

# AIM -> BDMS 帧类型
MSG_ID_NAMES: Dict[int, str] = {
    0x0F: "AIM_TO_BD_ALARM_INFO",
    0x10: "CI_PLAT_INFO",
    0x11: "ZC_PLAT_INFO",
    0x12: "DSU_PLAT_INFO",
    0x13: "TMC_PLAT_INFO",
    0x14: "RC_PLAT_INFO",
    0x20: "ZC_TO_BDMS_ALARM_INFO",
    0x40: "TMC_TO_BDMS_INFO",
    0x50: "RCOCI_TO_BDMS_HOST_INFO",
    0x51: "RCOCI_TO_BDMS_EXEC_INFO",
    0x53: "RCOCI_TO_BDMS_DEVC_STATUS",
    0x55: "RCOCI_TO_BDMS_ALARM",
    0x57: "RCOCI_TO_BDMS_RRC_INFO",
    0x5C: "RCOCI_TO_BDMS_LOSSLOCATION_INFO",
    0x5D: "RCOCI_TO_BDMS_IOINCONSISTENCY_ALARM",
    0x5E: "RCOCI_STATUS_INFO",
    0x61: "AIM_TO_BDMS_INFO(ZC 老平台)",
    0x62: "AIM_TO_BDMS_INFO(DSU 老平台)",
}

# 设备类型（SYS_ID 高字节）
SYS_TYPE_NAMES: Dict[int, str] = {
    0x3C: "CI",
    0x3D: "RC",
    0x1E: "ZC",
    0x2B: "DSU/TMC",
}


def crc32_ccitt(data: bytes, init: int = 0x00000000) -> int:
    """CRC32 CCITT: poly=0x04c11db7, MSB first, 不镜像, 无结果异或。"""
    crc = init & 0xFFFFFFFF
    for b in data:
        crc ^= (b << 24)
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ CRC_POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc & 0xFFFFFFFF


def crc_bytes(data: bytes) -> bytes:
    return crc32_ccitt(data).to_bytes(4, "big")


def build_frame(msg_id: int, stamp: int, sys_id: int, sn: int, frame_info: bytes) -> bytes:
    """按接口整体结构封装一帧（AIM -> BDMS）。"""
    body = (
        bytes([msg_id & 0xFF])
        + struct.pack(">I", stamp & 0xFFFFFFFF)
        + struct.pack(">H", sys_id & 0xFFFF)
        + struct.pack(">I", sn & 0xFFFFFFFF)
        + frame_info
    )
    length = len(body) + 4  # MSG_ID .. CRC 结束
    len_bytes = struct.pack(">H", length)
    crc = crc32_ccitt(len_bytes + body)
    return bytes([HEADER]) + len_bytes + body + struct.pack(">I", crc) + bytes([END])


@dataclass
class ParsedFrame:
    header: int
    length: int
    msg_id: int
    stamp: int
    sys_id: int
    sn: int
    frame_info: bytes
    crc: int
    crc_ok: bool
    end: int
    raw: bytes

    @property
    def ok(self) -> bool:
        return (
            self.header == HEADER
            and self.end == END
            and self.crc_ok
            and self.length == len(self.raw) - 4  # 去掉 HEADER + LEN(2) + END
        )


def parse_frame(data: bytes) -> ParsedFrame:
    """解析一帧 AIM->BDMS 数据帧（HEADER 1 + LEN 2 + MSG_ID 1 + STAMP 4 + SYS_ID 2 + SN 4 + INFO n + CRC 4 + END 1）。"""
    if len(data) < 19:
        raise ValueError(f"帧长度不足: {len(data)}")
    header = data[0]
    length = struct.unpack(">H", data[1:3])[0]
    msg_id = data[3]
    stamp = struct.unpack(">I", data[4:8])[0]
    sys_id = struct.unpack(">H", data[8:10])[0]
    sn = struct.unpack(">I", data[10:14])[0]
    frame_info = data[14:len(data) - 5]
    crc = struct.unpack(">I", data[len(data) - 5:len(data) - 1])[0]
    end = data[-1]
    crc_calc = crc32_ccitt(data[1:len(data) - 5])
    return ParsedFrame(header, length, msg_id, stamp, sys_id, sn, frame_info,
                       crc, crc_calc == crc, end, data)


@dataclass
class ParsedAck:
    header: int
    length: int
    msg_id: int
    stamp: int
    sn: int
    crc: int
    crc_ok: bool
    end: int
    raw: bytes

    @property
    def ok(self) -> bool:
        return self.header == HEADER and self.end == END and self.crc_ok and self.length == 13


def parse_ack(data: bytes) -> ParsedAck:
    """解析 BDMS->AIM 反馈应答帧（17 字节）。"""
    if len(data) < 17:
        raise ValueError(f"应答帧长度不足: {len(data)}")
    header = data[0]
    length = struct.unpack(">H", data[1:3])[0]
    msg_id = data[3]
    stamp = struct.unpack(">I", data[4:8])[0]
    sn = struct.unpack(">I", data[8:12])[0]
    crc = struct.unpack(">I", data[12:16])[0]
    end = data[16]
    crc_ok = crc32_ccitt(data[1:12]) == crc
    return ParsedAck(header, length, msg_id, stamp, sn, crc, crc_ok, end, data[:17])


class SnManager:
    """按 MSG_ID 独立维护报文序列号：1 开始，累加到 0xFFFFFFFF 后回 1。"""

    def __init__(self, initial: Optional[Dict[int, int]] = None):
        self._sn: Dict[int, int] = dict(initial or {})

    def peek(self, msg_id: int) -> int:
        """下一次将要使用的 SN（不消耗）。"""
        v = self._sn.get(msg_id, 0) + 1
        if v > 0xFFFFFFFF:
            v = 1
        return v

    def next(self, msg_id: int) -> int:
        v = self.peek(msg_id)
        self._sn[msg_id] = v
        return v

    def set(self, msg_id: int, sn: int) -> None:
        self._sn[msg_id] = sn & 0xFFFFFFFF

    def reset(self, msg_id: Optional[int] = None) -> None:
        if msg_id is None:
            self._sn.clear()
        else:
            self._sn.pop(msg_id, None)


def now_stamp() -> int:
    """当前时间：1970-01-01 00:00:00 起秒数（本地时区按北京时间）。"""
    return int(time.time())
