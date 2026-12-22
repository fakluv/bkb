# -*- coding: utf-8 -*-
"""无界面冒烟测试：实例化主窗口，模拟界面操作，检查组包与预览。"""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["AIM_TOOL_CONFIG"] = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_test_config.json")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

import gui  # noqa: E402

app = QApplication(sys.argv)
w = gui.MainWindow()
w.show()
app.processEvents()

p10 = w.panels[0x10]
p50 = w.panels[0x50]
print("0x10 items:", len(p10.items), "groups:", len(p10.groups))
print("0x50 items:", len(p50.items), "groups:", len(p50.groups))
print("status10:", p10.lbl_status.text())
print("status50:", p50.lbl_status.text())

for g, gi, spin in p10.groups:
    if spin is not None:
        spin.setValue(2)
        break
app.processEvents()
print("after seb=2:", p10.lbl_status.text())

for g, gi, spin in p50.groups:
    if g.kind == "repeat" and spin is not None:
        spin.setValue(2)
app.processEvents()
print("after counts=2:", p50.lbl_status.text())
print("0x50 items:", len(p50.items))

it = p10.items["r2"]
it.setText(3, "0x1234")
app.processEvents()
print("r2 value:", p10.values.get("r2"))
print("preview line:", p10.hex_view.toPlainText().splitlines()[1][:70])

vals = p10.export_values()
p10.clear_values()
print("after clear:", p10.values.get("r2"), p10.lbl_status.text()[:40])
p10.load_values(vals)
print("after reload:", p10.values.get("r2"), p10.lbl_status.text()[:40])

# 0x50 段数量回退到 0 再恢复，检查 items 清理
for g, gi, spin in p50.groups:
    if g.kind == "repeat" and spin is not None:
        spin.setValue(0)
app.processEvents()
print("after counts=0:", p50.lbl_status.text(), "items:", len(p50.items))
w.close()
print("SMOKE OK")
