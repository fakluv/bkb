# -*- coding: utf-8 -*-
"""5G TAU 报文解析工具（BDMSS - 5G NMS Interface Specification Rev A, 2.6.1.1）

帧格式（Big Endian）：
  HEADER(1)=0xAA | LEN(2) | MSG_ID(1)=0x10 | STAMP(4) | NMS_INDEX(1) | TAU_NUM(2)
  TAU(1..n): TAU_ID(2) STATUS(1) 固件校验(1) CPU(2) CPU阈值(2)
             内存(4) 硬盘(4) 硬盘阈值(4) WAN流量(8) 5G场强(2, 有符号) 端口数(2)
             端口(1..m): 编号(2) 状态(1) 错包率(2) 错包率阈值(2) 利用率(2) 速率(4)
  END(1)=0x55 | CRC(4)   CRC 范围：MSG_ID 至 END，多项式 0x04C11DB7，初值 0
"""

import csv
import datetime
import os
import queue
import re
import sys
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

import paramiko


def resource_path(relative):
    """兼容源码运行与 PyInstaller 打包后的资源路径。"""
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, relative)

# 用户提供的示例报文
SAMPLE_HEX = (
    "AA 00 01 10 6B 17 5C 98 01 00 06 00 07 55 55 23 29 23 28 "
    "00 00 00 C9 00 00 00 C7 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "FF A9 00 02 00 01 AA 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 08 55 55 23 29 23 28 "
    "00 00 00 C9 00 00 00 C9 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "00 00 00 02 00 01 55 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 09 55 55 21 48 23 28 "
    "00 00 00 C9 00 00 00 C9 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "00 00 00 02 00 01 55 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 0A 55 55 21 48 23 28 "
    "00 00 00 C9 00 00 00 C9 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "00 00 00 02 00 01 55 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 0B 55 55 21 48 23 28 "
    "00 00 00 C9 00 00 00 C9 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "00 00 00 02 00 01 55 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 0C 55 55 21 48 23 28 "
    "00 00 00 C9 00 00 00 C9 00 00 00 C8 00 00 00 00 00 00 00 00 "
    "00 00 00 02 00 01 55 00 63 00 64 00 00 00 00 00 00 00 02 "
    "55 00 63 00 64 00 00 00 00 00 00 00 55 55 33 44 11"
)

POLY = 0x04C11DB7


class ParseError(Exception):
    pass


def crc32_ccitt(data: bytes) -> int:
    """JIS X 5203 / CCITT CRC32，MSB-first，初值 0，无反射、无异或。"""
    crc = 0
    for byte in data:
        crc ^= byte << 24
        for _ in range(8):
            if crc & 0x80000000:
                crc = ((crc << 1) ^ POLY) & 0xFFFFFFFF
            else:
                crc = (crc << 1) & 0xFFFFFFFF
    return crc


def hex_to_bytes(text: str) -> bytes:
    if not text or not text.strip():
        raise ParseError("请输入十六进制报文，或点击“载入示例”。")
    s = re.sub(r"0[xX]", "", text)
    s = re.sub(r"[^0-9A-Fa-f]", "", s)
    if len(s) % 2:
        raise ParseError("十六进制字符个数为奇数，请检查输入是否缺少一位。")
    try:
        return bytes.fromhex(s)
    except ValueError as exc:
        raise ParseError(f"十六进制格式错误：{exc}") from exc


def _need(data, pos, size, name):
    if pos + size > len(data):
        raise ParseError(f"解析 {name} 时数据不足：偏移 {pos} 需要 {size} 字节，实际仅剩 {len(data) - pos} 字节。")


def _u16(data, pos):
    return int.from_bytes(data[pos:pos + 2], "big")


def _i16(data, pos):
    return int.from_bytes(data[pos:pos + 2], "big", signed=True)


def _u32(data, pos):
    return int.from_bytes(data[pos:pos + 4], "big")


def _u64(data, pos):
    return int.from_bytes(data[pos:pos + 8], "big")


def _pct(raw):
    return f"{raw / 100.0:.2f}%"


def _mb(raw):
    return f"{raw / 100.0:.2f} MB"


def _kbps(raw):
    return f"{raw / 100.0:.2f} kbps"


TAU_STATUS = {0x55: "正常", 0xAA: "离线"}
FW_STATUS = {0x55: "成功", 0xAA: "失败"}
PORT_STATUS = {0x55: "连接中", 0xAA: "无连接"}


def parse_frame(data: bytes, check_crc: bool = True) -> dict:
    if len(data) < 11:
        raise ParseError("报文长度不足 11 字节，无法容纳帧头。")
    if data[0] != 0xAA:
        raise ParseError(f"帧头错误：应为 0xAA，实际为 0x{data[0]:02X}。")

    warnings = []
    fields = []

    def field(offset, size, name, raw, decoded):
        fields.append({
            "offset": offset, "size": size, "name": name,
            "raw": raw.hex(" ").upper(), "decoded": decoded,
        })

    field(0, 1, "HEADER 帧头", data[0:1], f"0x{data[0]:02X}")
    len_be = _u16(data, 1)
    len_le = int.from_bytes(data[1:3], "little")
    expected_len = len(data) - 3
    field(1, 2, "LEN 帧长度", data[1:3], f"大端 {len_be} / 小端 {len_le}（实测 MSG_ID..CRC 为 {expected_len}）")
    if len_be != expected_len:
        msg = f"LEN 字段（大端 {len_be}）与实测帧长 {expected_len} 不一致"
        if len_le == expected_len:
            msg += "，小端解释 {0} 与实测一致".format(len_le)
        warnings.append(msg + "；已按 TAU_NUM / 端口数自描述方式解析。")

    msg_id = data[3]
    field(3, 1, "MSG_ID 消息类型", data[3:4], f"0x{msg_id:02X} (TAU_TO_BDMSS_INFO)" if msg_id == 0x10 else f"0x{msg_id:02X}")
    if msg_id != 0x10:
        warnings.append(f"MSG_ID 不是 0x10（TAU_TO_BDMSS_INFO），实际为 0x{msg_id:02X}。")

    stamp = _u32(data, 4)
    try:
        dt = datetime.datetime.fromtimestamp(stamp)  # 按运行机器本地时区显示
        stamp_txt = dt.strftime("%Y-%m-%d %H:%M:%S (本地时间)")
    except (OverflowError, OSError, ValueError):
        stamp_txt = "无法转换的时间戳"
    field(4, 4, "STAMP 时间戳", data[4:8], f"{stamp} 秒 / {stamp_txt}")

    nms_index = data[8]
    field(8, 1, "NMS_INDEX", data[8:9], str(nms_index))

    tau_num = _u16(data, 9)
    field(9, 2, "TAU_NUM AP 数量", data[9:11], str(tau_num))
    if tau_num > 256:
        raise ParseError(f"TAU_NUM = {tau_num} 明显异常，请确认报文是否正确。")

    pos = 11
    taus = []
    ports = []

    for tau_i in range(1, tau_num + 1):
        start = pos
        _need(data, pos, 32, f"TAU{tau_i} 固定字段")
        label = f"TAU{tau_i}"

        tau_id = _u16(data, pos); field(pos, 2, f"{label}_ID", data[pos:pos + 2], str(tau_id)); pos += 2
        st = data[pos]; field(pos, 1, f"{label}_STATUS", data[pos:pos + 1], f"0x{st:02X} {TAU_STATUS.get(st, '未知')}"); pos += 1
        fw = data[pos]; field(pos, 1, f"{label} 固件与配置校验", data[pos:pos + 1], f"0x{fw:02X} {FW_STATUS.get(fw, '未知')}"); pos += 1
        cpu = _u16(data, pos); field(pos, 2, f"{label} CPU 使用量", data[pos:pos + 2], _pct(cpu)); pos += 2
        cpu_alarm = _u16(data, pos); field(pos, 2, f"{label} CPU 报警阈值", data[pos:pos + 2], _pct(cpu_alarm)); pos += 2
        mem = _u32(data, pos); field(pos, 4, f"{label} 内存剩余量", data[pos:pos + 4], _mb(mem)); pos += 4
        disk = _u32(data, pos); field(pos, 4, f"{label} 硬盘剩余量", data[pos:pos + 4], _mb(disk)); pos += 4
        disk_alarm = _u32(data, pos); field(pos, 4, f"{label} 硬盘报警阈值", data[pos:pos + 4], _mb(disk_alarm)); pos += 4
        wan = _u64(data, pos); field(pos, 8, f"{label} WAN 口流量", data[pos:pos + 8], f"{wan} kB"); pos += 8
        rssi = _i16(data, pos); field(pos, 2, f"{label} 5G 场强", data[pos:pos + 2], f"{rssi} dBm"); pos += 2
        port_count = _u16(data, pos); field(pos, 2, f"{label} 端口总数", data[pos:pos + 2], str(port_count)); pos += 2

        if port_count > 256:
            raise ParseError(f"{label} 端口总数 {port_count} 明显异常。")
        _need(data, pos, port_count * 13, f"{label} 的 {port_count} 个端口")

        for p_i in range(1, port_count + 1):
            p_id = _u16(data, pos); field(pos, 2, f"{label} 端口{p_i} 编号", data[pos:pos + 2], str(p_id)); pos += 2
            pst = data[pos]; field(pos, 1, f"{label} 端口{p_i} 状态", data[pos:pos + 1], f"0x{pst:02X} {PORT_STATUS.get(pst, '未知')}"); pos += 1
            perr = _u16(data, pos); field(pos, 2, f"{label} 端口{p_i} 错包率", data[pos:pos + 2], _pct(perr)); pos += 2
            perr_alarm = _u16(data, pos); field(pos, 2, f"{label} 端口{p_i} 错包率阈值", data[pos:pos + 2], _pct(perr_alarm)); pos += 2
            util = _u16(data, pos); field(pos, 2, f"{label} 端口{p_i} 利用率", data[pos:pos + 2], _pct(util)); pos += 2
            speed = _u32(data, pos); field(pos, 4, f"{label} 端口{p_i} 速率", data[pos:pos + 4], _kbps(speed)); pos += 4
            ports.append({
                "tau_id": tau_id, "port_id": p_id, "status": pst,
                "err": perr, "err_alarm": perr_alarm, "util": util, "speed": speed,
            })

        taus.append({
            "tau_id": tau_id, "status": st, "fw": fw, "cpu": cpu,
            "cpu_alarm": cpu_alarm, "mem": mem, "disk": disk,
            "disk_alarm": disk_alarm, "wan": wan, "rssi": rssi,
            "port_count": port_count, "offset": start, "length": pos - start,
        })

    # 帧尾：END(0x55) + CRC(4)，允许样例中 END 前存在填充字节
    if pos < len(data) and data[pos] == 0x55 and len(data) - pos >= 5:
        end = pos
    else:
        end = -1
        for i in range(pos, len(data) - 4):
            if data[i] == 0x55:
                end = i
                break
        if end < 0:
            end = len(data) - 5
            warnings.append("未找到帧结束标识 0x55，按最后 5 字节推断 CRC 位置。")

    pad = end - pos
    if pad > 0:
        warnings.append(f"帧结束标识前存在 {pad} 个填充字节。")
    if end < 0 or end + 5 > len(data):
        raise ParseError("帧尾数据不足，无法读取 END 与 CRC。")

    field(end, 1, "END 帧结束标识", data[end:end + 1], f"0x{data[end]:02X}")
    crc_stored = _u32(data, end + 1)
    crc_calc = crc32_ccitt(data[3:end + 1])
    field(end + 1, 4, "CRC 校验", data[end + 1:end + 5], f"报文 0x{crc_stored:08X} / 计算 0x{crc_calc:08X}")

    if check_crc and crc_stored != crc_calc:
        warnings.append(f"CRC 校验不通过：报文 0x{crc_stored:08X}，按 MSG_ID..END 计算 0x{crc_calc:08X}。")

    leftover = len(data) - (end + 5)
    if leftover > 0:
        warnings.append(f"CRC 之后还有 {leftover} 字节未解析。")

    return {
        "total": len(data), "msg_id": msg_id, "stamp": stamp, "stamp_txt": stamp_txt,
        "nms_index": nms_index, "tau_num": tau_num, "len_be": len_be, "len_le": len_le,
        "expected_len": expected_len, "end": end, "crc_stored": crc_stored,
        "crc_calc": crc_calc, "warnings": warnings, "fields": fields,
        "taus": taus, "ports": ports,
    }


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("5G TAU 报文解析工具  |  BDMSS-5G NMS Interface Rev A §2.6.1.1")
        icon_path = resource_path("parser.ico")
        if os.path.exists(icon_path):
            try:
                self.iconbitmap(icon_path)
            except tk.TclError:
                pass
        self.geometry("1180x760")
        self.minsize(980, 640)
        self.result = None
        self.status = tk.StringVar(value="就绪")
        self.check_crc = tk.BooleanVar(value=True)
        self.realtime_thread = None
        self.realtime_stop = threading.Event()
        self.realtime_queue = queue.Queue()
        self.realtime_offset = 0
        self.realtime_buffer = ""
        self.realtime_count = 0
        self.realtime_paused = False
        self.rt_items = {}
        self.rt_ascending = True
        self.rt_follow_latest = True
        self._build_ui()
        self.after(100, self._poll_realtime_queue)

    def _build_ui(self):
        style = ttk.Style(self)
        try:
            style.theme_use("xpnative")
        except tk.TclError:
            try:
                style.theme_use("winnative")
            except tk.TclError:
                pass
        default_font = ("Microsoft YaHei UI", 10)
        self.option_add("*Font", default_font)

        top = ttk.Frame(self, padding=(10, 10, 10, 0))
        top.pack(fill="x")
        ttk.Label(top, text="十六进制报文（支持空格 / 换行 / 逗号 / 0x 前缀）").pack(anchor="w")

        inp = ttk.Frame(top)
        inp.pack(fill="x", pady=(4, 6))
        self.input_text = tk.Text(inp, height=6, wrap="word", font=("Consolas", 10))
        scroll = ttk.Scrollbar(inp, orient="vertical", command=self.input_text.yview)
        self.input_text.configure(yscrollcommand=scroll.set)
        self.input_text.pack(side="left", fill="x", expand=True)
        scroll.pack(side="right", fill="y")

        btns = ttk.Frame(top)
        btns.pack(fill="x", pady=(0, 8))
        ttk.Button(btns, text="解析报文", command=self.on_parse).pack(side="left")
        ttk.Button(btns, text="载入示例", command=self.on_sample).pack(side="left", padx=6)
        ttk.Button(btns, text="载入文件", command=self.on_load_file).pack(side="left")
        ttk.Button(btns, text="导出 CSV", command=self.on_export).pack(side="left", padx=6)
        ttk.Button(btns, text="清空", command=self.on_clear).pack(side="left")
        ttk.Checkbutton(btns, text="校验 CRC", variable=self.check_crc).pack(side="left", padx=12)

        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=10, pady=6)

        # 实时报文
        f0 = ttk.Frame(self.nb, padding=8)
        self.nb.add(f0, text="实时报文")
        self._build_realtime_tab(f0)

        # 帧概览
        f1 = ttk.Frame(self.nb, padding=8)
        self.nb.add(f1, text="帧概览")
        self.overview = tk.Text(f1, wrap="word", font=("Consolas", 10))
        ov_scroll = ttk.Scrollbar(f1, orient="vertical", command=self.overview.yview)
        self.overview.configure(yscrollcommand=ov_scroll.set)
        self.overview.pack(side="left", fill="both", expand=True)
        ov_scroll.pack(side="right", fill="y")
        self.overview.tag_configure("warn", foreground="#C00000")
        self.overview.tag_configure("ok", foreground="#006100")
        self.overview.tag_configure("key", foreground="#1F4E79")

        # TAU 列表
        f2 = ttk.Frame(self.nb, padding=8)
        self.nb.add(f2, text="TAU 列表")
        tau_cols = [
            ("tau_id", "TAU_ID", 70), ("status", "状态", 80), ("fw", "固件校验", 80),
            ("cpu", "CPU使用量", 100), ("cpu_alarm", "CPU阈值", 90),
            ("mem", "内存剩余", 100), ("disk", "硬盘剩余", 100),
            ("disk_alarm", "硬盘阈值", 100), ("wan", "WAN流量(kB)", 110),
            ("rssi", "5G场强(dBm)", 100), ("port_count", "端口数", 70),
            ("offset", "偏移", 70), ("length", "字节数", 70),
        ]
        self.tau_tree = self._make_tree(f2, tau_cols)

        # 端口明细
        f3 = ttk.Frame(self.nb, padding=8)
        self.nb.add(f3, text="端口明细")
        port_cols = [
            ("tau_id", "TAU_ID", 80), ("port_id", "端口编号", 90),
            ("status", "状态", 90), ("err", "错包率", 90),
            ("err_alarm", "错包率阈值", 110), ("util", "利用率", 90),
            ("speed", "速率", 110),
        ]
        self.port_tree = self._make_tree(f3, port_cols)

        # 字段偏移
        f4 = ttk.Frame(self.nb, padding=8)
        self.nb.add(f4, text="字段偏移")
        cols = [("offset", "偏移", 70), ("size", "长度", 60), ("name", "字段", 260),
                ("raw", "原始字节", 300), ("decoded", "解析值", 300)]
        self.field_tree = self._make_tree(f4, cols)

        bar = ttk.Frame(self)
        bar.pack(fill="x", side="bottom")
        ttk.Label(bar, textvariable=self.status, anchor="w", padding=(12, 4)).pack(fill="x")

    # ---------------- 实时报文（SSH 轮询） ----------------
    def _build_realtime_tab(self, parent):
        cfg = ttk.LabelFrame(parent, text="SSH 连接配置", padding=8)
        cfg.pack(fill="x", pady=(0, 8))

        self.rt_ip = tk.StringVar(value="192.168.1.216")
        self.rt_port = tk.StringVar(value="22")
        self.rt_user = tk.StringVar(value="root")
        self.rt_pwd = tk.StringVar(value="")
        self.rt_path = tk.StringVar(value="/var/local/project/mss-app-bdms300/Logs/data/DCS_5G/DataDCS_5G.TXT")
        self.rt_interval = tk.StringVar(value="1")
        self.rt_state = tk.StringVar(value="未连接")

        ttk.Label(cfg, text="服务器 IP").grid(row=0, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(cfg, textvariable=self.rt_ip, width=18).grid(row=0, column=1, sticky="w")
        ttk.Label(cfg, text="端口").grid(row=0, column=2, sticky="w", padx=(12, 4))
        ttk.Entry(cfg, textvariable=self.rt_port, width=6).grid(row=0, column=3, sticky="w")
        ttk.Label(cfg, text="账号").grid(row=0, column=4, sticky="w", padx=(12, 4))
        ttk.Entry(cfg, textvariable=self.rt_user, width=10).grid(row=0, column=5, sticky="w")
        ttk.Label(cfg, text="密码").grid(row=0, column=6, sticky="w", padx=(12, 4))
        ttk.Entry(cfg, textvariable=self.rt_pwd, show="*", width=12).grid(row=0, column=7, sticky="w")

        ttk.Label(cfg, text="文件路径").grid(row=1, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(cfg, textvariable=self.rt_path, width=104).grid(row=1, column=1, columnspan=7, sticky="w", pady=(4, 0), ipady=2)

        ttk.Label(cfg, text="间隔(秒)").grid(row=2, column=0, sticky="w", padx=(0, 4))
        ttk.Entry(cfg, textvariable=self.rt_interval, width=6).grid(row=2, column=1, sticky="w", pady=(4, 0))
        ttk.Button(cfg, text="开始监控", command=self.on_realtime_start).grid(row=2, column=2, pady=(4, 0))
        ttk.Button(cfg, text="停止监控", command=self.on_realtime_stop).grid(row=2, column=3, pady=(4, 0))
        ttk.Button(cfg, text="清空列表", command=self.on_rt_clear).grid(row=2, column=4, pady=(4, 0))
        ttk.Label(cfg, textvariable=self.rt_state, foreground="#1F4E79").grid(row=2, column=5, columnspan=3, sticky="w", pady=(4, 0))

        cols = [
            ("log_time", "日志时间", 160), ("frame_time", "帧时间", 165),
            ("tau_num", "TAU数", 70), ("tau_summary", "TAU 状态摘要", 260),
            ("crc", "CRC", 70), ("warnings", "告警", 220), ("raw", "原始报文(截断)", 260),
        ]
        self.rt_tree = self._make_tree(parent, cols)
        self.rt_tree.bind("<Double-1>", self.on_rt_double_click)
        self.rt_tree.heading("log_time", command=self._toggle_rt_sort)
        self._update_rt_sort_heading()

    def _update_rt_sort_heading(self):
        label = "日志时间 ▲" if self.rt_ascending else "日志时间 ▼"
        self.rt_tree.heading("log_time", text=label)

    @staticmethod
    def _rt_sort_key(iid, tree):
        return tree.set(iid, "log_time")

    def _apply_rt_sort(self):
        items = list(self.rt_tree.get_children())
        items.sort(key=lambda iid: self._rt_sort_key(iid, self.rt_tree),
                   reverse=not self.rt_ascending)
        for index, iid in enumerate(items):
            self.rt_tree.move(iid, "", index)

    def _rt_at_latest_edge(self):
        top, bottom = self.rt_tree.yview()
        if self.rt_ascending:
            return bottom >= 0.999
        return top <= 0.001

    def _scroll_to_latest(self):
        self.rt_tree.yview_moveto(1.0 if self.rt_ascending else 0.0)

    def _toggle_rt_sort(self):
        self.rt_ascending = not self.rt_ascending
        self._apply_rt_sort()
        self._update_rt_sort_heading()
        self.rt_follow_latest = True
        self._scroll_to_latest()
        order = "升序（最新在最下）" if self.rt_ascending else "倒序（最新在最上）"
        self.status.set(f"实时列表已切换为日志时间{order}")

    def on_realtime_start(self):
        if self.realtime_thread and self.realtime_thread.is_alive():
            messagebox.showinfo("提示", "实时监控已在运行。")
            return
        if not self.rt_pwd.get():
            if not messagebox.askyesno("密码", "密码输入框为空，将以空密码尝试登录。继续吗？"):
                return
        try:
            interval = max(1, int(self.rt_interval.get()))
        except ValueError:
            messagebox.showerror("错误", "轮询间隔必须是整数秒。")
            return
        self.realtime_stop.clear()
        self.realtime_offset = 0
        self.realtime_buffer = ""
        self.realtime_count = 0
        self.realtime_paused = False
        self.rt_items.clear()
        self.rt_follow_latest = True
        self._clear_tree(self.rt_tree)
        self.rt_state.set("连接中...")
        config = {
            "ip": self.rt_ip.get(), "port": self.rt_port.get(),
            "user": self.rt_user.get(), "password": self.rt_pwd.get(),
            "path": self.rt_path.get(),
        }
        self.realtime_thread = threading.Thread(
            target=self._realtime_worker, args=(interval, config), daemon=True)
        self.realtime_thread.start()
        self.status.set(f"实时监控已启动（间隔 {interval}s）")

    def on_realtime_stop(self):
        self.realtime_stop.set()
        self.rt_state.set("已停止")
        self.status.set("实时监控已停止")

    def on_rt_clear(self):
        self._clear_tree(self.rt_tree)
        self.rt_items.clear()
        self.realtime_count = 0
        self.rt_follow_latest = True
        self.status.set("实时列表已清空")

    def _realtime_worker(self, interval, config):
        client = None
        while not self.realtime_stop.is_set():
            try:
                if client is None:
                    client = paramiko.SSHClient()
                    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
                    client.connect(
                        config["ip"], int(config["port"]),
                        config["user"], config["password"],
                        timeout=10, allow_agent=False, look_for_keys=False,
                    )
                    self.realtime_queue.put(("state", "已连接"))
                path = config["path"]
                _, out, _ = client.exec_command(f'wc -c < "{path}"', timeout=10)
                size = int(out.read().decode("utf-8", "replace").strip())
                if size < self.realtime_offset:      # 日志轮转
                    self.realtime_offset = 0
                    self.realtime_buffer = ""
                if size > self.realtime_offset:
                    _, out, _ = client.exec_command(
                        f'tail -c +{self.realtime_offset + 1} "{path}"', timeout=10)
                    chunk = out.read().decode("utf-8", "replace")
                    self.realtime_offset = size
                    self.realtime_buffer += chunk
                    while "\n" in self.realtime_buffer:
                        line, self.realtime_buffer = self.realtime_buffer.split("\n", 1)
                        if line.strip():
                            parsed = self._parse_realtime_line(line)
                            if parsed:
                                self.realtime_queue.put(("frame", parsed))
            except Exception as exc:
                self.realtime_queue.put(("state", f"异常：{type(exc).__name__}: {exc}"))
                if client:
                    try:
                        client.close()
                    except Exception:
                        pass
                    client = None
            self.realtime_stop.wait(interval)
        if client:
            try:
                client.close()
            except Exception:
                pass

    @staticmethod
    def _parse_realtime_line(line):
        mt = re.search(r"\[([^\]]+)\]\s*:\s*\[([^\]]+)\]\s*\{([^}]+)\}", line)
        if not mt:
            return None
        log_time, _dcs, hexpart = mt.groups()
        try:
            data = hex_to_bytes(hexpart)
            r = parse_frame(data, check_crc=False)
        except Exception:
            return None
        summary = "；".join(
            f"TAU{t['tau_id']}={TAU_STATUS.get(t['status'], '未知')} "
            f"{t['rssi']}dBm"
            for t in r["taus"]
        )
        return {
            "log_time": log_time.strip(),
            "frame_time": r["stamp_txt"],
            "tau_num": r["tau_num"],
            "tau_summary": summary,
            "crc": "OK" if r["crc_stored"] == r["crc_calc"] else "FAIL",
            "warnings": "；".join(r["warnings"]),
            "hex": re.sub(r"[^0-9A-Fa-f]", "", hexpart).upper(),
        }

    def _poll_realtime_queue(self):
        follow_latest = self.rt_follow_latest and self._rt_at_latest_edge()
        added = False
        try:
            while True:
                kind, payload = self.realtime_queue.get_nowait()
                if kind == "state":
                    self.rt_state.set(payload)
                elif kind == "frame":
                    iid = self.rt_tree.insert("", "end", values=(
                        payload["log_time"], payload["frame_time"], payload["tau_num"],
                        payload["tau_summary"], payload["crc"], payload["warnings"],
                        payload["hex"][:160] + ("..." if len(payload["hex"]) > 160 else ""),
                    ))
                    self.rt_items[iid] = payload["hex"]
                    self.realtime_count += 1
                    added = True
                    self.status.set(f"实时已处理 {self.realtime_count} 帧")
        except queue.Empty:
            pass
        if added:
            self._apply_rt_sort()
            children = sorted(self.rt_tree.get_children(),
                              key=lambda iid: self._rt_sort_key(iid, self.rt_tree))
            if len(children) > 500:
                for old in children[:-500]:
                    self.rt_tree.delete(old)
                    self.rt_items.pop(old, None)
            self._apply_rt_sort()
            if follow_latest:
                self._scroll_to_latest()
        self.rt_follow_latest = follow_latest
        self.after(100, self._poll_realtime_queue)

    def on_rt_double_click(self, _event):
        sel = self.rt_tree.selection()
        if not sel:
            return
        hexpart = self.rt_items.get(sel[0])
        if not hexpart:
            return
        spaced = " ".join(hexpart[i:i + 2] for i in range(0, len(hexpart), 2))
        self.input_text.delete("1.0", "end")
        self.input_text.insert("1.0", spaced)
        self.nb.select(1)  # 帧概览
        self.on_parse()
        self.status.set("已载入双击的实时报文并在“帧概览”中解析")

    def _make_tree(self, parent, cols):
        tree = ttk.Treeview(parent, columns=[c[0] for c in cols], show="headings", height=18)
        for key, title, width in cols:
            tree.heading(key, text=title)
            tree.column(key, width=width, anchor="center", stretch=False)
        vs = ttk.Scrollbar(parent, orient="vertical", command=tree.yview)
        hs = ttk.Scrollbar(parent, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
        tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        hs.pack(side="bottom", fill="x")
        return tree

    @staticmethod
    def _clear_tree(tree):
        for item in tree.get_children():
            tree.delete(item)

    def on_parse(self):
        try:
            data = hex_to_bytes(self.input_text.get("1.0", "end"))
            self.result = parse_frame(data, self.check_crc.get())
        except ParseError as exc:
            messagebox.showerror("解析失败", str(exc))
            self.status.set("解析失败：" + str(exc))
            return
        except Exception as exc:  # noqa: BLE001 - GUI 工具需给出可读错误
            messagebox.showerror("解析异常", f"{type(exc).__name__}: {exc}")
            self.status.set("解析异常")
            return

        r = self.result
        self.overview.delete("1.0", "end")

        def line(label, value, tag=None):
            self.overview.insert("end", f"{label:<22}", "key")
            self.overview.insert("end", str(value) + "\n", tag)

        line("帧总长度", f"{r['total']} 字节")
        line("帧头 HEADER", "0xAA")
        line("LEN 字段", f"大端 {r['len_be']} / 小端 {r['len_le']}（MSG_ID..CRC 实测 {r['expected_len']}）")
        line("MSG_ID", f"0x{r['msg_id']:02X}  TAU_TO_BDMSS_INFO")
        line("STAMP 时间戳", f"{r['stamp']} 秒  →  {r['stamp_txt']}")
        line("NMS_INDEX", r["nms_index"])
        line("TAU_NUM", r["tau_num"])
        line("END 偏移", f"{r['end']}（0x55）")
        crc_ok = (r["crc_stored"] == r["crc_calc"])
        line("CRC（报文/计算）", f"0x{r['crc_stored']:08X} / 0x{r['crc_calc']:08X}" +
             ("  一致" if crc_ok else "  不一致"),
             "ok" if crc_ok else "warn")
        line("校验结果", "通过" if crc_ok and not r["warnings"] else "存在提示/告警",
             "ok" if crc_ok and not r["warnings"] else "warn")
        self.overview.insert("end", "\n提示：缩放字段为原始值 ÷100；场强为有符号 Int16。\n")
        if r["warnings"]:
            self.overview.insert("end", "\n【告警】\n", "warn")
            for w in r["warnings"]:
                self.overview.insert("end", "  • " + w + "\n", "warn")

        self._clear_tree(self.tau_tree)
        for t in r["taus"]:
            self.tau_tree.insert("", "end", values=(
                t["tau_id"], TAU_STATUS.get(t["status"], f"未知(0x{t['status']:02X})"),
                FW_STATUS.get(t["fw"], f"未知(0x{t['fw']:02X})"),
                _pct(t["cpu"]), _pct(t["cpu_alarm"]), _mb(t["mem"]), _mb(t["disk"]),
                _mb(t["disk_alarm"]), t["wan"], f"{t['rssi']}", t["port_count"],
                t["offset"], t["length"],
            ))

        self._clear_tree(self.port_tree)
        for p in r["ports"]:
            self.port_tree.insert("", "end", values=(
                p["tau_id"], p["port_id"],
                PORT_STATUS.get(p["status"], f"未知(0x{p['status']:02X})"),
                _pct(p["err"]), _pct(p["err_alarm"]), _pct(p["util"]), _kbps(p["speed"]),
            ))

        self._clear_tree(self.field_tree)
        for f in r["fields"]:
            self.field_tree.insert("", "end", values=(
                f["offset"], f["size"], f["name"], f["raw"], f["decoded"],
            ))

        self.status.set(f"解析完成：{r['tau_num']} 个 TAU，{len(r['ports'])} 个端口，{len(r['warnings'])} 条告警。")

    def on_sample(self):
        self.input_text.delete("1.0", "end")
        self.input_text.insert("1.0", SAMPLE_HEX)
        self.status.set("已载入示例报文，点击“解析报文”查看结果。")

    def on_load_file(self):
        path = filedialog.askopenfilename(
            title="选择报文文件",
            filetypes=[("文本/十六进制", "*.txt *.hex *.log *.csv"), ("二进制", "*.bin *.dat"), ("所有文件", "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
            try:
                text = raw.decode("utf-8")
                compact = re.sub(r"[^0-9A-Fa-f]", "", text)
                if len(compact) >= 16 and len(compact) % 2 == 0:
                    content = text
                else:
                    content = raw.hex(" ").upper()
            except UnicodeDecodeError:
                content = raw.hex(" ").upper()
            self.input_text.delete("1.0", "end")
            self.input_text.insert("1.0", content)
            self.status.set(f"已载入文件：{path}（{len(raw)} 字节）")
        except OSError as exc:
            messagebox.showerror("读取失败", str(exc))

    def on_clear(self):
        self.input_text.delete("1.0", "end")
        self.overview.delete("1.0", "end")
        for tree in (self.tau_tree, self.port_tree, self.field_tree):
            self._clear_tree(tree)
        self.result = None
        self.status.set("已清空")

    def on_export(self):
        if not self.result:
            messagebox.showinfo("提示", "请先解析报文。")
            return
        path = filedialog.asksaveasfilename(
            title="导出解析结果", defaultextension=".csv",
            filetypes=[("CSV 文件", "*.csv")], initialfile="tau_parse_result.csv",
        )
        if not path:
            return
        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as fh:
                w = csv.writer(fh)
                r = self.result
                w.writerow(["帧总长度", r["total"], "MSG_ID", f"0x{r['msg_id']:02X}",
                            "STAMP", r["stamp_txt"], "NMS_INDEX", r["nms_index"],
                            "TAU_NUM", r["tau_num"], "CRC", f"0x{r['crc_stored']:08X}"])
                w.writerow([])
                w.writerow(["=== TAU 列表 ==="])
                w.writerow(["TAU_ID", "状态", "固件校验", "CPU使用量", "CPU阈值", "内存剩余",
                            "硬盘剩余", "硬盘阈值", "WAN流量(kB)", "5G场强(dBm)", "端口数"])
                for t in r["taus"]:
                    w.writerow([t["tau_id"], TAU_STATUS.get(t["status"], "未知"),
                                FW_STATUS.get(t["fw"], "未知"), _pct(t["cpu"]), _pct(t["cpu_alarm"]),
                                _mb(t["mem"]), _mb(t["disk"]), _mb(t["disk_alarm"]),
                                t["wan"], t["rssi"], t["port_count"]])
                w.writerow([])
                w.writerow(["=== 端口明细 ==="])
                w.writerow(["TAU_ID", "端口编号", "状态", "错包率", "错包率阈值", "利用率", "速率"])
                for p in r["ports"]:
                    w.writerow([p["tau_id"], p["port_id"], PORT_STATUS.get(p["status"], "未知"),
                                _pct(p["err"]), _pct(p["err_alarm"]), _pct(p["util"]), _kbps(p["speed"])])
                if r["warnings"]:
                    w.writerow([])
                    w.writerow(["=== 告警 ==="])
                    for msg in r["warnings"]:
                        w.writerow([msg])
            self.status.set(f"结果已导出：{path}")
        except OSError as exc:
            messagebox.showerror("导出失败", str(exc))


if __name__ == "__main__":
    if "--selftest" in sys.argv:
        try:
            r = parse_frame(hex_to_bytes(SAMPLE_HEX))
            assert r["tau_num"] == 6 and len(r["ports"]) == 12
            assert crc32_ccitt(bytes.fromhex("01020304")) == 0xBE33EAB6
            assert os.path.exists(resource_path("parser.ico")), "图标资源缺失"
            import paramiko
            paramiko.SSHClient()
            line = '[2026-12-21 11:41:35,055]:[DCS 172.16.0.90] {AA 01 09 10 6B 29 10 6A 01 00 03 00 07 AA 55 06 40 23 28 00 00 0F 99 00 B5 90 14 00 00 4E 20 00 00 00 00 00 00 08 1B 00 00 00 04 00 01 AA 00 00 00 64 00 00 00 00 00 00 00 02 55 00 00 00 64 00 00 00 00 00 C4 00 03 AA 00 00 00 64 00 00 00 00 00 00 00 04 AA 00 00 00 64 00 00 00 00 00 00 00 08 55 55 07 6C 03 E8 00 00 0C A8 00 AC 57 EC 00 01 90 00 00 00 00 00 00 00 02 A7 FF BE 00 04 00 01 AA 00 00 00 00 00 00 00 00 00 00 00 02 AA 00 00 00 00 00 00 00 00 00 00 00 03 AA 00 00 00 00 00 00 00 00 00 00 00 04 55 00 00 00 00 00 07 00 01 1D 12 00 09 55 55 09 C4 23 28 00 00 00 00 00 00 00 00 00 00 4E 20 00 00 00 00 00 00 00 00 00 08 00 04 00 01 AA 00 00 00 64 00 00 00 00 00 00 00 02 AA 00 00 00 64 00 00 00 00 00 00 00 03 AA 00 00 00 64 00 00 00 00 00 00 00 04 AA 00 00 00 64 00 00 00 00 00 00 55 82 69 29 29 }'
            parsed = App._parse_realtime_line(line)
            assert parsed and parsed["tau_num"] == 3 and parsed["crc"] == "OK"
            sys.exit(0)
        except Exception:  # noqa: BLE001
            sys.exit(1)
    App().mainloop()
