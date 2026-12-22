# -*- coding: utf-8 -*-
"""UDP 回环自测：本机起一个假 BDMS 应答端，验证发送、SN 自增、ACK 解析与日志。

运行：python tests/test_udp_loopback.py
"""
import os
import socket
import sys
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
CFG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "_test_config.json")
if os.path.exists(CFG):
    os.remove(CFG)
os.environ["AIM_TOOL_CONFIG"] = CFG
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication  # noqa: E402

import gui  # noqa: E402

gui.CONFIG_PATH = CFG          # 与其他界面测试同进程导入时保持隔离
import protocol  # noqa: E402

PORT = 19999
received = []


def fake_bdms():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.bind(("127.0.0.1", PORT))
    s.settimeout(3.0)
    try:
        for _ in range(2):
            data, addr = s.recvfrom(65535)
            f = protocol.parse_frame(data)
            received.append(f)
            body = bytes([f.msg_id]) + f.stamp.to_bytes(4, "big") + f.sn.to_bytes(4, "big")
            ln = (len(body) + 4).to_bytes(2, "big")
            crc = protocol.crc32_ccitt(ln + body).to_bytes(4, "big")
            ack = b"\xAA" + ln + body + crc + b"\x55"
            s.sendto(ack, addr)
    finally:
        s.close()


app = QApplication.instance() or QApplication(sys.argv)
w = gui.MainWindow()
w.ed_ip.setText("127.0.0.1")
w.sp_port.setValue(PORT)
w.chk_stamp_auto.setChecked(False)
w.ed_stamp.setText("1797580765")

p10 = w.panels[0x10]
p10.values["r310"] = 2
p10.load_values(p10.values)

t = threading.Thread(target=fake_bdms, daemon=True)
t.start()
time.sleep(0.2)

assert p10.send_once()
assert p10.send_once()
deadline = time.time() + 2.0
while time.time() < deadline:
    app.processEvents()
    time.sleep(0.02)

t.join(timeout=1.0)
log = w.log_view.toPlainText()
print(log)
assert len(received) == 2, "假 BDMS 应收到 2 帧"
assert [r.sn for r in received] == [1, 2], "SN 应按帧自增"
assert all(r.ok for r in received), "发出的帧应能通过自身解析校验"
assert received[0].frame_info == received[1].frame_info and len(received[0].frame_info) == 1169
assert log.count("RX ACK 0x10") == 2, "应收到 2 个应答"
assert "=> OK" in log, "应答校验应为 OK"
w.close()
print("UDP LOOPBACK OK")
