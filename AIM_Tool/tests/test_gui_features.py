# -*- coding: utf-8 -*-
"""界面功能测试（无界面模式）：进制显示、枚举下拉、表示灯联动、本机地址绑定。"""
import os
import socket
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_test_features_config.json")
if os.path.exists(CFG):
    os.remove(CFG)
os.environ["AIM_TOOL_CONFIG"] = CFG
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

import gui  # noqa: E402

gui.CONFIG_PATH = CFG          # 与其他界面测试同进程导入时保持隔离
app = QApplication.instance() or QApplication(sys.argv)
w = gui.MainWindow()
w.show()
app.processEvents()
p10 = w.panels[0x10]
p50 = w.panels[0x50]

# ---------- 1. 数值字段十进制显示 / 状态字段十六进制 ----------
assert p10.items["r2"].text(3) == "0", p10.items["r2"].text(3)
assert p10.items["r7"].text(3) == "0"
p10.items["r7"].setText(3, "35125")
app.processEvents()
assert p10.values["r7"] == 35125 and p10.items["r7"].text(3) == "35125"
p10._on_item_changed(p10.items["r7"], 3)
app.processEvents()
assert p10.values["r7"] == 35125
p10.items["r7"].setText(3, "0x10")
p10._on_item_changed(p10.items["r7"], 3)
app.processEvents()
assert p10.values["r7"] == 16 and p10.items["r7"].text(3) == "16", p10.items["r7"].text(3)

# ---------- 2. 通用枚举下拉（可选 + 可手输） ----------
c27 = p10.combos.get("r27")
assert c27 is not None, "运行状态指示灯应有枚举下拉"
items27 = [c27.itemText(i) for i in range(c27.count())]
assert any(t.startswith("0x55") and "正常" in t for t in items27), items27
assert any(t.startswith("0xAA") and "故障" in t for t in items27), items27
c27.setCurrentIndex(c27.findData(0xAA))
app.processEvents()
assert p10.values["r27"] == 0xAA
c27.setEditText("0x77")
c27.lineEdit().editingFinished.emit()
app.processEvents()
assert p10.values["r27"] == 0x77 and c27.currentText() == "0x77", (hex(p10.values["r27"]), c27.currentText())
c27.setEditText("123")           # 手输十进制也接受
c27.lineEdit().editingFinished.emit()
app.processEvents()
assert p10.values["r27"] == 123, p10.values["r27"]
c27.setEditText("zzz")           # 非法输入还原
c27.lineEdit().editingFinished.emit()
app.processEvents()
assert p10.values["r27"] == 123 and c27.currentText() == "0x7B", c27.currentText()
p10.items["r7"].setText(3, "abc")  # 十进制字段不接受裸字母（不按十六进制解析）
p10._on_item_changed(p10.items["r7"], 3)
app.processEvents()
assert p10.values["r7"] == 16 and p10.items["r7"].text(3) == "16"

# ---------- 3. 0x50 表示灯：分类号 → 状态 联动下拉 ----------
g, gi, spin = next(t for t in p50.groups
                   if t[0].kind == "repeat" and any(f.name == "INDCAT_TYPE" for f in t[0].fields))
spin.setValue(2)
app.processEvents()
assert p50.combos["r5[0]"].currentText().startswith("0x01")
assert p50.values["r5[0]"] == 0x01 and p50.values["r7[0]"] == 0x55   # 默认第一个分类（0x01）及其第一个状态
assert p50.combos["r7[0]"].currentText().startswith("0x55")

ct = p50.combos["r5[0]"]
ct.setCurrentIndex(next(i for i in range(ct.count()) if ct.itemData(i) == 0x11))
app.processEvents()
st = p50.combos["r7[0]"]
opts = [st.itemText(i) for i in range(st.count())]
assert len(opts) == 3 and opts[0].startswith("0x00"), opts
assert p50.values["r5[0]"] == 0x11 and p50.values["r7[0]"] == 0x00
st.setCurrentIndex(st.findData(0x03))
app.processEvents()
assert p50.values["r7[0]"] == 0x03
info = p50.frame_info()
assert info[5:8] == bytes([0x11, 0x00, 0x03]), info[:10].hex()
# 第 2 条不受第 1 条影响
assert p50.values["r5[1]"] == 0x01 and p50.values["r7[1]"] == 0x55

# 模板/配置存取后联动仍正确
vals = p50.export_values()
p50.clear_values()
p50.load_values(vals)
app.processEvents()
assert p50.combos["r5[0]"].currentText().startswith("0x11")
assert p50.combos["r7[0]"].currentText().startswith("0x03")
assert p50.values["r7[0]"] == 0x03

# ---------- 4. 本机 IP / 端口绑定 ----------
w.ed_lip.setText("127.0.0.1")
w.sp_lport.setValue(0)
assert w.rebind_socket()
assert w.lbl_bind.text().startswith("已绑定 127.0.0.1:")
assert w.sock.state().name == "BoundState" or w.sock.localPort() > 0

# 选一个空闲端口做固定绑定
tmp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
tmp.bind(("127.0.0.1", 0))
free_port = tmp.getsockname()[1]
tmp.close()
w.sp_lport.setValue(free_port)
assert w.rebind_socket()
assert w.sock.localPort() == free_port, (w.sock.localPort(), free_port)
assert str(free_port) in w.lbl_bind.text()
# 修改端口后提示需要重新绑定
w.sp_lport.setValue(0)
assert "绑定本机地址" in w.lbl_bind.text(), w.lbl_bind.text()
# 非法本机 IP
w.ed_lip.setText("999.1.1.1")
assert w.rebind_socket() is False
assert "绑定失败" in w.lbl_bind.text()
# 恢复自动绑定
w.ed_lip.setText("0.0.0.0")
w.sp_lport.setValue(0)
assert w.rebind_socket()
assert "监听所有网卡" in w.lbl_bind.text()

# ---------- 5. 本机绑定配置落盘 ----------
w._save_config()
import json  # noqa: E402
cfg = json.load(open(os.environ["AIM_TOOL_CONFIG"], encoding="utf-8"))
assert cfg["local_ip"] == "0.0.0.0" and cfg["local_port"] == 0, cfg

w.close()
print("GUI FEATURES OK")
