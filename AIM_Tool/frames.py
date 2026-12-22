# -*- coding: utf-8 -*-
"""按解析出的帧定义 + 字段取值字典，组出 FRAME_INFO 字节流。

取值字典 values 的 key 规则：
  * 0x10：固定字段用 "r{行号}"；"4*5" 展开字段用 "r47#1".."r47#5"
  * 0x50：固定字段 "r2"/"r3"；数量字段 "r4" 等；重复条目用 "r5[0]"（行号[序号]）
  * 0x53：数量字段与倒切控制字段 "r2"/"r18"/…/"r201"；重复条目用 "r3[0]"（行号[序号]）
"""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from frame_parser import FieldDef, FrameDef, Group

DEFAULT_SEB_QTY = 0


def to_int(v, default: int = 0) -> int:
    """把界面/JSON 中的值统一转成整数（支持 0x 十六进制、空串）。"""
    if v is None:
        return default
    if isinstance(v, bool):
        return int(v)
    if isinstance(v, int):
        return v
    s = str(v).strip().replace("_", "")
    if not s:
        return default
    try:
        return int(s, 0)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            return default


def max_of(size: int) -> int:
    return (1 << (8 * size)) - 1 if size > 0 else 0


def _put(buf: bytearray, off: int, size: int, value: int) -> None:
    if size <= 0:
        return
    v = value & max_of(size)
    buf[off:off + size] = v.to_bytes(size, "big")


# --------------------------------------------------------------------------- #
# 0x10 (0x1x 表)
# --------------------------------------------------------------------------- #
def layout_0x10(defn: FrameDef, values: Dict[str, int]) -> List[Tuple[Group, FieldDef, int, str]]:
    """返回 [(组, 字段, 偏移, 取值key)]，含条件组（SEB1/SEB2 依赖 SEB_QTY）。"""
    rows: List[Tuple[Group, FieldDef, int, str]] = []
    off = 0
    for g in defn.groups:
        if g.kind == "cond":
            qty = to_int(values.get(g.cond_key, DEFAULT_SEB_QTY))
            if qty < g.cond_min:
                continue
        for f in g.fields:
            rows.append((g, f, off, f.key))
            off += f.size
    return rows


def info_length_0x10(defn: FrameDef, values: Dict[str, int]) -> int:
    rows = layout_0x10(defn, values)
    return sum(f.size for _, f, _, _ in rows)


def build_0x10(defn: FrameDef, values: Dict[str, int]) -> bytes:
    rows = layout_0x10(defn, values)
    total = sum(f.size for _, f, _, _ in rows)
    buf = bytearray(total)
    for _g, f, off, key in rows:
        _put(buf, off, f.size, to_int(values.get(key, 0)))
    return bytes(buf)


# --------------------------------------------------------------------------- #
# 0x50 (0x50 表，变长)
# --------------------------------------------------------------------------- #
def layout_0x50(defn: FrameDef, values: Dict[str, int]) -> List[Tuple[Group, FieldDef, int, str]]:
    rows: List[Tuple[Group, FieldDef, int, str]] = []
    off = 0
    for g in defn.groups:
        if g.kind == "fixed":
            for f in g.fields:
                rows.append((g, f, off, f.key))
                off += f.size
        else:  # repeat
            qty = max(0, to_int(values.get(g.qty.key, 0)))
            rows.append((g, g.qty, off, g.qty.key))
            off += g.qty.size
            for i in range(qty):
                for f in g.fields:
                    rows.append((g, f, off, f"r{f.row}[{i}]"))
                    off += f.size
    return rows


def info_length_0x50(defn: FrameDef, values: Dict[str, int]) -> int:
    return sum(f.size for _, f, _, _ in layout_0x50(defn, values))


def build_0x50(defn: FrameDef, values: Dict[str, int]) -> bytes:
    rows = layout_0x50(defn, values)
    total = sum(f.size for _, f, _, _ in rows)
    buf = bytearray(total)
    for _g, f, off, key in rows:
        if f.kind == "auto" and f.name == "INFO_LEN":
            _put(buf, off, f.size, total - f.size)   # 总长度不含自身 2 字节
        else:
            _put(buf, off, f.size, to_int(values.get(key, 0)))
    return bytes(buf)


# --------------------------------------------------------------------------- #
# 0x53 (0x53 表，变长：9 个 repeat 段 + 倒切开关条件段)
# --------------------------------------------------------------------------- #
def layout_0x53(defn: FrameDef, values: Dict[str, int]) -> List[Tuple[Group, FieldDef, int, str]]:
    """返回 [(组, 字段, 偏移, 取值key)]。

    组顺序与表行序一致：
      9 个 xxx_QTY 段 → 倒切开关数量(1B) → (≥1 时)开关信息 → (≥1 时)板卡数量 + 板卡条目
    Group.cond_key/cond_min 表示该组仅在 cond_key 字段值 ≥ cond_min 时才发送。
    """
    rows: List[Tuple[Group, FieldDef, int, str]] = []
    off = 0
    for g in defn.groups:
        if g.cond_key and to_int(values.get(g.cond_key, 0)) < g.cond_min:
            continue
        if g.kind == "repeat":
            qty = max(0, to_int(values.get(g.qty.key, 0)))
            rows.append((g, g.qty, off, g.qty.key))
            off += g.qty.size
            for i in range(qty):
                for f in g.fields:
                    rows.append((g, f, off, f"r{f.row}[{i}]"))
                    off += f.size
        else:  # fixed / cond：按行顺序排列
            for f in g.fields:
                rows.append((g, f, off, f.key))
                off += f.size
    return rows


def info_length_0x53(defn: FrameDef, values: Dict[str, int]) -> int:
    return sum(f.size for _g, f, _o, _k in layout_0x53(defn, values))


def build_0x53(defn: FrameDef, values: Dict[str, int]) -> bytes:
    rows = layout_0x53(defn, values)
    total = sum(f.size for _g, f, _o, _k in rows)
    buf = bytearray(total)
    for _g, f, off, key in rows:
        _put(buf, off, f.size, to_int(values.get(key, 0)))
    return bytes(buf)


BUILDERS = {
    0x10: build_0x10,
    0x50: build_0x50,
    0x53: build_0x53,
}

LAYOUTS = {
    0x10: layout_0x10,
    0x50: layout_0x50,
    0x53: layout_0x53,
}


def build_frame_info(defn: FrameDef, values: Dict[str, int]) -> bytes:
    return BUILDERS[defn.msg_id](defn, values)
