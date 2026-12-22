# -*- coding: utf-8 -*-
"""AIM 报文模拟工具 —— 桌面界面（PySide6）。

支持帧：0x10 CI_PLAT_INFO（0x1x 表）、0x50 RCOCI_TO_BDMS_HOST_INFO（0x50 表）、
      0x53 RCOCI_TO_BDMS_DEVC_STATUS 设备状态（0x53 表）
功能：字段级编辑（含位字段 / 变长重复段 / 数量字段）、Hex 预览、
      单次发送 / 周期发送（SN 按 MSG_ID 自增）、BDMS 应答接收与校验、日志导出、模板保存/加载。
"""
from __future__ import annotations

import json
import os
import re
import sys
import time
from collections import deque
from typing import Dict, List, Optional

from PySide6.QtCore import Qt, QTimer, QSize
from PySide6.QtGui import QFont, QTextCursor, QAction
from PySide6.QtNetwork import QUdpSocket, QHostAddress, QAbstractSocket
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QGridLayout,
    QLabel, QLineEdit, QPushButton, QCheckBox, QSpinBox, QComboBox, QTabWidget,
    QTreeWidget, QTreeWidgetItem, QPlainTextEdit, QSplitter, QFileDialog,
    QMessageBox, QDialog, QDialogButtonBox, QHeaderView, QGroupBox, QFrame,
)

import protocol
from frame_parser import FieldDef, FrameDef, Group, parse_all, parse_indicator_list
import frames

APP_DIR = os.path.dirname(os.path.abspath(__file__))
# 可用环境变量 AIM_TOOL_CONFIG 指定配置文件路径（测试时避免污染正式配置）
CONFIG_PATH = os.environ.get("AIM_TOOL_CONFIG") or os.path.join(APP_DIR, "config.json")

DEFAULT_CONFIG = {
    "ip": "127.0.0.1",
    "port": 10040,
    "local_ip": "0.0.0.0",
    "local_port": 0,
    "sys_id": "0x3C01",
    "period_ms": 1000,
    "stamp_auto": True,
    "xlsx": "FRAME_INFO.xlsx",
    "values": {"0x10": {}, "0x50": {}, "0x53": {}},
}

MONO = QFont("Consolas", 9)


def trunc_txt(s: str, n: int = 16) -> str:
    s = " ".join(str(s or "").split())
    return s if len(s) <= n else s[:n - 1] + "…"


def parse_int_text(text: str) -> Optional[int]:
    """解析输入框文本：支持十进制、0x 十六进制、0b 二进制。非法返回 None。"""
    s = text.strip().replace("_", "").replace(" ", "")
    if not s:
        return None
    try:
        return int(s, 0)
    except ValueError:
        try:
            return int(s, 16)
        except ValueError:
            return None


def parse_field_text(text: str, fmt: str = "hex") -> Optional[int]:
    """解析字段值输入：十进制字段只收十进制或显式 0x/0b；十六进制字段另接受不带 0x 的十六进制（如 AA）。"""
    s = text.strip().replace("_", "").replace(" ", "")
    if not s:
        return None
    low = s.lower()
    if low.startswith(("0x", "0b")):
        try:
            return int(s, 0)
        except ValueError:
            return None
    if s.isdigit():
        return int(s, 10)
    if fmt == "hex":
        try:
            return int(s, 16)
        except ValueError:
            return None
    return None


def fmt_hex(v: int, size: int) -> str:
    return "0x" + format(v & frames.max_of(size), "0%dX" % max(2, size * 2))


def qty_ui_max(f: FieldDef) -> int:
    """数量字段在界面微调框里的上限：优先用表里的显式最大值，否则按字段字节数。"""
    hard = frames.max_of(f.size)
    m = re.match(r"^\s*(\d+)\s*$", str(f.maximum or ""))
    if m:
        return min(hard, int(m.group(1)))
    m = re.search(r"(\d+)\s*[-~～]\s*(\d+)", str(f.enum or ""))
    if m:
        return min(hard, int(m.group(2)))
    m = re.search(r"最大值\s*(\d+)", str(f.note or ""))
    if m:
        return min(hard, int(m.group(1)))
    return hard


def hex_dump(data: bytes) -> str:
    lines = []
    for i in range(0, len(data), 16):
        chunk = data[i:i + 16]
        hx = " ".join(f"{b:02X}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{i:04X}  {hx:<47s}  {asc}")
    return "\n".join(lines)


class BitDialog(QDialog):
    """位字段编辑框：按位勾选，实时合成字节值。"""

    def __init__(self, field: FieldDef, value: int, parent=None):
        super().__init__(parent)
        self.setWindowTitle(f"位编辑 - {field.label}")
        self._cbs: List[tuple] = []
        lay = QVBoxLayout(self)
        tip = QLabel(f"字段：{field.label}\n字节值当前为 {fmt_hex(value, 1)}，勾选各 bit 后确定。")
        tip.setWordWrap(True)
        lay.addWidget(tip)
        box = QGroupBox("bit 定义")
        grid = QGridLayout(box)
        for i, (idx, desc) in enumerate(field.bits):
            cb = QCheckBox(f"bit{idx}")
            cb.setChecked(bool((value >> idx) & 1))
            cb.setEnabled(idx <= 7)
            lbl = QLabel(desc)
            lbl.setWordWrap(True)
            grid.addWidget(cb, i, 0)
            grid.addWidget(lbl, i, 1)
            self._cbs.append((idx, cb))
        lay.addWidget(box)
        self.lbl_val = QLabel()
        lay.addWidget(self.lbl_val)
        bb = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        bb.accepted.connect(self.accept)
        bb.rejected.connect(self.reject)
        lay.addWidget(bb)
        self.resize(720, 380)
        self._update_label()
        for _idx, cb in self._cbs:
            cb.toggled.connect(self._update_label)

    def value(self) -> int:
        v = 0
        for idx, cb in self._cbs:
            if cb.isChecked():
                v |= (1 << idx)
        return v

    def _update_label(self):
        self.lbl_val.setText(f"合成字节值：{fmt_hex(self.value(), 1)}")


class FramePanel(QWidget):
    """单帧编辑面板（一个 tab）。"""

    def __init__(self, defn: FrameDef, app: "MainWindow"):
        super().__init__()
        self.defn = defn
        self.app = app
        self.msg_id = defn.msg_id
        self.values: Dict[str, int] = {}
        self.items: Dict[str, QTreeWidgetItem] = {}      # key -> 字段 item
        self.combos: Dict[str, QComboBox] = {}           # key -> 下拉编辑控件（枚举/表示灯）
        self.groups: List[tuple] = []                    # (group, group_item, spinbox|None)
        self._loading = False
        self._build_ui()
        self.rebuild_tree()
        self.refresh_preview()

    # ---------------- UI ----------------
    def _build_ui(self):
        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 6, 6, 6)

        bar = QHBoxLayout()
        self.btn_send = QPushButton("发送一次")
        self.btn_send.setMinimumHeight(30)
        self.btn_send.clicked.connect(self.send_once)
        self.chk_period = QCheckBox("周期发送")
        self.chk_period.setMinimumHeight(30)
        self.chk_period.toggled.connect(self._toggle_period)
        self.btn_zero = QPushButton("全部清零")
        self.btn_zero.clicked.connect(self.clear_values)
        self.btn_load = QPushButton("加载模板")
        self.btn_load.clicked.connect(self.load_template)
        self.btn_save = QPushButton("保存模板")
        self.btn_save.clicked.connect(self.save_template)
        self.lbl_status = QLabel("")
        self.lbl_status.setTextInteractionFlags(Qt.TextSelectableByMouse)
        for w in (self.btn_send, self.chk_period, self.btn_zero, self.btn_load, self.btn_save):
            bar.addWidget(w)
        bar.addSpacing(12)
        bar.addWidget(self.lbl_status, 1)
        lay.addLayout(bar)

        split = QSplitter(Qt.Horizontal)
        self.tree = QTreeWidget()
        self.tree.setColumnCount(5)
        self.tree.setHeaderLabels(["字段", "偏移", "字节", "值", "说明 / 枚举"])
        self.tree.setAlternatingRowColors(True)
        self.tree.setUniformRowHeights(False)
        self.tree.header().setStretchLastSection(True)
        self.tree.setColumnWidth(0, 225)
        self.tree.setColumnWidth(1, 52)
        self.tree.setColumnWidth(2, 42)
        self.tree.setColumnWidth(3, 190)
        self.tree.setFont(MONO)
        self.tree.itemChanged.connect(self._on_item_changed)
        self.tree.itemDoubleClicked.connect(self._on_item_double_clicked)
        self.tree.setContextMenuPolicy(Qt.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._on_context_menu)
        split.addWidget(self.tree)

        right = QWidget()
        rl = QVBoxLayout(right)
        rl.setContentsMargins(0, 0, 0, 0)
        rl.addWidget(QLabel("整帧 Hex 预览（HEADER 0xAA + LEN + MSG_ID + STAMP + SYS_ID + SN + FRAME_INFO + CRC + END 0x55）"))
        self.hex_view = QPlainTextEdit()
        self.hex_view.setReadOnly(True)
        self.hex_view.setFont(MONO)
        self.hex_view.setLineWrapMode(QPlainTextEdit.NoWrap)
        rl.addWidget(self.hex_view, 1)
        split.addWidget(right)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([760, 520])
        lay.addWidget(split, 1)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._on_timer)

    # ---------------- 字段树 ----------------
    def rebuild_tree(self):
        self._loading = True
        self.tree.clear()
        self.items.clear()
        self.combos.clear()
        self.groups.clear()
        if self.msg_id == 0x10:
            self._build_tree_0x10()
        elif self.msg_id == 0x50:
            self._build_tree_0x50()
        else:
            self._build_tree_0x53()
        self._loading = False
        self.refresh_layout()
        self.refresh_preview()

    def _field_tooltip(self, f: FieldDef) -> str:
        parts = [f"字段名: {f.name}", f"行号: r{f.row}  长度: {f.size} 字节"]
        if f.minimum or f.maximum:
            parts.append(f"范围: {f.minimum or '-'} ~ {f.maximum or '-'}")
        if f.enum and f.enum not in ("——", "/"):
            parts.append(f"枚举/说明: {f.enum}")
        if f.meaning and f.meaning not in ("——", "/"):
            parts.append(f"含义: {f.meaning}")
        if f.note and f.note not in ("——", "/"):
            parts.append(f"备注: {f.note}")
        return "\n".join(parts)

    def _is_ind_field(self, f: FieldDef, name: str) -> bool:
        return self.msg_id == 0x50 and f.name == name

    def _entry_index(self, key: str) -> int:
        try:
            return int(key.split("[")[1].rstrip("]"))
        except Exception:
            return -1

    def _new_field_item(self, f: FieldDef, parent: QTreeWidgetItem, key: str):
        label = f.label
        if f.kind == "bits":
            label = f"[位] {f.label}"
        it = QTreeWidgetItem([label, "", f"{f.size}", "", self._short_desc(f)])
        it.setFont(0, MONO)
        it.setFont(3, MONO)
        it.setToolTip(0, self._field_tooltip(f))
        it.setToolTip(4, self._field_tooltip(f))
        if f.kind == "bits":
            it.setToolTip(3, "双击编辑各 bit")
        elif f.kind == "auto":
            it.setForeground(3, Qt.gray)
            it.setToolTip(3, "自动计算（不包含自身 2 字节）")
        else:
            it.setFlags(it.flags() | Qt.ItemIsEditable)
        parent.addChild(it)
        self.items[key] = it
        self._attach_editor(it, f, key)
        self._set_item_value(it, f, key)
        return it

    # ---------------- 值编辑器（下拉 / 手输文本框） ----------------
    def _attach_editor(self, it: QTreeWidgetItem, f: FieldDef, key: str):
        """给字段挂编辑控件：表示灯分类号/状态用联动下拉，可枚举的状态字段用可编辑下拉，其余用文本单元格。"""
        if f.kind in ("bits", "auto"):
            return
        if self._is_ind_field(f, "INDCAT_TYPE"):
            combo = QComboBox()
            combo.setEditable(False)
            for ind in self.app.indicators:
                idx = combo.count()
                combo.addItem(f"0x{ind.code:02X}  {trunc_txt(ind.desc, 18)}", ind.code)
                combo.setItemData(idx, f"{ind.desc}\n（表示灯列表 · 分类号 0x{ind.code:02X}）", Qt.ToolTipRole)
            combo.view().setMinimumWidth(430)
            combo.setToolTip("表示灯分类号，选项来自 FRAME_INFO.xlsx「表示灯列表」")
            combo.currentIndexChanged.connect(
                lambda idx, c=combo, ff=f, kk=key: self._on_combo_activated(idx, c, ff, kk))
            self._place_editor(it, key, combo)
        elif self._is_ind_field(f, "INDCAT_STATUS"):
            self._attach_status_combo(it, f, key)
        elif f.fmt == "hex" and len(f.options) >= 2:
            combo = QComboBox()
            combo.setEditable(True)
            combo.setInsertPolicy(QComboBox.NoInsert)
            for v, d in f.options:
                idx = combo.count()
                combo.addItem(f"{fmt_hex(v, f.size)}  {trunc_txt(d, 14)}", v)
                combo.setItemData(idx, d, Qt.ToolTipRole)
            combo.view().setMinimumWidth(320)
            combo.setToolTip("下拉选择枚举，或直接手输：0x 十六进制 / 十进制")
            combo.currentIndexChanged.connect(
                lambda idx, c=combo, ff=f, kk=key: self._on_combo_activated(idx, c, ff, kk))
            combo.lineEdit().editingFinished.connect(
                lambda c=combo, ff=f, kk=key: self._on_combo_edit_finished(c, ff, kk))
            self._place_editor(it, key, combo)

    def _place_editor(self, it: QTreeWidgetItem, key: str, widget: QWidget):
        self.tree.setItemWidget(it, 3, widget)
        self.combos[key] = widget
        it.setFlags(it.flags() & ~Qt.ItemIsEditable)

    def _states_for_entry(self, key: str) -> List[tuple]:
        """当前条目的表示灯状态选项（按同条目的分类号查「表示灯列表」）。"""
        i = self._entry_index(key)
        if i < 0:
            return []
        type_key = f"r5[{i}]"
        code = frames.to_int(self.values.get(type_key, 0))
        ind = self.app.indicator_map.get(code)
        return list(ind.states) if ind else []

    def _attach_status_combo(self, it: QTreeWidgetItem, f: FieldDef, key: str):
        states = self._states_for_entry(key)
        old = self.combos.get(key)
        if old is not None:
            self.tree.removeItemWidget(it, 3)
            old.setParent(None)
            old.deleteLater()
            self.combos.pop(key, None)
        combo = QComboBox()
        combo.setEditable(not states)       # 该分类在列表里没有状态枚举时，退回手输
        for v, d in states:
            idx = combo.count()
            combo.addItem(f"{fmt_hex(v, 1)}  {trunc_txt(d, 14)}", v)
            combo.setItemData(idx, d, Qt.ToolTipRole)
        combo.view().setMinimumWidth(380)
        if states:
            combo.setToolTip("表示灯状态（该分类的状态枚举来自「表示灯列表」），随分类号联动")
            combo.currentIndexChanged.connect(
                lambda idx, c=combo, ff=f, kk=key: self._on_combo_activated(idx, c, ff, kk))
        else:
            combo.setToolTip("该分类在「表示灯列表」中无状态枚举，可手输 0x 十六进制 / 十进制")
            combo.lineEdit().editingFinished.connect(
                lambda c=combo, ff=f, kk=key: self._on_combo_edit_finished(c, ff, kk))
        self._place_editor(it, key, combo)

    def _sync_combo(self, combo: QComboBox, f: FieldDef, v: int):
        combo.blockSignals(True)
        idx = combo.findData(int(v))
        if idx >= 0:
            combo.setCurrentIndex(idx)
            if combo.isEditable():
                combo.setEditText(combo.itemText(idx))
        else:
            txt = fmt_hex(v, f.size) if f.fmt == "hex" else str(v)
            if combo.isEditable():
                combo.setCurrentIndex(-1)
                combo.setEditText(txt)
            else:
                # 非编辑下拉（表示灯分类/状态）：临时补一项显示当前值
                combo.addItem(txt, int(v))
                combo.setCurrentIndex(combo.count() - 1)
        combo.blockSignals(False)

    def _on_combo_activated(self, idx: int, combo: QComboBox, f: FieldDef, key: str):
        if self._loading or idx < 0:
            return
        v = combo.itemData(idx)
        if v is None:
            return
        self._commit_value(f, key, int(v))

    def _on_combo_edit_finished(self, combo: QComboBox, f: FieldDef, key: str):
        if self._loading:
            return
        txt = combo.currentText().strip()
        head = txt.split(" ")[0] if txt else ""
        v = parse_field_text(head, f.fmt)
        if v is None:
            v_old = frames.to_int(self.values.get(key, 0))
            self.app.log(f"输入非法：{txt!r}（支持十进制或 0x 十六进制），已还原为 "
                         f"{fmt_hex(v_old, f.size) if f.fmt == 'hex' else v_old}")
            self._loading = True
            self._set_item_value(self.items[key], f, key)
            self._loading = False
            return
        self._commit_value(f, key, v)

    def _commit_value(self, f: FieldDef, key: str, v: int):
        if v < 0 or v > frames.max_of(f.size):
            self.app.log(f"取值越界：{f.label} = {v}，{f.size} 字节范围 0 ~ {frames.max_of(f.size)}，已按掩码截断")
            v &= frames.max_of(f.size)
        self.values[key] = v
        it = self.items.get(key)
        self._loading = True
        if it is not None:
            self._set_item_value(it, f, key)
        if self._is_ind_field(f, "INDCAT_TYPE") and "[" in key:
            self._on_ind_type_changed(key, v)
        self._loading = False
        self.refresh_layout()
        self.refresh_preview()

    def _on_ind_type_changed(self, type_key: str, code: int):
        """表示灯分类号改变 → 重建同条目的状态下拉，并切换/保留当前状态值。"""
        i = self._entry_index(type_key)
        if i < 0:
            return
        st_key = f"r7[{i}]"
        st_it = self.items.get(st_key)
        if st_it is None:
            return
        st_f = self._field_for_key(st_key)
        if st_f is None:
            return
        ind = self.app.indicator_map.get(code)
        states = list(ind.states) if ind else []
        valid = [v for v, _ in states]
        old = frames.to_int(self.values.get(st_key, 0))
        new = old if (not valid or old in valid) else valid[0]
        self.values[st_key] = new
        self._attach_status_combo(st_it, st_f, st_key)
        self._loading = True
        self._set_item_value(st_it, st_f, st_key)
        self._loading = False
        if ind:
            self.app.log(f"[0x50] 表示灯 0x{ind.code:02X} {trunc_txt(ind.desc, 24)} 状态改为 "
                         f"{fmt_hex(new, 1)}")

    def _short_desc(self, f: FieldDef) -> str:
        txt = f.enum if (f.enum and f.enum not in ("——", "/")) else f.meaning
        if f.kind == "bits" and f.bits:
            txt = "；".join(f"bit{i}:{d[:24]}" for i, d in f.bits if d and d != "（预留）")
        txt = " ".join(str(txt).split())
        return txt[:80]

    def _set_item_value(self, it: QTreeWidgetItem, f: FieldDef, key: str):
        v = frames.to_int(self.values.get(key, 0))
        if f.kind == "auto":
            it.setText(3, "自动")
            return
        combo = self.combos.get(key)
        if combo is not None:
            it.setText(3, "")
            self._sync_combo(combo, f, v)
            return
        if f.kind == "bits":
            it.setText(3, fmt_hex(v, 1))
            return
        if f.fmt == "dec":
            it.setText(3, str(v))
            return
        it.setText(3, fmt_hex(v, f.size))

    def _build_tree_0x10(self):
        for g in self.defn.groups:
            title = g.name
            if g.kind == "cond":
                title = f"{g.name}  （条件组：SEB_QTY ≥ {g.cond_min} 时才发送）"
            g_total = sum(f.size for f in g.fields)
            desc = f"{len(g.fields)} 个字段"
            if g.name == "SEB_QTY":
                desc = "串口扩展板数量 0/1/2；为 0 则 SEB1/SEB2 不发送"
            gi = QTreeWidgetItem([title, "", f"{g_total}", "", desc])
            gi.setFont(0, MONO)
            gi.setFont(2, MONO)
            gi.setExpanded(False)
            self.tree.addTopLevelItem(gi)
            spin = None
            if g.name == "SEB_QTY":
                f = g.fields[0]
                spin = QSpinBox()
                spin.setRange(0, 2)
                spin.setValue(frames.to_int(self.values.get(f.key, 0)))
                spin.setToolTip("串口扩展板数量（0/1/2）；0 则 SEB1/SEB2 不发送")
                spin.valueChanged.connect(lambda val, ff=f: self._on_qty_changed(ff, val))
                self.tree.setItemWidget(gi, 3, spin)
            self.groups.append((g, gi, spin))
            for f in g.fields:
                self._new_field_item(f, gi, f.key)

    def _build_tree_0x50(self):
        for g in self.defn.groups:
            if g.kind == "fixed":
                gi = QTreeWidgetItem(["固定头", "", f"{sum(f.size for f in g.fields)}", "", "INFO_LEN 自动计算"])
                gi.setFont(0, MONO)
                self.tree.addTopLevelItem(gi)
                self.groups.append((g, gi, None))
                for f in g.fields:
                    self._new_field_item(f, gi, f.key)
                continue
            qf = g.qty
            gi = QTreeWidgetItem([g.name, "", "", "", f"数量字段 {qf.name}（{qf.size}B），每增 1 生成 {len(g.fields)} 个字段"])
            gi.setFont(0, MONO)
            gi.setExpanded(True)
            self.tree.addTopLevelItem(gi)
            spin = QSpinBox()
            spin.setRange(0, min(255, frames.max_of(qf.size)))
            spin.setValue(frames.to_int(self.values.get(qf.key, 0)))
            spin.setToolTip(f"{qf.name}：{qf.meaning}")
            spin.valueChanged.connect(lambda val, gg=g: self._on_qty_changed(gg.qty, val))
            self.tree.setItemWidget(gi, 3, spin)
            self.groups.append((g, gi, spin))
            self._fill_repeat_items(g, gi)

    def _build_tree_0x53(self):
        """0x53：9 个数量段（行首微调框控制条目数）+ 倒切开关控制段 + 其下条件组。"""
        for g in self.defn.groups:
            if g.kind == "repeat":
                gi = QTreeWidgetItem([g.name, "", "", "", ""])
                gi.setFont(0, MONO)
                gi.setToolTip(
                    0,
                    f"{g.name}\n数量字段 {g.qty.name}（{g.qty.size}B）：{g.qty.meaning}\n"
                    f"每增 1 生成 {len(g.fields)} 个字段 / {sum(f.size for f in g.fields)} 字节（数量为 0 只发数量字段）",
                )
                gi.setExpanded(True)
                self.tree.addTopLevelItem(gi)
                spin = QSpinBox()
                spin.setRange(0, qty_ui_max(g.qty))
                spin.setValue(frames.to_int(self.values.get(g.qty.key, 0)))
                spin.setToolTip(f"{g.qty.name}：{g.qty.meaning}（0 ~ {qty_ui_max(g.qty)}）")
                spin.valueChanged.connect(lambda val, gg=g: self._on_qty_changed(gg.qty, val))
                self.tree.setItemWidget(gi, 3, spin)
                self.groups.append((g, gi, spin))
                self._fill_repeat_items(g, gi)
            elif g.kind == "cond":
                gi = QTreeWidgetItem([g.name, "", str(sum(f.size for f in g.fields)), "",
                                      "倒切开关数量 ≥ 1 时才发送，为 0 时隐藏且不计入长度"])
                gi.setFont(0, MONO)
                gi.setFont(2, MONO)
                gi.setToolTip(0, f"{g.name}\n条件组：{g.cond_key} ≥ {g.cond_min} 时发送")
                self.tree.addTopLevelItem(gi)
                self.groups.append((g, gi, None))
                for f in g.fields:
                    self._new_field_item(f, gi, f.key)
            else:  # fixed：0x53 中为倒切开关数量控制字段（NUMBER_OF_TRANSFER_SWITCHES，0/1）
                qf = g.fields[0]
                gi = QTreeWidgetItem([g.name, "", f"{qf.size}", "",
                                      "0：无倒切配置（后续倒切信息不发送）；1：有倒切开关"])
                gi.setFont(0, MONO)
                gi.setFont(2, MONO)
                gi.setToolTip(0, self._field_tooltip(qf))
                self.tree.addTopLevelItem(gi)
                spin = QSpinBox()
                spin.setRange(0, qty_ui_max(qf))
                spin.setValue(frames.to_int(self.values.get(qf.key, 0)))
                spin.setToolTip(f"{qf.name}：{qf.meaning}（0/1）\n{qf.enum}")
                spin.valueChanged.connect(lambda val, ff=qf: self._on_qty_changed(ff, val))
                self.tree.setItemWidget(gi, 3, spin)
                self.groups.append((g, gi, spin))

    def _fill_repeat_items(self, g: Group, gi: QTreeWidgetItem):
        qty = frames.to_int(self.values.get(g.qty.key, 0))
        rows = {f.row for f in g.fields}
        # 清掉旧子项及其挂载控件、key 映射
        while gi.childCount():
            ch = gi.child(0)
            self.tree.removeItemWidget(ch, 3)
            gi.takeChild(0)
        for k in [k for k in self.items if "[" in k and int(k.split("[")[0][1:]) in rows]:
            del self.items[k]
            self.combos.pop(k, None)
        # 表示灯段：新条目（分类号为 0）默认取「表示灯列表」第一个分类及其第一个状态
        ind_type_f = next((f for f in g.fields if f.name == "INDCAT_TYPE"), None)
        ind_st_f = next((f for f in g.fields if f.name == "INDCAT_STATUS"), None)
        if ind_type_f is not None and self.msg_id == 0x50 and self.app.indicators:
            first = self.app.indicators[0]
            for i in range(qty):
                tk = f"r{ind_type_f.row}[{i}]"
                if frames.to_int(self.values.get(tk, 0)) == 0:
                    self.values[tk] = first.code
                    if ind_st_f is not None:
                        sk = f"r{ind_st_f.row}[{i}]"
                        valid = [v for v, _ in first.states]
                        cur = frames.to_int(self.values.get(sk, 0))
                        if valid and cur not in valid:
                            self.values[sk] = valid[0]
        for i in range(qty):
            for f in g.fields:
                key = f"r{f.row}[{i}]"
                self._new_field_item(f, gi, key)
        gi.setText(2, str(qty * sum(f.size for f in g.fields)))
        gi.setExpanded(True)

    # ---------------- 交互 ----------------
    def _on_qty_changed(self, f: FieldDef, val: int):
        if self._loading:
            return
        self.values[f.key] = int(val)
        if self.msg_id == 0x10:
            # SEB_QTY：显隐条件组并重算偏移
            self.refresh_layout()
        else:
            for g, gi, spin in self.groups:
                if g.kind == "repeat" and g.qty.key == f.key:
                    self._fill_repeat_items(g, gi)
                    break
            self.refresh_layout()
        self.refresh_preview()

    def _on_item_changed(self, item: QTreeWidgetItem, column: int):
        if self._loading or column != 3:
            return
        key = next((k for k, it in self.items.items() if it is item), None)
        if key is None:
            return
        f = self._field_for_key(key)
        if f is None or f.kind in ("bits", "auto"):
            return
        v = parse_field_text(item.text(3), f.fmt)
        if v is None:
            self.app.log(f"输入非法：{item.text(3)!r}（支持十进制或 0x 十六进制），已还原")
            self._loading = True
            self._set_item_value(item, f, key)
            self._loading = False
            return
        if v < 0 or v > frames.max_of(f.size):
            self.app.log(f"取值越界：{f.label} = {item.text(3)}，{f.size} 字节范围 0 ~ {frames.max_of(f.size)}，已按掩码截断")
            v &= frames.max_of(f.size)
        self.values[key] = v
        self._loading = True
        self._set_item_value(item, f, key)
        self._loading = False
        self.refresh_layout()
        self.refresh_preview()

    def _on_item_double_clicked(self, item: QTreeWidgetItem, column: int):
        if column != 3:
            return
        key = next((k for k, it in self.items.items() if it is item), None)
        f = self._field_for_key(key) if key else None
        if f is None or f.kind != "bits":
            return
        cur = frames.to_int(self.values.get(key, 0))
        dlg = BitDialog(f, cur, self)
        if dlg.exec() == QDialog.Accepted:
            self.values[key] = dlg.value()
            self._loading = True
            self._set_item_value(item, f, key)
            self._loading = False
            self.refresh_layout()
            self.refresh_preview()

    def _on_context_menu(self, pos):
        item = self.tree.itemAt(pos)
        if item is None:
            return
        key = next((k for k, it in self.items.items() if it is item), None)
        f = self._field_for_key(key) if key else None
        if f is None or f.kind in ("auto",):
            return
        from PySide6.QtWidgets import QMenu
        menu = QMenu(self)
        if f.fmt == "dec" and f.kind != "bits":
            opts = [("填 0", 0), ("填 1", 1), ("填 0xFF", 0xFF),
                    (f"填最大值 {frames.max_of(f.size)}", frames.max_of(f.size))]
        else:
            opts = [("填 0x00", 0), ("填 0x55（正常/成功）", 0x55), ("填 0xAA（异常/故障）", 0xAA),
                    ("填 0xFF（默认/无效）", 0xFF),
                    (f"填最大值 {fmt_hex(frames.max_of(f.size), f.size)}", frames.max_of(f.size))]
        acts = [(menu.addAction(txt), val) for txt, val in opts]
        act = menu.exec(self.tree.viewport().mapToGlobal(pos))
        val = next((v for a, v in acts if a == act), None) if act is not None else None
        if val is not None:
            self._commit_value(f, key, val)

    def _field_for_key(self, key: str) -> Optional[FieldDef]:
        base = key.split("[")[0].split("#")[0]
        row = int(base[1:])
        for f in self.defn.all_fields():
            if f.row == row:
                return f
        return None

    # ---------------- 偏移/显隐刷新 ----------------
    def refresh_layout(self):
        rows = frames.LAYOUTS[self.msg_id](self.defn, self.values)
        off_map = {key: off for _g, _f, off, key in rows}
        if self.msg_id == 0x10:
            # 条件组显隐
            seb = frames.to_int(self.values.get("r310", 0))
            for g, gi, spin in self.groups:
                if g.kind == "cond":
                    vis = seb >= g.cond_min
                    gi.setHidden(not vis)
                    if vis:
                        gi.setText(1, str(off_map.get(g.fields[0].key, 0)))
                    continue
                if g.fields:
                    gi.setText(1, str(off_map.get(g.fields[0].key, 0)))
            for key, it in self.items.items():
                if key in off_map:
                    it.setText(1, str(off_map[key]))
        elif self.msg_id == 0x50:
            # 固定头 + 重复段
            for g, gi, spin in self.groups:
                if g.kind == "fixed":
                    gi.setText(1, str(off_map.get(g.fields[0].key, 0)))
                else:
                    gi.setText(1, str(off_map.get(g.qty.key, 0)))
            for key, it in self.items.items():
                if key in off_map:
                    it.setText(1, str(off_map[key]))
        else:
            # 0x53：9 个数量段 + 倒切开关（r201）：为 0 时隐藏开关信息与板卡段，且不计入偏移
            for g, gi, spin in self.groups:
                if g.kind == "repeat":
                    vis = (not g.cond_key) or frames.to_int(self.values.get(g.cond_key, 0)) >= g.cond_min
                    gi.setHidden(not vis)
                    if vis:
                        qty = frames.to_int(self.values.get(g.qty.key, 0))
                        gi.setText(1, str(off_map.get(g.qty.key, 0)))
                        gi.setText(2, str(qty * sum(f.size for f in g.fields)))
                    else:
                        gi.setText(1, "")
                elif g.kind == "cond":
                    vis = (not g.cond_key) or frames.to_int(self.values.get(g.cond_key, 0)) >= g.cond_min
                    gi.setHidden(not vis)
                    gi.setText(1, str(off_map.get(g.fields[0].key, 0)) if (vis and g.fields) else "")
                else:  # fixed：倒切开关数量
                    if g.fields:
                        gi.setText(1, str(off_map.get(g.fields[0].key, 0)))
            for key, it in self.items.items():
                it.setText(1, str(off_map[key]) if key in off_map else "")
        # 自动字段（INFO_LEN）显示当前计算值
        if self.msg_id == 0x50:
            it = self.items.get("r2")
            if it is not None:
                total = sum(f.size for _g, f, _o, _k in rows)
                it.setText(3, fmt_hex(total - 2, 2))

    # ---------------- 组帧/预览 ----------------
    def frame_info(self) -> bytes:
        return frames.build_frame_info(self.defn, self.values)

    def refresh_preview(self):
        info = self.frame_info()
        stamp = self.app.get_stamp()
        sys_id = self.app.get_sys_id()
        sn = self.app.sn_mgr.peek(self.msg_id)
        frame = protocol.build_frame(self.msg_id, stamp, sys_id, sn, info)
        crc = int.from_bytes(frame[-5:-1], "big")
        self.hex_view.setPlainText(hex_dump(frame))
        self.lbl_status.setText(
            f"FRAME_INFO {len(info)} B | 整帧 {len(frame)} B | CRC 0x{crc:08X} | 下次SN {sn} | "
            f"STAMP {stamp} | SYS_ID 0x{sys_id:04X}"
        )

    # ---------------- 发送 ----------------
    def _toggle_period(self, on: bool):
        if on:
            self.timer.start(self.app.get_period())
            self.btn_send.setEnabled(False)
            self.app.log(f"[0x{self.msg_id:02X}] 开始周期发送，周期 {self.app.get_period()} ms")
        else:
            self.timer.stop()
            self.btn_send.setEnabled(True)
            self.app.log(f"[0x{self.msg_id:02X}] 停止周期发送")
        self.app.sync_period_timers()

    def send_once(self):
        info = self.frame_info()
        ok, msg = self.app.send_frame(self.msg_id, info)
        self.refresh_preview()
        return ok

    def _on_timer(self):
        self.send_once()

    def set_period(self, ms: int):
        if self.timer.isActive():
            self.timer.setInterval(ms)

    # ---------------- 值操作 ----------------
    def clear_values(self):
        for key in list(self.values):
            self.values[key] = 0
        self._sync_all_widgets()

    def load_values(self, vals: Dict[str, int]):
        self.values = {k: frames.to_int(v) for k, v in (vals or {}).items()}
        self._sync_all_widgets()

    def _sync_all_widgets(self):
        self._loading = True
        # 数量控件
        for g, gi, spin in self.groups:
            if spin is None:
                continue
            qf = g.qty if g.kind == "repeat" else (
                g.fields[0] if g.fields and g.fields[0].kind == "qty" else None)
            if qf is not None:
                spin.setValue(frames.to_int(self.values.get(qf.key, 0)))
        # 重复段子项重建（0x50 / 0x53）
        if self.msg_id != 0x10:
            for g, gi, spin in self.groups:
                if g.kind == "repeat":
                    self._fill_repeat_items(g, gi)
        # 普通字段值
        for key, it in self.items.items():
            f = self._field_for_key(key)
            if f is not None:
                self._set_item_value(it, f, key)
        self._loading = False
        self.refresh_layout()
        self.refresh_preview()

    # ---------------- 模板 ----------------
    def save_template(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "保存模板", os.path.join(APP_DIR, f"template_0x{self.msg_id:02X}.json"),
            "JSON 文件 (*.json)")
        if not path:
            return
        data = {"frame": f"0x{self.msg_id:02X}", "sheet": self.defn.sheet,
                "values": {k: frames.to_int(v) for k, v in self.values.items()}}
        with open(path, "w", encoding="utf-8") as fp:
            json.dump(data, fp, ensure_ascii=False, indent=2)
        self.app.log(f"[0x{self.msg_id:02X}] 模板已保存：{path}")

    def load_template(self):
        path, _ = QFileDialog.getOpenFileName(self, "加载模板", APP_DIR, "JSON 文件 (*.json)")
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as fp:
                data = json.load(fp)
        except Exception as e:  # noqa
            QMessageBox.warning(self, "加载失败", f"读取模板失败：{e}")
            return
        fr = str(data.get("frame", "")).lower()
        if fr and fr != f"0x{self.msg_id:02x}":
            QMessageBox.warning(self, "加载失败", f"模板帧类型 {data.get('frame')} 与当前面板 0x{self.msg_id:02X} 不一致")
            return
        self.load_values(data.get("values", {}))
        self.app.log(f"[0x{self.msg_id:02X}] 模板已加载：{path}")

    def export_values(self) -> Dict[str, int]:
        return {k: frames.to_int(v) for k, v in self.values.items() if frames.to_int(v) != 0}


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("AIM 报文模拟工具（AIM → BDMS）")
        self.resize(1320, 860)
        self.cfg = self._load_config()
        self.sn_mgr = protocol.SnManager()
        self.xlsx_path = self._resolve_xlsx()
        self.defs = parse_all(self.xlsx_path)
        self.indicators = parse_indicator_list(self.xlsx_path)
        self.indicator_map = {ind.code: ind for ind in self.indicators}
        self.panels: Dict[int, FramePanel] = {}
        self.sock: Optional[QUdpSocket] = None
        self._pending: Dict[int, deque] = {}   # msg_id -> 已发出待应答的 SN 队列
        self._build_ui()
        self.rebind_socket()
        self.log(f"AIM 报文模拟工具已启动；帧定义：{self.xlsx_path}")
        self.log(f"表示灯列表：{len(self.indicators)} 个分类（0x50 表示灯段下拉数据源）")
        self.log(f"目标 {self.cfg['ip']}:{self.cfg['port']}  SYS_ID {self.cfg['sys_id']}  周期 {self.cfg['period_ms']} ms")

    # ---------------- 配置 ----------------
    def _load_config(self) -> dict:
        cfg = json.loads(json.dumps(DEFAULT_CONFIG))
        if os.path.exists(CONFIG_PATH):
            try:
                with open(CONFIG_PATH, "r", encoding="utf-8") as fp:
                    user = json.load(fp)
                for k in ("ip", "port", "local_ip", "local_port", "sys_id", "period_ms", "stamp_auto", "xlsx"):
                    if k in user:
                        cfg[k] = user[k]
                if isinstance(user.get("values"), dict):
                    cfg["values"] = user["values"]
            except Exception:
                pass
        return cfg

    def _save_config(self):
        try:
            self.cfg["ip"] = self.ed_ip.text().strip()
            self.cfg["port"] = int(self.sp_port.value())
            self.cfg["local_ip"] = self.ed_lip.text().strip() or "0.0.0.0"
            self.cfg["local_port"] = int(self.sp_lport.value())
            self.cfg["sys_id"] = self.ed_sys.text().strip()
            self.cfg["period_ms"] = int(self.sp_period.value())
            self.cfg["stamp_auto"] = bool(self.chk_stamp_auto.isChecked())
            self.cfg["values"] = {f"0x{p.msg_id:02X}": p.export_values() for p in self.panels.values()}
            with open(CONFIG_PATH, "w", encoding="utf-8") as fp:
                json.dump(self.cfg, fp, ensure_ascii=False, indent=2)
        except Exception as e:  # noqa
            self.log(f"保存配置失败：{e}")

    def _resolve_xlsx(self) -> str:
        p = self.cfg.get("xlsx", "FRAME_INFO.xlsx")
        if not os.path.isabs(p):
            p = os.path.join(APP_DIR, p)
        if not os.path.exists(p):
            p = os.path.join(APP_DIR, "FRAME_INFO.xlsx")
        return p

    # ---------------- UI ----------------
    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 8)

        # 顶部参数区
        top = QGroupBox("通信参数")
        grid = QGridLayout(top)
        grid.setContentsMargins(10, 6, 10, 6)
        self.ed_ip = QLineEdit(str(self.cfg["ip"]))
        self.ed_ip.setFixedWidth(130)
        self.sp_port = QSpinBox()
        self.sp_port.setRange(1, 65535)
        self.sp_port.setValue(int(self.cfg["port"]))
        self.sp_port.setFixedWidth(90)
        self.ed_sys = QLineEdit(str(self.cfg["sys_id"]))
        self.ed_sys.setFixedWidth(90)
        self.ed_sys.setToolTip("设备类型 + 设备ID，如 0x3C01=CI、0x3D01=RC、0x1E01=ZC、0x2B01=DSU/TMC")
        self.lbl_sys = QLabel("")
        self.chk_stamp_auto = QCheckBox("STAMP 自动取当前时间")
        self.chk_stamp_auto.setChecked(bool(self.cfg.get("stamp_auto", True)))
        self.ed_stamp = QLineEdit(str(protocol.now_stamp()))
        self.ed_stamp.setFixedWidth(120)
        self.ed_stamp.setEnabled(not self.chk_stamp_auto.isChecked())
        self.sp_period = QSpinBox()
        self.sp_period.setRange(50, 60000)
        self.sp_period.setSingleStep(100)
        self.sp_period.setValue(int(self.cfg["period_ms"]))
        self.sp_period.setSuffix(" ms")
        self.sp_period.setFixedWidth(100)

        # 第二行：本机 IP / 本机端口绑定
        self.ed_lip = QLineEdit(str(self.cfg.get("local_ip", "0.0.0.0") or "0.0.0.0"))
        self.ed_lip.setFixedWidth(130)
        self.ed_lip.setToolTip("本机绑定 IP：0.0.0.0 表示监听所有网卡；填本机某块网卡的 IP 可指定收发网卡")
        self.sp_lport = QSpinBox()
        self.sp_lport.setRange(0, 65535)
        self.sp_lport.setValue(int(self.cfg.get("local_port", 0) or 0))
        self.sp_lport.setSpecialValueText("自动(0)")
        self.sp_lport.setFixedWidth(100)
        self.sp_lport.setToolTip("本机绑定端口：0 由系统随机分配；填固定端口则 BDMS 应答回到该端口")
        self.btn_bind = QPushButton("绑定本机地址")
        self.btn_bind.setToolTip("按上面的本机 IP / 端口重新绑定 UDP 套接字（修改后点此生效）")
        self.btn_bind.clicked.connect(self.rebind_socket)
        self.lbl_bind = QLabel("")
        self.lbl_bind.setTextInteractionFlags(Qt.TextSelectableByMouse)

        grid.addWidget(QLabel("目标 IP"), 0, 0)
        grid.addWidget(self.ed_ip, 0, 1)
        grid.addWidget(QLabel("端口"), 0, 2)
        grid.addWidget(self.sp_port, 0, 3)
        grid.addWidget(QLabel("SYS_ID"), 0, 4)
        grid.addWidget(self.ed_sys, 0, 5)
        grid.addWidget(self.lbl_sys, 0, 6)
        grid.addWidget(self.chk_stamp_auto, 0, 7)
        grid.addWidget(self.ed_stamp, 0, 8)
        grid.addWidget(QLabel("周期"), 0, 9)
        grid.addWidget(self.sp_period, 0, 10)
        grid.setColumnStretch(11, 1)

        grid.addWidget(QLabel("本机 IP"), 1, 0)
        grid.addWidget(self.ed_lip, 1, 1)
        grid.addWidget(QLabel("本机端口"), 1, 2)
        grid.addWidget(self.sp_lport, 1, 3)
        grid.addWidget(self.btn_bind, 1, 4)
        grid.addWidget(self.lbl_bind, 1, 5, 1, 4)
        self.ed_lip.editingFinished.connect(self._mark_bind_dirty)
        self.sp_lport.valueChanged.connect(lambda _v: self._mark_bind_dirty())

        self.ed_sys.textChanged.connect(self._on_sys_changed)
        self.ed_sys.textChanged.connect(lambda _: self.refresh_all_previews())
        self.ed_ip.textChanged.connect(lambda _: self.refresh_all_previews())
        self.sp_port.valueChanged.connect(lambda _: self.refresh_all_previews())
        self.chk_stamp_auto.toggled.connect(self._on_stamp_auto)
        self.ed_stamp.textChanged.connect(lambda _: self.refresh_all_previews())
        self.sp_period.valueChanged.connect(self._on_period_changed)
        root.addWidget(top)

        # 帧面板
        self.tabs = QTabWidget()
        for mid in (0x10, 0x50, 0x53):
            defn = self.defs[mid]
            panel = FramePanel(defn, self)
            panel.load_values(self.cfg["values"].get(f"0x{mid:02X}", {}))
            self.panels[mid] = panel
            title = f"0x{mid:02X} {defn.title}"
            self.tabs.addTab(panel, title)
        root.addWidget(self.tabs, 1)

        # 日志区
        log_box = QGroupBox("收发日志")
        ll = QVBoxLayout(log_box)
        ll.setContentsMargins(8, 4, 8, 6)
        self.log_view = QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setFont(MONO)
        self.log_view.setMaximumBlockCount(3000)
        self.log_view.setFixedHeight(180)
        ll.addWidget(self.log_view)
        lb = QHBoxLayout()
        btn_clear_log = QPushButton("清空日志")
        btn_clear_log.clicked.connect(lambda: self.log_view.clear())
        btn_export_log = QPushButton("导出日志")
        btn_export_log.clicked.connect(self.export_log)
        btn_reset_sn = QPushButton("SN 归零（各帧从 1 重新开始）")
        btn_reset_sn.clicked.connect(self.reset_sn)
        lb.addWidget(btn_clear_log)
        lb.addWidget(btn_export_log)
        lb.addWidget(btn_reset_sn)
        lb.addStretch(1)
        ll.addLayout(lb)
        root.addWidget(log_box)

        self._on_sys_changed()

    # ---------------- 参数 ----------------
    def _on_sys_changed(self):
        v = parse_int_text(self.ed_sys.text())
        if v is None or v < 0 or v > 0xFFFF:
            self.lbl_sys.setText("SYS_ID 非法（应为 0x0000~0xFFFF）")
            self.lbl_sys.setStyleSheet("color:#c00;")
            return
        t = (v >> 8) & 0xFF
        name = protocol.SYS_TYPE_NAMES.get(t, "未知类型")
        self.lbl_sys.setText(f"= {name} / ID {v & 0xFF}")
        self.lbl_sys.setStyleSheet("color:#060;")

    def _on_stamp_auto(self, on: bool):
        self.ed_stamp.setEnabled(not on)
        if on:
            self.ed_stamp.setText(str(protocol.now_stamp()))
        self.refresh_all_previews()

    def _on_period_changed(self, ms: int):
        for p in self.panels.values():
            p.set_period(ms)
        self.refresh_all_previews()

    def sync_period_timers(self):
        for p in self.panels.values():
            if p.timer.isActive():
                p.timer.setInterval(self.get_period())

    def get_period(self) -> int:
        return int(self.sp_period.value())

    def get_sys_id(self) -> int:
        v = parse_int_text(self.ed_sys.text())
        if v is None or v < 0 or v > 0xFFFF:
            return 0
        return v

    def get_stamp(self) -> int:
        if self.chk_stamp_auto.isChecked():
            return protocol.now_stamp()
        v = parse_int_text(self.ed_stamp.text())
        return v if v is not None and 0 <= v <= 0xFFFFFFFF else protocol.now_stamp()

    def get_target(self):
        return self.ed_ip.text().strip(), int(self.sp_port.value())

    def refresh_all_previews(self):
        for p in self.panels.values():
            p.refresh_preview()

    # ---------------- UDP ----------------
    def _mark_bind_dirty(self):
        if getattr(self, "sock", None) is not None and self.sock.state() == QAbstractSocket.SocketState.BoundState:
            self.lbl_bind.setText(f"本机地址已修改，点击「绑定本机地址」生效（当前 {self.sock.localAddress().toString()}:{self.sock.localPort()}）")
            self.lbl_bind.setStyleSheet("color:#b60;")

    def rebind_socket(self, *_args) -> bool:
        """关闭旧套接字，按界面上的本机 IP / 本机端口重新绑定 UDP。返回是否成功。"""
        if getattr(self, "sock", None) is not None:
            try:
                self.sock.readyRead.disconnect(self._on_ready_read)
            except Exception:  # noqa
                pass
            self.sock.close()
            self.sock.deleteLater()
            self.sock = None
        sock = QUdpSocket(self)
        sock.readyRead.connect(self._on_ready_read)
        ip_txt = self.ed_lip.text().strip() or "0.0.0.0"
        lport = int(self.sp_lport.value())
        if ip_txt in ("*", "0.0.0.0"):
            addr = QHostAddress(QHostAddress.SpecialAddress.AnyIPv4)
        else:
            addr = QHostAddress(ip_txt)
            if addr.isNull():
                self.lbl_bind.setText(f"绑定失败：本机 IP 非法（{ip_txt}）")
                self.lbl_bind.setStyleSheet("color:#c00;")
                self.log(f"UDP 绑定失败：本机 IP 非法 {ip_txt!r}")
                self.sock = sock
                return False
        if not sock.bind(addr, lport):
            err = sock.errorString()
            self.lbl_bind.setText(f"绑定失败：{err}")
            self.lbl_bind.setStyleSheet("color:#c00;")
            self.log(f"UDP 绑定失败 {ip_txt}:{lport}：{err}")
            self.sock = sock
            return False
        self.sock = sock
        actual_ip = sock.localAddress().toString()
        actual_port = sock.localPort()
        # 0.0.0.0 绑定时 toString 可能返回 0.0.0.0，注明监听所有网卡
        note = "（监听所有网卡）" if ip_txt in ("*", "0.0.0.0") else ""
        self.lbl_bind.setText(f"已绑定 {actual_ip}:{actual_port}{note}")
        self.lbl_bind.setStyleSheet("color:#060;")
        self.log(f"UDP 已绑定本机 {actual_ip}:{actual_port}{note}（应答将回到此地址端口）")
        return True

    def send_frame(self, msg_id: int, info: bytes):
        ip, port = self.get_target()
        stamp = self.get_stamp()
        sys_id = self.get_sys_id()
        sn = self.sn_mgr.next(msg_id)
        frame = protocol.build_frame(msg_id, stamp, sys_id, sn, info)
        n = self.sock.writeDatagram(frame, QHostAddress(ip), port)
        ts = time.strftime("%H:%M:%S")
        if n != len(frame):
            self.log(f"{ts} TX 0x{msg_id:02X} 发送失败：{self.sock.errorString()}（目标 {ip}:{port}）")
            return False, "发送失败"
        self._pending.setdefault(msg_id, deque(maxlen=128)).append(sn)
        crc = int.from_bytes(frame[-5:-1], "big")
        self.log(f"{ts} TX 0x{msg_id:02X} -> {ip}:{port}  len={len(frame)}  sn={sn}  stamp={stamp}  sys=0x{sys_id:04X}  crc=0x{crc:08X}")
        return True, "OK"

    def _on_ready_read(self):
        while self.sock.hasPendingDatagrams():
            dg = self.sock.receiveDatagram()
            data = bytes(dg.data())
            sender = dg.senderAddress().toString()
            sport = dg.senderPort()
            ts = time.strftime("%H:%M:%S")
            try:
                ack = protocol.parse_ack(data)
            except Exception as e:  # noqa
                self.log(f"{ts} RX 未知报文（{len(data)} B）来自 {sender}:{sport}  {data.hex(' ')[:120]}")
                continue
            pend = self._pending.get(ack.msg_id)
            expected = pend[0] if pend else None
            sn_ok = True
            if pend:
                if ack.sn in pend:
                    pend.remove(ack.sn)
                else:
                    sn_ok = False
            exp_txt = f"期望 {expected}" if expected is not None else "无待应答"
            flag = "OK" if (ack.ok and sn_ok) else ("SN不匹配" if not sn_ok else "异常")
            self.log(
                f"{ts} RX ACK 0x{ack.msg_id:02X} <- {sender}:{sport}  len={len(ack.raw)}  sn={ack.sn}"
                f"（{exp_txt}）  stamp={ack.stamp}  crc={'正确' if ack.crc_ok else '错误'}  "
                f"头={'OK' if ack.header == 0xAA else hex(ack.header)} 尾={'OK' if ack.end == 0x55 else hex(ack.end)}  => {flag}"
            )

    # ---------------- 日志/SN ----------------
    def log(self, text: str):
        self.log_view.appendPlainText(text)
        sb = self.log_view.verticalScrollBar()
        sb.setValue(sb.maximum())

    def export_log(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "导出日志", os.path.join(APP_DIR, f"aim_log_{time.strftime('%Y%m%d_%H%M%S')}.txt"),
            "文本文件 (*.txt)")
        if not path:
            return
        with open(path, "w", encoding="utf-8") as fp:
            fp.write(self.log_view.toPlainText())
        self.log(f"日志已导出：{path}")

    def reset_sn(self):
        self.sn_mgr.reset()
        self.refresh_all_previews()
        self.log("SN 已归零：各帧下一次从 1 开始")

    def closeEvent(self, event):
        for p in self.panels.values():
            p.timer.stop()
        self._save_config()
        super().closeEvent(event)


def main():
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    app.setFont(QFont("Microsoft YaHei UI", 9))
    w = MainWindow()
    w.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
