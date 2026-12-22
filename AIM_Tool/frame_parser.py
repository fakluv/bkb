# -*- coding: utf-8 -*-
"""解析 FRAME_INFO.xlsx 中 0x1xPLAT_INFO / 0x50_RCOCI_TO_BDMS_ HOST_INFO / 0x53_RCOCI_TO_BDMS_DEVC_STATUS 三个 sheet。

表中只有「大小（字节）」，没有偏移列，偏移由解析器按行累加得出；
同时处理表里的几类特殊写法：
  * A 列纵向合并的「字段组」（0x1x 的 10 个组）
  * B 列合并的多行位描述（"1字节，bit0-3有含义..." → 1 个字节，多条 bit 说明）
  * "4*5" 写法（4 字节 × 5 个字段，字段含义按换行拆成 5 条）
  * 0x50 的 "……" 省略行 + 以 1 结尾的模板行 + 以 n 结尾的重复行 + xxx_QTY 数量字段
  * 0x53 的 9 个 xxx_QTY 变长段（先数量字段、再模板行、再 "……" 与第 n 条示意行）、
    无 "……" 的洗车机段（按「首字段名+n」识别示意行）、倒切开关段（0/1 控制开关信息与板卡）
"""
from __future__ import annotations

import re
import warnings
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

import openpyxl

warnings.filterwarnings("ignore", message="Title is more than 31 characters")

X1X_SHEET = "0x1xPLAT_INFO"
X50_SHEET = "0x50_RCOCI_TO_BDMS_ HOST_INFO"
X53_SHEET = "0x53_RCOCI_TO_BDMS_DEVC_STATUS"
INDICATOR_SHEET = "表示灯列表"

PLACEHOLDER = {"", "——", "/", "…", "……", "...", "—— ", "N/A", "n/a"}

_HEX_NUM_RE = re.compile(r"(?<![0-9A-Za-z])[0Oo][xX]([0-9a-fA-F]{1,8})")
# 枚举里出现这些状态码（0x55 正常 / 0xaa 异常 / 0x5a / 0x77 / 0xcc / 0xff / 0x00）→ 按十六进制显示
_STATUS_CODE_RE = re.compile(r"(?<![0-9A-Za-z])[0Oo][xX](?:55|aa|5a|77|cc|ff|00)(?![0-9a-fA-F])", re.I)
# 数值量字段关键词（即使枚举里顺带写了 0xffff 等失败码，也按十进制显示）
_DEC_HINT_RE = re.compile(r"温度|电压|电流|功率|周期|数量|计数|时间|长度|频率")


def _s(v) -> str:
    """单元格值规范化为去空白字符串。"""
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return str(v).strip()


@dataclass
class FieldDef:
    row: int
    key: str
    name: str
    label: str
    size: int
    minimum: str = ""
    maximum: str = ""
    enum: str = ""
    meaning: str = ""
    kind: str = "int"            # int | bits | auto | qty
    bits: List[Tuple[int, str]] = field(default_factory=list)
    offset: int = 0              # 固定偏移（0x1x）；0x50 变长由 builder 计算
    fmt: str = "dec"             # 值显示/输入进制："dec"（温度/电压/数量/ID…）| "hex"（0x55/0xAA 状态码…）
    options: List[Tuple[int, str]] = field(default_factory=list)   # 枚举下拉项 [(值, 含义)]
    note: str = ""               # 备注（G 列），显示在悬停提示里


@dataclass
class Group:
    name: str
    kind: str = "fixed"          # fixed | cond | repeat
    fields: List[FieldDef] = field(default_factory=list)   # fixed 字段 / repeat 条目模板
    qty: Optional[FieldDef] = None                          # repeat 的数量字段
    cond_key: str = ""                                      # cond 依赖字段
    cond_min: int = 0
    row_start: int = 0
    row_end: int = 0


@dataclass
class FrameDef:
    msg_id: int
    title: str
    sheet: str
    groups: List[Group] = field(default_factory=list)

    # ---- 便捷查询 ----
    def all_fields(self) -> List[FieldDef]:
        out: List[FieldDef] = []
        for g in self.groups:
            if g.kind == "repeat":
                if g.qty:
                    out.append(g.qty)
                out.extend(g.fields)
            else:
                out.extend(g.fields)
        return out

    def field_by_key(self, key: str) -> Optional[FieldDef]:
        for f in self.all_fields():
            if f.key == key:
                return f
        return None


def _merged_map(ws) -> Dict[Tuple[int, int], object]:
    """把合并区域内所有单元格映射到左上角锚点值。"""
    m: Dict[Tuple[int, int], object] = {}
    for rng in ws.merged_cells.ranges:
        anchor = ws.cell(rng.min_row, rng.min_col).value
        for r in range(rng.min_row, rng.max_row + 1):
            for c in range(rng.min_col, rng.max_col + 1):
                m[(r, c)] = anchor
    return m


def _val(ws, mmap, r: int, c: int):
    if (r, c) in mmap:
        return mmap[(r, c)]
    return ws.cell(r, c).value


def _last_content_row(ws, cols: int) -> int:
    last = 1
    for r in range(2, ws.max_row + 1):
        for c in range(1, cols + 1):
            v = _s(ws.cell(r, c).value)
            if v and v not in ("……", "…", "..."):
                last = r
                break
    return last


def _merge_span(mmap_rows: Dict[int, Tuple[int, int]], r: int) -> Tuple[int, int]:
    """返回 r 所在纵向合并区间 (min_row, max_row)；不在合并内则 (r, r)。"""
    return mmap_rows.get(r, (r, r))


@dataclass
class IndicatorDef:
    """「表示灯列表」sheet 的一行定义：分类号 + 中文描述 + 该分类的状态枚举。"""
    code: int
    desc: str
    states: List[Tuple[int, str]] = field(default_factory=list)
    raw_type: str = ""


def _tail_after_sep(s: str) -> str:
    """取最后一个冒号之后的部分（去掉“板卡ID 主机板：”这类前缀）。"""
    parts = re.split(r"[:：]", str(s or ""))
    return parts[-1] if parts else ""


def _clean_desc(s: str) -> str:
    s = " ".join(str(s or "").replace("\u3000", " ").split())
    # 去掉前导编号（如 "1、"）与尾部的下一项编号（如 "站控 2、"）
    s = re.sub(r"^\s*\d+\s*[、.．)）]\s*", "", s)
    s = re.sub(r"\s+\d+\s*[、.．)）]\s*$", "", s)
    s = s.strip(" \t;；,，、:：=/|\\-—·")
    s = re.sub(r"\s+\d+\s*[、.．)）]\s*$", "", s)
    s = s.strip(" \t;；,，、:：=/|\\-—·")
    return s


def parse_enum_options(txt: str, size: int, allow_single: bool = False) -> List[Tuple[int, str]]:
    """从说明文本里抽取枚举 [(值, 含义)]。

    兼容表里各种写法：
      0x55：正常；0xaa：异常；0x5a：单网通信故障
      成功：0x55；失败：0xaa；未知：0x00
      主:0x55 备0xAA 退出运营（…）:0xff 未知（…）:0x00
      连接：0x55,断：0xaa
      Oxaa 引导总锁有效 0x55 引导总锁无效（字母 O 笔误）
    解析不出（或只有 1 项且 allow_single=False、或超过 16 项）返回 []。
    """
    s = " ".join(str(txt or "").split())
    if not s:
        return []
    # 数据笔误：0x55U：有效 / 0xaaU:无效（值后多了一个 U），先归一化为 0x55：
    s = re.sub(r"(?<![0-9A-Za-z])([0Oo][xX][0-9a-fA-F]+)[Uu](?=\s*[:：])", r"\1", s)
    toks = list(_HEX_NUM_RE.finditer(s))
    if not toks:
        return []
    maxv = (1 << (8 * size)) - 1 if size > 0 else 0xFFFFFFFF
    out: List[Tuple[int, str]] = []
    seen = set()
    prev_used = ""
    for i, m in enumerate(toks):
        try:
            v = int(m.group(1), 16)
        except ValueError:
            continue
        if v > maxv:
            prev_used = ""
            continue
        b_start = toks[i - 1].end() if i > 0 else 0
        before_raw = s[b_start:m.start()]
        a_end = toks[i + 1].start() if i + 1 < len(toks) else len(s)
        after_raw = s[m.end():a_end]
        b_strip = before_raw.rstrip()
        before_colon = b_strip.endswith((":", "："))
        after_colon = after_raw.lstrip().startswith((":", "："))
        desc = ""
        used = ""
        if before_colon:
            desc = _clean_desc(_tail_after_sep(b_strip.rstrip(":：")))
            if desc:
                used = "before"
        if not desc and after_colon:
            desc = _clean_desc(after_raw.lstrip().lstrip(":："))
            if desc:
                used = "after"
        if not desc:
            b = _clean_desc(_tail_after_sep(before_raw))
            if b and prev_used != "after":
                desc = b
                used = "before"
            else:
                desc = _clean_desc(after_raw)
                if desc:
                    used = "after"
        if not desc:
            continue
        if len(desc) > 24:
            desc = desc[:23] + "…"
        prev_used = used
        if v in seen:
            continue
        seen.add(v)
        out.append((v, desc))
    if len(out) < (1 if allow_single else 2) or len(out) > 16:
        return []
    return out


def _finalize_fields(fields: List[FieldDef]) -> None:
    """给字段判定显示/输入进制（dec/hex），并抽取枚举下拉项。"""
    for f in fields:
        if f.kind == "bits":
            f.fmt = "hex"
            continue
        if f.kind in ("qty", "auto"):
            f.fmt = "dec" if f.kind == "qty" else "hex"
            f.options = []
            continue
        enum_s = str(f.enum or "")
        text = f"{f.name} {f.meaning} {f.label}"
        if _STATUS_CODE_RE.search(enum_s):
            f.fmt = "hex"
        elif _DEC_HINT_RE.search(text):
            f.fmt = "dec"
        elif _HEX_NUM_RE.search(enum_s):
            f.fmt = "hex"
        else:
            f.fmt = "dec"
        if f.fmt == "hex":
            f.options = parse_enum_options(enum_s, f.size)
        else:
            f.options = []


def parse_indicator_list(xlsx_path: str) -> List[IndicatorDef]:
    """解析「表示灯列表」sheet → [(分类号, 描述, 状态枚举)]。

    同一分类号的多行（不同状态）合并；`0x17~0x1A` 这类区间展开为多个分类号。
    """
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    if INDICATOR_SHEET not in wb.sheetnames:
        return []
    ws = wb[INDICATOR_SHEET]
    mmap = _merged_map(ws)
    result: Dict[int, IndicatorDef] = {}
    for r in range(2, ws.max_row + 1):
        raw_type = _s(_val(ws, mmap, r, 1))
        desc = _s(_val(ws, mmap, r, 2))
        state_txt = _val(ws, mmap, r, 3)
        states = parse_enum_options(_s(state_txt), 1, allow_single=True)
        codes = _parse_type_codes(raw_type)
        if not codes:
            continue
        clean_desc = " ".join(desc.split())
        for code in codes:
            ind = result.get(code)
            if ind is None:
                ind = IndicatorDef(code=code, desc=clean_desc, raw_type=raw_type)
                result[code] = ind
            elif not ind.desc and clean_desc:
                ind.desc = clean_desc
            have = {v for v, _ in ind.states}
            for v, d in states:
                if v not in have:
                    ind.states.append((v, d))
                    have.add(v)
    return [result[k] for k in sorted(result)]


def _parse_type_codes(raw: str) -> List[int]:
    s = str(raw or "").strip()
    m = re.match(r"^0?[xX]([0-9a-fA-F]{1,2})\s*[~～\-－—]\s*0?[xX]([0-9a-fA-F]{1,2})", s)
    if m:
        a, b = int(m.group(1), 16), int(m.group(2), 16)
        return list(range(a, b + 1)) if a <= b else [a]
    m = re.search(r"0?[xX]([0-9a-fA-F]{1,2})", s)
    if m:
        return [int(m.group(1), 16)]
    return []


def _parse_size_cell(raw) -> Tuple[str, Optional[int], Optional[int]]:
    """解析「大小（字节）」单元格。
    返回 (kind, size, expand):
      ("int", n, 1)      普通 n 字节字段
      ("bits", 1, 1)     "1字节，bit0-3有含义..." 位字段
      ("expand", a, b)   "4*5" 形式：a 字节 × b 个
      ("none", None, None)
    """
    s = _s(raw)
    if not s:
        return "none", None, None
    m = re.match(r"^(\d+)\s*[*×xX]\s*(\d+)$", s)
    if m:
        return "expand", int(m.group(1)), int(m.group(2))
    if "字节" in s and "bit" in s.lower():
        return "bits", 1, 1
    m = re.match(r"^(\d+)$", s)
    if m:
        return "int", int(m.group(1)), 1
    # 兜底：抽取第一个数字
    m = re.search(r"(\d+)", s)
    if m:
        return "int", int(m.group(1)), 1
    return "none", None, None


# --------------------------------------------------------------------------- #
# 0x1xPLAT_INFO  (0x10 / 0x11 / 0x12 / 0x13 / 0x14 共用)
# --------------------------------------------------------------------------- #
def parse_0x1x(xlsx_path: str) -> FrameDef:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb[X1X_SHEET]
    mmap = _merged_map(ws)
    last = _last_content_row(ws, 6)

    # 行 -> 列 A 合并组名 / 列 B 合并跨度 / 列 F 合并跨度
    a_groups: Dict[int, str] = {}
    b_span: Dict[int, Tuple[int, int]] = {}
    f_span: Dict[int, Tuple[int, int]] = {}
    for rng in ws.merged_cells.ranges:
        if rng.min_col == 1 and rng.max_col == 1:
            a_groups[rng.min_row] = _s(rng and ws.cell(rng.min_row, 1).value)
        if rng.min_col == 2 and rng.max_col == 2:
            for r in range(rng.min_row, rng.max_row + 1):
                b_span[r] = (rng.min_row, rng.max_row)
        if rng.min_col == 6 and rng.max_col == 6:
            for r in range(rng.min_row, rng.max_row + 1):
                f_span[r] = (rng.min_row, rng.max_row)

    # 显式单行组（如 SEB_QTY，A 列有值但未合并）
    for r in range(2, last + 1):
        if r not in a_groups:
            v = _s(ws.cell(r, 1).value)
            if v and not v.startswith("…") and not v.startswith("..."):
                # 仅当该行 B 列是数字时才当作组名（排除表格外的杂项）
                k, sz, _ = _parse_size_cell(_val(ws, mmap, r, 2))
                if k != "none":
                    a_groups[r] = v

    groups: List[Group] = []
    cur: Optional[Group] = None
    r = 2
    while r <= last:
        if r in a_groups:
            cur = Group(name=a_groups[r], row_start=r)
            groups.append(cur)
        if cur is None:
            r += 1
            continue

        # 跳过被 B 列合并覆盖的非锚点行（位描述行，随锚点一起处理）
        if r in b_span and b_span[r][0] != r:
            r += 1
            continue

        raw_size = _val(ws, mmap, r, 2)
        kind, size, expand = _parse_size_cell(raw_size)
        enum_txt = _s(_val(ws, mmap, r, 5))
        meaning_txt = _s(_val(ws, mmap, r, 6))
        label = meaning_txt if (meaning_txt and meaning_txt not in PLACEHOLDER) else enum_txt
        if not label:
            label = f"字段{r}"

        if kind == "none":
            r += 1
            continue

        if kind == "bits":
            r2 = b_span.get(r, (r, r))[1]
            bits: List[Tuple[int, str]] = []
            for rr in range(r, r2 + 1):
                desc = _s(_val(ws, mmap, rr, 5))
                m = re.search(r"bit\s*(\d+)", desc, re.I)
                idx = int(m.group(1)) if m else len(bits)
                bits.append((idx, desc))
            # 未描述的 bit 也补齐 8 位，便于位编辑
            described = {b[0] for b in bits}
            for i in range(8):
                if i not in described:
                    bits.append((i, "（预留）"))
            bits.sort(key=lambda x: x[0])
            cur.fields.append(FieldDef(
                row=r, key=f"r{r}", name=label, label=label, size=1,
                minimum=_s(_val(ws, mmap, r, 3)), maximum=_s(_val(ws, mmap, r, 4)),
                enum=enum_txt, meaning=meaning_txt, kind="bits", bits=bits,
            ))
            r = r2 + 1
            continue

        if kind == "expand":
            n = expand or 1
            lines = [x.strip() for x in re.split(r"[\r\n]+", meaning_txt) if x.strip()]
            for k in range(n):
                lab = lines[k] if k < len(lines) else f"{label}_{k + 1}"
                cur.fields.append(FieldDef(
                    row=r, key=f"r{r}#{k + 1}", name=lab, label=lab, size=size or 0,
                    minimum=_s(_val(ws, mmap, r, 3)), maximum=_s(_val(ws, mmap, r, 4)),
                    enum=enum_txt, meaning=meaning_txt, kind="int",
                ))
            r += 1
            continue

        # 普通字段
        cur.fields.append(FieldDef(
            row=r, key=f"r{r}", name=label, label=label, size=size or 0,
            minimum=_s(_val(ws, mmap, r, 3)), maximum=_s(_val(ws, mmap, r, 4)),
            enum=enum_txt, meaning=meaning_txt, kind="int",
        ))
        r += 1

    # 后处理：SEB1_STATUS / SEB2_STATUS 依赖 SEB_QTY（"为0则以下信息不发"）
    seb_qty_field = None
    for g in groups:
        for f in g.fields:
            if g.name == "SEB_QTY":
                f.kind = "qty"
                seb_qty_field = f
    for g in groups:
        if g.name == "SEB1_STATUS":
            g.kind = "cond"
            g.cond_key = seb_qty_field.key if seb_qty_field else "r310"
            g.cond_min = 1
        elif g.name == "SEB2_STATUS":
            g.kind = "cond"
            g.cond_key = seb_qty_field.key if seb_qty_field else "r310"
            g.cond_min = 2

    # 静态偏移
    off = 0
    for g in groups:
        if g.kind == "cond":
            continue
        for f in g.fields:
            f.offset = off
            off += f.size

    _finalize_fields([f for g in groups for f in g.fields])

    return FrameDef(msg_id=0x10, title="CI_PLAT_INFO 平台信息帧", sheet=X1X_SHEET, groups=groups)


# --------------------------------------------------------------------------- #
# 0x50_RCOCI_TO_BDMS_ HOST_INFO
# --------------------------------------------------------------------------- #
def _strip_item_suffix(name: str) -> Tuple[str, bool]:
    """去掉模板行/重复行末尾的序号。返回 (base_name, is_template_row)。"""
    m = re.match(r"^(.*?)[-_]?(\d+)$", name)
    if m and m.group(2) in ("1",):
        return m.group(1), True
    return name, False


def parse_0x50(xlsx_path: str) -> FrameDef:
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb[X50_SHEET]
    mmap = _merged_map(ws)
    last = _last_content_row(ws, 6)

    def row_vals(r: int):
        return (
            _s(_val(ws, mmap, r, 1)),
            _val(ws, mmap, r, 2),
            _s(_val(ws, mmap, r, 3)),
            _s(_val(ws, mmap, r, 4)),
            _s(_val(ws, mmap, r, 5)),
            _s(_val(ws, mmap, r, 6)),
        )

    # 先收集所有有效行；"……" 行之后直到下一个 xxx_QTY 行都是重复条目的第 n 条示意行，跳过
    rows = []
    in_tail = False
    for r in range(2, last + 1):
        name, raw_size, mn, mx, enum_txt, meaning = row_vals(r)
        kind, size, expand = _parse_size_cell(raw_size)
        if name in ("……", "…", "..."):
            in_tail = True
            continue
        if kind == "none" or not name:
            continue
        if in_tail and "QTY" not in name.upper():
            continue
        if "QTY" in name.upper():
            in_tail = False
        rows.append(dict(row=r, name=name, kind=kind, size=size, min=mn, max=mx,
                         enum=enum_txt, meaning=meaning))

    groups: List[Group] = []
    fixed_head = Group(name="固定头", kind="fixed", row_start=2)
    cur_repeat: Optional[Group] = None

    for it in rows:
        name = it["name"]
        r = it["row"]

        label = it["meaning"] if (it["meaning"] and it["meaning"] not in PLACEHOLDER) else it["enum"]
        if not label:
            label = name

        is_qty = "QTY" in name.upper()
        if is_qty:
            qty_field = FieldDef(row=r, key=f"r{r}", name=name, label=label, size=it["size"],
                                 minimum=it["min"], maximum=it["max"], enum=it["enum"],
                                 meaning=it["meaning"], kind="qty")
            cur_repeat = Group(name=f"{label}（{name}）", kind="repeat", qty=qty_field,
                               row_start=r, row_end=r)
            groups.append(cur_repeat)
            continue

        # 模板行：去掉末尾 1；同一重复段内同名（含 n 结尾的第 n 条示意行）视为重复，跳过
        if cur_repeat is not None:
            existing = {f.name for f in cur_repeat.fields}
            cand = name[:-1] if (len(name) > 1 and name.endswith("n")) else name
            base_name, is_tmpl = _strip_item_suffix(cand)
            if base_name in existing or cand in existing:
                continue
        else:
            base_name, is_tmpl = _strip_item_suffix(name)
        # 0x50 字段有真实字段名，界面显示「字段名 + 中文说明」
        desc_txt = it["meaning"] if (it["meaning"] and it["meaning"] not in PLACEHOLDER) else it["enum"]
        label = f"{base_name}  {desc_txt}".strip() if desc_txt and desc_txt != base_name else base_name
        f = FieldDef(row=r, key=f"r{r}", name=base_name, label=label, size=it["size"],
                     minimum=it["min"], maximum=it["max"], enum=it["enum"],
                     meaning=it["meaning"], kind="int")
        if cur_repeat is not None and is_tmpl:
            cur_repeat.fields.append(f)
            cur_repeat.row_end = r
        elif cur_repeat is not None:
            # 无序号后缀的模板字段（如 COMM_SYS_REDUN / COMM_ZC_STATUS）
            cur_repeat.fields.append(f)
            cur_repeat.row_end = r
        else:
            if name == "INFO_LEN":
                f.kind = "auto"
            fixed_head.fields.append(f)
            fixed_head.row_end = r

    groups.insert(0, fixed_head)

    # 固定头内 INFO_LEN 的偏移等 builder 动态计算；这里仅给固定头字段标静态偏移
    off = 0
    for f in fixed_head.fields:
        f.offset = off
        off += f.size

    all_fields = [f for g in groups for f in (([g.qty] if g.qty else []) + g.fields)]
    _finalize_fields(all_fields)
    # 表示灯段的三个字段：分类号/状态用十六进制（下拉来自「表示灯列表」），设备ID 用十进制
    for f in all_fields:
        if f.name == "INDCAT_TYPE":
            f.fmt, f.options = "hex", []
        elif f.name == "INDCAT_STATUS":
            f.fmt, f.options = "hex", []
        elif f.name == "NC_ID":
            f.fmt, f.options = "dec", []

    return FrameDef(msg_id=0x50, title="RCOCI_TO_BDMS_HOST_INFO 主机信息帧", sheet=X50_SHEET, groups=groups)


# --------------------------------------------------------------------------- #
# 0x53_RCOCI_TO_BDMS_DEVC_STATUS（10 大段变长帧，无固定头）
# --------------------------------------------------------------------------- #
TRANSFER_CTRL_NAME = "NUMBER_OF_TRANSFER_SWITCHES"
TRANSFER_BOARDS_NAME = "NUMBWE_OF_BOARDS_ASSOCIATED_WITH_THE_TRANSFER_SWITCH"

_BIT_LINE_RE = re.compile(r"bit\s*(\d+)(?:\s*[~～\-—]\s*bit\s*(\d+))?\s*[:：]?\s*(.*)", re.I)


def _is_sep_name(name: str) -> bool:
    """「……」「............」这类分隔行。"""
    s = str(name or "").strip()
    return bool(s) and all(ch in ".…·" for ch in s)


def _parse_bits_from_text(txt: str) -> List[Tuple[int, str]]:
    """从 0x53 ANN_DS_STATUS 的枚举说明里解析 bit 定义。

    形如：
      bit7：1表示存在红灯断丝；0未断丝
      bit6：1表示存在蓝灯断丝；0未断丝
      bit5~bit4：11表示存在绿灯断丝；0未断丝，其他非法
    区间位（bit5~bit4）的说明同时挂到区间内每个 bit 上，并在末尾注明是组合位。
    返回 [(bit, 描述)]，bit7 在前；未提及的 bit 补「（预留）」。
    """
    bits: Dict[int, str] = {}
    for line in re.split(r"[\r\n]+", str(txt or "")):
        m = _BIT_LINE_RE.search(line)
        if not m:
            continue
        hi = int(m.group(1))
        lo = int(m.group(2)) if m.group(2) else hi
        if lo > hi:
            hi, lo = lo, hi
        desc = " ".join(m.group(3).split()).strip("；;，, ")
        if not desc:
            continue
        for i in range(lo, hi + 1):
            if not (0 <= i <= 7) or i in bits:
                continue
            bits[i] = desc if hi == lo else f"{desc}（bit{hi}~bit{lo} 组合位）"
    out = [(i, bits[i]) for i in sorted(bits, reverse=True)]
    for i in range(7, -1, -1):
        if i not in bits:
            out.append((i, "（预留）"))
    out.sort(key=lambda x: -x[0])
    return out


def parse_0x53(xlsx_path: str) -> FrameDef:
    """解析 0x53_RCOCI_TO_BDMS_DEVC_STATUS。

    结构：9 个 xxx_QTY 变长段（数量字段 + 每条模板字段）+ 倒切开关段：
      NUMBER_OF_TRANSFER_SWITCHES(1B, 0/1)
        └─ 为 1 时：TRANSFER_SWITCH_ID(2B) + TRANSFER_SWITCH_STATUS(1B)
                     + NUMBWE_OF_BOARDS...(2B) + 每块板卡(2B ID + 1B 状态)
    """
    wb = openpyxl.load_workbook(xlsx_path, data_only=True)
    ws = wb[X53_SHEET]
    mmap = _merged_map(ws)
    last = _last_content_row(ws, 6)

    recs = []
    for r in range(2, last + 1):
        name = _s(_val(ws, mmap, r, 1))
        if not name:
            continue
        if _is_sep_name(name):
            recs.append(dict(row=r, sep=True))
            continue
        kind, size, _expand = _parse_size_cell(_val(ws, mmap, r, 2))
        if kind == "none":
            continue
        recs.append(dict(
            row=r, sep=False, name=name, size=size or 0,
            minimum=_s(_val(ws, mmap, r, 3)),
            maximum=_s(_val(ws, mmap, r, 4)),
            enum=_s(_val(ws, mmap, r, 5)),
            meaning=_s(_val(ws, mmap, r, 6)),
            note=_s(_val(ws, mmap, r, 7)),
        ))

    def make_field(rec, fname: Optional[str] = None, kind: str = "int") -> FieldDef:
        raw = fname if fname is not None else rec["name"]
        meaning = rec["meaning"] if rec["meaning"] not in PLACEHOLDER else ""
        enum_txt = rec["enum"]
        desc_txt = meaning or (enum_txt if enum_txt not in PLACEHOLDER else "")
        label = f"{raw}  {desc_txt}".strip() if desc_txt else raw
        f = FieldDef(row=rec["row"], key=f"r{rec['row']}", name=raw, label=label,
                     size=rec["size"], minimum=rec["minimum"], maximum=rec["maximum"],
                     enum=enum_txt, meaning=meaning, kind=kind, note=rec["note"])
        if kind == "int" and rec["size"] == 1 and len(re.findall(r"bit\s*\d", enum_txt, re.I)) >= 2:
            f.kind = "bits"
            f.bits = _parse_bits_from_text(enum_txt)
        return f

    def section_name(qf: FieldDef, raw_name: str) -> str:
        return f"{qf.meaning}（{raw_name}）" if qf.meaning else raw_name

    groups: List[Group] = []
    cur: Optional[Group] = None
    in_nblock = False
    ctrl_key = f"r{next((r['row'] for r in recs if not r['sep'] and r['name'] == TRANSFER_CTRL_NAME), 201)}"

    for rec in recs:
        if rec["sep"]:
            in_nblock = True
            continue
        name = rec["name"]
        uname = name.upper()

        # xxx_QTY：开启新的变长段
        if uname.endswith("_QTY"):
            qf = make_field(rec, kind="qty")
            cur = Group(name=section_name(qf, name), kind="repeat", qty=qf,
                        row_start=rec["row"], row_end=rec["row"])
            groups.append(cur)
            in_nblock = False
            continue

        # 倒切开关数量（0/1 控制字段，本身不是 _QTY 命名）
        if name == TRANSFER_CTRL_NAME:
            qf = make_field(rec, kind="qty")
            groups.append(Group(name=section_name(qf, name), kind="fixed", fields=[qf],
                                row_start=rec["row"], row_end=rec["row"]))
            cur = Group(name="倒切开关信息", kind="cond", cond_key=qf.key, cond_min=1,
                        row_start=rec["row"] + 1)
            groups.append(cur)
            in_nblock = False
            continue

        # 倒切板卡数量（仅在倒切开关数量为 1 时发送）
        if name.startswith(TRANSFER_BOARDS_NAME):
            qf = make_field(rec, kind="qty")
            cur = Group(name=section_name(qf, name), kind="repeat", qty=qf,
                        cond_key=ctrl_key, cond_min=1,
                        row_start=rec["row"], row_end=rec["row"])
            groups.append(cur)
            in_nblock = False
            continue

        if in_nblock:
            continue
        if cur is None:
            continue

        # 无 "……" 的段（洗车机）：出现「首字段名+n」（如 WASHMACH_IDn）即进入第 n 条示意区
        if cur.kind == "repeat" and cur.fields and name.endswith(("n", "N")):
            first = cur.fields[0].name
            if name[:-1].rstrip("_") == first.rstrip("_"):
                in_nblock = True
                continue

        fname = name
        if cur.kind == "repeat":
            # 模板行去掉末尾序号 1（SWITCH_ID1 → SWITCH_ID、TRANSFER_BOARD_ID_1 → TRANSFER_BOARD_ID）
            fname = _strip_item_suffix(name)[0]
        f = make_field(rec, fname=fname, kind="int")
        cur.fields.append(f)
        cur.row_end = rec["row"]

    all_fields = [f for g in groups for f in (([g.qty] if g.qty else []) + g.fields)]
    _finalize_fields(all_fields)
    for f in all_fields:
        if f.name == TRANSFER_CTRL_NAME:
            f.kind, f.fmt, f.options = "qty", "dec", []

    return FrameDef(msg_id=0x53, title="RCOCI_TO_BDMS_DEVC_STATUS 设备状态帧", sheet=X53_SHEET, groups=groups)


def parse_all(xlsx_path: str) -> Dict[int, FrameDef]:
    """解析当前支持的全部帧定义。"""
    return {
        0x10: parse_0x1x(xlsx_path),
        0x50: parse_0x50(xlsx_path),
        0x53: parse_0x53(xlsx_path),
    }


if __name__ == "__main__":
    import sys
    path = sys.argv[1] if len(sys.argv) > 1 else "FRAME_INFO.xlsx"
    defs = parse_all(path)
    for mid, d in defs.items():
        print(f"=== 0x{mid:02X} {d.title} ({d.sheet}) ===")
        for g in d.groups:
            if g.kind == "repeat":
                item_bytes = sum(f.size for f in g.fields)
                print(f"  [repeat] {g.name}: qty=r{g.qty.row}({g.qty.size}B) + {len(g.fields)} 字段/条 ({item_bytes}B)")
                for f in g.fields:
                    print(f"      r{f.row} {f.name:<20s} {f.size}B  {f.label}")
            else:
                total = sum(f.size for f in g.fields)
                print(f"  [{g.kind}] {g.name}: {len(g.fields)} 字段, {total}B")
                for f in g.fields[:3]:
                    print(f"      r{f.row} off={f.offset} {f.size}B {f.kind:<4s} {f.label}")
