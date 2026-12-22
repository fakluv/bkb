# -*- coding: utf-8 -*-
"""0x53 设备状态帧界面功能测试（无界面模式）：数量段展开、位字段、倒切开关条件段、模板存取。"""
import json
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
HERE = os.path.dirname(os.path.abspath(__file__))
CFG = os.path.join(HERE, "_test_0x53_config.json")
if os.path.exists(CFG):
    os.remove(CFG)
os.environ["AIM_TOOL_CONFIG"] = CFG
sys.path.insert(0, os.path.dirname(HERE))

from PySide6.QtWidgets import QApplication  # noqa: E402

app = QApplication.instance() or QApplication(sys.argv)

import gui  # noqa: E402
import frames  # noqa: E402

gui.CONFIG_PATH = CFG
w = gui.MainWindow()
w.show()
app.processEvents()
assert 0x53 in w.panels
assert [w.tabs.tabText(i) for i in range(w.tabs.count())][-1].startswith("0x53")
p = w.panels[0x53]
assert len(p.groups) == 12
assert len(p.items) == 2                      # 倒切开关信息组 2 个字段（初始隐藏）
assert "FRAME_INFO 19 B" in p.lbl_status.text(), p.lbl_status.text()

# ---------- 1. 道岔数量 1：展开 7 个字段，长度 27 ----------
g_sw, gi_sw, spin_sw = p.groups[0]
assert g_sw.qty.name == "SWITCH_QTY" and spin_sw.maximum() == 65535
spin_sw.setValue(1)
app.processEvents()
assert p.values["r2"] == 1
assert len(p.items) == 9                      # 条件组 2 + 道岔 7
assert "FRAME_INFO 27 B" in p.lbl_status.text(), p.lbl_status.text()
assert p.items["r3[0]"].text(3) == "0"
# 十进制 ID 输入
p.items["r3[0]"].setText(3, "1234")
p._on_item_changed(p.items["r3[0]"], 3)
app.processEvents()
assert p.values["r3[0]"] == 1234 and p.items["r3[0]"].text(3) == "1234"
# 枚举下拉：CUR_POSITION 选“四开 0x04”
c4 = p.combos["r4[0]"]
assert [c4.itemText(i) for i in range(c4.count())][0].startswith("0x01")
c4.setCurrentIndex(c4.findData(0x04))
app.processEvents()
assert p.values["r4[0]"] == 0x04
# DRIV_POSITION 选 0xAA
c5 = p.combos["r5[0]"]
c5.setCurrentIndex(c5.findData(0xAA))
app.processEvents()
assert p.values["r5[0]"] == 0xAA
info = p.frame_info()
assert len(info) == 27
assert info[:4] == bytes.fromhex("000104d2")      # QTY=0001 + SWITCH_ID=1234(0x04D2)
assert info[4] == 0x04 and info[5] == 0xAA

# ---------- 2. 信号机数量 1：ANN_DS_STATUS 位字段 ----------
g_ann, gi_ann, spin_ann = p.groups[1]
spin_ann.setValue(1)
app.processEvents()
assert "FRAME_INFO 35 B" in p.lbl_status.text(), p.lbl_status.text()
f25 = p._field_for_key("r25[0]")
assert f25.kind == "bits" and f25.size == 1
assert p.items["r25[0]"].text(3) == "0x00"
dlg = gui.BitDialog(f25, 0)
cbs = dict(dlg._cbs)                              # bit -> QCheckBox
cbs[7].setChecked(True)                           # 红灯断丝
cbs[0].setChecked(True)                           # 白灯断丝（bit1~bit0 组合位之一）
app.processEvents()
assert dlg.value() == 0x81 and "0x81" in dlg.lbl_val.text()
dlg.close()
p.values["r25[0]"] = 0x81
p._loading = True
p._set_item_value(p.items["r25[0]"], f25, "r25[0]")
p._loading = False
p.refresh_layout()
p.refresh_preview()
assert p.items["r25[0]"].text(3) == "0x81"
off25 = {k: o for _g, _f, o, k in frames.layout_0x53(p.defn, p.values)}["r25[0]"]
assert p.frame_info()[off25] == 0x81
assert off25 == 19

# ---------- 3. 倒切开关 0 → 1 → 板卡数量 2 ----------
g_fix, gi_fix, spin_fix = next(t for t in p.groups if t[0].kind == "fixed")
g_cond, gi_cond, _ = next(t for t in p.groups if t[0].kind == "cond")
g_brd, gi_brd, spin_brd = next(
    t for t in p.groups if t[0].kind == "repeat" and t[0].qty.name.startswith("NUMBWE"))
assert spin_fix.maximum() == 1 and spin_fix.value() == 0
assert spin_brd.maximum() == 42
assert gi_cond.isHidden() and gi_brd.isHidden()

spin_fix.setValue(1)
app.processEvents()
assert not gi_cond.isHidden() and not gi_brd.isHidden()
assert "FRAME_INFO 40 B" in p.lbl_status.text(), p.lbl_status.text()   # 35+1+2+1+2
assert p.items["r202"].text(1) == "35" and p.items["r203"].text(1) == "37"
c203 = p.combos["r203"]
c203.setCurrentIndex(c203.findData(0xAA))         # 新设系统
app.processEvents()
assert p.values["r203"] == 0xAA

spin_brd.setValue(2)
app.processEvents()
assert "FRAME_INFO 46 B" in p.lbl_status.text(), p.lbl_status.text()   # 40+2+2×3
assert len(p.items) == 2 + 7 + 7 + 4            # 条件组 2 + 道岔 7 + 信号机 7 + 板卡 4
assert p.items["r205[0]"].text(1) == "40" and p.items["r206[1]"].text(1) == "45"
assert p.items["r205[1]"].text(3) == "0"          # 板卡 ID 十进制
c206 = p.combos["r206[0]"]
c206.setCurrentIndex(c206.findData(0x55))         # 既有系统
app.processEvents()
assert p.values["r206[0]"] == 0x55
assert p.frame_info()[42] == 0x55                 # r206[0] 偏移 42

# ---------- 4. 倒切开关回 0：隐藏条件组与板卡组，偏移清空，长度回到 35 ----------
spin_fix.setValue(0)
app.processEvents()
assert gi_cond.isHidden() and gi_brd.isHidden()
assert "FRAME_INFO 35 B" in p.lbl_status.text()
assert p.items["r202"].text(1) == "" and p.items["r205[0]"].text(1) == ""
spin_fix.setValue(1)
app.processEvents()
assert p.items["r202"].text(1) == "35" and p.items["r205[0]"].text(1) == "40"
assert "FRAME_INFO 46 B" in p.lbl_status.text(), p.lbl_status.text()

# ---------- 5. 模板值导出 → 清零 → 恢复 ----------
vals = p.export_values()
p.clear_values()
app.processEvents()
assert "FRAME_INFO 19 B" in p.lbl_status.text()
assert spin_sw.value() == 0 and spin_ann.value() == 0
assert spin_fix.value() == 0 and spin_brd.value() == 0
p.load_values(vals)
app.processEvents()
assert "FRAME_INFO 46 B" in p.lbl_status.text(), p.lbl_status.text()
assert (spin_sw.value(), spin_ann.value(), spin_fix.value(), spin_brd.value()) == (1, 1, 1, 2)
assert p.values["r2"] == 1 and p.values["r18"] == 1
assert p.values["r201"] == 1 and p.values["r204"] == 2
assert p.items["r25[0]"].text(3) == "0x81"
assert p.combos["r203"].currentText().startswith("0xAA")
assert p.values["r3[0]"] == 1234 and p.items["r3[0]"].text(3) == "1234"

# ---------- 6. 配置写盘包含 0x53 ----------
w._save_config()
cfg = json.load(open(CFG, encoding="utf-8"))
v53 = cfg["values"]["0x53"]
assert v53["r2"] == 1 and v53["r201"] == 1 and v53["r204"] == 2, v53
assert v53["r25[0]"] == 0x81 and "r3[0]" in v53, v53
assert "r205[0]" not in v53      # 0 值字段不存

w.close()
print("GUI 0x53 OK")
