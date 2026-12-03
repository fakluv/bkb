# -*- coding: utf-8 -*-
"""
PowerDH 点表处理工具
勾选控制报文数据内容（告警置位 / 模拟量赋值），报文结构始终全量
"""

import os
import re
import math
import time
import random
import struct
import threading
import traceback
import sys
import queue
import socket
import difflib
import tkinter as tk
from tkinter import *
from tkinter import ttk
from tkinter import filedialog, scrolledtext, messagebox

# chardet 只用于给编码探测提供“提示”，真正解码还有 gb18030/gbk/big5 兜底，
# 所以做成可选依赖：打包时漏了它也不会一启动就 ModuleNotFoundError。
try:
    import chardet
    CHARDET_AVAILABLE = True
except ImportError:
    chardet = None
    CHARDET_AVAILABLE = False

try:
    import pymysql
    PYMYSQL_AVAILABLE = True
except ImportError:
    pymysql = None
    PYMYSQL_AVAILABLE = False


class _NullStream:
    """PyInstaller --windowed 下没有控制台，sys.stdout/stderr 为 None。

    此时任何 print() 或 traceback.print_exc() 都会抛 AttributeError，
    先塞一个空流兜住，避免“窗口都没出来就退出”。
    """

    def write(self, *_):
        pass

    def flush(self):
        pass

    def isatty(self):
        return False


if sys.stdout is None:
    sys.stdout = _NullStream()
if sys.stderr is None:
    sys.stderr = _NullStream()


# ============================================================
# 一、公共工具类
# ============================================================
# CRC32/MPEG-2 查表（多项式 0x04C11DB7，初值 0，输入输出均不反转）。
# 原实现是逐位循环，大帧（几千字节）每秒算两次会明显占 CPU，这里改查表。
def _build_crc32_table(poly=0x04C11DB7):
    table = []
    for i in range(256):
        crc = i << 24
        for _ in range(8):
            crc = ((crc << 1) ^ poly) if crc & 0x80000000 else (crc << 1)
            crc &= 0xFFFFFFFF
        table.append(crc)
    return tuple(table)


_CRC32_TABLE = _build_crc32_table()

# 一次性告警去重：同一类问题只在日志里提示一次，避免循环发送时刷屏。
_WARNED = set()


def _warn_once(key, msg):
    if key in _WARNED:
        return
    if len(_WARNED) > 500:
        _WARNED.clear()
    _WARNED.add(key)
    print(msg)


class PublicFunc:
    def crc32_ccitt(self, data: bytes) -> int:
        crc = 0x00000000
        for byte in data:
            crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC32_TABLE[((crc >> 24) ^ byte) & 0xFF]
        return crc

    def _build_time_hex(self, old_time_hex, ori_time):
        """按占位符长度生成时间字段；占位符里带 R 表示按字节反序。"""
        stamp_time = time.localtime(ori_time)
        part_time = ''.join(self.fix_str(hex(stamp_time[i])[2:]) for i in (1, 2, 3, 4, 5))
        isreverse = 'R' in old_time_hex.upper()
        time_len = len(old_time_hex.upper().replace('R', ''))

        if time_len == 8:
            hex_time = hex(int(ori_time))[2:]
            if isreverse:
                hex_time = self.str_reverse(hex_time)
        elif time_len == 12:
            time_year = self.fix_str(hex(stamp_time[0] - 2000)[2:])
            hex_time = time_year + part_time
            if isreverse:
                hex_time = self.str_reverse(hex_time)
        elif time_len in (14, 18):
            time_year = self.fix_str(hex(stamp_time[0])[2:], 4)
            if isreverse:
                time_year = self.str_reverse(time_year)
            hex_time = time_year + part_time
            if time_len == 18:
                ms_int = int(str(ori_time - int(ori_time))[2:5])
                ms_hex = self.fix_str(hex(ms_int)[2:], 4)
                if isreverse:
                    ms_hex = self.str_reverse(ms_hex)
                hex_time += ms_hex
        else:
            hex_time = hex(int(ori_time))[2:]
            if isreverse:
                hex_time = self.str_reverse(hex_time)
        return hex_time

    def deal_data(self, data, fix_hour=0, israndomtime=False, isformat=True,
                  time_type=1, return_data_type=1):
        """把带占位符的报文模板变成真实十六进制。

        支持：`#...#` 注释、`[...]` 时间戳、`{...}` / `<...>` 帧边界（用于自动算长度）、
        `(...)` 帧长度占位符（写几个 hex 字符就占几个字节，含 R 表示反序）、末尾 4 字节 CRC。
        """
        return_time = []
        text = data if isinstance(data, str) else data.decode('utf-8')
        text = re.sub(r'#.*?#', '', text, flags=re.S)
        text = text.replace('\n', '').replace('\t', '').replace(' ', '').upper()
        text = (text.replace('（', '(').replace('）', ')')
                    .replace('｛', '{').replace('｝', '}')
                    .replace('＜', '<').replace('＞', '>'))

        # 1) 时间戳占位符：一条报文里允许出现多次
        while True:
            match = re.search(r'\[([^\]]*)\]', text)
            if not match:
                break
            old_time_hex = match.group(1)
            if time_type == 1:
                hour = random.randint(0, 30 * 24) if israndomtime else fix_hour
                ori_time = int(time.time()) - hour * 3600
            else:
                ori_time = time.time()
            hex_time = self._build_time_hex(old_time_hex, ori_time)
            return_time.append(int(ori_time))
            text = text[:match.start()] + hex_time + text[match.end():]

        # 2) 帧边界：只取第一个，用于自动计算帧长度（原实现混用 data3/data4，两边都不一致）
        frame_len_int = 0
        for left, right in (('{', '}'), ('<', '>')):
            match = re.search(re.escape(left) + r'(.*?)' + re.escape(right), text, re.S)
            if not match:
                continue
            frame_clean = re.sub(r'\([^()]*\)', '', match.group(1))
            frame_len_int = len(frame_clean) // 2
            text = text[:match.start()] + match.group(1) + text[match.end():]
            break

        # 3) 帧长度占位符 (...)
        match = re.search(r'\(([^()]*)\)', text)
        if match:
            spec = match.group(1)
            clean_spec = spec.replace('R', '')
            if frame_len_int and clean_spec:
                len_hex = self.int_to_hex(frame_len_int, max(2, len(clean_spec)))
                if 'R' in spec:
                    len_hex = self.str_reverse(len_hex)
                text = text[:match.start()] + len_hex + text[match.end():]
            else:
                text = text[:match.start()] + text[match.end():]

        # 时间占位符替换会引入小写 hex，帧长度也可能来自小写表，这里统一大写后再取 hex
        text = text.upper()
        hex_clean = re.sub(r'[^0-9A-F]', '', text)
        if not hex_clean:
            raise ValueError('报文模板里没有有效十六进制内容')
        if len(hex_clean) % 2:
            raise ValueError(f'报文十六进制长度为奇数（{len(hex_clean)}），无法组帧')
        if len(hex_clean) >= 16:
            raw_bytes = bytes.fromhex(hex_clean)
            # 前 3 字节（aa + 帧长度）不参与校验，末尾 4 字节是 CRC 占位
            crc_val = self.crc32_ccitt(raw_bytes[3:-4])
            hex_clean = hex_clean[:-8] + crc_val.to_bytes(4, 'big').hex().upper()

        return_data = self.data_format(hex_clean) if isformat else hex_clean
        time_val = return_time[0] if return_time else 0
        return return_data if return_data_type == 1 else (return_data, time_val)

    def data_format(self, data, num=2):
        num = int(num)
        result = ''
        data = data.replace(" ", "")
        for i in range(0, len(data), num):
            result += data[i:i + num] + ' '
        return result.upper().strip()

    def fix_str(self, data, num=2, ishead=True, fix_char='0'):
        str_len = len(data)
        if str_len < num:
            pad = fix_char * (num - str_len)
            data = pad + data if ishead else data + pad
        return data

    def str_reverse(self, data, num=2):
        data = data.replace(' ', '')
        parts = [data[i * num: (i + 1) * num] for i in range(int(len(data) / num))]
        return ''.join(reversed(parts))

    def int_to_hex(self, data, num=2):
        data = int(data)
        hex_str = hex(data)[2:]
        if len(hex_str) > num:
            num = math.ceil(len(hex_str) / 2) * 2
        return self.fix_str(hex_str, num).upper()

    def int_to_bin(self, data, num=8):
        bin_str = bin(data)[2:]
        if len(bin_str) > num:
            num = math.ceil(len(bin_str) / 8) * 8
        return self.fix_str(bin_str, num)

    def float_to_hex(self, f):
        # 这两个分支都必须返回 4 字节（8 个 hex 字符）。原实现 0.0 会返回 '0'，
        # 经 str_reverse 后直接变成空串，导致每个 0 值模拟量少 4 字节、整帧错位
        # （“模拟量为0”勾选或未勾选点位时必然触发）。
        if '.' in str(f):
            val = struct.unpack('<I', struct.pack('<f', float(f)))[0]
            return self.fix_str(hex(val)[2:], 8)
        else:
            f_int = int(f)
            f_hex = self.int_to_hex(abs(f_int), 8)
            if f_int >= 0:
                return f_hex
            byte_num = int(len(f_hex) / 2)
            boundary = int('80' + '00' * (byte_num - 1), 16)
            real_val = float(f) + boundary
            bin_str = '1' + self.int_to_bin(int(real_val))[1:]
            return self.int_to_hex(int(bin_str, 2), 8)

    def decode_text_file(self, file_path):
        """尽量可靠地识别常见点表编码；优先处理 BOM 和 UTF-8。"""
        with open(file_path, 'rb') as f:
            raw = f.read()
        if not raw:
            return ''
        # BOM 必须优先处理，特别是 UTF-16 导出的点表。
        if raw.startswith(b'\xef\xbb\xbf'):
            return raw.decode('utf-8-sig')
        if raw.startswith((b'\xff\xfe', b'\xfe\xff')):
            return raw.decode('utf-16')

        # UTF-8 严格解码成功时优先采用，避免 UTF-8 中文被 GBK“成功但错误”地解码。
        try:
            return raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            pass

        # chardet 只是“提示”，缺失时直接走下面的 gb18030/gbk/big5 兜底链
        detected = {}
        if CHARDET_AVAILABLE:
            try:
                detected = chardet.detect(raw) or {}
            except Exception:
                detected = {}
        enc = detected.get('encoding')
        confidence = float(detected.get('confidence') or 0)
        candidates = []
        if enc and confidence >= 0.75 and not any(x in enc.lower() for x in ('1252', 'latin', 'ascii')):
            candidates.append(enc)
        # GB18030 是 GBK/GB2312 的超集，适合中文 Windows 点表。
        candidates.extend(['gb18030', 'gbk', 'gb2312', 'big5'])
        if enc and confidence >= 0.60:
            candidates.append(enc)
        tried = set()
        for encoding in candidates:
            key = encoding.lower().replace('-', '').replace('_', '')
            if key in tried:
                continue
            tried.add(key)
            try:
                text = raw.decode(encoding)
                # 解码结果中出现大量替换字符或 NUL，通常代表编码判断错误。
                if text.count('\ufffd') or ('\x00' in text and not encoding.lower().startswith('utf-16')):
                    continue
                return text
            except (UnicodeDecodeError, LookupError):
                continue
        raise UnicodeError(f'无法可靠识别文件编码：{file_path}；请将点表另存为 UTF-8 或 GB18030')

    def get_text_data(self, dir_path, file_name, return_type=1):
        deal_files = []
        result = []
        try:
            available = os.listdir(dir_path)
        except Exception:
            available = []
        # 优先读取文件名完全对应的单个点表，避免“东站”误把“东站备份.txt”合并进来。
        exact = [f for f in available if os.path.splitext(f)[0].casefold() == os.path.splitext(str(file_name))[0].casefold()]
        if exact:
            deal_files = sorted(exact)
        else:
            deal_files = sorted(f for f in available if str(file_name) in f)

        for file in deal_files:
            file_path = os.path.join(dir_path, file)
            try:
                text = self.decode_text_file(file_path)
                result.extend(line.rstrip('\r\n') for line in text.splitlines() if line.strip())
            except Exception as e:
                print(f"读取文件{file}失败: {e}")
        return result


# ============================================================
# 二、辅助函数
# ============================================================
def pack_alarms_to_hex(alarm_count, is_alarm):
    if alarm_count <= 0:
        return ''
    byte_num = (alarm_count + 7) // 8
    mask = (1 << alarm_count) - 1 if is_alarm else 0
    return mask.to_bytes(byte_num, 'little').hex().upper()


DECOR_CHARS = r'\-=_*~#|'


def clean_point_name(line):
    """把点表里的一行整理成点位名。

    装饰性分隔行（如 `----- 告警量 -----`）必须彻底去掉；原实现用非贪婪的
    `^---.*?---` 只会吃掉一部分，残留的 `--` 会被当成点位，导致后续告警位序整体偏移。
    """
    line = (line or '').strip()
    if not line or re.fullmatch(r'[\s' + DECOR_CHARS + r']+', line):
        return '未命名点位'
    line = re.sub(r'^\d+\s*[:：]\s*', '', line)
    # 首尾各一段装饰，中间是标题：整行丢弃
    line = re.sub(r'^[' + DECOR_CHARS + r']{2,}.*?[' + DECOR_CHARS + r']{2,}$', '', line).strip()
    line = line.split(';')[0].strip()
    line = re.sub(r'^[' + DECOR_CHARS + r']{2,}', '', line).strip()
    line = re.sub(r'[' + DECOR_CHARS + r']{2,}$', '', line).strip()
    if not line or re.fullmatch(r'[\s' + DECOR_CHARS + r']+', line):
        return '未命名点位'
    return line


def _compact(text):
    """去掉装饰符号与空格再比较，保留中文，避免中文关键词被归一化成空/半截。"""
    text = str(text or '').strip()
    text = re.sub(r'[\s\-_=*#|:：\[\]（）()&]+', '', text)
    return text.casefold()


def find_section_index(lines, keyword):
    """按分区标题定位行号。

    原实现用 `[^A-Za-z0-9]` 归一化，会把 `PMS_输出端子表` 压成 `PMS`，
    从而匹配到任意“只剩 PMS 三个字母”的行，导致分区边界错位。
    """
    keyword_key = _compact(keyword)
    if not keyword_key:
        return -1
    lines = lines or []
    for i, line in enumerate(lines):
        if _compact(line) == keyword_key:
            return i
    # 标题行可能带后缀（如 “PMS_输出端子表(共12个)”），退化为包含匹配
    for i, line in enumerate(lines):
        if keyword_key in _compact(line):
            return i
    return -1


def find_title_index(module_data, keyword):
    for idx, line in enumerate(module_data):
        cleaned = re.sub(r'[-\s]+', '', line).strip()
        if cleaned == keyword or keyword in cleaned:
            return idx
    return -1


def detect_protocol_from_lines(files_data):
    for line in files_data or []:
        if '[' in line and ']' in line:
            match = re.search(r'\[(.*?)\]', line)
            if match and 'BAT' in match.group(1).upper():
                return 'DH2'
        if 'BAT-' in line.upper() or 'BAT1' in line.upper():
            return 'DH2'
    return 'DH1'


# ============================================================
# 三、结构化解析
# ============================================================
def parse_modules(module_data):
    type_count = 0
    modules = []
    current = None
    flags = {'analog': False, 'state': False, 'alarm': False}

    for line in module_data:
        line_strip = line.strip()

        if 'PWR_MODULE_TYPE_NUM' in line_strip.replace(' ', '').upper():
            try:
                type_count = int(line_strip.split('=')[1].strip())
            except Exception:
                type_count = 0
            continue

        if '[' in line_strip and ']' in line_strip and '模块个数' in line_strip:
            try:
                name = line_strip.split('[')[1].split(']')[0]
                m_count = int(line_strip.split('=')[1])
                current = {
                    'name': name, 'count': m_count,
                    'analog': [], 'state': [], 'alarm': []
                }
                modules.append(current)
                flags = {'analog': False, 'state': False, 'alarm': False}
            except Exception:
                pass
            continue

        if 'Module_Analog' in line_strip:
            flags = {'analog': True, 'state': False, 'alarm': False}
            continue
        if 'Module_State' in line_strip:
            flags = {'analog': False, 'state': True, 'alarm': False}
            continue
        if 'Module_Alarm' in line_strip:
            flags = {'analog': False, 'state': False, 'alarm': True}
            continue

        if current:
            point_name = clean_point_name(line_strip)
            if not point_name or point_name == '未命名点位':
                continue
            if flags['analog']:
                current['analog'].append(point_name)
            if flags['state']:
                current['state'].append(point_name)
            if flags['alarm']:
                current['alarm'].append(point_name)

    return type_count, modules


def parse_power_data(files_data):
    result = {
        'input_analog': [], 'state': [], 'alarm': [], 'output_analog': [],
        'modules': [], 'module_type_count': 0,
        'section_indices': {}, 'has_ups_section': False
    }

    ups_section_idx = find_section_index(files_data, 'UPS&BAT_Info')
    if ups_section_idx == -1:
        ups_section_idx = len(files_data)
    else:
        result['has_ups_section'] = True

    power_data = files_data[:ups_section_idx]

    input_analog_idx = find_section_index(power_data, 'PMS_INPUT_ANALOG')
    state_idx = find_section_index(power_data, 'PMS_SWITCH_STATE')

    idx_input_alarm = find_section_index(power_data, 'PMS_INPUT_ALARM')
    idx_alarm = find_section_index(power_data, 'PMS_ALARM')
    if idx_input_alarm != -1 and idx_alarm != -1:
        alarm_idx = min(idx_input_alarm, idx_alarm)
    else:
        alarm_idx = idx_input_alarm if idx_input_alarm != -1 else idx_alarm

    out_term_idx = find_section_index(power_data, 'PMS_输出端子表')
    output_analog_idx = find_section_index(power_data, 'PMS_OUTPUT_ANALOG')
    module_info_idx = find_section_index(power_data, 'PMS_Module_Info')

    result['section_indices'] = {
        'PMS_INPUT_ANALOG': input_analog_idx,
        'PMS_SWITCH_STATE': state_idx,
        'PMS_ALARM': alarm_idx,
        'PMS_输出端子表': out_term_idx,
        'PMS_OUTPUT_ANALOG': output_analog_idx,
        'PMS_Module_Info': module_info_idx,
        'UPS&BAT_Info': ups_section_idx if ups_section_idx != len(files_data) else -1,
    }

    # 分区缺失会让对应点位静默变成 0，这里必须提示出来，不能让它当成“正常”。
    for section_name, idx in (('PMS_INPUT_ANALOG', input_analog_idx),
                              ('PMS_SWITCH_STATE', state_idx),
                              ('PMS_ALARM', alarm_idx)):
        if idx == -1:
            _warn_once(f'section|{section_name}',
                       f"警告：点表中未找到分区 [{section_name}]，该分区点位将按 0 个生成，请核对点表标题")

    def extract_points(start_idx, end_idx):
        if start_idx == -1 or end_idx == -1 or start_idx >= end_idx:
            return []
        points = []
        skip_titles = [
            'PMS_INPUT_ANALOG', 'PMS_SWITCH_STATE', 'PMS_ALARM', 'PMS_INPUT_ALARM',
            'PMS_OUTPUT_ANALOG', 'PMS_MODULE_INFO', 'PMS_输出端子表', 'UPS&BAT_INFO'
        ]
        for line in power_data[start_idx + 1:end_idx]:
            raw_line = line.strip()
            if raw_line.startswith('-----') and any(
                    kw.upper() in raw_line.upper() for kw in skip_titles):
                continue
            name = clean_point_name(line)
            if not name or name == '未命名点位':
                continue
            points.append(name)
        return points

    result['input_analog'] = extract_points(input_analog_idx, state_idx)
    result['state'] = extract_points(state_idx, alarm_idx)

    alarm_end_idx = out_term_idx if out_term_idx != -1 else output_analog_idx
    if alarm_end_idx == -1:
        alarm_end_idx = len(power_data)
    result['alarm'] = extract_points(alarm_idx, alarm_end_idx)

    output_end_idx = module_info_idx if module_info_idx != -1 else len(power_data)
    result['output_analog'] = extract_points(output_analog_idx, output_end_idx)

    module_data = power_data[module_info_idx + 1:] if module_info_idx != -1 else []
    type_count, modules = parse_modules(module_data)
    result['modules'] = modules
    result['module_type_count'] = type_count

    return result


def collect_ups_bat_modules(files):
    """UPS/BAT 设备的唯一识别入口（界面展示与报文生成共用）。

    原实现有两套规则：展示侧把任何含 BAT 的方括号行都当设备（[UPS&BAT_Info]
    分区标题因此变成一个假 BAT 设备），生成侧用 'BAT1' 子串找起点（BAT10/BAT11
    也会命中）。两边键对不上时，勾选会静默变成 0，所以这里必须只用一套。
    """
    section_idx = find_section_index(files, 'UPS&BAT_Info')
    section = files[section_idx + 1:] if section_idx != -1 else list(files or [])

    starts = []
    for i, line in enumerate(section):
        if '[' not in line or ']' not in line:
            continue
        content = line.split('[')[1].split(']')[0].strip()
        upper = content.upper()
        if not content or upper == 'UPS&BAT_INFO':
            continue
        if 'BAT' in upper:
            starts.append((i, 'bat', content))
        elif 'UPS' in upper:
            starts.append((i, 'ups', content))

    modules = []
    for idx, (start, kind, name) in enumerate(starts):
        end = starts[idx + 1][0] if idx + 1 < len(starts) else len(section)
        block = section[start:end]
        analog_idx = find_title_index(block, '模拟量')
        alarm_idx = find_title_index(block, '告警量')
        if analog_idx == -1 or alarm_idx == -1:
            _warn_once(f'upsbat|{kind}|{name}',
                       f"警告：{kind.upper()} 设备 [{name}] 未找到“模拟量/告警量”标题，已跳过")
            continue
        analog_names = [clean_point_name(l) for l in block[analog_idx + 1:alarm_idx]]
        alarm_names = [clean_point_name(l) for l in block[alarm_idx + 1:]]
        modules.append({
            'kind': kind,
            'name': name,
            'analog': [n for n in analog_names if n and n != '未命名点位'],
            'alarm': [n for n in alarm_names if n and n != '未命名点位'],
        })
    return modules


def parse_ups_bat_data(files):
    result = {'ups': [], 'bat': []}
    for mod in collect_ups_bat_modules(files):
        result[mod['kind']].append({
            'name': mod['name'], 'analog': mod['analog'], 'alarm': mod['alarm']})
    return result


# ============================================================
# 三-2、汇总（按实例展开）
# ============================================================
def _expand_module_instances(mod, points_key):
    count = mod.get('count', 1)
    points = mod.get(points_key, [])
    out = []
    if count <= 1:
        src = f"模块-{mod['name']}"
        prefix = mod['name']
        for pt in points:
            out.append((src, f"{prefix}{pt}"))
    else:
        for inst in range(1, count + 1):
            inst_name = f"{mod['name']}-{inst}"
            src = f"模块-{inst_name}"
            for pt in points:
                out.append((src, f"{inst_name}{pt}"))
    return out


def collect_all_analogs(power_result, ups_bat_result):
    items = []
    for pt in power_result['input_analog']:
        items.append(('电源屏-输入模拟量', pt))
    for pt in power_result['output_analog']:
        items.append(('电源屏-输出模拟量', pt))
    for mod in power_result['modules']:
        items.extend(_expand_module_instances(mod, 'analog'))
    for ups in ups_bat_result['ups']:
        for pt in ups['analog']:
            items.append((f"UPS-{ups['name']}", pt))
    for bat in ups_bat_result['bat']:
        for pt in bat['analog']:
            items.append((f"BAT-{bat['name']}", pt))
    return items


def collect_all_alarms(power_result, ups_bat_result):
    items = []
    for pt in power_result['alarm']:
        items.append(('电源屏-输入告警', pt))
    for mod in power_result['modules']:
        items.extend(_expand_module_instances(mod, 'alarm'))
    for ups in ups_bat_result['ups']:
        for pt in ups['alarm']:
            items.append((f"UPS-{ups['name']}", pt))
    for bat in ups_bat_result['bat']:
        for pt in bat['alarm']:
            items.append((f"BAT-{bat['name']}", pt))
    return items


# ============================================================
# 四、报文生成（支持勾选控制数据内容）
# ============================================================
def _stable_rand(seed, key):
    """同一 seed + 点位键恒定产生同一随机值，保证“预览值 == 发送值”。"""
    if seed is None:
        return random
    return random.Random(f"{seed}|{key}")


def get_analog_value_int(analog_name, zero_analog=False):
    if zero_analog:
        return 0
    return random.randint(0, 500 * 100)


def get_analog_code(analog_data, is_use_analog, func, data_type=1, ex_info='',
                    zero_analog=False, checked_keys=None, source_label='',
                    point_prefix='', value_seed=None):
    """
    checked_keys=None  → 全量随机（原行为）
    checked_keys=set   → 勾选的点赋随机值，未勾选的置 0
    zero_analog=True   → 优先级最高，全部置 0
    value_seed 给定 时，同一 key 每次生成同一个值，避免勾选一个点就让整表数值变化。
    """
    count = len(analog_data)
    count_hex = func.int_to_hex(count, 4)
    type_name = {1: '输入', 2: '输出'}.get(data_type, '模块输出')

    value_str = ''
    for i in range(count):
        name = analog_data[i]
        full_name = point_prefix + name if point_prefix else name
        key = f"{source_label}|{full_name}"

        if zero_analog:
            val_int = 0
        elif checked_keys is None or key in checked_keys:
            rnd = _stable_rand(value_seed, key)
            if '电压' in name:
                val_int = rnd.randint(0, 500 * 100)
            else:
                val_int = rnd.randint(0, 4000)
        else:
            val_int = 0

        value_str += func.int_to_hex(val_int, 4) + ' '
        if i != 0 and (i + 1) % 10 == 0:
            value_str += '\n'

    code = f'{count_hex} #{type_name}模拟量个数 {count}个#\n{value_str}'
    return code.replace(' ', '').strip('\n')


def get_state_code(state_data, is_use_state, func, ex_info='', value_seed=None):
    count = len(state_data)
    count_hex = func.int_to_hex(count, 4)
    value_str = ''
    for i in range(count):
        rnd = _stable_rand(value_seed, f"状态|{state_data[i]}|{i}")
        value_str += f'0{rnd.randint(0, 1)} '
    code = f'{count_hex} #开关状态量个数 {count}个#\n{value_str}'
    return code.replace(' ', '').strip('\n')


def get_alarm_code(alarm_data, is_use_alarm, is_alarm, func, data_type=1,
                   ex_info='', protocol='DH2', checked_keys=None,
                   source_label='', point_prefix=''):
    """
    checked_keys=None  → 原行为（is_alarm=True 全 FF/全1；False 全 00/全0）
    checked_keys=set   → 勾选的告警置 1，未勾选置 0
    """
    count = len(alarm_data)
    count_hex = func.int_to_hex(count, 4)
    type_name = '输入输出' if data_type == 1 else '模块'

    if checked_keys is None:
        # 原行为
        if protocol == 'DH1':
            value_str = pack_alarms_to_hex(count, is_alarm)
        else:
            byte_num = math.ceil(count / 8) if count > 0 else 0
            value_str = ''
            for _ in range(byte_num):
                value_str += 'FF ' if is_alarm else '00 '
            value_str = value_str.strip()
    else:
        # 按勾选构造位图（bit order: 点位 i → 字节 i//8 的第 i%8 位）
        byte_num = math.ceil(count / 8) if count > 0 else 0
        packed = bytearray(byte_num)
        for i, name in enumerate(alarm_data):
            full_name = point_prefix + name if point_prefix else name
            key = f"{source_label}|{full_name}"
            # 勾选点位表示本次处理的目标点；全局“报警/恢复”决定其置位或清零。
            # 未勾选点位保持正常（0），避免随机抽取和全局处理选项互相覆盖。
            if key in checked_keys and is_alarm:
                packed[i // 8] |= (1 << (i % 8))
        value_str = ' '.join(f"{b:02X}" for b in packed)

    code = f'{count_hex} #{type_name}告警个数 {count}个#\n{value_str}'
    return code.replace(' ', '').strip('\n')


def get_module_code(modules, module_type_count, name_code_map, is_use_analog,
                    is_use_state, is_use_alarm, is_alarm, func, protocol='DH2',
                    zero_analog=False, analog_checked_keys=None,
                    alarm_checked_keys=None, value_seed=None):
    """modules 直接使用 parse_power_data() 的解析结果，避免第二套解析规则与展示不一致。"""
    type_count = module_type_count
    all_code = f'{func.int_to_hex(type_count)} #模块类型总数{type_count}#'

    for idx, info in enumerate(modules, 1):
        name = info['name']
        count = int(info.get('count') or 1)
        m_code = name_code_map.get(name.upper())
        if m_code is None:
            _warn_once(f'module_code|{name.upper()}',
                       f"警告：模块类型 {name} 不在类型码映射表中，已按 00 生成，请补充 module_name_code")
            m_code = '00'

        value_code = ''
        for i in range(count):
            inst_name = f"{name}-{i + 1}" if count > 1 else name
            src = f"模块-{inst_name}"
            idx_hex = func.int_to_hex(i + 1)

            a_code = get_analog_code(
                info['analog'], is_use_analog, func, 3, '', zero_analog,
                checked_keys=analog_checked_keys,
                source_label=src, point_prefix=inst_name, value_seed=value_seed)
            s_code = get_state_code(info['state'], is_use_state, func, value_seed=value_seed)
            al_code = get_alarm_code(
                info['alarm'], is_use_alarm, is_alarm, func, 2, '', protocol,
                checked_keys=alarm_checked_keys,
                source_label=src, point_prefix=inst_name)

            block = f'{idx_hex} #模块{name}序号{idx}-{i + 1}#\n{a_code}\n{s_code}\n{al_code}'
            value_code += '\n' + block.replace(' ', '').strip('\n')

        part_code = (f'{m_code} #类型{idx}的模块{name}类型码#\n'
                     f'{func.int_to_hex(count)} #类型{idx}的模块数量{count}#\n{value_code}')
        all_code += '\n' + part_code.replace(' ', '').strip('\n')

    return all_code


MODULE_NAME_CODE = {
    'TH1': '00', 'TC1': '01', 'TE1': '04', 'TE2': '05', 'TE3': '07',
    'DHXDD1': '08', 'DHXDD2': '09', 'DHXDE': '0A', 'DHXDF2': '0C',
    'DHXDF3': '0D', 'DHXDH4': '15', 'TU1': '16', 'SC1': '20', 'SD1': '21',
    'SD2': '22', 'SD3': '23', 'SE1': '24', 'SE2': '25', 'SE3': '26',
    'SE4': '27', 'SE5': '28', 'SH1': '29', 'SF1': '2a', 'SF2': '2b',
    'SF3': '2c', 'SC2': '2d', 'SW1': '2e', 'SD4': '2f', 'SD5': '30',
    'SE6': '31', 'SD7': '32', 'SC3': '33', 'HD11010(20)': '34', 'TH5': '0F'
}


def get_powerdh_code(file_path, file_name, is_use_analog, is_use_state,
                     is_use_alarm, is_alarm, func, station_index=1, sn=1,
                     protocol='DH2', zero_analog=False,
                     analog_checked_keys=None, alarm_checked_keys=None,
                     files_data=None, value_seed=None):
    """生成电源屏报文（Message Type 0x30）。

    files_data 由调用方传入已解析好的行时不再重复读盘，保证界面展示与报文完全同源。
    """
    lines = files_data if files_data is not None else func.get_text_data(file_path, file_name)
    if not lines:
        raise ValueError(f'点表无有效数据，无法生成电源屏报文：{file_path}/{file_name}')

    parsed = parse_power_data(lines)

    input_code = get_analog_code(
        parsed['input_analog'], is_use_analog, func, 1, zero_analog=zero_analog,
        checked_keys=analog_checked_keys,
        source_label='电源屏-输入模拟量', point_prefix='', value_seed=value_seed)
    state_code = get_state_code(parsed['state'], is_use_state, func, value_seed=value_seed)
    alarm_code = get_alarm_code(
        parsed['alarm'], is_use_alarm, is_alarm, func, 1, '', protocol,
        checked_keys=alarm_checked_keys,
        source_label='电源屏-输入告警', point_prefix='')
    output_code = get_analog_code(
        parsed['output_analog'], is_use_analog, func, 2, zero_analog=zero_analog,
        checked_keys=analog_checked_keys,
        source_label='电源屏-输出模拟量', point_prefix='', value_seed=value_seed)
    module_code = get_module_code(
        parsed['modules'], parsed['module_type_count'], MODULE_NAME_CODE,
        is_use_analog, is_use_state, is_use_alarm, is_alarm, func,
        protocol, zero_analog,
        analog_checked_keys=analog_checked_keys,
        alarm_checked_keys=alarm_checked_keys, value_seed=value_seed)

    return f'''
        aa #帧开始标志#
        (01 f1) #帧长度#
        {{30 #Message Type#
        [5e426a31] #时间戳#
        {func.int_to_hex(station_index, 2)} #站点编号#
        {func.int_to_hex(sn, 8)} #报文序列号#
        {input_code}
        {state_code}
        {alarm_code}
        {output_code}
        {module_code}
        55 #结束标识#
        64a4aca2 #CRC校验#}}
    '''


def _build_dh2_ups_bat_data(modules, is_alarm, is_use_alarm, is_use_analog, func,
                            zero_analog=False,
                            analog_checked_keys=None, alarm_checked_keys=None,
                            value_seed=None):
    """按 collect_ups_bat_modules() 的结果生成 UPS/BAT 模块数据块。"""

    def build(kind, kind_prefix):
        code = ''
        count = 0
        for mod in [m for m in modules if m['kind'] == kind]:
            src = f"{kind_prefix}-{mod['name']}"
            analog_names = mod['analog']
            alarm_names = mod['alarm']
            analog_num = len(analog_names)
            alarm_num = len(alarm_names)

            module_no = func.int_to_hex(count + 1)
            single_code = f'\n            {module_no} \n            '
            single_code += f'{func.int_to_hex(analog_num, 4)} \n            '

            # 模拟量
            for name in analog_names:
                key = f"{src}|{name}"
                if zero_analog:
                    val = 0.0
                elif analog_checked_keys is None or key in analog_checked_keys:
                    val = round(_stable_rand(value_seed, key).uniform(0, 50), 2)
                else:
                    val = 0.0
                single_code += f'{func.str_reverse(func.float_to_hex(val))} '

            single_code += f'\n            {func.int_to_hex(alarm_num, 4)} \n            '

            # 告警：勾选点位按“全局报警/恢复”置位，未勾选保持正常（与电源屏一致）
            byte_num = math.ceil(alarm_num / 8) if alarm_num > 0 else 0
            if alarm_checked_keys is None:
                single_code += ''.join('FF ' if is_alarm else '00 ' for _ in range(byte_num))
            else:
                packed = bytearray(byte_num)
                for j, name in enumerate(alarm_names):
                    if is_alarm and f"{src}|{name}" in alarm_checked_keys:
                        packed[j // 8] |= (1 << (j % 8))
                single_code += ''.join(f'{b:02X} ' for b in packed)

            code += single_code
            count += 1
        return count, code

    ups_count, ups_code = build('ups', 'UPS')
    bat_count, bat_code = build('bat', 'BAT')

    return ups_count, bat_count, ups_code, bat_code


def get_powerdh_anolog(file_path, file_name, is_alarm, is_use_alarm, is_use_analog,
                       func, station_index=1, sn=1, protocol='DH2', zero_analog=False,
                       analog_checked_keys=None, alarm_checked_keys=None,
                       files_data=None, value_seed=None):
    """生成 UPS/BAT 报文（Message Type 0x33）。"""
    lines = files_data if files_data is not None else func.get_text_data(file_path, file_name)
    if not lines:
        raise ValueError(f'点表无有效数据，无法生成 UPS/BAT 报文：{file_path}/{file_name}')

    modules = collect_ups_bat_modules(lines)

    if protocol == 'DH1':
        ups_modules = [m for m in modules if m['kind'] == 'ups']
        ups_code = ''
        for i, mod in enumerate(ups_modules):
            src = f"UPS-{mod['name']}"
            analog_names = mod['analog']
            alarm_names = mod['alarm']
            analog_num = len(analog_names)
            alarm_num = len(alarm_names)

            code = func.int_to_hex(analog_num, 4) + '\n'
            for name in analog_names:
                key = f"{src}|{name}"
                if zero_analog:
                    val = 0.0
                elif analog_checked_keys is None or key in analog_checked_keys:
                    val = round(_stable_rand(value_seed, key).uniform(0, 50), 2)
                else:
                    val = 0.0
                code += func.str_reverse(func.float_to_hex(val)) + ' '
            code += '\n' + func.int_to_hex(alarm_num, 4) + '\n'

            byte_num = math.ceil(alarm_num / 8) if alarm_num > 0 else 0
            if alarm_checked_keys is None:
                code += ''.join('FF ' if is_alarm else '00 ' for _ in range(byte_num))
            else:
                packed = bytearray(byte_num)
                for j, name in enumerate(alarm_names):
                    if is_alarm and f"{src}|{name}" in alarm_checked_keys:
                        packed[j // 8] |= (1 << (j % 8))
                code += ''.join(f'{b:02X} ' for b in packed)

            ups_code += f'{func.int_to_hex(i + 1, 2)} #UPS{i + 1}序号#\n{code}\n'

        return (f'AA (0000) <33 [00000000] {func.int_to_hex(station_index, 2)} '
                f'{func.int_to_hex(sn, 8)} {func.int_to_hex(len(ups_modules), 2)} '
                f'{ups_code} 55 00000000>')

    ups_count, bat_count, ups_code, bat_code = _build_dh2_ups_bat_data(
        modules, is_alarm, is_use_alarm, is_use_analog, func, zero_analog,
        analog_checked_keys=analog_checked_keys,
        alarm_checked_keys=alarm_checked_keys, value_seed=value_seed)

    return (f'AA (01 C2) <33 [5C B4 79 D7] {func.int_to_hex(station_index, 2)} '
            f'{func.int_to_hex(sn, 8)} {func.int_to_hex(ups_count, 2)} '
            f'{func.int_to_hex(bat_count, 2)} {ups_code} {bat_code} 55 00000000>')


# ============================================================
# 四-2、报文解析（上面生成逻辑的逆向解码）
# ============================================================
class _ByteCursor:
    """按字节顺序读报文，越界时给出能看懂的提示。"""

    def __init__(self, data):
        self.data = data
        self.pos = 0

    def left(self):
        return len(self.data) - self.pos

    def take(self, n, label):
        if n < 0:
            raise ValueError(f'字段长度异常：{label}')
        if self.pos + n > len(self.data):
            raise ValueError(f'报文长度不足：读取“{label}”需要 {n} 字节，实际只剩 {self.left()} 字节')
        chunk = self.data[self.pos:self.pos + n]
        self.pos += n
        return chunk

    def u8(self, label):
        return self.take(1, label)[0]

    def u16(self, label):
        return int.from_bytes(self.take(2, label), 'big')

    def rest(self):
        return self.data[self.pos:]


def split_report_frame(hex_text, func):
    """把粘贴进来的报文拆成：帧头、消息体、结束标识与 CRC，并做基本校验。"""
    text = str(hex_text or '').strip()
    if not text:
        raise ValueError('请先输入报文内容')
    if re.search(r'[\[\]#]', text):
        raise ValueError('输入里含模板占位符（[] 或 #注释#），'
                         '请粘贴“生成报文”页里已经生成的十六进制报文')
    clean = re.sub(r'[^0-9A-Fa-f]', '', text)
    if not clean:
        raise ValueError('没有识别到十六进制内容')
    if len(clean) % 2:
        raise ValueError(f'十六进制长度为奇数（{len(clean)}），报文可能不完整')
    data = bytes.fromhex(clean)
    if len(data) < 12:
        raise ValueError(f'报文太短（{len(data)} 字节），至少应有 12 字节')
    if data[0] != 0xAA:
        raise ValueError(f'帧起始标志应为 AA，实际是 {data[0]:02X}')

    declared = int.from_bytes(data[1:3], 'big')
    body = data[3:]
    warnings = []
    if declared != len(body):
        warnings.append(f'长度字段声明 {declared} 字节，实际 {len(body)} 字节，二者不一致')
    if len(body) < 5:
        raise ValueError('报文长度不足，缺少结束标识或 CRC')
    if body[-5] != 0x55:
        warnings.append(f'结束标识应为 55，实际是 {body[-5]:02X}')

    crc_recv = int.from_bytes(body[-4:], 'big')
    crc_calc = func.crc32_ccitt(body[:-4])
    if crc_recv != crc_calc:
        warnings.append(f'CRC 校验不通过：报文内 {crc_recv:08X}，本地计算 {crc_calc:08X}')

    return {
        'data': data, 'declared': declared, 'body_len': len(body),
        'payload': body[:-5], 'warnings': warnings,
        'crc_ok': crc_recv == crc_calc, 'crc_recv': crc_recv, 'crc_calc': crc_calc,
    }


def format_hex_dump(data, per_line=16):
    """十六进制 + 偏移 + ASCII 的常规 dump，便于对照原始报文。"""
    lines = []
    for off in range(0, len(data), per_line):
        chunk = data[off:off + per_line]
        hex_part = ' '.join(f'{b:02X}' for b in chunk).ljust(per_line * 3 - 1)
        ascii_part = ''.join(chr(b) if 32 <= b < 127 else '.' for b in chunk)
        lines.append(f'{off:04X}  {hex_part}  |{ascii_part}|')
    return '\n'.join(lines)


def _fmt_ts(ts):
    try:
        return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(ts))
    except Exception:
        return '非法时间'


def _point_name(names, i, prefix=''):
    """点表里取第 i 个点位名；取不到时明确标出来，而不是留空。"""
    if i < len(names) and names[i]:
        return f'{prefix}{names[i]}'
    return '（点表无此点位）'


def _add_count_warning(warnings, label, declared, table_len):
    if declared != table_len:
        warnings.append(f'{label}：报文内 {declared} 个，点表里 {table_len} 个，'
                        '多出的点位无法命名，缺少的不会出现在报文里')


def _decode_analog_rows(cur, count, names, label, warnings, prefix=''):
    """模拟量：每个点位 2 字节无符号（生成侧的 int_to_hex(val, 4)）。"""
    rows = []
    for i in range(count):
        chunk = cur.take(2, f'{label}第 {i + 1} 个')
        value = int.from_bytes(chunk, 'big')
        name = _point_name(names, i, prefix)
        note = '2 字节无符号整数'
        show = str(value)
        if '电压' in name:
            note += '；点表按 0.01 单位（原始值 ÷ 100）'
            show = f'{value}  (={value / 100:.2f})'
        rows.append({'index': i + 1, 'name': name, 'raw': chunk.hex().upper(),
                     'value': show, 'note': note})
    _add_count_warning(warnings, label, count, len(names))
    return rows


def _decode_state_rows(cur, count, names, label, warnings):
    """开关状态量：每个点位 1 字节，生成侧写的是 0x00/0x01。"""
    rows = []
    for i in range(count):
        chunk = cur.take(1, f'{label}第 {i + 1} 个')
        value = chunk[0]
        if value == 0x01:
            show = '1（合 / 动作）'
        elif value == 0x00:
            show = '0（分 / 复归）'
        else:
            show = f'0x{value:02X}（未定义）'
        rows.append({'index': i + 1, 'name': _point_name(names, i),
                     'raw': chunk.hex().upper(), 'value': show,
                     'note': '1 字节状态量'})
    _add_count_warning(warnings, label, count, len(names))
    return rows


def _decode_alarm_rows(cur, count, names, label, warnings, stats, prefix=''):
    """告警量：位图，点位 i → 字节 i//8 的第 i%8 位。"""
    byte_num = math.ceil(count / 8) if count > 0 else 0
    bitmap = cur.take(byte_num, f'{label}位图')
    rows = []
    for i in range(count):
        bit = (bitmap[i // 8] >> (i % 8)) & 1
        if bit:
            stats['alarm_on'] += 1
        rows.append({'index': i + 1, 'name': _point_name(names, i, prefix),
                     'raw': f'bit{(i % 8)}={bit}',
                     'value': '1（报警）' if bit else '0（正常）',
                     'note': f'位图第 {i // 8 + 1} 字节（0x{bitmap[i // 8]:02X}）的 bit{i % 8}'})
    if byte_num:
        rows.append({'index': '—', 'name': '原始位图', 'raw': bitmap.hex().upper(),
                     'value': f'{byte_num} 字节',
                     'note': '点位 i 对应字节 i//8、bit i%8；低位在前'})
    _add_count_warning(warnings, label, count, len(names))
    return rows


def _decode_device_block(cur, mod, kind, index, out, warnings):
    """UPS/BAT 单台设备的数据块：序号 + 模拟量 + 告警位图。"""
    stats = out['stats']
    label = f'{kind}{index + 1}'
    no = cur.u8(f'{label} 序号')
    analog_names = mod['analog'] if mod else []
    alarm_names = mod['alarm'] if mod else []
    analog_count = cur.u16(f'{label} 模拟量个数')
    rows = []
    for i in range(analog_count):
        chunk = cur.take(4, f'{label}第 {i + 1} 个模拟量')
        value = struct.unpack('<f', chunk)[0]
        if math.isnan(value) or math.isinf(value):
            show = f'{value}'
        else:
            show = f'{value:.4f}'.rstrip('0').rstrip('.') or '0'
        rows.append({'index': i + 1, 'name': _point_name(analog_names, i),
                     'raw': chunk.hex().upper(), 'value': show,
                     'note': '4 字节小端 IEEE754 单精度浮点'})
    _add_count_warning(warnings, f'{label} 模拟量', analog_count, len(analog_names))

    alarm_count = cur.u16(f'{label} 告警量个数')
    alarm_rows = _decode_alarm_rows(cur, alarm_count, alarm_names,
                                    f'{label} 告警量', warnings, stats)
    out['sections'].append({
        'title': f'{kind} 第 {index + 1} 台（报文内序号 0x{no:02X}，'
                 f'点名 {mod["name"] if mod else "点表无此设备"}）',
        'note': f'模拟量 {analog_count} 个、告警量 {alarm_count} 个'
                + ('' if mod else '；点表里找不到对应设备，点位无法命名'),
        'rows': rows + alarm_rows,
    })
    if not mod:
        warnings.append(f'{label}：点表里没有第 {index + 1} 台 {kind} 设备，该块点位无法命名')


def _decode_power_payload(cur, lines, out):
    """0x30 电源屏报文：输入模拟量 → 开关状态量 → 告警 → 输出模拟量 → 模块。"""
    parsed = parse_power_data(lines)
    warnings = out['warnings']
    stats = out['stats']
    base = 3  # payload 在整帧里的起始偏移（AA + 长度 2 字节）

    start = base + cur.pos
    count = cur.u16('输入模拟量个数')
    _section(out, f'输入模拟量（{count} 个）', f'帧内偏移 {start}，每点 2 字节',
             _decode_analog_rows(cur, count, parsed['input_analog'], '输入模拟量', warnings))

    start = base + cur.pos
    count = cur.u16('开关状态量个数')
    _section(out, f'开关状态量（{count} 个）', f'帧内偏移 {start}，每点 1 字节',
             _decode_state_rows(cur, count, parsed['state'], '开关状态量', warnings))

    start = base + cur.pos
    count = cur.u16('告警量个数')
    _section(out, f'输入告警（{count} 个）', f'帧内偏移 {start}，位图 {math.ceil(count / 8) if count else 0} 字节',
             _decode_alarm_rows(cur, count, parsed['alarm'], '输入告警', warnings, stats))

    start = base + cur.pos
    count = cur.u16('输出模拟量个数')
    _section(out, f'输出模拟量（{count} 个）', f'帧内偏移 {start}，每点 2 字节',
             _decode_analog_rows(cur, count, parsed['output_analog'], '输出模拟量', warnings))

    start = base + cur.pos
    type_count = cur.u8('模块类型总数')
    table_mods = parsed['modules']
    if type_count != len(table_mods):
        warnings.append(f'模块类型：报文内 {type_count} 种，点表里 {len(table_mods)} 种')
    code_to_name = {str(v).upper(): k for k, v in MODULE_NAME_CODE.items()}
    for t in range(type_count):
        type_code = cur.u8(f'第 {t + 1} 种模块类型码')
        m_count = cur.u8(f'第 {t + 1} 种模块数量')
        mod = table_mods[t] if t < len(table_mods) else None
        type_name = code_to_name.get(f'{type_code:02X}', '未知类型码')
        rows = []
        for inst in range(m_count):
            idx = cur.u8(f'第 {t + 1} 种模块第 {inst + 1} 台序号')
            inst_name = f'{mod["name"]}-{inst + 1}' if (mod and m_count > 1) else (mod['name'] if mod else '')
            a_count = cur.u16('模块模拟量个数')
            inst_rows = _decode_analog_rows(cur, a_count, mod['analog'] if mod else [],
                                            f'模块第 {inst + 1} 台模拟量', warnings,
                                            prefix=inst_name)
            s_count = cur.u16('模块状态量个数')
            inst_rows += _decode_state_rows(cur, s_count, mod['state'] if mod else [],
                                            f'模块第 {inst + 1} 台状态量', warnings)
            al_count = cur.u16('模块告警量个数')
            inst_rows += _decode_alarm_rows(cur, al_count, mod['alarm'] if mod else [],
                                            f'模块第 {inst + 1} 台告警量', warnings, stats,
                                            prefix=inst_name)
            rows.append({'index': f'#{inst + 1}', 'name': f'实例 {inst_name or "?"}'
                                                         f'（帧内序号 0x{idx:02X}）',
                         'raw': '', 'value': f'模拟量 {a_count} / 状态 {s_count} / 告警 {al_count}',
                         'note': '本实例下的点位见后续行'})
            rows.extend(inst_rows)
        _section(out, f'模块类型 0x{type_code:02X}（{type_name}）× {m_count} 台',
                 f'帧内偏移 {start}，点表第 {t + 1} 种类型 {mod["name"] if mod else "缺失"}',
                 rows)


def _decode_ups_payload(cur, lines, protocol, out):
    """0x33 UPS/BAT 报文：DH2 有 UPS、BAT 两组数量，DH1 只有 UPS 数量。"""
    modules = collect_ups_bat_modules(lines)
    ups_mods = [m for m in modules if m['kind'] == 'ups']
    bat_mods = [m for m in modules if m['kind'] == 'bat']

    ups_count = cur.u8('UPS 数量')
    bat_count = cur.u8('BAT 数量') if protocol == 'DH2' else 0
    if protocol != 'DH2':
        out['warnings'].append('按 DH1 解析：报文内没有 BAT 数量字段')
    if ups_count != len(ups_mods):
        out['warnings'].append(f'UPS 数量：报文内 {ups_count} 台，点表里 {len(ups_mods)} 台')
    if bat_count != len(bat_mods):
        out['warnings'].append(f'BAT 数量：报文内 {bat_count} 台，点表里 {len(bat_mods)} 台')

    for i in range(ups_count):
        _decode_device_block(cur, ups_mods[i] if i < len(ups_mods) else None, 'UPS', i, out, out['warnings'])
    for i in range(bat_count):
        _decode_device_block(cur, bat_mods[i] if i < len(bat_mods) else None, 'BAT', i, out, out['warnings'])


def _section(out, title, note, rows):
    out['sections'].append({'title': title, 'note': note, 'rows': rows})


def parse_report_message(lines, protocol, hex_text, func):
    """按点表解析一条报文，返回可直接渲染的结构（点位名 + 注释 + 原始字节）。"""
    if not lines:
        raise ValueError('点表为空，无法按点位解析')
    frame = split_report_frame(hex_text, func)
    cur = _ByteCursor(frame['payload'])
    out = {
        'protocol': protocol or '未知',
        'header': [], 'sections': [], 'warnings': frame['warnings'],
        'stats': {'alarm_on': 0},
        'raw': frame['data'], 'raw_hex': func.data_format(frame['data'].hex().upper()),
        'declared': frame['declared'], 'byte_len': len(frame['data']),
        'crc_ok': frame['crc_ok'], 'crc_recv': frame['crc_recv'], 'crc_calc': frame['crc_calc'],
    }
    header = out['header']

    def add(field, offset, raw, value, note):
        header.append((field, f'{offset:04X}', len(raw), raw.hex().upper(), value, note))

    add('帧起始标志', 0, frame['data'][0:1], 'AA', '固定 0xAA')
    add('帧长度', 1, frame['data'][1:3], str(frame['declared']),
        '不含 AA 与长度本身；与实际长度' + ('一致' if frame['declared'] == frame['body_len'] else '不一致'))

    msg_type = cur.u8('Message Type')
    type_map = {0x30: '电源屏数据', 0x33: 'UPS/BAT 数据'}
    out['msg_type'] = msg_type
    out['msg_type_name'] = type_map.get(msg_type, '未知类型')
    add('Message Type', 3, bytes([msg_type]), f'0x{msg_type:02X}',
        f'{out["msg_type_name"]}（0x30=电源屏、0x33=UPS/BAT）')

    ts_raw = cur.take(4, '时间戳')
    ts = int.from_bytes(ts_raw, 'big')
    add('时间戳', 3 + cur.pos - 4, ts_raw, str(ts), f'Unix 秒 → {_fmt_ts(ts)}')

    station_raw = cur.take(1, '站点编号')
    add('站点编号', 3 + cur.pos - 1, station_raw, str(station_raw[0]), '1 字节')
    sn_raw = cur.take(4, '报文序列号')
    add('报文序列号', 3 + cur.pos - 4, sn_raw, str(int.from_bytes(sn_raw, 'big')), '4 字节')

    if msg_type not in (0x30, 0x33):
        raise ValueError(f'不支持的 Message Type：0x{msg_type:02X}')
    # 解析中途长度不够时保留已解析部分，并把原因带出来，便于定位是点表还是报文的问题
    try:
        if msg_type == 0x30:
            _decode_power_payload(cur, lines, out)
        else:
            _decode_ups_payload(cur, lines, protocol, out)
    except ValueError as e:
        out['parse_error'] = str(e)
        out['warnings'].append(f'解析在中途中断：{e}（已解析的部分仍可查看）')
    out['truncated'] = bool(out.get('parse_error'))

    # payload 已去掉末尾 5 字节（55 + CRC），这里剩下的就是没被任何字段消费的字节
    tail = cur.rest()
    if tail:
        out['warnings'].append(f'消息体解析后还剩 {len(tail)} 字节未被任何字段消费，'
                               '报文结构与点表可能不一致')
        add('未消费数据', 3 + len(frame['payload']) - len(tail), tail,
            f'{len(tail)} 字节', '多出来的数据，请核对点表与报文是否配套')

    end_off = 3 + len(frame['payload'])
    tail_data = frame['data'][end_off:end_off + 5]
    if len(tail_data) >= 1:
        add('结束标识', end_off, tail_data[0:1], f'{tail_data[0]:02X}', '固定 0x55')
    if len(tail_data) >= 5:
        add('CRC 校验', end_off + 1, tail_data[1:5], f'{frame["crc_recv"]:08X}',
            f'本地计算 {frame["crc_calc"]:08X} → ' + ('通过' if frame['crc_ok'] else '不通过'))

    out['summary'] = {
        'points': sum(len(s['rows']) for s in out['sections']),
        'alarm_on': out['stats']['alarm_on'],
        'sections': len(out['sections']),
    }
    return out


# ============================================================
# 五、GUI
# ============================================================
class PointTableApp:
    def __init__(self, root):
        self.root = root
        self.root.title("PowerDH 协议报文工具v1.0")
        self.root.geometry("1350x820")
        self.set_window_icon()

        self.func = PublicFunc()
        self.folder_path = tk.StringVar()
        self.selected_station = tk.StringVar()
        self.selected_files = []
        self.file_contexts = []
        self.site_info_list = []
        self.selected_site = None
        self.db_host = tk.StringVar(value="192.168.1.238")
        self.db_port = tk.IntVar(value=3306)
        self.db_user = tk.StringVar(value="root")
        self.db_pass = tk.StringVar(value="mysql")
        self.db_name = tk.StringVar(value="base")
        self.send_mode = tk.StringVar(value="单站发送")
        self.random_percent = tk.StringVar(value="30")
        self.time_offset = tk.StringVar(value="0")
        self.target_port = tk.IntVar(value=10030)
        self.source_port = tk.IntVar(value=10000)
        self.source_ip = tk.StringVar(value="")
        self.send_interval = tk.DoubleVar(value=1.0)
        self._send_running = False
        self._send_thread = None
        self._send_stop = threading.Event()
        self._last_sent = []
        # 报文里的模拟量/告警取值种子：固定种子保证“预览值 == 发送值”，
        # 只有点击“重新生成报文”或重新解析时才换一批。
        self._value_seed = random.randrange(1, 1 << 30)
        self._sn_counter = 0
        self.protocol = tk.StringVar(value="DH1")
        self.zero_analog = tk.BooleanVar(value=False)
        self.is_alarm = tk.BooleanVar(value=True)

        # 报文解析页的独立状态（不依赖左侧文件列表）
        self.parse_file_display = tk.StringVar(value="未选择（点“选择点表文件”或用左侧当前文件）")
        self.parse_protocol = tk.StringVar(value="未识别")
        self.parse_table_summary = tk.StringVar(value="")
        self._parse_lines = None
        self._parse_protocol = None
        self._parse_result = None

        self.log_queue = queue.Queue()
        self.send_log_queue = queue.Queue()
        self.after_id = None
        self.original_stdout = sys.stdout

        self._last_context = None
        self._regen_after_id = None

        self._build_ui()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        sys.stdout = self
        self._start_log_consumer()

    def _get_app_icon_path(self):
        """查找 power.ico，兼容源码运行和 PyInstaller 打包运行。"""
        candidates = []
        if getattr(sys, "_MEIPASS", None):
            candidates.append(os.path.join(sys._MEIPASS, "power.ico"))
        # 源码所在目录优先，避免从其他工作目录启动时找不到图标
        candidates.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), "power.ico"))
        candidates.append(os.path.join(os.path.abspath(os.getcwd()), "power.ico"))
        for path in candidates:
            if os.path.isfile(path):
                return path
        return None

    def apply_window_icon(self, window):
        """将 power.ico 应用到指定 Tk/Toplevel 窗口。"""
        icon_path = getattr(self, "_app_icon_path", None) or self._get_app_icon_path()
        if not icon_path:
            return False
        try:
            window.iconbitmap(icon_path)
            return True
        except Exception as e:
            # 某些系统/主题不支持 iconbitmap 时不影响主程序运行
            print(f"设置窗口图标失败：{e}")
            return False

    def set_window_icon(self):
        """设置主窗口图标，并设置后续顶层窗口的默认图标。"""
        self._app_icon_path = self._get_app_icon_path()
        if not self._app_icon_path:
            print("未找到 power.ico，请将 power.ico 放在程序同目录，或打包时添加到程序根目录。")
            return
        try:
            # 设置 Tk 的默认顶层窗口图标，后续创建的 Toplevel 也会继承
            try:
                self.root.iconbitmap(default=self._app_icon_path)
            except Exception:
                pass
            self.apply_window_icon(self.root)
        except Exception as e:
            print(f"设置主窗口图标失败：{e}")

    def _start_log_consumer(self):
        self.after_id = self.root.after(100, self._process_log_queue)

    def _process_log_queue(self):
        try:
            messages = []
            while True:
                try:
                    msg = self.log_queue.get_nowait()
                    messages.append(msg)
                except queue.Empty:
                    break
            if messages:
                ts = time.strftime("%H:%M:%S")
                batch_text = "\n".join(f"[{ts}] {msg}" for msg in messages) + "\n"
                self.log_text.insert(tk.END, batch_text)
                self.log_text.see(tk.END)
                line_count = int(self.log_text.index('end-1c').split('.')[0])
                if line_count > 500:
                    self.log_text.delete('1.0', f'{line_count - 500}.0')
        except Exception:
            pass
        # 发送线程的日志统一走队列，绝不在子线程里直接操作 Tk 控件
        try:
            while True:
                try:
                    msg = self.send_log_queue.get_nowait()
                except queue.Empty:
                    break
                self._append_send_log(msg)
        except Exception:
            pass
        if not self.root.winfo_exists():
            return
        self.after_id = self.root.after(100, self._process_log_queue)

    def write(self, msg):
        if msg.strip():
            self._log(msg.strip())

    def flush(self):
        pass

    def _log(self, msg):
        if self.log_queue.qsize() > 1000:
            try:
                self.log_queue.get_nowait()
            except queue.Empty:
                pass
        self.log_queue.put(msg)

    # -------------------- UI --------------------
    def _build_ui(self):
        main_container = ttk.Frame(self.root)
        main_container.pack(fill=BOTH, expand=True, padx=5, pady=5)

        left_panel = ttk.Frame(main_container, width=320)
        left_panel.pack(side=LEFT, fill=Y, padx=(0, 5))
        left_panel.pack_propagate(False)

        frame_folder = ttk.LabelFrame(left_panel, text="点表文件（支持多选）")
        frame_folder.pack(fill=X, pady=(0, 5))
        inner_folder = ttk.Frame(frame_folder, padding=8)
        inner_folder.pack(fill=BOTH, expand=True)
        ttk.Button(inner_folder, text="选择多个文件", command=self.select_files).pack(side=LEFT)
        ttk.Button(inner_folder, text="清除文件", command=self.clear_files).pack(side=LEFT, padx=5)

        frame_single = ttk.LabelFrame(left_panel, text="已选择文件 / 站点")
        frame_single.pack(fill=BOTH, expand=True, pady=(0, 5))
        inner_single = ttk.Frame(frame_single, padding=8)
        inner_single.pack(fill=BOTH, expand=True)
        list_frame = ttk.Frame(inner_single)
        list_frame.pack(fill=BOTH, expand=True)
        sb = ttk.Scrollbar(list_frame, orient="vertical")
        self.station_list = tk.Listbox(list_frame, height=12, selectmode=tk.SINGLE, yscrollcommand=sb.set)
        sb.config(command=self.station_list.yview)
        self.station_list.pack(side=LEFT, fill=BOTH, expand=True)
        sb.pack(side=RIGHT, fill=Y)
        self.station_list.bind("<<ListboxSelect>>", self._on_station_select)

        frame_opt = ttk.LabelFrame(left_panel, text="处理选项")
        frame_opt.pack(fill=X, pady=(0, 5))
        inner_opt = ttk.Frame(frame_opt, padding=8)
        inner_opt.pack(fill=BOTH, expand=True)

        ttk.Checkbutton(inner_opt, text="模拟量为0（强制全部为0）",
                        variable=self.zero_analog).pack(anchor=W, pady=2)

        alarm_row = ttk.Frame(inner_opt)
        alarm_row.pack(fill=X, pady=2)
        ttk.Label(alarm_row, text="全局报警:").pack(side=LEFT)
        ttk.Radiobutton(alarm_row, text="报警",
                        variable=self.is_alarm, value=True).pack(side=LEFT, padx=2)
        ttk.Radiobutton(alarm_row, text="恢复",
                        variable=self.is_alarm, value=False).pack(side=LEFT, padx=2)
        ttk.Label(inner_opt, text="(勾选的点按此设置置位；某类完全无勾选时，该类按此设置全量生成)",
                  foreground="#888", wraplength=290, justify=LEFT).pack(anchor=W, pady=2)

        proto_row = ttk.Frame(inner_opt)
        proto_row.pack(fill=X, pady=2)
        ttk.Label(proto_row, text="检测协议:").pack(side=LEFT)
        ttk.Label(proto_row, textvariable=self.protocol,
                  foreground="blue", font=("", 10, "bold")).pack(side=LEFT, padx=5)

        btn_row = ttk.Frame(left_panel)
        btn_row.pack(fill=X, pady=(0, 5))
        ttk.Button(btn_row, text="解析并展示",
                   command=self.process_station).pack(side=LEFT, padx=5)
        ttk.Button(btn_row, text="清空日志",
                   command=self.clear_log).pack(side=LEFT, padx=5)

        right_panel = ttk.Frame(main_container)
        right_panel.pack(side=LEFT, fill=BOTH, expand=True)

        self.notebook = ttk.Notebook(right_panel)
        self.notebook.pack(fill=BOTH, expand=True)

        self.tab_overview = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_overview, text="解析概览")
        self._build_overview_tab()

        self.tab_power = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_power, text="电源屏点位")
        self.power_tree = self._build_tree_tab(self.tab_power)

        self.tab_module = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_module, text="模块信息")
        self.module_tree = self._build_tree_tab(self.tab_module)

        self.tab_ups = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_ups, text="UPS/BAT")
        self.ups_tree = self._build_tree_tab(self.tab_ups)

        self.tab_all_analog = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_all_analog, text="全部模拟量")
        self.all_analog_tree = self._build_table_tab(self.tab_all_analog)

        self.tab_all_alarm = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_all_alarm, text="全部告警量")
        self.all_alarm_tree = self._build_table_tab(self.tab_all_alarm)

        self.tab_message = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_message, text="生成报文")
        self._build_message_tab()

        self.tab_parse = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_parse, text="报文解析")
        self._build_parse_tab()

        self.tab_send = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_send, text="发送报文")
        self._build_send_tab()

        self.tab_log = ttk.Frame(self.notebook)
        self.notebook.add(self.tab_log, text="运行日志")
        self.log_text = self._build_text_tab(self.tab_log)

    def _build_overview_tab(self):
        frame = ttk.Frame(self.tab_overview, padding=5)
        frame.pack(fill=BOTH, expand=True)
        self.overview_text = scrolledtext.ScrolledText(
            frame, font=("Consolas", 10), wrap=tk.WORD)
        self.overview_text.pack(fill=BOTH, expand=True)

    def _build_tree_tab(self, parent):
        frame = ttk.Frame(parent, padding=5)
        frame.pack(fill=BOTH, expand=True)
        sb = ttk.Scrollbar(frame, orient="vertical")
        tree = ttk.Treeview(frame, show="tree", yscrollcommand=sb.set)
        sb.config(command=tree.yview)
        sb.pack(side=RIGHT, fill=Y)
        tree.pack(side=LEFT, fill=BOTH, expand=True)
        tree.tag_configure('header', background='#e8f0fe',
                           font=('', 10, 'bold'))
        tree.tag_configure('section', foreground='#0066cc',
                           font=('', 10, 'bold'))
        tree.tag_configure('sub', foreground='#0b7a0b',
                           font=('', 9, 'bold'))
        tree.tag_configure('point', foreground='#333333')
        return tree

    def _build_table_tab(self, parent):
        frame = ttk.Frame(parent, padding=5)
        frame.pack(fill=BOTH, expand=True)

        toolbar = ttk.Frame(frame)
        toolbar.pack(fill=X, pady=(0, 5))

        count_var = tk.StringVar(value="共 0 条")
        ttk.Label(toolbar, textvariable=count_var,
                  foreground="#0066cc", font=('', 10, 'bold')).pack(side=LEFT, padx=5)

        ttk.Label(toolbar, text="搜索:").pack(side=LEFT, padx=(20, 2))
        search_var = tk.StringVar()
        ttk.Entry(toolbar, textvariable=search_var, width=25).pack(side=LEFT, padx=2)

        ttk.Button(toolbar, text="全选",
                   command=lambda: tree._select_all(True)).pack(side=LEFT, padx=(15, 2))
        ttk.Button(toolbar, text="取消全选",
                   command=lambda: tree._select_all(False)).pack(side=LEFT, padx=2)

        tree_frame = ttk.Frame(frame)
        tree_frame.pack(fill=BOTH, expand=True)

        columns = ('勾选', '序号', '文件/站点', '来源', '点位名称')
        sb_y = ttk.Scrollbar(tree_frame, orient="vertical")
        sb_x = ttk.Scrollbar(tree_frame, orient="horizontal")
        tree = ttk.Treeview(tree_frame, columns=columns, show='headings',
                            yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
        for col, width, anchor in [
            ('勾选', 60, 'center'),
            ('序号', 60, 'w'),
            ('文件/站点', 180, 'w'),
            ('来源', 200, 'w'),
            ('点位名称', 500, 'w'),
        ]:
            tree.heading(col, text=col)
            tree.column(col, width=width, anchor=anchor,
                        stretch=(col != '勾选'))

        tree.tag_configure('odd', background='#f7f9fc')
        tree.tag_configure('even', background='#ffffff')
        tree.tag_configure('checked', background='#fff5cc')

        sb_y.config(command=tree.yview)
        sb_x.config(command=tree.xview)
        sb_y.pack(side=RIGHT, fill=Y)
        sb_x.pack(side=BOTTOM, fill=X)
        tree.pack(side=LEFT, fill=BOTH, expand=True)

        tree._count_var = count_var
        tree._search_var = search_var
        tree._all_items = []
        tree._checked_ids = set()
        tree._items_data = {}

        def _update_count():
            total = len(tree._all_items)
            checked = len(tree._checked_ids)
            shown = len(tree.get_children())
            count_var.set(f"共 {shown} 条  (全部 {total}, 已勾选 {checked})")

        def _filter(*_):
            keyword = search_var.get().strip().lower()
            for item in tree.get_children():
                tree.delete(item)
            tree._items_data = {}
            shown = 0
            for i, entry in enumerate(tree._all_items):
                if len(entry) == 3:
                    station, src, pt = entry
                else:
                    station, (src, pt) = "", entry
                if keyword and (keyword not in station.lower() and keyword not in src.lower()
                                and keyword not in pt.lower()):
                    continue
                shown += 1
                is_checked = i in tree._checked_ids
                mark = '☑' if is_checked else '☐'
                if is_checked:
                    tag = 'checked'
                else:
                    tag = 'odd' if shown % 2 else 'even'
                item = tree.insert('', 'end',
                                   values=(mark, shown, station, src, pt),
                                   tags=(tag,))
                tree._items_data[item] = i
            _update_count()

        def _select_all(state):
            if state:
                for i in range(len(tree._all_items)):
                    tree._checked_ids.add(i)
            else:
                tree._checked_ids.clear()
            _filter()
            self._schedule_regen()

        def _on_click(event):
            region = tree.identify('region', event.x, event.y)
            if region != 'cell':
                return
            col = tree.identify_column(event.x)
            if col != '#1':
                return
            item = tree.identify_row(event.y)
            if not item:
                return
            global_idx = tree._items_data.get(item)
            if global_idx is None:
                return
            if global_idx in tree._checked_ids:
                tree._checked_ids.discard(global_idx)
                new_mark = '☐'
                is_checked = False
            else:
                tree._checked_ids.add(global_idx)
                new_mark = '☑'
                is_checked = True
            tree.set(item, '勾选', new_mark)
            values = tree.item(item, 'values')
            try:
                shown = int(values[1])
            except Exception:
                shown = 1
            tag = 'checked' if is_checked else ('odd' if shown % 2 else 'even')
            tree.item(item, tags=(tag,))
            _update_count()
            self._schedule_regen()

        # 搜索框每次按键都会重建整棵表，几千个点位时明显卡顿，这里做 150ms 防抖
        pending = {'id': None}

        def _run_filter():
            pending['id'] = None
            _filter()

        def _filter_later(*_):
            if pending['id'] is not None:
                try:
                    tree.after_cancel(pending['id'])
                except Exception:
                    pass
            pending['id'] = tree.after(150, _run_filter)

        search_var.trace_add('write', _filter_later)
        tree.bind('<Button-1>', _on_click)
        tree._filter = _filter
        tree._select_all = _select_all
        tree._update_count = _update_count
        return tree

    def _build_message_tab(self):
        frame = ttk.Frame(self.tab_message, padding=5)
        frame.pack(fill=BOTH, expand=True)

        toolbar = ttk.Frame(frame)
        toolbar.pack(fill=X, pady=(0, 5))
        ttk.Button(toolbar, text="重新生成报文",
                   command=lambda: self._regen_message(reseed=True)).pack(side=LEFT, padx=5)
        ttk.Label(toolbar,
                  text="报文结构始终全量；勾选仅决定每个点位的数据内容（告警置位/模拟量赋值）",
                  foreground="#666").pack(side=LEFT, padx=10)

        text_frame = ttk.Frame(frame)
        text_frame.pack(fill=BOTH, expand=True)
        self.message_text = scrolledtext.ScrolledText(
            text_frame, font=("Consolas", 9))
        self.message_text.pack(fill=BOTH, expand=True)

    def _build_text_tab(self, parent):
        frame = ttk.Frame(parent, padding=5)
        frame.pack(fill=BOTH, expand=True)
        text = scrolledtext.ScrolledText(frame, font=("Consolas", 9))
        text.pack(fill=BOTH, expand=True)
        return text

    # -------------------- 报文解析页 --------------------
    def _build_parse_tab(self):
        outer = ttk.Frame(self.tab_parse, padding=8)
        outer.pack(fill=BOTH, expand=True)

        step1 = ttk.LabelFrame(outer, text="① 上传点表文件", padding=8)
        step1.pack(fill=X, pady=(0, 6))
        row1 = ttk.Frame(step1)
        row1.pack(fill=X)
        ttk.Button(row1, text="选择点表文件", command=self.select_parse_file).pack(side=LEFT)
        ttk.Entry(row1, textvariable=self.parse_file_display,
                  state="readonly").pack(side=LEFT, fill=X, expand=True, padx=6)
        ttk.Button(row1, text="沿用左侧当前文件",
                   command=self.use_displayed_file_for_parse).pack(side=LEFT)

        step2 = ttk.LabelFrame(outer, text="② 识别协议", padding=8)
        step2.pack(fill=X, pady=(0, 6))
        row2 = ttk.Frame(step2)
        row2.pack(fill=X)
        ttk.Label(row2, text="识别结果：").pack(side=LEFT)
        ttk.Label(row2, textvariable=self.parse_protocol, foreground="blue",
                  font=("", 11, "bold")).pack(side=LEFT, padx=4)
        ttk.Label(row2, textvariable=self.parse_table_summary,
                  foreground="#666").pack(side=LEFT, padx=12)

        step3 = ttk.LabelFrame(
            outer, text="③ 输入报文（十六进制，可直接从“生成报文”页复制粘贴）", padding=8)
        step3.pack(fill=X, pady=(0, 6))
        self.parse_input_text = scrolledtext.ScrolledText(
            step3, height=6, font=("Consolas", 9), wrap=tk.WORD)
        self.parse_input_text.pack(fill=BOTH, expand=True)

        step4 = ttk.Frame(outer)
        step4.pack(fill=X, pady=(0, 6))
        ttk.Button(step4, text="④ 解析报文", command=self.do_parse_message).pack(side=LEFT)
        ttk.Button(step4, text="清空报文",
                   command=lambda: self.parse_input_text.delete('1.0', tk.END)).pack(side=LEFT, padx=6)
        ttk.Label(step4, text="解析成功后会弹出提示，点“查看解析内容”看完整明细。",
                  foreground="#888").pack(side=LEFT, padx=10)

        result_frame = ttk.LabelFrame(outer, text="解析结果预览", padding=6)
        result_frame.pack(fill=BOTH, expand=True)
        # 结果区自带搜索：支持按点位名/原始数据/解析值/注释过滤，段标题命中则整段显示
        self._parse_view = self._build_parse_view(result_frame, lambda: self._parse_result)
        self.parse_tree = self._parse_view['tree']

    def _build_parse_view(self, parent, get_result):
        """在 parent 里建「搜索栏 + 结果树」，返回可直接 refresh 的视图对象。"""
        bar = ttk.Frame(parent)
        bar.pack(fill=X, pady=(0, 4))
        ttk.Label(bar, text="搜索关键字：").pack(side=LEFT)
        var = tk.StringVar()
        entry = ttk.Entry(bar, textvariable=var, width=30)
        entry.pack(side=LEFT, padx=4)
        ttk.Button(bar, text="清空", command=lambda: var.set('')).pack(side=LEFT, padx=2)
        count = ttk.Label(bar, foreground="#0066cc", font=('', 9, 'bold'))
        count.pack(side=LEFT, padx=10)
        ttk.Label(bar, foreground="#999",
                  text="匹配点位名 / 原始数据 / 解析值 / 注释；数据段标题命中则显示整段").pack(side=LEFT)

        tree = self._make_parse_tree(parent)
        state = {'after': None}

        def refresh():
            state['after'] = None
            shown, total = self._fill_parse_tree(tree, get_result(), var.get().strip())
            if not total:
                count.config(text="共 0 行")
            elif var.get().strip():
                count.config(text=f"命中 {shown} / 共 {total} 行")
            else:
                count.config(text=f"共 {total} 行")

        def on_change(*_):
            if state['after'] is not None:
                try:
                    parent.after_cancel(state['after'])
                except Exception:
                    pass
            # 报文里几千行时按键即重建会卡，做 200ms 防抖
            state['after'] = parent.after(200, refresh)

        var.trace_add('write', on_change)
        refresh()
        return {'tree': tree, 'refresh': refresh, 'var': var, 'count': count}

    @staticmethod
    def _row_search_text(row):
        return ' '.join(str(row.get(k, '')) for k in ('index', 'name', 'raw', 'value', 'note')).casefold()

    def _make_parse_tree(self, parent):
        frame = ttk.Frame(parent)
        frame.pack(fill=BOTH, expand=True)
        cols = ('序号', '点位 / 字段', '原始数据', '解析值', '注释')
        sb_y = ttk.Scrollbar(frame, orient="vertical")
        sb_x = ttk.Scrollbar(frame, orient="horizontal")
        tree = ttk.Treeview(frame, columns=cols, show='tree headings',
                            yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
        tree.heading('#0', text='')
        tree.column('#0', width=34, stretch=False)
        for col, width, stretch in (('序号', 70, False), ('点位 / 字段', 320, False),
                                    ('原始数据', 190, False), ('解析值', 230, False),
                                    ('注释', 460, True)):
            tree.heading(col, text=col)
            tree.column(col, width=width, anchor='w', stretch=stretch)
        tree.tag_configure('section', background='#eef4ff', font=('', 9, 'bold'))
        tree.tag_configure('warn', foreground='#b35c00')
        sb_y.config(command=tree.yview)
        sb_x.config(command=tree.xview)
        sb_y.pack(side=RIGHT, fill=Y)
        sb_x.pack(side=BOTTOM, fill=X)
        tree.pack(side=LEFT, fill=BOTH, expand=True)
        return tree

    def _fill_parse_tree(self, tree, result, keyword=''):
        """渲染解析结果；keyword 非空时只留命中的行，返回 (命中行数, 总行数)。"""
        for item in tree.get_children():
            tree.delete(item)
        if not result:
            return 0, 0

        kw = (keyword or '').strip().casefold()
        total = sum(len(s['rows']) for s in result['sections'])
        shown = 0
        for sec in result['sections']:
            rows = sec['rows']
            title_hit = bool(kw) and kw in sec['title'].casefold()
            if kw and not title_hit:
                rows = [r for r in rows if kw in self._row_search_text(r)]
            if not rows:
                continue
            label = sec['title']
            note = sec['note']
            if title_hit:
                note += '（数据段标题命中，显示整段）' if note else '数据段标题命中，显示整段'
            elif kw:
                label += f'　（命中 {len(rows)} 条）'
            node = tree.insert('', 'end', text='▸', open=True, tags=('section',),
                               values=('', label, '', '', note))
            for row in rows:
                tree.insert(node, 'end', text='',
                            values=(row['index'], row['name'], row['raw'],
                                    row['value'], row['note']))
            shown += len(rows)

        if kw and not shown:
            # 空树容易让人以为没解析出来，明确告诉是“搜不到”
            tree.insert('', 'end', text='', tags=('section',),
                        values=('', '未找到匹配内容', '',
                                f'关键字：{keyword.strip()}',
                                '试试更短的关键字，或点“清空”恢复全部'))
        return shown, total

    def select_parse_file(self):
        path = filedialog.askopenfilename(
            title="选择用于解析报文的点表文件",
            filetypes=[("点表文本", "*.txt"), ("所有文件", "*.*")])
        if not path:
            return
        try:
            lines = self._read_exact_file(path)
        except Exception as e:
            self._log(f"读取点表失败：{e}")
            messagebox.showerror("读取失败", f"读取点表文件失败：\n{e}")
            return
        self._load_parse_table(path, lines)

    def use_displayed_file_for_parse(self):
        ctx = getattr(self, '_displayed_context', None)
        if not ctx:
            messagebox.showinfo("提示", "左侧还没有已解析的文件，请先“解析并展示”或直接选择点表文件。")
            return
        self._load_parse_table(ctx['path'], ctx.get('lines') or [])

    def _load_parse_table(self, path, lines):
        if not lines:
            messagebox.showerror("文件无效", f"该文件没有可用的点表内容：\n{path}")
            return
        protocol = detect_protocol_from_lines(lines)
        self._parse_lines = lines
        self._parse_protocol = protocol
        self.parse_file_display.set(f"{os.path.basename(path)}（{len(lines)} 行）")
        self.parse_protocol.set(protocol)
        power = parse_power_data(lines)
        ups = parse_ups_bat_data(lines)
        self.parse_table_summary.set(
            f"模拟量 {len(collect_all_analogs(power, ups))} 个 / "
            f"告警量 {len(collect_all_alarms(power, ups))} 个 / "
            f"模块 {len(power['modules'])} 种 / UPS {len(ups['ups'])} 台 / "
            f"BAT {len(ups['bat'])} 台")
        # 换点表后旧的解析结果不再有效，直接清掉（搜索框保留，方便对新结果继续搜）
        self._parse_result = None
        if getattr(self, '_parse_view', None):
            self._parse_view['refresh']()
        self._log(f"报文解析：已加载点表 {os.path.basename(path)}，识别协议 {protocol}")

    def do_parse_message(self):
        if not self._parse_lines:
            messagebox.showwarning("缺少点表", "请先完成第①步：选择点表文件（或沿用左侧当前文件）。")
            return
        text = self.parse_input_text.get('1.0', tk.END).strip()
        if not text:
            messagebox.showwarning("缺少报文", "请先完成第③步：把报文的十六进制内容粘贴进来。")
            return
        try:
            result = parse_report_message(self._parse_lines, self._parse_protocol, text, self.func)
        except Exception as e:
            self._log(f"报文解析失败：{e}")
            messagebox.showerror("解析失败", str(e))
            return
        self._parse_result = result
        if getattr(self, '_parse_view', None):
            self._parse_view['refresh']()
        if result.get('truncated'):
            self._log(f"报文解析未完成：{result['parse_error']}（已解析 {result['summary']['points']} 行）")
        else:
            self._log(f"报文解析成功：{result['msg_type_name']}，{result['byte_len']} 字节，"
                      f"{result['summary']['points']} 行明细，CRC "
                      f"{'通过' if result['crc_ok'] else '不通过'}")
        self._show_parse_success(result)

    def _show_parse_success(self, result):
        ok = not result.get('truncated')
        win = tk.Toplevel(self.root)
        self.apply_window_icon(win)
        win.title("解析结果" if ok else "解析未完成")
        win.transient(self.root)
        win.resizable(False, False)

        body = ttk.Frame(win, padding=20)
        body.pack(fill=BOTH, expand=True)
        ttk.Label(body, text="✔ 解析成功！" if ok else "⚠ 解析未完成",
                  font=("", 15, "bold"),
                  foreground="#0b7a0b" if ok else "#b35c00").pack(anchor=W)
        summary = result['summary']
        info = (f"协议 {result['protocol']}　报文类型 {result['msg_type_name']}"
                f"（0x{result['msg_type']:02X}）\n"
                f"报文长度 {result['byte_len']} 字节　CRC "
                f"{'通过' if result['crc_ok'] else '不通过'}\n"
                f"共 {summary['sections']} 个数据段、{summary['points']} 行明细，"
                f"其中标记为报警的点位 {summary['alarm_on']} 个")
        ttk.Label(body, text=info, justify=LEFT).pack(anchor=W, pady=(12, 6))
        if result.get('parse_error'):
            ttk.Label(body, foreground="#b35c00", wraplength=460, justify=LEFT,
                      text=f"中断原因：{result['parse_error']}").pack(anchor=W)
        elif result['warnings']:
            ttk.Label(body, foreground="#b35c00",
                      text=f"⚠ 有 {len(result['warnings'])} 条提示，详见“查看解析内容”的“提示”页").pack(anchor=W)

        btns = ttk.Frame(body)
        btns.pack(fill=X, pady=(18, 0))
        ttk.Button(btns, text="查看解析内容",
                   command=lambda: (win.destroy(), self._open_parse_window())).pack(side=LEFT)
        ttk.Button(btns, text="关闭", command=win.destroy).pack(side=LEFT, padx=8)

        win.update_idletasks()
        x = self.root.winfo_rootx() + (self.root.winfo_width() - win.winfo_width()) // 2
        y = self.root.winfo_rooty() + (self.root.winfo_height() - win.winfo_height()) // 3
        win.geometry(f"+{max(x, 0)}+{max(y, 0)}")
        win.grab_set()

    def _open_parse_window(self):
        result = getattr(self, '_parse_result', None)
        if not result:
            return
        win = tk.Toplevel(self.root)
        self.apply_window_icon(win)
        win.title(f"报文解析结果 - {result['protocol']} / {result['msg_type_name']}")
        win.geometry("1200x740")
        win.minsize(900, 520)

        nb = ttk.Notebook(win)
        nb.pack(fill=BOTH, expand=True, padx=8, pady=8)

        page1 = ttk.Frame(nb, padding=6)
        nb.add(page1, text=f"点位明细（{result['summary']['points']} 行）")
        # 弹窗里也带搜索，绑定的是本次解析结果
        self._build_parse_view(page1, lambda r=result: r)

        page2 = ttk.Frame(nb, padding=8)
        nb.add(page2, text=f"帧结构（{len(result['header'])} 个字段）")
        cols = ('字段', '偏移', '长度', '原始值', '解析值', '说明')
        frame2 = ttk.Frame(page2)
        frame2.pack(fill=BOTH, expand=True)
        sb_y = ttk.Scrollbar(frame2, orient="vertical")
        sb_x = ttk.Scrollbar(frame2, orient="horizontal")
        tree2 = ttk.Treeview(frame2, columns=cols, show='headings',
                             yscrollcommand=sb_y.set, xscrollcommand=sb_x.set)
        for col, width in zip(cols, (170, 70, 60, 130, 190, 520)):
            tree2.heading(col, text=col)
            tree2.column(col, width=width, anchor='w', stretch=(col == '说明'))
        sb_y.config(command=tree2.yview)
        sb_x.config(command=tree2.xview)
        sb_y.pack(side=RIGHT, fill=Y)
        sb_x.pack(side=BOTTOM, fill=X)
        tree2.pack(side=LEFT, fill=BOTH, expand=True)
        for row in result['header']:
            tree2.insert('', 'end', values=row)

        page3 = ttk.Frame(nb)
        nb.add(page3, text="原始报文")
        text3 = scrolledtext.ScrolledText(page3, font=("Consolas", 9), wrap=tk.NONE)
        text3.pack(fill=BOTH, expand=True)
        text3.insert(tk.END, f"/* 共 {result['byte_len']} 字节 */\n")
        text3.insert(tk.END, format_hex_dump(result['raw']) + "\n\n")
        text3.insert(tk.END, "/* 单行十六进制 */\n" + result['raw_hex'] + "\n")

        if result['warnings']:
            page4 = ttk.Frame(nb)
            nb.add(page4, text=f"提示（{len(result['warnings'])}）")
            text4 = scrolledtext.ScrolledText(page4, font=("", 10), wrap=tk.WORD)
            text4.pack(fill=BOTH, expand=True)
            for i, msg in enumerate(result['warnings'], 1):
                text4.insert(tk.END, f"{i}. {msg}\n")

        bottom = ttk.Frame(win)
        bottom.pack(fill=X, padx=8, pady=(0, 8))
        ttk.Label(bottom, foreground="#666",
                  text=f"点表识别协议：{result['protocol']}　帧内 Message Type："
                       f"0x{result['msg_type']:02X}（{result['msg_type_name']}）　"
                       f"声明长度 {result['declared']} 字节 / 实际 {result['byte_len']} 字节").pack(side=LEFT)
        ttk.Button(bottom, text="关闭", command=win.destroy).pack(side=RIGHT)

    # -------------------- 事件 --------------------
    def select_files(self):
        paths = filedialog.askopenfilenames(
            title="选择一个或多个站点点表文件",
            filetypes=[("点表文本", "*.txt"), ("所有文件", "*.*")])
        if not paths:
            return
        self.selected_files = list(paths)
        # 新文件集需要重新解析，避免旧解析结果与新列表索引错位。
        self.file_contexts = []
        self._refresh_file_list()
        self._clear_displayed_results()
        if self.selected_files:
            self.station_list.selection_set(0)
            self.station_list.activate(0)
            self._on_station_select(None)
        self._log(f"已选择 {len(self.selected_files)} 个文件；点击“解析并展示”后会一次性解析全部文件")

    def clear_files(self):
        self.selected_files = []
        self.file_contexts = []
        self.station_list.delete(0, tk.END)
        self._clear_displayed_results()
        self._log("已清除文件列表")

    def _clear_displayed_results(self):
        """清空当前展示，避免更换文件后仍显示上一次的内容。"""
        for tree_name in ("power_tree", "module_tree", "ups_tree"):
            tree = getattr(self, tree_name, None)
            if tree is not None:
                for item in tree.get_children():
                    tree.delete(item)
        for tree_name in ("all_analog_tree", "all_alarm_tree"):
            tree = getattr(self, tree_name, None)
            if tree is not None:
                tree._all_items = []
                tree._checked_ids.clear()
                tree._filter()
        if hasattr(self, "overview_text"):
            self.overview_text.delete("1.0", tk.END)
        if hasattr(self, "message_text"):
            self.message_text.delete("1.0", tk.END)
        self._last_context = None
        self._displayed_context = None

    def _refresh_file_list(self):
        """左侧统一管理文件/站点；数据库连接成功后在同一列表补充站点信息。"""
        self.station_list.delete(0, tk.END)
        contexts = {os.path.abspath(c['path']): c for c in self.file_contexts}
        for path in self.selected_files:
            file_name = os.path.basename(path)
            ctx = contexts.get(os.path.abspath(path))
            station = (ctx.get('station') if ctx else None) or self._find_site_for_name(os.path.splitext(file_name)[0])
            if station:
                suffix = f" | IP:{station.get('ip') or '无'} | 站点号:{station.get('station_no')}"
                # ctx 可能为 None（文件还没解析），这里必须判空，否则点击“选择文件”会抛 AttributeError
                if ctx and ctx.get('station_match_type') == 'similar':
                    suffix += ' | 相似匹配'
            else:
                suffix = ' | 数据库站点：未匹配'
            self.station_list.insert(tk.END, file_name + suffix)

    def _selected_file_paths(self):
        # 解析按钮始终解析全部已选择文件；左侧列表只用于切换查看对象。
        return list(self.selected_files)

    def _read_exact_file(self, path):
        text = self.func.decode_text_file(path)
        return [line.rstrip("\r\n") for line in text.splitlines() if line.strip()]

    def _on_station_select(self, _):
        sel = self.station_list.curselection()
        if not sel:
            return
        idx = sel[0]
        if idx >= len(self.selected_files):
            return
        path = self.selected_files[idx]
        file = os.path.basename(path)
        self.selected_station.set(file)
        station_name = os.path.splitext(file)[0]
        # 左侧文件/站点列表同时承担站点选择：单站发送直接使用当前选中文件匹配的站点。
        ctx = next((c for c in self.file_contexts if os.path.abspath(c['path']) == os.path.abspath(path)), None)
        site = (ctx.get('station') if ctx else None) or self._find_site_for_name(station_name)
        self.selected_site = site
        self.source_ip.set(site.get('ip', '') if site else '')
        if ctx:
            self._display_file_context(ctx)
            self._log(f"当前选择站点：{site['name']} | IP:{site.get('ip') or '无'} | 站点号:{site['station_no']}" if site else f"文件 {file} 暂无匹配数据库站点")
            self._log(f"当前展示文件：{file}（仅显示该文件的数据）")
            return
        if self.file_contexts:
            self._clear_displayed_results()
            self._log(f"文件 {file} 未成功解析，已清空旧展示内容；请检查文件后重新点击“解析并展示”")
            return
        try:
            lines = self._read_exact_file(path)
            detected = detect_protocol_from_lines(lines)
            self.protocol.set(detected)
            self._log(f"已选择站点文件: {file} | 自动检测协议: {detected}；请点击“解析并展示”完成批量解析")
        except Exception as e:
            self._log(f"读取文件失败 {file}: {e}")

    def clear_log(self):
        self.log_text.delete(1.0, tk.END)

    # -------------------- 核心 --------------------
    def process_station(self):
        """一次性解析全部已选择文件；解析后由左侧文件列表切换展示内容。"""
        paths = self._selected_file_paths()
        if not paths:
            self._log("请先选择一个或多个点表文件！")
            return
        self.file_contexts = []
        self._value_seed = random.randrange(1, 1 << 30)
        overview_parts = []
        for path in paths:
            station_name = os.path.splitext(os.path.basename(path))[0]
            folder = os.path.dirname(path) or "."
            try:
                files_data = self._read_exact_file(path)
                if not files_data:
                    self._log(f"文件无有效数据，跳过：{path}")
                    continue
                protocol = detect_protocol_from_lines(files_data)
                power_result = parse_power_data(files_data)
                ups_bat_result = parse_ups_bat_data(files_data)
                analog_items = [(station_name, src, pt) for src, pt in collect_all_analogs(power_result, ups_bat_result)]
                alarm_items = [(station_name, src, pt) for src, pt in collect_all_alarms(power_result, ups_bat_result)]
                self.file_contexts.append({
                    'path': path, 'folder': folder, 'station_name': station_name,
                    'file_name': os.path.basename(path), 'protocol': protocol,
                    'power': power_result, 'ups': ups_bat_result,
                    # 报文生成直接复用这里解析好的行，避免再次读盘导致“界面与报文不同源”
                    'lines': files_data,
                    'analogs': analog_items, 'alarms': alarm_items,
                    'analog_checked_ids': set(), 'alarm_checked_ids': set(),
                    'station': None,
                })
                overview_parts.append(f"{station_name}: 协议 {protocol}，模拟量 {len(analog_items)}，告警量 {len(alarm_items)}")
            except Exception as e:
                self._log(f"解析文件失败 {path}: {e}")
                traceback.print_exc()
        if not self.file_contexts:
            self._log("没有成功解析的文件")
            return
        self._match_selected_files_to_sites(log_only=False)
        self._refresh_file_list()
        # 解析完成后选中第一个成功解析的文件并展示；后续点击文件名只切换展示。
        first_path = self.file_contexts[0]['path']
        try:
            first_index = next(i for i, p in enumerate(self.selected_files) if os.path.abspath(p) == os.path.abspath(first_path))
            self.station_list.selection_clear(0, tk.END)
            self.station_list.selection_set(first_index)
            self.station_list.activate(first_index)
        except Exception:
            pass
        self._display_file_context(self.file_contexts[0])
        self._log(f"全部文件解析完成：成功 {len(self.file_contexts)} 个；" + "；".join(overview_parts))

    def _save_current_file_checks(self):
        """切换文件前，将当前两个点位表的勾选状态保存回对应文件上下文。"""
        ctx = getattr(self, '_displayed_context', None)
        if not ctx:
            return
        ctx['analog_checked_ids'] = set(self.all_analog_tree._checked_ids)
        ctx['alarm_checked_ids'] = set(self.all_alarm_tree._checked_ids)

    def _display_file_context(self, ctx):
        """仅展示当前选中文件的解析数据，绝不将多个文件汇总到同一界面。"""
        self._save_current_file_checks()
        self._displayed_context = ctx
        self.protocol.set(ctx['protocol'])
        self._update_overview(ctx['power'], ctx['ups'], ctx['protocol'])
        self._update_power_tree(ctx['power'])
        self._update_module_tree(ctx['power']['modules'], ctx['power']['module_type_count'])
        self._update_ups_tree(ctx['ups'])
        self.all_analog_tree._all_items = list(ctx['analogs'])
        self.all_analog_tree._checked_ids = set(ctx.get('analog_checked_ids', set()))
        self.all_analog_tree._filter()
        self.all_alarm_tree._all_items = list(ctx['alarms'])
        self.all_alarm_tree._checked_ids = set(ctx.get('alarm_checked_ids', set()))
        self.all_alarm_tree._filter()
        self.notebook.tab(self.tab_all_analog, text=f"全部模拟量 ({len(ctx['analogs'])})")
        self.notebook.tab(self.tab_all_alarm, text=f"全部告警量 ({len(ctx['alarms'])})")
        self._last_context = (ctx['folder'], ctx['station_name'], ctx['protocol'])
        self._regen_message()

    def _update_overview(self, power_result, ups_bat_result, protocol):
        lines = []
        lines.append("=" * 60)
        lines.append(f"  协议版本: {protocol}")
        lines.append(f"  UPS&BAT 分区: {'存在' if power_result['has_ups_section'] else '不存在'}")
        lines.append("=" * 60)
        lines.append("")
        lines.append("【电源屏点位统计】")
        lines.append(f"  输入模拟量:   {len(power_result['input_analog']):>4} 个")
        lines.append(f"  开关状态量:   {len(power_result['state']):>4} 个")
        lines.append(f"  告警量:       {len(power_result['alarm']):>4} 个")
        lines.append(f"  输出模拟量:   {len(power_result['output_analog']):>4} 个")
        lines.append(f"  模块类型数:   {power_result['module_type_count']:>4} 个")
        lines.append(f"  模块实例数:   {sum(m['count'] for m in power_result['modules']):>4} 个")
        lines.append("")

        all_analogs = collect_all_analogs(power_result, ups_bat_result)
        all_alarms = collect_all_alarms(power_result, ups_bat_result)
        lines.append("【当前文件点位汇总（按实例展开）】")
        lines.append(f"  全部模拟量:   {len(all_analogs):>4} 条")
        lines.append(f"  全部告警量:   {len(all_alarms):>4} 条")
        lines.append("")
        n_an = len(self.all_analog_tree._checked_ids)
        n_al = len(self.all_alarm_tree._checked_ids)
        lines.append("【勾选关注点（决定报文数据内容）】")
        lines.append(f"  已勾选模拟量: {n_an} / {len(all_analogs)}  (勾选=有值, 未勾选=0)")
        lines.append(f"  已勾选告警:   {n_al} / {len(all_alarms)}  (勾选=报警, 未勾选=正常)")
        if n_an == 0:
            lines.append("  → 模拟量无勾选：按全量随机生成")
        if n_al == 0:
            lines.append("  → 告警无勾选：按左侧【全局报警/恢复】全量生成")
        lines.append("")

        lines.append("【UPS/BAT 统计】")
        lines.append(f"  UPS 设备数: {len(ups_bat_result['ups'])} 台")
        for ups in ups_bat_result['ups']:
            lines.append(f"    - {ups['name']}: 模拟量 {len(ups['analog'])} 个, "
                         f"告警量 {len(ups['alarm'])} 个")
        lines.append(f"  BAT 设备数: {len(ups_bat_result['bat'])} 台")
        for bat in ups_bat_result['bat']:
            lines.append(f"    - {bat['name']}: 模拟量 {len(bat['analog'])} 个, "
                         f"告警量 {len(bat['alarm'])} 个")
        lines.append("")
        lines.append("【分区定位（行索引）】")
        for name, idx in power_result['section_indices'].items():
            label = "未找到" if idx == -1 else f"行 {idx}"
            lines.append(f"  {name:<22}: {label}")

        self.overview_text.delete(1.0, tk.END)
        self.overview_text.insert(tk.END, "\n".join(lines))

    def _update_power_tree(self, power_result):
        tree = self.power_tree
        for item in tree.get_children():
            tree.delete(item)

        sections = [
            ('输入模拟量', power_result['input_analog']),
            ('开关状态量', power_result['state']),
            ('告警量', power_result['alarm']),
            ('输出模拟量', power_result['output_analog']),
        ]
        for name, points in sections:
            node = tree.insert("", "end",
                               text=f"{name}  ({len(points)} 个)",
                               open=True, tags=('section',))
            for i, point in enumerate(points, 1):
                tree.insert(node, "end", text=f"{i:>3}.  {point}", tags=('point',))
            if not points:
                tree.insert(node, "end", text="（无点位）", tags=('point',))

    def _update_module_tree(self, modules, type_count):
        tree = self.module_tree
        for item in tree.get_children():
            tree.delete(item)

        root = tree.insert("", "end",
                           text=f"模块类型总数: {type_count}",
                           open=True, tags=('header',))

        if not modules:
            tree.insert(root, "end", text="（无模块信息）", tags=('point',))
            return

        for i, mod in enumerate(modules, 1):
            mod_node = tree.insert(
                root, "end",
                text=f"{i}. 模块 {mod['name']}   数量: {mod['count']} 个",
                open=True, tags=('header',))

            for sub_name, sub_points, tag in [
                ('模拟量', mod['analog'], 'section'),
                ('状态量', mod['state'], 'sub'),
                ('告警量', mod['alarm'], 'sub'),
            ]:
                sub_node = tree.insert(
                    mod_node, "end",
                    text=f"{sub_name}  ({len(sub_points)} 个)",
                    open=False, tags=(tag,))
                for j, pt in enumerate(sub_points, 1):
                    tree.insert(sub_node, "end",
                                text=f"{j:>3}.  {pt}", tags=('point',))
                if not sub_points:
                    tree.insert(sub_node, "end", text="（无点位）", tags=('point',))

    def _update_ups_tree(self, ups_bat_result):
        tree = self.ups_tree
        for item in tree.get_children():
            tree.delete(item)

        for kind, label, modules in [
            ('ups', 'UPS 设备', ups_bat_result['ups']),
            ('bat', 'BAT 设备', ups_bat_result['bat']),
        ]:
            kind_node = tree.insert(
                "", "end",
                text=f"{label}  ({len(modules)} 台)",
                open=True, tags=('header',))
            if not modules:
                tree.insert(kind_node, "end", text="（未识别到设备）", tags=('point',))
                continue
            for i, mod in enumerate(modules, 1):
                mod_node = tree.insert(
                    kind_node, "end",
                    text=f"{i}. {mod['name']}",
                    open=True, tags=('header',))
                a_node = tree.insert(
                    mod_node, "end",
                    text=f"模拟量 ({len(mod['analog'])} 个)",
                    open=False, tags=('section',))
                for j, pt in enumerate(mod['analog'], 1):
                    tree.insert(a_node, "end", text=f"{j:>3}.  {pt}", tags=('point',))
                al_node = tree.insert(
                    mod_node, "end",
                    text=f"告警量 ({len(mod['alarm'])} 个)",
                    open=False, tags=('sub',))
                for j, pt in enumerate(mod['alarm'], 1):
                    tree.insert(al_node, "end", text=f"{j:>3}.  {pt}", tags=('point',))

    # -------------------- 报文生成 --------------------
    def _build_checked_keys(self, station_name=None):
        analog_keys, alarm_keys = set(), set()
        an_items = getattr(self.all_analog_tree, '_all_items', [])
        for gid in getattr(self.all_analog_tree, '_checked_ids', set()):
            if 0 <= gid < len(an_items):
                entry = an_items[gid]
                if len(entry) == 3:
                    station, src, pt = entry
                    if station_name is not None and station != station_name:
                        continue
                else:
                    src, pt = entry
                analog_keys.add(f"{src}|{pt}")
        al_items = getattr(self.all_alarm_tree, '_all_items', [])
        for gid in getattr(self.all_alarm_tree, '_checked_ids', set()):
            if 0 <= gid < len(al_items):
                entry = al_items[gid]
                if len(entry) == 3:
                    station, src, pt = entry
                    if station_name is not None and station != station_name:
                        continue
                else:
                    src, pt = entry
                alarm_keys.add(f"{src}|{pt}")
        return analog_keys, alarm_keys

    def _build_checked_keys_for_context(self, ctx):
        """根据每个文件独立保存的勾选状态构建发送点位集合。"""
        analog_keys, alarm_keys = set(), set()
        for idx in ctx.get('analog_checked_ids', set()):
            if 0 <= idx < len(ctx.get('analogs', [])):
                entry = ctx['analogs'][idx]
                analog_keys.add(f"{entry[1]}|{entry[2]}")
        for idx in ctx.get('alarm_checked_ids', set()):
            if 0 <= idx < len(ctx.get('alarms', [])):
                entry = ctx['alarms'][idx]
                alarm_keys.add(f"{entry[1]}|{entry[2]}")
        return analog_keys, alarm_keys

    def _schedule_regen(self):
        """勾选变化后自动重新生成报文（带防抖）。"""
        if self._regen_after_id:
            try:
                self.root.after_cancel(self._regen_after_id)
            except Exception:
                pass
        self._regen_after_id = self.root.after(400, self._do_regen)

    def _do_regen(self):
        self._regen_after_id = None
        if self._last_context:
            self._regen_message()

    @staticmethod
    def _normalize_checked(analog_keys, alarm_keys):
        """模拟量与告警互不牵连：某类完全没有勾选时，该类退回全量原行为。"""
        return (analog_keys or None), (alarm_keys or None)

    def _regen_message(self, reseed=False):
        contexts = getattr(self, 'file_contexts', [])
        ctx = getattr(self, '_displayed_context', None)
        if not contexts or not ctx:
            self.message_text.delete(1.0, tk.END)
            self.message_text.insert(tk.END, "请先点击“解析并展示”，然后在左侧点击要查看的文件。")
            return
        if reseed:
            # 只有明确要求“重新生成”时才换一批随机值，其余情况保持稳定，便于核对
            self._value_seed = random.randrange(1, 1 << 30)
        self._save_current_file_checks()
        station_name = ctx['station_name']
        analog_keys, alarm_keys = self._build_checked_keys(station_name)
        analog_arg, alarm_arg = self._normalize_checked(analog_keys, alarm_keys)
        try:
            offset_hours = -int(self.time_offset.get())
        except Exception:
            offset_hours = 0
        common = dict(station_index=1, sn=1, protocol=ctx['protocol'],
                      zero_analog=self.zero_analog.get(),
                      analog_checked_keys=analog_arg, alarm_checked_keys=alarm_arg,
                      files_data=ctx.get('lines'), value_seed=self._value_seed)
        try:
            power_msg = get_powerdh_code(
                ctx['folder'], station_name, True, True, True,
                self.is_alarm.get(), self.func, **common)
            formatted_power = self.func.deal_data(power_msg, fix_hour=offset_hours, isformat=True)
        except Exception as e:
            formatted_power = f"生成失败: {e}"
        try:
            ups_msg = get_powerdh_anolog(
                ctx['folder'], station_name, self.is_alarm.get(), True, True,
                self.func, **common)
            formatted_ups = self.func.deal_data(ups_msg, fix_hour=offset_hours, isformat=True)
        except Exception as e:
            formatted_ups = f"生成失败: {e}"
        station = ctx.get('station')
        station_desc = (f"数据库站点：{station['name']} | 站点号：{station['station_no']}"
                        if station else "数据库站点：未匹配（允许预览，禁止发送和校验）")
        analog_desc = (f"{len(analog_keys)} 个（未勾选的点位为 0）" if analog_arg is not None
                       else "无勾选（全量随机）")
        alarm_desc = (f"{len(alarm_keys)} 个（按全局{'报警' if self.is_alarm.get() else '恢复'}置位）"
                      if alarm_arg is not None
                      else f"无勾选（按全局{'报警' if self.is_alarm.get() else '恢复'}全量生成）")
        summary = (f"当前文件：{ctx['file_name']} | 协议：{ctx['protocol']}\n{station_desc}\n"
                   f"模拟量勾选：{analog_desc}；告警勾选：{alarm_desc}\n"
                   "提示：预览值与发送值一致（同一随机种子）；预览不会发送。\n\n")
        chunk = ("=" * 68 + f"\n站点：{station_name} | 文件：{ctx['file_name']} | 协议：{ctx['protocol']}\n" + "=" * 68 +
                 "\n【电源屏报文 (Message Type 0x30)】\n" + formatted_power +
                 "\n\n【UPS/BAT 报文 (Message Type 0x33)】\n" + formatted_ups + "\n")
        self.message_text.delete(1.0, tk.END)
        self.message_text.insert(tk.END, summary + chunk)

    # -------------------- 数据库、发送、校验 --------------------
    def _build_send_tab(self):
        outer = ttk.Frame(self.tab_send, padding=8)
        outer.pack(fill=BOTH, expand=True)
        db = ttk.LabelFrame(outer, text="数据库连接（与站点获取、校验共用）", padding=8)
        db.pack(fill=X, pady=(0, 8))
        row1 = ttk.Frame(db); row1.pack(fill=X, pady=2)
        ttk.Label(row1, text="主机").pack(side=LEFT)
        ttk.Entry(row1, textvariable=self.db_host, width=16).pack(side=LEFT, padx=4)
        ttk.Label(row1, text="端口").pack(side=LEFT, padx=(8, 0))
        ttk.Entry(row1, textvariable=self.db_port, width=7).pack(side=LEFT, padx=4)
        ttk.Label(row1, text="数据库").pack(side=LEFT, padx=(8, 0))
        ttk.Entry(row1, textvariable=self.db_name, width=12).pack(side=LEFT, padx=4)
        row2 = ttk.Frame(db); row2.pack(fill=X, pady=2)
        ttk.Label(row2, text="用户名").pack(side=LEFT)
        ttk.Entry(row2, textvariable=self.db_user, width=16).pack(side=LEFT, padx=4)
        ttk.Label(row2, text="密码").pack(side=LEFT, padx=(8, 0))
        ttk.Entry(row2, textvariable=self.db_pass, width=16, show="*").pack(side=LEFT, padx=4)
        ttk.Button(row2, text="获取数据连接并更新左侧站点", command=self.fetch_sites_from_db).pack(side=LEFT, padx=8)
        send = ttk.LabelFrame(outer, text="网络配置与发送", padding=8)
        send.pack(fill=X, pady=(0, 8))
        r1 = ttk.Frame(send); r1.pack(fill=X, pady=3)
        ttk.Label(r1, text="发送模式").pack(side=LEFT)
        ttk.Combobox(r1, textvariable=self.send_mode, values=["单站发送", "全站发送"], state="readonly", width=12).pack(side=LEFT, padx=4)
        ttk.Label(r1, text="源 IP（在左侧已选择文件/站点中选择）").pack(side=LEFT, padx=(8, 2))
        ttk.Entry(r1, textvariable=self.source_ip, width=14, state="readonly").pack(side=LEFT, padx=3)
        ttk.Label(r1, text="统一目标 IP（默认 db_host）").pack(side=LEFT, padx=(8, 2))
        ttk.Entry(r1, textvariable=self.db_host, width=16, state="readonly").pack(side=LEFT, padx=4)
        ttk.Label(r1, text="目标端口").pack(side=LEFT, padx=(8, 0))
        ttk.Entry(r1, textvariable=self.target_port, width=7).pack(side=LEFT, padx=4)
        ttk.Label(r1, text="源端口").pack(side=LEFT, padx=(8, 0))
        ttk.Entry(r1, textvariable=self.source_port, width=7).pack(side=LEFT, padx=4)
        ttk.Label(r1, text="(源 IP 上绑定失败时自动改用随机端口)",
                  foreground="#888").pack(side=LEFT, padx=(4, 0))
        r2 = ttk.Frame(send); r2.pack(fill=X, pady=3)
        ttk.Label(r2, text="报文时间").pack(side=LEFT)
        ttk.Combobox(r2, textvariable=self.time_offset, values=["-8", "0", "+8"], state="readonly", width=8).pack(side=LEFT, padx=4)
        ttk.Label(r2, text="小时（默认 0） 发送间隔秒").pack(side=LEFT, padx=(8, 2))
        ttk.Entry(r2, textvariable=self.send_interval, width=8).pack(side=LEFT, padx=4)
        r3 = ttk.Frame(send); r3.pack(fill=X, pady=3)
        ttk.Label(r3, text="随机抽取比例").pack(side=LEFT)
        ttk.Combobox(r3, textvariable=self.random_percent, values=["10", "30", "50", "70", "100"], state="readonly", width=8).pack(side=LEFT, padx=4)
        ttk.Button(r3, text="随机抽取模拟和报警", command=self.random_select_points).pack(side=LEFT, padx=8)
        ttk.Button(r3, text="生成报文预览", command=lambda: self._regen_message(reseed=True)).pack(side=LEFT, padx=4)
        r4 = ttk.Frame(send); r4.pack(fill=X, pady=5)
        ttk.Button(r4, text="开始发送", command=self.start_send).pack(side=LEFT, padx=4)
        ttk.Button(r4, text="停止发送", command=self.stop_send).pack(side=LEFT, padx=4)
        ttk.Button(r4, text="校验所选模拟量和报警", command=self.validate_sent_points).pack(side=LEFT, padx=12)
        self.send_result_text = scrolledtext.ScrolledText(outer, height=8, font=("Consolas", 9))
        self.send_result_text.pack(fill=BOTH, expand=True, pady=(5, 0))

    def _db_connect(self):
        if not PYMYSQL_AVAILABLE:
            raise RuntimeError("未安装 pymysql，请运行 pip install pymysql")
        return pymysql.connect(host=self.db_host.get().strip(), port=int(self.db_port.get()),
            user=self.db_user.get().strip(), password=self.db_pass.get(),
            database=self.db_name.get().strip(), charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor, connect_timeout=8)

    @staticmethod
    def _name_similarity(a, b):
        return difflib.SequenceMatcher(None, str(a or "").casefold(), str(b or "").casefold()).ratio()

    @staticmethod
    def _digits_signature(name):
        return re.findall(r"\d+", str(name or ""))

    def _safe_name_match(self, a, b):
        # 保护设备编号：数字序列不一致时，不自动认定为同一个设备。
        if self._digits_signature(a) != self._digits_signature(b):
            return False
        return self._name_similarity(a, b) >= 0.8

    def fetch_sites_from_db(self):
        try:
            conn = self._db_connect()
            try:
                with conn.cursor() as cur:
                    cur.execute("""SELECT a.IP, b.STATION_NAME, b.STATION_NO
                        FROM dic_mss_netaddress_config a
                        RIGHT JOIN dic_station b ON a.STATION_NO=b.STATION_NO
                        WHERE (a.sys_no=6 AND a.master=1) OR a.IP IS NULL""")
                    rows = cur.fetchall()
            finally:
                conn.close()
            self.site_info_list = []
            for row in rows:
                name = str(row.get("STATION_NAME") or "").strip()
                ip = str(row.get("IP") or "").strip()
                no = row.get("STATION_NO")
                if name and no is not None:
                    self.site_info_list.append({'name': name, 'ip': ip, 'station_no': no, 'target_ip': self.db_host.get().strip()})
            self._match_selected_files_to_sites(log_only=False)
            self._refresh_file_list()
            # 保持当前文件选择，并同步选中站点及源 IP。
            sel = self.station_list.curselection()
            if sel:
                self._on_station_select(None)
            self._send_log(f"数据库连接成功，获取站点 {len(self.site_info_list)} 个；站点信息已更新到左侧“已选择文件 / 站点”列表")
        except Exception as e:
            self._send_log(f"获取数据连接/站点失败：{e}")
            traceback.print_exc()

    def _find_site_for_name(self, name):
        exact = [site for site in self.site_info_list if site['name'].casefold() == str(name).casefold()]
        if len(exact) == 1:
            return exact[0]
        candidates = [site for site in self.site_info_list if self._safe_name_match(name, site['name'])]
        return candidates[0] if len(candidates) == 1 else None

    def _match_selected_files_to_sites(self, log_only=False):
        if not self.site_info_list:
            return
        for ctx in getattr(self, 'file_contexts', []):
            name = ctx['station_name']
            exact = [s for s in self.site_info_list if s['name'].casefold() == name.casefold()]
            if len(exact) == 1:
                ctx['station'] = exact[0]
                ctx['station_match_type'] = 'exact'
                continue
            candidates = [s for s in self.site_info_list if self._safe_name_match(name, s['name'])]
            if len(candidates) == 1:
                ctx['station'] = candidates[0]
                ctx['station_match_type'] = 'similar'
                if not log_only:
                    self._send_log(f"文件站点 {name} 使用相似匹配：{candidates[0]['name']}")
            else:
                ctx['station'] = None
                ctx['station_match_type'] = None
                if not log_only:
                    msg = "未匹配到站点" if not candidates else "存在多个相似站点"
                    self._send_log(f"警告：文件 {name} {msg}；可解析预览，但禁止发送和校验")

    def _send_log(self, msg):
        """发送日志可能来自子线程：子线程只入队，由主线程刷新控件。"""
        if threading.current_thread() is threading.main_thread():
            self._append_send_log(msg)
        else:
            if self.send_log_queue.qsize() > 2000:
                try:
                    self.send_log_queue.get_nowait()
                except queue.Empty:
                    pass
            self.send_log_queue.put(msg)

    def _append_send_log(self, msg):
        try:
            self.send_result_text.insert(tk.END, f"[{time.strftime('%H:%M:%S')}] {msg}\n")
            self.send_result_text.see(tk.END)
            if int(self.send_result_text.index('end-1c').split('.')[0]) > 2000:
                self.send_result_text.delete('1.0', '1000.0')
        except Exception:
            self._log(msg)

    def random_select_points(self):
        if not self.file_contexts or not getattr(self, '_displayed_context', None):
            self._send_log("请先选择文件并点击“解析并展示”")
            return
        try:
            ratio = max(0.0, min(1.0, int(self.random_percent.get()) / 100.0))
        except Exception:
            self._send_log("随机抽取比例无效")
            return

        if self.send_mode.get() == "全站发送":
            targets = [ctx for ctx in self.file_contexts if ctx.get('station')]
            if not targets:
                self._send_log("没有匹配数据库站点的文件，无法按全站随机抽取")
                return
        else:
            targets = [self._displayed_context]

        total_a = total_l = 0
        for ctx in targets:
            for items_key, checked_key in (("analogs", "analog_checked_ids"), ("alarms", "alarm_checked_ids")):
                count = len(ctx.get(items_key, []))
                n = max(1, int(math.floor(count * ratio + 0.5))) if count else 0
                ctx[checked_key] = set(random.sample(range(count), min(n, count))) if n else set()
            total_a += len(ctx.get('analog_checked_ids', set()))
            total_l += len(ctx.get('alarm_checked_ids', set()))

        # 将当前展示文件的抽取结果同步回表格；其他站点的勾选状态保存在各自上下文。
        current = self._displayed_context
        self.all_analog_tree._checked_ids = set(current.get('analog_checked_ids', set()))
        self.all_analog_tree._filter()
        self.all_alarm_tree._checked_ids = set(current.get('alarm_checked_ids', set()))
        self.all_alarm_tree._filter()
        self._schedule_regen()
        mode_desc = "全站" if self.send_mode.get() == "全站发送" else "当前单站"
        self._send_log(f"{mode_desc}随机抽取完成：比例 {int(ratio*100)}%，覆盖站点 {len(targets)} 个，模拟量共 {total_a} 个，告警量共 {total_l} 个。各站点独立抽取；报警/恢复由左侧处理选项统一控制。")

    def _selected_contexts_for_send(self):
        """单站发送必须只发“当前展示的那个文件”，避免同站点号多文件被一起发出。"""
        if self.send_mode.get() == "单站发送":
            if not self.selected_site:
                raise RuntimeError("请先在左侧“已选择文件 / 站点”列表中选择一个已匹配站点")
            station_no = self.selected_site['station_no']
            current = getattr(self, '_displayed_context', None)
            if current and current.get('station') and current['station']['station_no'] == station_no:
                return [current]
            by_no = [c for c in self.file_contexts
                     if c.get('station') and c['station']['station_no'] == station_no]
            by_name = [c for c in by_no if c['station_name'].casefold() == self.selected_site['name'].casefold()]
            candidates = by_name or by_no
            if not candidates:
                raise RuntimeError("当前选中站点没有匹配的已解析文件，禁止发送")
            if len(candidates) > 1:
                names = '、'.join(sorted(c['file_name'] for c in candidates))
                raise RuntimeError(f"站点 {self.selected_site['name']} 对应多个已解析文件（{names}），"
                                   "请在左侧点选要发送的那一个文件后再发送")
            return candidates
        contexts = [c for c in self.file_contexts if c.get('station')]
        if not contexts:
            raise RuntimeError("没有匹配数据库站点的文件，禁止全站发送")
        return contexts

    def _generate_raw(self, ctx, kind, analog_keys, alarm_keys, cfg, sn=1):
        """注意：只在发送线程里调用，所有可变配置都来自 cfg 快照，不读 Tk 变量。"""
        station = ctx['station']
        if not station:
            raise RuntimeError(f"文件 {ctx['file_name']} 未匹配站点，禁止发送")
        analog_arg, alarm_arg = self._normalize_checked(analog_keys, alarm_keys)
        kwargs = dict(station_index=station['station_no'], sn=sn, protocol=ctx['protocol'],
                      zero_analog=cfg['zero_analog'], analog_checked_keys=analog_arg,
                      alarm_checked_keys=alarm_arg, files_data=ctx.get('lines'),
                      value_seed=cfg['value_seed'])
        if kind == 'power':
            msg = get_powerdh_code(ctx['folder'], ctx['station_name'], True, True, True,
                                   cfg['is_alarm'], self.func, **kwargs)
        else:
            msg = get_powerdh_anolog(ctx['folder'], ctx['station_name'], cfg['is_alarm'],
                                     True, True, self.func, **kwargs)
        # deal_data 的 fix_hour 采用“当前时间 - fix_hour小时”，传入负值实现明确的加减偏移。
        raw_hex, stamp = self.func.deal_data(msg, fix_hour=-cfg['time_offset'],
                                             isformat=False, return_data_type=2)
        raw_hex = re.sub(r'[^0-9A-Fa-f]', '', raw_hex)
        if not raw_hex:
            raise ValueError('生成的报文为空')
        if len(raw_hex) % 2:
            # 不能截断一个字符合成，宁可中止这一次发送
            raise ValueError(f'报文十六进制长度为奇数（{len(raw_hex)}），已中止发送')
        return bytes.fromhex(raw_hex), int(stamp), self.func.data_format(raw_hex)

    def start_send(self):
        self._save_current_file_checks()
        if self._send_thread and self._send_thread.is_alive():
            self._send_log("发送任务已经在运行，请先点击“停止发送”")
            return
        try:
            if not self.site_info_list:
                raise RuntimeError("请先点击“获取数据连接并更新左侧站点”")
            contexts = self._selected_contexts_for_send()
            # 主线程一次性取值，子线程只读这份快照（子线程读 Tk 变量会偶发崩溃）
            try:
                cfg = {
                    'target_ip': self.db_host.get().strip(),
                    'target_port': int(self.target_port.get()),
                    'source_port': int(self.source_port.get()),
                    'is_alarm': bool(self.is_alarm.get()),
                    'zero_analog': bool(self.zero_analog.get()),
                    'time_offset': int(self.time_offset.get()),
                    'interval': float(self.send_interval.get()),
                    'value_seed': self._value_seed,
                }
            except Exception as e:
                raise RuntimeError(f"网络/时间参数无效：{e}")
            self._last_sent.clear()
            self._send_stop.clear()
            self._send_running = True
            self._send_thread = threading.Thread(
                target=self._send_loop_once_or_repeat, args=(contexts, cfg), daemon=True)
            self._send_thread.start()
            self._send_log(f"发送线程已启动，站点数 {len(contexts)}，"
                           f"目标 {cfg['target_ip']}:{cfg['target_port']}")
        except Exception as e:
            self._send_log(str(e))

    def _send_loop_once_or_repeat(self, contexts, cfg):
        try:
            while not self._send_stop.is_set():
                for ctx in contexts:
                    if self._send_stop.is_set():
                        break
                    station = ctx['station']
                    if not station or not station.get('ip'):
                        self._send_log(f"站点 {ctx['station_name']} 缺少源 IP，跳过")
                        continue
                    analog_keys, alarm_keys = self._build_checked_keys_for_context(ctx)
                    sock = None
                    try:
                        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                        try:
                            sock.bind((station['ip'], cfg['source_port']))
                            local_desc = f"{station['ip']}:{cfg['source_port']}"
                        except OSError as bind_err:
                            sock.bind(('', 0))
                            local_desc = f"随机端口:{sock.getsockname()[1]}"
                            self._send_log(f"源 {station['ip']}:{cfg['source_port']} 绑定失败（{bind_err}），"
                                           "已改用系统随机端口")
                        target = (cfg['target_ip'], cfg['target_port'])
                        sent_stamps = []
                        for kind in ('power', 'ups'):
                            self._sn_counter = self._sn_counter % 0xFFFFFFFE + 1
                            packet, stamp, _ = self._generate_raw(
                                ctx, kind, analog_keys, alarm_keys, cfg, self._sn_counter)
                            sock.sendto(packet, target)
                            sent_stamps.append(stamp)
                            self._send_log(
                                f"已发送 {ctx['station_name']} {kind} 报文，源 {local_desc} -> "
                                f"目标 {target[0]}:{target[1]}，序号 {self._sn_counter}，"
                                f"时间戳 {stamp}，长度 {len(packet)} 字节")
                        self._last_sent = [x for x in self._last_sent
                                           if x['context']['station_name'] != ctx['station_name']]
                        self._last_sent.append({'context': ctx, 'timestamps': sent_stamps,
                                                'analog_keys': set(analog_keys),
                                                'alarm_keys': set(alarm_keys)})
                    except Exception as e:
                        self._send_log(f"站点 {ctx['station_name']} 发送失败：{e}")
                    finally:
                        if sock:
                            sock.close()
                # 沿用 DH_TTK 的循环发送方式；设置为 0 或负数时只发送一轮。
                if cfg['interval'] <= 0 or self._send_stop.wait(cfg['interval']):
                    break
        finally:
            self._send_running = False
            self._send_log("发送任务结束")

    def stop_send(self):
        """只置标志，由发送线程自己在 finally 里收尾（否则会开出第二条线程重复发送）。"""
        if self._send_thread and self._send_thread.is_alive():
            self._send_stop.set()
            self._send_log("已请求停止发送")
        else:
            self._send_running = False
            self._send_log("当前没有正在运行的发送任务")

    def validate_sent_points(self):
        if not self._last_sent:
            self._send_log("没有本次发送记录，请先发送报文")
            return
        analog_results, alarm_results = [], []
        try:
            conn = self._db_connect()
            try:
                for sent in self._last_sent:
                    ctx = sent['context']; site = ctx.get('station')
                    if not site:
                        continue
                    station_no = site['station_no']
                    analog_keys = list(sent['analog_keys'])
                    alarm_keys = list(sent['alarm_keys'])
                    # 同一站点按报文来源分组查询，避免每个点位都重复访问数据库。
                    analog_rows_by_stamp = {}
                    for key in analog_keys:
                        source_name, point_name = key.split('|', 1)
                        stamp_index = 1 if source_name.startswith(('UPS-', 'BAT-')) else 0
                        stamp = sent['timestamps'][stamp_index] if len(sent['timestamps']) > stamp_index else int(time.time())
                        if stamp not in analog_rows_by_stamp:
                            with conn.cursor() as cur:
                                cur.execute("""SELECT b.DEVICE_NAME,b.STATION_NO,c.STATION_NAME
                                    FROM ftp_db.t_mq_powerquantity_currentvalue a
                                    LEFT JOIN base.dic_device b ON a.DeviceNo=b.device_no
                                    LEFT JOIN base.dic_station c ON b.STATION_NO=c.STATION_NO
                                    WHERE b.STATION_NO=%s AND a.Stamp BETWEEN %s AND %s""",
                                    (station_no, stamp - 5, stamp + 5))
                                analog_rows_by_stamp[stamp] = cur.fetchall()
                        analog_results.append(self._match_validation_row(point_name, site, analog_rows_by_stamp[stamp], '模拟量'))
                    alarm_rows = None
                    if alarm_keys:
                        with conn.cursor() as cur:
                            cur.execute("""SELECT DEVICE_NAME,STATION_NO,STATION_NAME
                                FROM base.alarm_history
                                WHERE sys_no=6 AND STATION_NO=%s AND RECOVER_TIME IS NULL""", (station_no,))
                            alarm_rows = cur.fetchall()
                    for key in alarm_keys:
                        point_name = key.split('|', 1)[-1]
                        alarm_results.append(self._match_validation_row(point_name, site, alarm_rows or [], '告警量'))
            finally:
                conn.close()
            self._show_validation_results(analog_results, alarm_results)
        except Exception as e:
            self._send_log(f"数据库校验异常：{e}")
            traceback.print_exc()

    @staticmethod
    def _normalize_for_match(name):
        """校验用归一化：去掉模块实例号（TH1-1电压 → TH1电压）和空白，避免系统性误判“失败”。

        `-48V电源` 这类真带负号的名字不会被误删（要求 -数字 前面紧跟字母/数字/汉字）。
        """
        text = str(name or '').strip().casefold()
        text = re.sub(r'(?<=[0-9a-z\u4e00-\u9fff])-\d+(?=\D|$)', '', text)
        return re.sub(r'[\s_]+', '', text)

    def _match_validation_row(self, point_name, site, rows, kind):
        target = self._normalize_for_match(point_name)
        exact = next((r for r in rows
                      if self._normalize_for_match(r.get('DEVICE_NAME')) == target), None)
        if exact:
            return {'point': point_name, 'db_name': exact.get('DEVICE_NAME'),
                    'station': exact.get('STATION_NAME') or site['name'], 'status': '通过'}
        similar = [r for r in rows
                   if self._safe_name_match(target, self._normalize_for_match(r.get('DEVICE_NAME')))]
        if similar:
            best = max(similar, key=lambda r: self._name_similarity(
                target, self._normalize_for_match(r.get('DEVICE_NAME'))))
            return {'point': point_name, 'db_name': best.get('DEVICE_NAME'),
                    'station': best.get('STATION_NAME') or site['name'], 'status': '通过（相似）'}
        return {'point': point_name, 'db_name': '未找到', 'station': site['name'],
                'status': '失败：数据库未找到'}

    def _show_validation_results(self, analog_rows, alarm_rows):
        """在同一个窗口中用 Notebook 分页展示模拟量、告警量校验结果。"""
        win = tk.Toplevel(self.root)
        self.apply_window_icon(win)
        win.title("报文点位校验结果")
        win.geometry("1120x680")
        win.minsize(850, 480)

        notebook = ttk.Notebook(win)
        notebook.pack(fill=BOTH, expand=True, padx=8, pady=8)

        def build_page(tab_title, rows):
            page = ttk.Frame(notebook)
            notebook.add(page, text=tab_title)

            filter_frame = ttk.Frame(page)
            filter_frame.pack(fill=X, padx=8, pady=(8, 4))
            ttk.Label(filter_frame, text="站点：").pack(side=LEFT)
            station_var = tk.StringVar(value="全部站点")
            station_values = ["全部站点"] + sorted({str(r.get('station') or '') for r in rows if r.get('station')})
            station_box = ttk.Combobox(filter_frame, textvariable=station_var,
                                       values=station_values, state="readonly", width=24)
            station_box.pack(side=LEFT, padx=(0, 12))

            ttk.Label(filter_frame, text="结果：").pack(side=LEFT)
            result_var = tk.StringVar(value="全部结果")
            result_values = ["全部结果", "通过", "通过（相似）", "失败"]
            result_box = ttk.Combobox(filter_frame, textvariable=result_var,
                                      values=result_values, state="readonly", width=16)
            result_box.pack(side=LEFT, padx=(0, 12))

            ttk.Label(filter_frame, text="点位搜索：").pack(side=LEFT)
            search_var = tk.StringVar()
            search_entry = ttk.Entry(filter_frame, textvariable=search_var, width=24)
            search_entry.pack(side=LEFT, padx=(0, 8))
            reset_btn = ttk.Button(filter_frame, text="重置筛选")
            reset_btn.pack(side=LEFT)

            table_frame = ttk.Frame(page)
            table_frame.pack(fill=BOTH, expand=True, padx=8, pady=4)
            cols = ('点表点位名称', '数据库设备名称', '站点', '结果')
            tree = ttk.Treeview(table_frame, columns=cols, show='headings')
            widths = (340, 340, 190, 150)
            for col, width in zip(cols, widths):
                tree.heading(col, text=col)
                tree.column(col, width=width, minwidth=100, anchor=W, stretch=True)
            ybar = ttk.Scrollbar(table_frame, orient=VERTICAL, command=tree.yview)
            xbar = ttk.Scrollbar(table_frame, orient=HORIZONTAL, command=tree.xview)
            tree.configure(yscrollcommand=ybar.set, xscrollcommand=xbar.set)
            tree.grid(row=0, column=0, sticky='nsew')
            ybar.grid(row=0, column=1, sticky='ns')
            xbar.grid(row=1, column=0, sticky='ew')
            table_frame.rowconfigure(0, weight=1)
            table_frame.columnconfigure(0, weight=1)

            summary = ttk.Label(page, anchor=W)
            summary.pack(fill=X, padx=10, pady=(2, 8))

            def refresh(*_):
                selected_station = station_var.get()
                selected_result = result_var.get()
                keyword = search_var.get().strip().casefold()
                filtered = []
                for row in rows:
                    status = str(row.get('status') or '')
                    if selected_station != '全部站点' and row.get('station') != selected_station:
                        continue
                    if selected_result == '通过' and status != '通过':
                        continue
                    if selected_result == '通过（相似）' and status != '通过（相似）':
                        continue
                    if selected_result == '失败' and '失败' not in status:
                        continue
                    if keyword and keyword not in (str(row.get('point') or '') + ' ' + str(row.get('db_name') or '')).casefold():
                        continue
                    filtered.append(row)
                tree.delete(*tree.get_children())
                for row in filtered:
                    tree.insert('', 'end', values=(row.get('point', ''), row.get('db_name', ''),
                                                   row.get('station', ''), row.get('status', '')))
                passed = sum('通过' in str(r.get('status', '')) for r in filtered)
                failed = sum('失败' in str(r.get('status', '')) for r in filtered)
                summary.config(text=f"当前显示 {len(filtered)} / {len(rows)} 个点位；通过 {passed} 个；失败 {failed} 个")

            station_box.bind('<<ComboboxSelected>>', refresh)
            result_box.bind('<<ComboboxSelected>>', refresh)
            search_var.trace_add('write', refresh)
            reset_btn.config(command=lambda: (station_var.set('全部站点'), result_var.set('全部结果'), search_var.set('')))
            refresh()
            return page

        build_page("模拟量校验", analog_rows)
        build_page("报警校验", alarm_rows)

        bottom = ttk.Frame(win)
        bottom.pack(fill=X, padx=8, pady=(0, 8))
        ttk.Label(bottom, text=f"模拟量 {len(analog_rows)} 条；报警 {len(alarm_rows)} 条").pack(side=LEFT)
        ttk.Label(bottom, foreground="#888",
                  text="　注：报警校验匹配的是“当前仍未恢复的告警”，未限定时间窗，请结合发送时间人工确认。").pack(side=LEFT)
        ttk.Button(bottom, text="关闭", command=win.destroy).pack(side=RIGHT)

    # -------------------- 关闭 --------------------
    def on_close(self):
        # 先让发送线程自己退出，避免关闭窗口后仍有线程在发包
        self._send_stop.set()
        if self._send_thread and self._send_thread.is_alive():
            self._send_thread.join(1.5)
        if self._regen_after_id:
            try:
                self.root.after_cancel(self._regen_after_id)
            except Exception:
                pass
        if self.after_id:
            try:
                self.root.after_cancel(self.after_id)
            except Exception:
                pass
        sys.stdout = self.original_stdout
        self.root.destroy()


def _log_dir():
    """日志写在 exe（或脚本）同目录，不依赖双击启动时的工作目录。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.dirname(os.path.abspath(__file__))


def main():
    try:
        root = tk.Tk()
        style = ttk.Style(root)
        style.theme_use('classic')
        app = PointTableApp(root)
        root.protocol("WM_DELETE_WINDOW", app.on_close)
        root.mainloop()
    except Exception:
        log_path = os.path.join(_log_dir(), "error.log")
        try:
            with open(log_path, "w", encoding="utf-8") as f:
                traceback.print_exc(file=f)
        except Exception:
            log_path = "error.log"
            try:
                with open(log_path, "w", encoding="utf-8") as f:
                    traceback.print_exc(file=f)
            except Exception:
                pass
        try:
            import tkinter.messagebox as msgbox
            msgbox.showerror("程序启动失败", f"请查看 {log_path} 获取详细信息")
        except Exception:
            pass
        sys.exit(1)


if __name__ == "__main__":
    main()