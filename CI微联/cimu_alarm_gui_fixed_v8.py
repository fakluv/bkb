# -*- coding: utf-8 -*-
"""CIMU 报警/恢复报文发送工具 v8

相对 v7 的修复：
1. 抽测模式 bit 状态不再错位：选文件不再预填 bit，未勾选取保存时禁止发送。
2. 发送线程不再读取任何 Tk 变量：启动前把模式/开关/报文字段快照进 cfg。
3. Excel 解析改用 pd.isna 判断空值，列名大小写不敏感，列索引按表重置。
4. deal_data 注释改为非贪婪匹配，时间戳括号配对，返回值不再越界。
5. 报文模板只保留一份，序列号/设备号/CRC 可在界面配置（默认与 v7 一致）。
6. 运行中禁止重建连接；按 IP 合并已有配置；停止/关闭流程加状态保护。
7. 连接列表支持滚轮与横向滚动；日志带滚动条；密码隐藏。
8. 批量选文件、bit 搜索、预览复制 HEX、参数持久化。
"""

import json
import os
import re
import socket
import threading
import time
import traceback
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional, Set

try:
    import pandas as pd
except Exception as exc:
    pd = None
    _PANDAS_IMPORT_ERROR = exc
else:
    _PANDAS_IMPORT_ERROR = None

try:
    import pymysql
except Exception as exc:
    pymysql = None
    _PYMYSQL_IMPORT_ERROR = exc
else:
    _PYMYSQL_IMPORT_ERROR = None

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
except Exception as exc:  # 允许在无 GUI 环境下 import 本模块做数据处理
    tk = None
    filedialog = messagebox = ttk = None
    _TK_IMPORT_ERROR = exc
else:
    _TK_IMPORT_ERROR = None


# 报文固定字段默认值（与 v7 生成结果一致）
DEFAULT_SEQ = '00 19 12 A9'
DEFAULT_DEVICE = '00 A9'
DEFAULT_CRC = '1F BB 5A A7'
DEFAULT_SHEET = 'SDI码位'
CONFIG_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'cimu_alarm_gui_config.json')


class PublicFunc:
    def deal_data(self, data, fix_hour=0, israndomtime=False, isformat=True,
                  time_type=1, return_data_type=1):
        """把带占位符的模板文本转换为空格分隔的 HEX 串。"""
        return_time = []
        text = data.decode('utf-8') if isinstance(data, bytes) else str(data)

        # 注释按行成对去除。原 v7 用贪婪 #.*#，同一行两个注释会吞掉中间数据。
        text = re.sub(r'#[^#\r\n]*#', '', text)
        text = text.upper().replace('\n', '').replace('\t', '').replace(' ', '')
        for left, right in (('[', ']'), ('{', '}'), ('(', ')')):
            if text.count(left) != text.count(right):
                raise ValueError(f'占位符 {left}{right} 不成对，请检查报文模板')

        def replace_time(match):
            old = match.group(1)
            hour = fix_hour
            if time_type == 1:
                if israndomtime:
                    import random
                    hour = random.randint(0, 30 * 24)
                ori = int(time.time()) - hour * 3600
            else:
                ori = int(time.time())
            st = time.localtime(ori)
            part = ''.join(self.fix_str(hex(st[i])[2:]) for i in (1, 2, 3, 4, 5))
            rev = 'R' in old.upper()
            th = old.replace('R', '').replace('r', '')
            tl = len(th)
            if tl == 8:
                hx = hex(int(ori))[2:]
            elif tl == 12:
                hx = self.fix_str(hex(st[0] - 2000)[2:]) + part
            elif tl in (14, 18):
                hx = self.fix_str(hex(st[0])[2:], 4) + part
                if tl == 18:
                    hx += self.fix_str(hex(int(str(ori - int(ori))[2:5]))[2:], 4)
            else:
                hx = hex(int(ori))[2:]
            return_time.append(int(ori))
            return self.str_reverse(hx) if rev else hx

        # 时间戳占位符必须成对，避免出现孤立的 '[' 污染 HEX。
        text = re.sub(r'\[([^\[\]]*)\]', replace_time, text)

        frame_len = 0
        if '{' in text and '}' in text:
            si, ei = text.index('{'), text.index('}')
            if ei > si:
                body = text[si + 1:ei].replace('(', '').replace(')', '').replace('R', '')
                frame_len = len(body) // 2
            text = text.replace('{', '').replace('}', '')
        if '<' in text and '>' in text:
            si, ei = text.index('<'), text.index('>')
            if ei > si:
                body = text[si + 1:ei].replace('(', '').replace(')', '').replace('R', '')
                frame_len = len(body) // 2
            text = text.replace('<', '').replace('>', '')

        text = text.replace('（', '(').replace('）', ')')
        if '(' in text and ')' in text:
            si, ei = text.index('('), text.index(')')
            if ei > si and frame_len:
                placeholder = text[si:ei + 1]
                n = self.int_to_hex(frame_len, len(placeholder) - 2)
                if 'R' in placeholder:
                    n = self.str_reverse(n)
                text = text[:si] + n + text[ei + 1:]
            else:
                text = text.replace('(', '').replace(')', '')

        result = self.data_format(text) if isformat else text
        if return_data_type == 1:
            return result
        return result, (return_time[0] if return_time else None)

    def data_format(self, data, num=2):
        data = data.replace(' ', '')
        return ' '.join(data[i:i + num] for i in range(0, len(data), num)).upper()

    def fix_str(self, data, num=2, ishead=True, fix_character='0'):
        data = str(data)
        return (fix_character * max(0, num - len(data)) + data) if ishead else (
            data + fix_character * max(0, num - len(data)))

    def str_reverse(self, data, num=2):
        data = data.replace(' ', '')
        return ''.join(data[i:i + num] for i in range(len(data) - num, -1, -num))

    def str_to_bytes(self, str_data):
        return bytes.fromhex(str_data.upper().replace(' ', ''))

    def bin_to_hex(self, data, fix_num=2):
        return self.fix_str(hex(int('0b' + self.fix_str(data.replace(' ', ''), 8), 2))[2:], fix_num).upper()

    def int_to_hex(self, data, num=2):
        import math
        h = hex(int(data))[2:]
        num = max(num, math.ceil(len(h) / 2) * 2) if len(h) > num else num
        return self.fix_str(h, num).upper()


func = PublicFunc()


def split_row(s):
    out = []
    for x in s.split(' '):
        if not x:
            continue
        out.extend(x.strip().split('\t'))
    return [x for x in out if x]


def get_excel_data(file_path, sheet_name):
    """解析码位 Excel。返回位号列表、位号名称与最大位号。"""
    if pd is None:
        raise RuntimeError(f'缺少 pandas：{_PANDAS_IMPORT_ERROR}')
    df = pd.read_excel(file_path, sheet_name=sheet_name, header=None, dtype=object)

    alarms, switches, special = [], [], []
    bit_items = []
    maxbit = 0
    item = 0
    name_index = None
    col_idx = {}

    table_names = {
        1: 'Xin Hao Table', 2: 'Qu Duan Table', 3: 'Dao Cha Table',
        4: 'Bao Jing Table', 5: 'Gong Neng Deng Table', 6: 'Biao Shi Deng Table',
        7: 'Jin Lu Table', 8: 'Te Shu Delay Message',
    }

    for idx in df.index.values:
        vals = df.loc[idx]
        cells = []
        for v in vals:
            try:
                if pd.isna(v):
                    continue
            except (TypeError, ValueError):
                pass
            s = str(v).strip()
            if s and s.lower() != 'nat':
                cells.append(s)
        if not cells:
            continue

        parts = split_row(' '.join(cells))
        if not parts:
            continue

        first = parts[0].strip().lower()
        if first in ('sum', 'total', '合计', '总计', '小计'):
            continue

        if '[' in parts[0] or (any('[' in p and ']' in p for p in parts)):
            matched = False
            joined = ' '.join(parts).lower()
            for k, t in table_names.items():
                if f'[{t.lower()}]' in joined:
                    item = k
                    name_index = None
                    col_idx = {}
                    matched = True
                    break
            continue

        if '#' in parts:
            # 表头行：列名大小写不敏感，列索引按当前表重新计算。
            up = [p.upper() for p in parts]
            col_idx = {}
            if 'BR' in up:
                col_idx['br'] = up.index('BR')
            if 'D' in up:
                col_idx['d'] = up.index('D')
            if 'F' in up:
                col_idx['f'] = up.index('F')
            if 'S' in up:
                col_idx['s'] = up.index('S')
            for j, name in enumerate(up):
                if name in ('MAX', 'MAXBIT', 'MAX_BIT', '最大位号'):
                    col_idx['max'] = j
                    break
            name_index = up.index('NAME') if 'NAME' in up else None
            continue

        if not item:
            continue

        def cell(index):
            return parts[index] if index is not None and index < len(parts) else None

        def as_int(value):
            try:
                return int(float(value))
            except (TypeError, ValueError):
                return None

        name = ''
        if name_index is not None:
            name = str(cell(name_index) or '').strip()

        if item == 1 and 'br' in col_idx:
            bit = as_int(cell(col_idx['br']))
            if bit is not None:
                alarms.append(bit)
                bit_items.append({'table': table_names[item], 'bit': bit, 'name': name})
        elif item == 3 and 'd' in col_idx and 'f' in col_idx:
            di, fi = as_int(cell(col_idx['d'])), as_int(cell(col_idx['f']))
            if di is not None:
                alarms.append(di)
                special.append(di)
                bit_items.append({'table': table_names[item], 'bit': di, 'name': name})
            if fi is not None:
                alarms.append(fi)
                bit_items.append({'table': table_names[item], 'bit': fi, 'name': name})
        elif item == 4 and 's' in col_idx:
            bit = as_int(cell(col_idx['s']))
            if bit is not None:
                switches.append(bit)
                bit_items.append({'table': table_names[item], 'bit': bit, 'name': name})

        # 优先按表头 MAX 列读取；没有该列时再从末列猜测。只取最大值，避免位图被截断。
        candidates = []
        if 'max' in col_idx:
            candidates.append(cell(col_idx['max']))
        if len(parts) >= 3:
            candidates.extend((parts[-1], parts[-2], parts[-3]))
        for candidate in candidates:
            mb = as_int(candidate)
            if mb is not None and 1 <= mb <= 4096:
                maxbit = max(maxbit, mb)

    if not maxbit:
        maxbit = max([x['bit'] for x in bit_items] + [0])

    return {
        'alarm_bit_indexs': sorted(set(alarms)),
        'switch_bit_indexs': sorted(set(switches)),
        'special_bit_index': sorted(set(special)),
        'max_bit_index': maxbit,
        'bit_items': bit_items,
    }


def make_info2_code(d, is_alarm, is_switch, selected_alarm=None, selected_switch=None):
    """生成 Info2 位图。位号按 1 起始，每个字节内部按低位在前反转。"""
    bits = set()
    specials = set(d.get('special_bit_index', []))
    if selected_alarm is not None:
        bits.update(selected_alarm)
        specials = set()
    elif is_alarm:
        bits.update(d.get('alarm_bit_indexs', []))
        specials = set()
    if is_switch:
        bits.update(d.get('switch_bit_indexs', []) if selected_switch is None else selected_switch)

    # 位图至少覆盖已选中的最高位，避免 Excel 的 max_bit_index 偏小导致位被截断。
    max_bit = int(d.get('max_bit_index', 0) or 0)
    max_bit = max([max_bit] + list(bits) + list(specials) + [0])
    if max_bit <= 0:
        return ''

    raw = ''.join('1' if i + 1 in bits or i + 1 in specials else '0' for i in range(max_bit))
    return ' '.join(func.bin_to_hex(func.fix_str(raw[i:i + 8][::-1], 8)) for i in range(0, len(raw), 8))


def _frame_template(is_alarm, info, fields=None, with_comments=True):
    """唯一的报文模板来源。预览与发送共用，避免两份模板漂移。"""
    fields = fields or {}

    def c(text):
        return f' #{text}#' if with_comments else ''

    msg = '01' if is_alarm else '02'
    if is_alarm:
        info1 = [
            'AA 55', '00 00 00 00', '00', '00 00',
            '00 00 00 00 00 00 00 00 00 00', '00 00', '00 00',
            '00 00 00 00 00', '00 00 00 00 00 00 00 00 00 00',
            '00 00 00 00 00 00 00 00 00 00',
        ]
    else:
        info1 = [
            'AA 55', 'FF FF FF FF', 'F0', 'FA FA',
            'F6 F6 F6 F6 F6 F6 F6 F6 F6 F6', '55 55', '55 55', '55 55',
            '55 55 00 00 00', '00 00 00 00 00 00 00 00 00 00',
            '00 00 00 00 00 00 00 00 00 00',
        ]

    lines = [
        f'AA{c("帧开始标识")}',
        f'(01 6B){c("帧长度")}',
        f'{{40{c("Message Type")}',
        f'[5B F0 41 {msg}]{c("时间戳")}',
        f'{fields.get("seq", DEFAULT_SEQ)}{c("报文序列号")}',
        f'{fields.get("devno", DEFAULT_DEVICE)}{c("联锁设备编号")}',
        c('info1信息'),
        *info1,
        c('info2信息'),
        info,
        f'{fields.get("crc", DEFAULT_CRC)}{c("CRC校验")}}}',
        f'55{c("帧结束标识")}',
    ]
    return '\n'.join(lines)


def make_raw_code(d, is_alarm, is_switch, selected_alarm=None, selected_switch=None, fields=None):
    info = make_info2_code(d, is_alarm, is_switch, selected_alarm, selected_switch)
    return _frame_template(is_alarm, info, fields, with_comments=True)


def make_code(d, is_alarm, is_switch, selected_alarm=None, selected_switch=None, fields=None):
    raw = make_raw_code(d, is_alarm, is_switch, selected_alarm, selected_switch, fields)
    return func.deal_data(raw)


@dataclass
class ConnectionConfig:
    local_ip: str
    station_no: str = ''
    station_name: str = ''
    master: str = ''
    enabled: bool = True
    file_path: str = ''
    alarm_bits: Set[int] = field(default_factory=set)
    switch_bits: Set[int] = field(default_factory=set)
    excel_data: Optional[dict] = None
    server: object = None
    client: object = None
    thread: object = None
    sent_count: int = 0
    bits_initialized: bool = False
    snapshot: dict = field(default_factory=dict)


class Worker:
    def __init__(self, cfg, dest_ip, port, stop_event, barrier, packet_factory,
                 interval, log, status):
        self.cfg = cfg
        self.dest_ip = dest_ip
        self.port = port
        self.stop = stop_event
        self.barrier = barrier
        self.packet_factory = packet_factory
        self.interval = interval
        self.log = log
        self.status = status

    @staticmethod
    def close(s):
        if s:
            try:
                s.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            try:
                s.close()
            except OSError:
                pass

    def _drain(self, client):
        """排空对端发来的 ACK/心跳，避免接收缓冲区满造成反压。返回 False 表示对端已关闭。"""
        try:
            client.setblocking(False)
            while True:
                try:
                    data = client.recv(4096)
                except (BlockingIOError, InterruptedError):
                    return True
                except OSError:
                    return True
                if not data:
                    return False
        finally:
            try:
                client.setblocking(True)
                client.settimeout(0.5)
            except OSError:
                pass

    def run(self):
        server = client = None
        try:
            server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            server.settimeout(0.5)
            server.bind((self.cfg.local_ip, self.port))
            server.listen(5)
            self.cfg.server = server
            self.status(self.cfg.local_ip, '等待目标连接')
            self.log(f'[{self.cfg.local_ip}] TCP 服务端已启动')

            try:
                self.barrier.wait(timeout=10)
            except threading.BrokenBarrierError:
                pass

            while not self.stop.is_set():
                try:
                    client, addr = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break

                if addr[0] != self.dest_ip:
                    self.close(client)
                    client = None
                    continue

                client.settimeout(0.5)
                self.cfg.client = client
                self.status(self.cfg.local_ip, f'已连接 {addr[0]}')

                while not self.stop.is_set():
                    try:
                        packet = self.packet_factory(self.cfg)
                        client.sendall(func.str_to_bytes(packet))
                        self.cfg.sent_count += 1
                        if self.cfg.sent_count == 1 or self.cfg.sent_count % 5 == 0:
                            self.status(self.cfg.local_ip, f'发送中 #{self.cfg.sent_count}')
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        break
                    except Exception as exc:
                        if not self.stop.is_set():
                            self.log(f'[{self.cfg.local_ip}] 发送异常：{exc}')
                        break

                    if not self._drain(client):
                        break
                    if self.stop.wait(self.interval):
                        break

                self.close(client)
                self.cfg.client = None
                if not self.stop.is_set():
                    self.status(self.cfg.local_ip, '客户端断开，继续等待')
        except Exception as exc:
            self.log(f'[{self.cfg.local_ip}] 启动失败：{exc}\n{traceback.format_exc()}')
            self.status(self.cfg.local_ip, f'错误：{exc}')
        finally:
            self.close(client)
            self.close(server)
            self.cfg.client = None
            self.cfg.server = None
            self.status(self.cfg.local_ip, '已停止')


if tk is None:
    raise RuntimeError(f'缺少 tkinter：{_TK_IMPORT_ERROR}')


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title('CIMU 报警/恢复报文发送工具 v8')
        self.geometry('1450x900')
        self.minsize(1200, 700)

        self.rows = []
        self.widgets = []
        self.running = False
        self._stopping = False
        self.stop_event = threading.Event()
        self.workers = []

        self.dest = tk.StringVar(value='192.168.1.134')
        self.master_no = tk.StringVar(value='1')
        self.port = tk.StringVar(value='10040')
        self.sheet = tk.StringVar(value=DEFAULT_SHEET)
        self.interval = tk.StringVar(value='1.5')
        self.startip = tk.StringVar(value='192.168.2.131')
        self.count = tk.StringVar(value='8')
        self.db_host = tk.StringVar(value='192.168.1.134')
        self.db_port = tk.StringVar(value='3306')
        self.db_name = tk.StringVar(value='base')
        self.db_user = tk.StringVar(value='root')
        self.db_pass = tk.StringVar(value='mysql')
        self.send_mode = tk.StringVar(value='alarm')
        self.switch = tk.BooleanVar(value=True)
        self.testmode = tk.StringVar(value='full')
        self.all_enabled = tk.BooleanVar(value=True)
        self.status = tk.StringVar(value='未运行')
        self.seq = tk.StringVar(value=DEFAULT_SEQ)
        self.devno = tk.StringVar(value=DEFAULT_DEVICE)
        self.crc = tk.StringVar(value=DEFAULT_CRC)

        self._ui()
        self.load_settings()
        self.protocol('WM_DELETE_WINDOW', self.close_app)

    # ---------------- UI 构建 ----------------

    def _ui(self):
        top = ttk.Frame(self, padding=8)
        top.pack(fill='x')
        ttk.Label(top, text='CIMU 报警/恢复报文发送工具 v8',
                  font=('Microsoft YaHei UI', 11, 'bold')).pack(side='left')
        ttk.Label(top, textvariable=self.status).pack(side='right')

        p = ttk.LabelFrame(self, text='参数', padding=8)
        p.pack(fill='x', padx=8, pady=(0, 8))

        r0 = ttk.Frame(p)
        r0.grid(row=0, column=0, sticky='w')
        fields = [
            ('目标IP', self.dest, 14), ('master', self.master_no, 10),
            ('目标端口', self.port, 8), ('Sheet', self.sheet, 12),
            ('间隔(s)', self.interval, 7), ('起始本机IP', self.startip, 15),
            ('数量', self.count, 6),
        ]
        for i, (label, var, w) in enumerate(fields):
            ttk.Label(r0, text=label).grid(row=0, column=i * 2, sticky='w')
            ttk.Entry(r0, textvariable=var, width=w).grid(row=0, column=i * 2 + 1, padx=(4, 12))

        r1 = ttk.Frame(p)
        r1.grid(row=1, column=0, sticky='w', pady=(8, 0))
        dbfields = [
            ('数据库IP', self.db_host, 15), ('端口', self.db_port, 7),
            ('数据库名', self.db_name, 12), ('账号', self.db_user, 10),
            ('密码', self.db_pass, 10),
        ]
        for i, (label, var, w) in enumerate(dbfields):
            ttk.Label(r1, text=label).grid(row=0, column=i * 2, sticky='w')
            show = '*' if label == '密码' else ''
            ttk.Entry(r1, textvariable=var, width=w, show=show).grid(
                row=0, column=i * 2 + 1, padx=(4, 12))
        ttk.Button(r1, text='获取数据库连接',
                   command=self.load_db_connections).grid(row=0, column=10, padx=(4, 0))

        r2 = ttk.Frame(p)
        r2.grid(row=2, column=0, sticky='w', pady=(8, 0))
        ttk.Label(r2, text='发送模式').grid(row=0, column=0, sticky='w')
        self.alarm_rb = ttk.Radiobutton(r2, text='报警', value='alarm', variable=self.send_mode)
        self.alarm_rb.grid(row=0, column=1, sticky='w')
        self.restore_rb = ttk.Radiobutton(r2, text='恢复', value='restore', variable=self.send_mode)
        self.restore_rb.grid(row=0, column=2, sticky='w')
        self.switch_cb = ttk.Checkbutton(r2, text='开关量', variable=self.switch)
        self.switch_cb.grid(row=0, column=3, sticky='w', padx=(12, 0))
        ttk.Label(r2, text='测试模式').grid(row=0, column=4, sticky='w', padx=(30, 0))
        ttk.Radiobutton(r2, text='全量模式', value='full', variable=self.testmode,
                        command=self.mode_changed).grid(row=0, column=5, sticky='w')
        ttk.Radiobutton(r2, text='抽测模式', value='sample', variable=self.testmode,
                        command=self.mode_changed).grid(row=0, column=6, sticky='w')
        ttk.Button(r2, text='批量生成连接', command=self.generate_rows).grid(row=0, column=7, padx=(30, 8))
        ttk.Checkbutton(r2, text='全选连接', variable=self.all_enabled,
                        command=self.toggle_all).grid(row=0, column=8)

        r3 = ttk.Frame(p)
        r3.grid(row=3, column=0, sticky='w', pady=(8, 0))
        ttk.Label(r3, text='报文字段').grid(row=0, column=0, sticky='w')
        ttk.Label(r3, text='序列号').grid(row=0, column=1, sticky='w', padx=(12, 0))
        ttk.Entry(r3, textvariable=self.seq, width=16).grid(row=0, column=2, padx=(4, 12))
        ttk.Label(r3, text='设备编号').grid(row=0, column=3, sticky='w')
        ttk.Entry(r3, textvariable=self.devno, width=10).grid(row=0, column=4, padx=(4, 12))
        ttk.Label(r3, text='CRC').grid(row=0, column=5, sticky='w')
        ttk.Entry(r3, textvariable=self.crc, width=16).grid(row=0, column=6, padx=(4, 12))
        ttk.Button(r3, text='批量选择文件', command=self.batch_select_file).grid(row=0, column=7, padx=(30, 8))
        ttk.Label(r3, text='提示：CRC 默认为占位值，若对端校验请填写协议规定的值',
                  foreground='#854F0B').grid(row=0, column=8, sticky='w')

        tb = ttk.Frame(self, padding=(8, 0, 8, 8))
        tb.pack(fill='x')
        self.startb = ttk.Button(tb, text='发送报文', command=self.start_send)
        self.startb.pack(side='right', padx=6)
        self.stopb = ttk.Button(tb, text='停止发送', command=self.stop_send, state='disabled')
        self.stopb.pack(side='right')

        lf = ttk.LabelFrame(self, text='连接列表', padding=5)
        lf.pack(fill='both', expand=True, padx=8, pady=(0, 8))
        self.canvas = tk.Canvas(lf, highlightthickness=0)
        self.scroll = ttk.Scrollbar(lf, orient='vertical', command=self.canvas.yview)
        self.hscroll = ttk.Scrollbar(lf, orient='horizontal', command=self.canvas.xview)
        self.container = ttk.Frame(self.canvas)
        self.canvas.create_window((0, 0), window=self.container, anchor='nw')
        self.container.bind('<Configure>',
                            lambda e: self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.canvas.bind('<Configure>', self._on_canvas_configure)
        self.canvas.configure(yscrollcommand=self.scroll.set, xscrollcommand=self.hscroll.set)
        self.canvas.pack(side='left', fill='both', expand=True)
        self.scroll.pack(side='right', fill='y')
        self.hscroll.pack(side='bottom', fill='x')

        self.bind('<MouseWheel>', self._on_mousewheel)
        self.bind('<Button-4>', lambda e: self.canvas.yview_scroll(-1, 'units'))
        self.bind('<Button-5>', lambda e: self.canvas.yview_scroll(1, 'units'))

        self.widths = [50, 55, 130, 260, 180, 170, 70, 300]
        header = ttk.Frame(self.container)
        header.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        titles = ['启用', '序号', '本机 IP', '文件', '数据库站点', '状态', '已发送', '操作']
        for i, (t, w) in enumerate(zip(titles, self.widths)):
            header.grid_columnconfigure(i, minsize=w, weight=0)
            ttk.Label(header, text=t, anchor='center').grid(row=0, column=i, sticky='ew')

        logf = ttk.Frame(self)
        logf.pack(fill='both', padx=8, pady=(0, 8))
        self.logtxt = tk.Text(logf, height=8, wrap='none')
        logv = ttk.Scrollbar(logf, orient='vertical', command=self.logtxt.yview)
        logh = ttk.Scrollbar(logf, orient='horizontal', command=self.logtxt.xview)
        self.logtxt.configure(yscrollcommand=logv.set, xscrollcommand=logh.set)
        self.logtxt.grid(row=0, column=0, sticky='nsew')
        logv.grid(row=0, column=1, sticky='ns')
        logh.grid(row=1, column=0, sticky='ew')
        logf.grid_rowconfigure(0, weight=1)
        logf.grid_columnconfigure(0, weight=1)

    def _on_canvas_configure(self, event):
        # 让内部容器跟随画布宽度，内容超出时才出现横向滚动条。
        self.container.configure(width=event.width)
        bbox = self.canvas.bbox('all')
        if bbox:
            self.canvas.configure(scrollregion=bbox)

    def _on_mousewheel(self, event):
        if event.widget is self.logtxt:
            return
        self.canvas.yview_scroll(int(-event.delta / 120), 'units')
        return 'break'

    # ---------------- 配置持久化 ----------------

    def load_settings(self):
        keys = ('dest', 'master_no', 'port', 'sheet', 'interval', 'startip', 'count',
                'db_host', 'db_port', 'db_name', 'db_user', 'send_mode', 'testmode',
                'seq', 'devno', 'crc')
        try:
            with open(CONFIG_FILE, encoding='utf-8') as f:
                data = json.load(f)
        except Exception:
            return
        for key in keys:
            if key in data:
                try:
                    getattr(self, key).set(data[key])
                except Exception:
                    pass
        try:
            self.switch.set(bool(data.get('switch', True)))
        except Exception:
            pass

    def save_settings(self):
        # 密码不写入配置文件。
        data = {
            'dest': self.dest.get(), 'master_no': self.master_no.get(),
            'port': self.port.get(), 'sheet': self.sheet.get(),
            'interval': self.interval.get(), 'startip': self.startip.get(),
            'count': self.count.get(), 'db_host': self.db_host.get(),
            'db_port': self.db_port.get(), 'db_name': self.db_name.get(),
            'db_user': self.db_user.get(), 'send_mode': self.send_mode.get(),
            'switch': self.switch.get(), 'testmode': self.testmode.get(),
            'seq': self.seq.get(), 'devno': self.devno.get(), 'crc': self.crc.get(),
        }
        try:
            with open(CONFIG_FILE, 'w', encoding='utf-8') as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
        except Exception as exc:
            self.log(f'参数保存失败：{exc}')

    # ---------------- 工具方法 ----------------

    def db_summary(self, cfg):
        if cfg.station_no:
            return f'{cfg.station_no} {cfg.station_name}'
        return '未获取站点'

    def db_connect(self):
        if pymysql is None:
            raise RuntimeError(f'缺少 pymysql：{_PYMYSQL_IMPORT_ERROR}，请安装 pymysql')
        host = self.db_host.get().strip() or self.dest.get().strip()
        try:
            port = int(self.db_port.get().strip() or '3306')
        except ValueError:
            raise ValueError('数据库端口必须是数字')
        return pymysql.connect(
            host=host, port=port,
            database=self.db_name.get().strip() or 'base',
            user=self.db_user.get().strip() or 'root',
            password=self.db_pass.get(),
            charset='utf8mb4', connect_timeout=5,
            read_timeout=10, write_timeout=10, autocommit=True,
        )

    def log(self, msg):
        try:
            self.after(0, lambda: self._log(msg))
        except tk.TclError:
            pass

    def _log(self, msg):
        self.logtxt.insert('end', f'[{datetime.now():%H:%M:%S}] {msg}\n')
        self.logtxt.see('end')

    def status_update(self, ip, msg):
        def f():
            for cfg, w in zip(self.rows, self.widgets):
                if cfg.local_ip == ip:
                    w['status'].configure(text=msg)
                    w['count'].configure(text=str(cfg.sent_count))
                    break
        try:
            self.after(0, f)
        except tk.TclError:
            pass

    @staticmethod
    def ip_int(ip):
        p = [int(x.strip()) for x in ip.strip().split('.')]
        if len(p) != 4 or any(x < 0 or x > 255 for x in p):
            raise ValueError('IP 地址非法')
        return (p[0] << 24) | (p[1] << 16) | (p[2] << 8) | p[3]

    @staticmethod
    def ip_str(n):
        if not 0 <= n <= 0xffffffff:
            raise ValueError('批量 IP 超出范围')
        return '.'.join(str((n >> s) & 255) for s in (24, 16, 8, 0))

    def _clear_rows(self):
        for ch in list(self.container.winfo_children())[1:]:
            ch.destroy()
        self.rows = []
        self.widgets = []

    def ensure_data(self, cfg):
        if not cfg.file_path:
            raise ValueError(f'{cfg.local_ip} 未选择 Excel 文件')
        if cfg.excel_data is None:
            sheet = (cfg.snapshot or {}).get('sheet') or self.sheet.get().strip() or DEFAULT_SHEET
            cfg.excel_data = get_excel_data(cfg.file_path, sheet)
        return cfg.excel_data

    def _apply_file(self, cfg, path, data):
        cfg.file_path = path
        cfg.excel_data = data
        # 换文件后必须重新勾选 bit，避免沿用旧文件的位号。
        cfg.alarm_bits = set()
        cfg.switch_bits = set()
        cfg.bits_initialized = False

    # ---------------- 连接管理 ----------------

    def load_db_connections(self):
        if self.running:
            messagebox.showwarning('提示', '发送过程中不能重新获取数据库连接')
            return
        master = self.master_no.get().strip()
        if not master:
            messagebox.showwarning('提示', '请先填写 master 过滤值')
            return
        try:
            conn = self.db_connect()
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT b.STATION_NO,a.IP,STATION_NAME FROM dic_mss_netaddress_config a "
                        "RIGHT JOIN dic_station b ON a.STATION_NO=b.STATION_NO "
                        "WHERE a.SYS_NO=9 AND master=%s", (master,))
                    rows = cur.fetchall()
            finally:
                conn.close()

            found, seen = [], set()
            for r in rows:
                ip = str(r[1] or '').strip()
                if not ip or ip in seen:
                    continue
                seen.add(ip)
                found.append((ip, str(r[0] or ''), str(r[2] or '')))

            old = {r.local_ip: r for r in self.rows}
            self._clear_rows()
            for ip, station_no, station_name in found:
                o = old.get(ip)
                cfg = ConnectionConfig(
                    local_ip=ip, station_no=station_no, station_name=station_name,
                    master=master, enabled=o.enabled if o else True,
                    file_path=o.file_path if o else '',
                    alarm_bits=set(o.alarm_bits) if o and o.bits_initialized else set(),
                    switch_bits=set(o.switch_bits) if o and o.bits_initialized else set(),
                    excel_data=o.excel_data if o else None,
                    bits_initialized=o.bits_initialized if o else False,
                )
                self.add_row(cfg)
            self.update_bit_buttons()
            self.log(f'数据库获取完成：master={master}，创建 {len(found)} 条连接')
        except Exception as e:
            messagebox.showerror('数据库连接失败', str(e))
            self.log(f'数据库获取失败：{e}')

    def generate_rows(self):
        if self.running:
            messagebox.showwarning('提示', '发送过程中不能重新生成连接')
            return
        try:
            st = self.ip_int(self.startip.get())
            num = int(self.count.get())
            if not 1 <= num <= 200:
                raise ValueError('数量需在 1~200 之间')
            if num > 64 and not messagebox.askyesno(
                    '确认', f'即将创建 {num} 条并发连接，线程数较多，确认继续？'):
                return
        except Exception as e:
            messagebox.showerror('参数错误', str(e))
            return

        old = {r.local_ip: r for r in self.rows}
        self._clear_rows()
        for i in range(num):
            ip = self.ip_str(st + i)
            o = old.get(ip)
            cfg = ConnectionConfig(
                local_ip=ip,
                station_no=o.station_no if o else '',
                station_name=o.station_name if o else '',
                master=o.master if o else '',
                enabled=o.enabled if o else True,
                file_path=o.file_path if o else '',
                alarm_bits=set(o.alarm_bits) if o and o.bits_initialized else set(),
                switch_bits=set(o.switch_bits) if o and o.bits_initialized else set(),
                excel_data=o.excel_data if o else None,
                bits_initialized=o.bits_initialized if o else False,
            )
            self.add_row(cfg)
        self.update_bit_buttons()
        self.log(f'已生成 {num} 条连接')

    def add_row(self, cfg):
        self.rows.append(cfg)
        idx = len(self.rows)
        row = ttk.Frame(self.container)
        row.grid(row=idx, column=0, sticky='ew')

        en = tk.BooleanVar(value=cfg.enabled)
        ttk.Checkbutton(row, variable=en,
                        command=lambda c=cfg, v=en: setattr(c, 'enabled', v.get())
                        ).grid(row=0, column=0, padx=2)
        ttk.Label(row, text=str(idx), anchor='center').grid(row=0, column=1, padx=2)
        ttk.Label(row, text=cfg.local_ip, anchor='center').grid(row=0, column=2, padx=2)

        filevar = tk.StringVar(value=os.path.basename(cfg.file_path) if cfg.file_path else '未选择')
        fb = ttk.Frame(row)
        fb.grid(row=0, column=3, sticky='ew')
        ttk.Label(fb, textvariable=filevar, anchor='w').pack(side='left', fill='x', expand=True)
        ttk.Button(fb, text='选择文件', width=9,
                   command=lambda c=cfg, v=filevar: self.select_file(c, v)).pack(side='right')

        bits = tk.StringVar(value=self.db_summary(cfg))
        ttk.Label(row, textvariable=bits, anchor='center').grid(row=0, column=4, sticky='ew')
        sl = ttk.Label(row, text='未运行', anchor='w')
        sl.grid(row=0, column=5, sticky='ew')
        cl = ttk.Label(row, text='0', anchor='center')
        cl.grid(row=0, column=6, sticky='ew')

        op = ttk.Frame(row)
        op.grid(row=0, column=7, sticky='w')
        bb = ttk.Button(op, text='选择 bit',
                        command=lambda c=cfg, v=bits: self.bits_dialog(c, v))
        bb.pack(side='left')
        ttk.Button(op, text='预览', command=lambda c=cfg: self.preview(c)).pack(side='left', padx=4)
        ttk.Button(op, text='SQL 校验',
                   command=lambda c=cfg: self.validate_sql_safe(c)).pack(side='left', padx=4)

        for col, w in enumerate(self.widths):
            row.grid_columnconfigure(col, minsize=w, weight=0)
        self.widgets.append({'enabled': en, 'file': filevar, 'bits': bits,
                             'status': sl, 'count': cl, 'bit': bb})

    def toggle_all(self):
        v = self.all_enabled.get()
        for c, w in zip(self.rows, self.widgets):
            c.enabled = v
            w['enabled'].set(v)

    def refresh_summary(self, cfg):
        i = self.rows.index(cfg)
        self.widgets[i]['bits'].set(self.db_summary(cfg))

    def select_file(self, cfg, var):
        path = filedialog.askopenfilename(filetypes=[('Excel', '*.xls *.xlsx *.xlsm'), ('All', '*.*')])
        if not path:
            return
        try:
            data = get_excel_data(path, self.sheet.get().strip() or DEFAULT_SHEET)
        except Exception as e:
            messagebox.showerror('读取 Excel 失败', str(e))
            return
        self._apply_file(cfg, path, data)
        var.set(os.path.basename(path))
        self.refresh_summary(cfg)
        self.log(f'[{cfg.local_ip}] 文件已选择')

    def batch_select_file(self):
        if self.running:
            messagebox.showwarning('提示', '发送过程中不能更换文件')
            return
        paths = filedialog.askopenfilenames(
            filetypes=[('Excel', '*.xls *.xlsx *.xlsm'), ('All', '*.*')])
        if not paths:
            return
        sheet = self.sheet.get().strip() or DEFAULT_SHEET
        try:
            if len(paths) == 1:
                # 一个文件应用到全部连接，Excel 只读一次。
                data = get_excel_data(paths[0], sheet)
                for cfg in self.rows:
                    self._apply_file(cfg, paths[0], data)
                    self.widgets[self.rows.index(cfg)]['file'].set(os.path.basename(paths[0]))
                    self.refresh_summary(cfg)
                self.log(f'已将 {os.path.basename(paths[0])} 应用到全部 {len(self.rows)} 条连接')
            else:
                targets = [c for c in self.rows if c.enabled]
                if len(targets) != len(paths):
                    raise ValueError(f'选择的文件数({len(paths)})与启用连接数({len(targets)})不一致')
                for cfg, path in zip(targets, paths):
                    data = get_excel_data(path, sheet)
                    self._apply_file(cfg, path, data)
                    self.widgets[self.rows.index(cfg)]['file'].set(os.path.basename(path))
                    self.refresh_summary(cfg)
                self.log(f'已按启用顺序为 {len(targets)} 条连接分别分配文件')
            self.update_bit_buttons()
        except Exception as e:
            messagebox.showerror('批量读取 Excel 失败', str(e))

    # ---------------- bit 选择与 SQL 校验 ----------------

    def mode_changed(self):
        self.update_bit_buttons()
        if self.testmode.get() == 'sample':
            pending = [c.local_ip for c in self.rows
                       if c.file_path and not c.bits_initialized]
            if pending:
                self.log(f'抽测模式：{len(pending)} 条连接尚未勾选 bit，请逐条打开“选择 bit”')
        self.log(f'测试模式：{"全量模式" if self.testmode.get() == "full" else "抽测模式"}')

    def update_bit_buttons(self):
        sample = self.testmode.get() == 'sample'
        for w in self.widgets:
            w['bit'].configure(state='normal' if sample else 'disabled')
        st = 'disabled' if sample else 'normal'
        for ctrl in (getattr(self, 'alarm_rb', None),
                     getattr(self, 'restore_rb', None),
                     getattr(self, 'switch_cb', None)):
            if ctrl is not None:
                ctrl.configure(state=st)

    def _center(self, dlg):
        dlg.transient(self)
        dlg.grab_set()
        dlg.update_idletasks()
        self.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - dlg.winfo_width()) // 2
        y = self.winfo_rooty() + (self.winfo_height() - dlg.winfo_height()) // 2
        dlg.geometry(f'+{max(0, x)}+{max(0, y)}')

    def bits_dialog(self, cfg, label):
        if self.testmode.get() != 'sample':
            messagebox.showinfo('提示', '该按钮仅在抽测模式下可用')
            return
        try:
            d = self.ensure_data(cfg)
        except Exception as e:
            messagebox.showerror('提示', str(e))
            return

        dlg = tk.Toplevel(self)
        dlg.title(f'{cfg.local_ip} - 选择 bit')
        dlg.geometry('1050x760')
        self._center(dlg)
        ttk.Label(dlg, text='抽测模式固定发送恢复报文；以下勾选的 bit 会写入 Info2').pack(
            anchor='w', padx=10, pady=8)

        av = {b: tk.BooleanVar(value=b in cfg.alarm_bits) for b in d['alarm_bit_indexs']}
        sv = {b: tk.BooleanVar(value=b in cfg.switch_bits) for b in d['switch_bit_indexs']}

        acts = ttk.Frame(dlg)
        acts.pack(fill='x', padx=10)
        ttk.Button(acts, text='报警全选',
                   command=lambda: [v.set(True) for v in av.values()]).pack(side='left')
        ttk.Button(acts, text='报警全不选',
                   command=lambda: [v.set(False) for v in av.values()]).pack(side='left', padx=4)
        ttk.Button(acts, text='开关量全选',
                   command=lambda: [v.set(True) for v in sv.values()]).pack(side='left', padx=(15, 4))
        ttk.Button(acts, text='开关量全不选',
                   command=lambda: [v.set(False) for v in sv.values()]).pack(side='left')

        search = ttk.Frame(dlg)
        search.pack(fill='x', padx=10, pady=(8, 0))
        ttk.Label(search, text='搜索').pack(side='left')
        kw = tk.StringVar()
        ttk.Entry(search, textvariable=kw, width=36).pack(side='left', padx=(4, 8))

        pane = ttk.Panedwindow(dlg, orient='horizontal')
        pane.pack(fill='both', expand=True, padx=10, pady=10)
        all_checks = []

        def group(title, vals, mp, kind):
            # 同一 bit 可能在多张表出现，合并名称，避免多个勾选框共用一个变量。
            box = ttk.LabelFrame(pane, text=title, padding=6)
            cv = tk.Canvas(box, highlightthickness=0)
            sb = ttk.Scrollbar(box, orient='vertical', command=cv.yview)
            ct = ttk.Frame(cv)
            ct.bind('<Configure>', lambda e: cv.configure(scrollregion=cv.bbox('all')))
            win = cv.create_window((0, 0), window=ct, anchor='nw')
            cv.bind('<Configure>', lambda e: cv.itemconfigure(win, width=e.width))
            cv.bind('<MouseWheel>', lambda e: cv.yview_scroll(int(-e.delta / 120), 'units'))
            ct.bind('<MouseWheel>', lambda e: cv.yview_scroll(int(-e.delta / 120), 'units'))
            cv.bind('<Button-4>', lambda e: cv.yview_scroll(-1, 'units'))
            cv.bind('<Button-5>', lambda e: cv.yview_scroll(1, 'units'))
            cv.configure(yscrollcommand=sb.set)
            cv.pack(side='left', fill='both', expand=True)
            sb.pack(side='right', fill='y')

            merged = {}
            tables = {}
            for x in d.get('bit_items', []):
                b = x['bit']
                if b not in vals:
                    continue
                nm = x.get('name', '')
                if b in merged:
                    if nm and nm not in merged[b]:
                        merged[b] += '/' + nm
                    if x['table'] not in tables[b]:
                        tables[b].append(x['table'])
                else:
                    merged[b] = nm
                    tables[b] = [x['table']]

            row = 0
            for b in sorted(merged):
                label = f'Bit {b}：{merged[b]}' if merged[b] else f'Bit {b}'
                cb = ttk.Checkbutton(ct, text=label, variable=mp[b])
                cb.grid(row=row, column=0, sticky='w', padx=10, pady=3)
                all_checks.append((cb, label.lower() + ' ' + ' '.join(tables[b]).lower()))
                row += 1
            pane.add(box, weight=1)

        group('报警 bit', set(av), av, 'alarm')
        group('开关量 bit', set(sv), sv, 'switch')

        def do_search():
            key = kw.get().strip().lower()
            for cb, text in all_checks:
                if key and key not in text:
                    cb.grid_remove()
                else:
                    cb.grid()

        kw.trace_add('write', lambda *a: do_search())

        bot = ttk.Frame(dlg)
        bot.pack(fill='x', padx=10, pady=8)
        ttk.Button(bot, text='取消', command=dlg.destroy).pack(side='right')

        def save():
            cfg.alarm_bits = {b for b, v in av.items() if v.get()}
            cfg.switch_bits = {b for b, v in sv.items() if v.get()}
            cfg.bits_initialized = True
            label.set(self.db_summary(cfg))
            self.log(f'[{cfg.local_ip}] 已保存 bit：报警 {len(cfg.alarm_bits)}，开关量 {len(cfg.switch_bits)}')
            dlg.destroy()

        ttk.Button(bot, text='保存', command=save).pack(side='right', padx=6)

    def validate_sql_safe(self, cfg):
        try:
            self.validate_sql(cfg)
        except Exception as e:
            messagebox.showerror('SQL 校验失败', str(e))

    def validate_sql(self, cfg):
        if not cfg.station_no:
            raise ValueError('该连接尚未获取到 station_no，请先点击"获取数据库连接"')
        if not cfg.bits_initialized:
            raise ValueError('请先在抽测模式中打开"选择 bit"，勾选并保存后再校验')
        d = self.ensure_data(cfg)
        names = []
        for item in d.get('bit_items', []):
            if item['bit'] in cfg.alarm_bits and item.get('name'):
                names.append(item['name'])
        names = list(dict.fromkeys(names))
        if not names:
            raise ValueError('勾选的报警 bit 对应的 Excel NAME 列为空，无法校验')

        conn = self.db_connect()
        try:
            placeholders = ','.join(['%s'] * len(names))
            sql = f"""
                select c.STATION_NAME, a.DEVICE_NAME
                from alarm_history a
                left join dic_cad_map_info b on a.DEVICE_NAME = b.name
                inner join dic_station c on b.STATION_NO = c.STATION_NO
                where a.SYS_NO=9
                  and a.DEVICE_NAME in ({placeholders})
                  and a.station_no=%s
                  and a.RECOVER_TIME is null
            """
            with conn.cursor() as cur:
                cur.execute(sql, tuple(names) + (cfg.station_no,))
                rows = cur.fetchall()

            result_map = {}
            for row in rows:
                station_name = str(row[0]) if row[0] is not None else ''
                device_name = str(row[1])
                result_map.setdefault(device_name, set()).add(station_name)
            result_set = set(result_map.keys())
            missing = [n for n in names if n not in result_set]

            missing_map = {}
            if missing:
                mp = ','.join(['%s'] * len(missing))
                sql2 = f"""
                    select a.name, b.STATION_NAME
                    from dic_cad_map_info a
                    left join dic_station b on a.station_no = b.STATION_NO
                    where a.name in ({mp})
                """
                with conn.cursor() as cur:
                    cur.execute(sql2, tuple(missing))
                    for name, station_name in cur.fetchall():
                        name = str(name)
                        station_name = str(station_name) if station_name is not None else ''
                        missing_map.setdefault(name, set()).add(station_name)
        finally:
            conn.close()

        def fmt(name, src_map, not_found_text):
            if name in src_map:
                locs = '、'.join(sorted(s for s in src_map[name] if s)) or '未获取到 STATION_NAME'
            else:
                locs = not_found_text
            return f'{name}（位于：{locs}）'

        matched_lines = [fmt(n, result_map, '未查询到') for n in names if n in result_set]
        missing_lines = [fmt(n, missing_map, '未查询到') for n in missing]

        dlg = tk.Toplevel(self)
        dlg.title(f'{cfg.local_ip} - SQL 校验')
        dlg.geometry('760x520')
        self._center(dlg)
        ttk.Label(dlg, text=(
            f'站点：{cfg.station_no} {cfg.station_name}\n'
            f'SQL 查询返回 {len(rows)} 条，勾选报警名称 {len(names)} 个'
        )).pack(anchor='w', padx=12, pady=10)

        t = tk.Text(dlg, wrap='word')
        t.pack(fill='both', expand=True, padx=12, pady=5)
        t.insert('end',
                 '勾选的报警名称：\n' + '\n'.join(names) +
                 '\n\n数据库匹配结果（报警名称 - STATION_NAME）：\n' +
                 ('\n'.join(matched_lines) if matched_lines else '（无数据）') +
                 '\n\n缺失报警名称：\n' +
                 ('\n'.join(missing_lines) if missing_lines else '无缺失，全部匹配'))
        t.configure(state='disabled')
        ttk.Button(dlg, text='关闭', command=dlg.destroy).pack(anchor='e', padx=12, pady=10)
        self.log(f'[{cfg.local_ip}] SQL 校验：勾选 {len(names)}，查询 {len(rows)}，缺失 {len(missing)}')

    # ---------------- 报文生成与预览 ----------------

    def _fields_snapshot(self):
        return {
            'seq': self.seq.get().strip() or DEFAULT_SEQ,
            'devno': self.devno.get().strip() or DEFAULT_DEVICE,
            'crc': self.crc.get().strip() or DEFAULT_CRC,
        }

    def packet(self, cfg):
        # 只使用 cfg 上的快照与普通字段，绝不触碰 Tk 变量。
        d = cfg.excel_data
        if d is None:
            raise ValueError(f'{cfg.local_ip} 尚未加载 Excel 数据')
        snap = cfg.snapshot or {}
        fields = snap.get('fields', {})
        if snap.get('testmode') == 'sample':
            return make_code(d, False, True, set(cfg.alarm_bits), set(cfg.switch_bits), fields)
        return make_code(d, snap.get('send_mode') == 'alarm',
                         bool(snap.get('switch', True)), None, None, fields)

    def preview(self, cfg):
        try:
            d = self.ensure_data(cfg)
            fields = self._fields_snapshot()
            if self.testmode.get() == 'sample':
                raw = make_raw_code(d, False, True, set(cfg.alarm_bits), set(cfg.switch_bits), fields)
                send = make_code(d, False, True, set(cfg.alarm_bits), set(cfg.switch_bits), fields)
                title = '抽测模式：恢复报文 + 已选择报警/开关量 bit'
            else:
                is_alarm = self.send_mode.get() == 'alarm'
                use_switch = self.switch.get()
                raw = make_raw_code(d, is_alarm, use_switch, fields=fields)
                send = make_code(d, is_alarm, use_switch, fields=fields)
                title = '全量模式：' + ('报警报文' if is_alarm else '恢复报文')
        except Exception as e:
            messagebox.showerror('预览失败', str(e))
            return

        dlg = tk.Toplevel(self)
        dlg.title(f'{cfg.local_ip} - 预览报文')
        dlg.geometry('1100x760')
        self._center(dlg)
        ttk.Label(dlg, text=title).pack(anchor='w', padx=10, pady=8)

        ttk.Label(dlg, text='原始报文（保留换行）').pack(anchor='w', padx=10)
        top = tk.Text(dlg, wrap='none', height=24)
        top.pack(fill='both', expand=True, padx=10, pady=(4, 8))
        top.insert('1.0', raw)
        top.configure(state='disabled')

        bar = ttk.Frame(dlg)
        bar.pack(fill='x', padx=10, pady=(0, 6))
        ttk.Button(bar, text='复制原始报文',
                   command=lambda: self._copy(dlg, raw)).pack(side='left')
        ttk.Button(bar, text='复制 HEX',
                   command=lambda: self._copy(dlg, send)).pack(side='left', padx=6)

        ttk.Label(dlg, text='实际发送 HEX').pack(anchor='w', padx=10)
        bottom = tk.Text(dlg, wrap='word', height=8)
        bottom.pack(fill='both', expand=True, padx=10, pady=(4, 10))
        bottom.insert('1.0', send)
        bottom.configure(state='disabled')

    @staticmethod
    def _copy(dlg, text):
        dlg.clipboard_clear()
        dlg.clipboard_append(text)

    # ---------------- 发送控制 ----------------

    def _check_local_ips(self, ips):
        bad = []
        for ip in ips:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                s.bind((ip, 0))
            except OSError as exc:
                bad.append((ip, str(exc)))
            finally:
                s.close()
        return bad

    def start_send(self):
        if self.running:
            return
        try:
            dest = self.dest.get().strip()
            self.ip_int(dest)
            port = int(self.port.get())
            interval = float(self.interval.get())
            if not 1 <= port <= 65535:
                raise ValueError('端口需在 1~65535 之间')
            if not interval > 0:
                raise ValueError('发送间隔必须大于 0')
            active = [c for c in self.rows if c.enabled]
            if not active:
                raise ValueError('请至少启用一条连接')
        except Exception as e:
            messagebox.showerror('参数错误', str(e))
            return

        bad = self._check_local_ips([c.local_ip for c in active])
        if bad:
            detail = '\n'.join(f'{ip}：{err}' for ip, err in bad[:10])
            messagebox.showerror('本机 IP 不可用',
                                 f'以下本机 IP 无法绑定，请检查是否已配置在本机：\n{detail}')
            return

        fields = self._fields_snapshot()
        snap = {
            'testmode': self.testmode.get(),
            'send_mode': self.send_mode.get(),
            'switch': self.switch.get(),
            'sheet': self.sheet.get().strip() or DEFAULT_SHEET,
            'fields': fields,
        }
        try:
            for c in active:
                self.ensure_data(c)
                d = c.excel_data
                if not d.get('max_bit_index'):
                    raise ValueError(f'{c.local_ip} 的 Excel 未解析出有效位号')
                if snap['testmode'] == 'sample':
                    if not c.bits_initialized:
                        raise ValueError(f'{c.local_ip} 尚未在抽测模式中勾选并保存 bit')
                    if not c.alarm_bits and not c.switch_bits:
                        raise ValueError(f'{c.local_ip} 抽测模式至少选择一个 bit')
        except Exception as e:
            messagebox.showerror('启动失败', str(e))
            return

        self.stop_event.clear()
        self.running = True
        self._stopping = False
        bar = threading.Barrier(len(active))
        self.workers = []
        for c in active:
            c.sent_count = 0
            c.snapshot = dict(snap)
            w = Worker(c, dest, port, self.stop_event, bar, self.packet,
                       interval, self.log, self.status_update)
            c.thread = threading.Thread(target=w.run, name='CIMU-' + c.local_ip, daemon=True)
            self.workers.append(w)
        for w in self.workers:
            w.cfg.thread.start()

        self.startb.configure(state='disabled')
        self.stopb.configure(state='normal')
        self.status.set(f'运行中：{len(active)} 条')
        self.log(f'所有启用连接并发启动，间隔 {interval}s')

    def stop_send(self):
        if not self.running or self._stopping:
            return
        self._stopping = True
        self.stop_event.set()
        self.status.set('正在停止…')
        for c in self.rows:
            for s in (c.client, c.server):
                if s:
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                    try:
                        s.close()
                    except OSError:
                        pass
        threading.Thread(target=self._join_watch, daemon=True).start()

    def _join_watch(self):
        deadline = time.time() + 5
        for w in self.workers:
            if w.cfg.thread:
                w.cfg.thread.join(max(0, deadline - time.time()))
        try:
            self.after(0, self._stopped)
        except tk.TclError:
            pass

    def _stopped(self):
        self.running = False
        self._stopping = False
        self.startb.configure(state='normal')
        self.stopb.configure(state='disabled')
        self.status.set('已停止')
        for i, c in enumerate(self.rows):
            if i < len(self.widgets):
                self.widgets[i]['count'].configure(text=str(c.sent_count))
        self.log('所有发送线程已停止')

    def close_app(self):
        self.save_settings()
        if self.running:
            self.stop_send()
            self._wait_destroy(0)
        else:
            try:
                self.destroy()
            except tk.TclError:
                pass

    def _wait_destroy(self, n):
        if not self.running or n > 100:
            try:
                self.destroy()
            except tk.TclError:
                pass
            return
        self.after(50, lambda: self._wait_destroy(n + 1))


if __name__ == '__main__':
    App().mainloop()
