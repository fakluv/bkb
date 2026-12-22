# -*- coding: utf-8 -*-
"""
DCS 拓扑数据校验工具 v4.0

相对 v2.2 的变化：
  1. 新增「版本」下拉：拓扑表校验 / DCS 1 / DCS 3-4 / Disney
     - 拓扑表校验：保持 v2.2 原有的 9 列拓扑表 xlsx 读取方式（完全兼容）
     - DCS 1     ：NEConfigData.ini + SwitchAndPortRelationConfigData.ini + IP地址规划表 xlsx
     - DCS 3-4   ：NMSConfig.INI（[SwitchAndPort] 平表）
     - Disney    ：正线 xlsx + 试车线 xlsx（[SwitchAndPort] 平表）
  2. 新增「自查文件」按钮 + 「自查结果」标签页（支持导出）
     直接自查文件区里已选的文件本身，不二次选文件、不与 API/数据库比对。
     自查项：端口号重复 / IP格式错误 / 端口号越界 / IP冲突与字段缺失 /
              DCS1 两文件对应性 / 交换机重名或IP重复 / 多份平表交换机重名
  3. 新增注册表缓存（HKCU\\Software\\DCS\\TopologyCheck）：版本、各文件路径、
     API 地址、数据库参数、过滤勾选项
  4. DCS 1 / DCS 3-4 / Disney 的比对改为「按交换机名全局匹配」：
     先按站点拉全 API 数据 → 汇总成 交换机名 → 端口表 → 再与文件按交换机名比对
     交换机级同时比对：交换机名（完全相等才配对）与交换机 IP（取自 API 的
     group.switchBoard[].ip，对比文件里的 SwitchIP / NE 的 IP）
"""

import os
import sys
import re
import queue
import base64
import threading
import traceback
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime


def _app_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


APP_DIR = _app_dir()


def _show_fatal(msg, title="启动失败"):
    """无控制台也能弹框提示的兜底"""
    try:
        import ctypes
        ctypes.windll.user32.MessageBoxW(0, str(msg), str(title), 0x10)  # MB_ICONERROR
    except Exception:
        pass


# ============================================================
# 1. 依赖导入（失败要可见、可提示）
# ============================================================
try:
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox, scrolledtext
except Exception as e:
    _show_fatal(f"tkinter 不可用：\n{e}\n\n请确认 Python 安装时勾选了 tcl/tk。")
    raise

try:
    import requests
    import pymysql
    from openpyxl import load_workbook, Workbook
    from openpyxl.styles import Alignment, Font
    from openpyxl.utils import get_column_letter
except Exception as e:
    _show_fatal(
        f"依赖库导入失败：\n{e}\n\n"
        f"请先执行：pip install requests pymysql openpyxl"
    )
    raise

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

try:
    import winreg
except ImportError:
    winreg = None

import json
import csv


# ============================================================
# 2. 常量
# ============================================================
VER_TOPOLOGY = "拓扑表校验"
VER_DCS1     = "DCS 1"
VER_DCS34    = "DCS 3-4"
VER_DISNEY   = "Disney"
VERSIONS = [VER_TOPOLOGY, VER_DCS1, VER_DCS34, VER_DISNEY]

LINE_MAIN = "正线"
LINE_TEST = "试车线"

REG_PATH = r"Software\DCS\TopologyCheck"

# 比对状态
ST_SUCCESS       = "success"
ST_MISMATCH      = "mismatch"
ST_MISSING_JSON  = "missing_json"
ST_MISSING_EXCEL = "missing_excel"
ST_ERROR         = "error"
ST_DUPLICATE     = "duplicate"
ST_INVALID_IP    = "invalid_ip"

STATUS_LABEL = {
    ST_SUCCESS: "一致",
    ST_MISMATCH: "值不一致",
    ST_MISSING_JSON: "JSON 缺失",
    ST_MISSING_EXCEL: "文件缺失",
    ST_ERROR: "错误",
    ST_DUPLICATE: "端口重复",
    ST_INVALID_IP: "IP格式错误",
}
FAIL_STATUSES = {ST_MISMATCH, ST_MISSING_JSON, ST_MISSING_EXCEL,
                 ST_ERROR, ST_DUPLICATE, ST_INVALID_IP}

# 条件筛选的「全部」占位值
FILTER_ALL_STATION = "全部站点"
FILTER_ALL_SWITCH  = "全部交换机"
FILTER_ALL_TYPE    = "全部对比项"

# 比对结果列（列头排序用）
RESULT_COLUMNS = ("station", "switch", "port", "type", "excel", "json", "status")
RESULT_HEADERS = {
    "station": "站点", "switch": "交换机", "port": "端口",
    "type": "对比项", "excel": "文件值", "json": "接口值", "status": "结果",
}

# 自查级别
SC_ERROR = "错误"
SC_WARN  = "警告"
SC_INFO  = "提示"


# ============================================================
# 3. 基础工具
# ============================================================
def clean_val(v):
    if v is None:
        return ""
    if isinstance(v, float):
        if v != v:  # NaN
            return ""
        if v == int(v):
            return str(int(v))
        return str(v)
    s = str(v).strip()
    s = s.replace("\xa0", " ").replace("\u3000", " ").strip()
    if s.lower() in ("nan", "none", "nat"):
        return ""
    if s.endswith(".0") and s[:-2].replace("-", "").isdigit():
        s = s[:-2]
    return s


def is_valid_ipv4(ip):
    """严格校验 IPv4：4 段、纯数字、0~255、拒绝前导零。空串返回 False。"""
    if ip is None:
        return False
    s = str(ip).strip()
    if not s:
        return False
    parts = s.split(".")
    if len(parts) != 4:
        return False
    for p in parts:
        if not p.isdigit():
            return False
        if len(p) > 1 and p[0] == "0":
            return False
        if not (0 <= int(p) <= 255):
            return False
    return True


def build_api_url(base, station_no):
    base = (base or "").strip()
    if not base:
        return ""
    if base.endswith("stationNo="):
        return f"{base}{station_no}"
    if base.endswith("stationNo"):
        return f"{base}={station_no}"
    if "getDcsSwitchLink" in base:
        sep = "&" if "?" in base else "?"
        return f"{base}{sep}stationNo={station_no}"
    base = base.rstrip("/")
    return f"{base}/bdms/isim-backend/isim/indoorDevice/getDcsSwitchLink?stationNo={station_no}"


def fmt_dev_ip(dev, ip):
    """展示用：「设备名 (IP)」，任一为空时不留空括号。"""
    dev = clean_val(dev)
    ip = clean_val(ip)
    if dev and ip:
        return f"{dev} ({ip})"
    return dev or ip


def split_fields(line):
    """按 Tab 切分；没有 Tab 时退化为 2 个以上空格切分。"""
    s = line.rstrip("\r\n")
    if "\t" in s:
        return [x.strip() for x in re.split(r"\t+", s)]
    return [x.strip() for x in re.split(r" {2,}", s.strip())]


def port_key(v):
    """端口号归一化：能转 int 就转 int，否则保留字符串。"""
    s = clean_val(v)
    if s.isdigit():
        return int(s)
    return s


def _port_sort(p):
    try:
        return (0, int(p))
    except Exception:
        return (1, str(p))


def extract_ips(text):
    """从单元格里抠出所有 IPv4 形态的串（去掉 （OMC）/（S1）等后缀）。"""
    s = clean_val(text)
    if not s:
        return []
    return re.findall(r"\d{1,3}(?:\.\d{1,3}){3}", s)


def split_ip_cell(text):
    """把一个 IP 单元格拆成多个 token。

    真实数据里存在一个端口填多个 IP 的写法，例如：
        "90.16.180.41/\\n90.16.180.43"
        "10.131.195.31（OMC）"
    拆开后能抠出 IP 的取 IP，抠不出来的保留原文（供自查报「IP 格式错误」）。
    """
    s = clean_val(text)
    if not s:
        return []
    out = []
    for part in re.split(r"[/\\\n\r,，、;；\s]+", s):
        part = part.strip()
        if not part:
            continue
        ips = re.findall(r"\d{1,3}(?:\.\d{1,3}){3}", part)
        if ips:
            out.extend(ips)
        else:
            out.append(part)
    return out


# ============================================================
# 4. 文本读取（兼容 utf-8 / gbk / utf-16 混排的 ini）
# ============================================================
def read_text_lines(path):
    """逐行读取文本文件，兼容同一个文件里 utf-8 与 utf-16le 混排的情况。

    NMSConfig.INI、NEConfigData.ini 都实测存在前半段单字节、后半段 UTF-16LE 的情况，
    因此按 b'\\n' 切块后逐块判断编码。
    """
    with open(path, "rb") as f:
        raw = f.read()

    if raw.startswith(b"\xff\xfe"):
        return raw[2:].decode("utf-16-le", "ignore").splitlines()
    if raw.startswith(b"\xfe\xff"):
        return raw[2:].decode("utf-16-be", "ignore").splitlines()

    out = []
    for chunk in raw.split(b"\n"):
        if not chunk:
            out.append("")
            continue
        if chunk.startswith(b"\x00"):
            chunk = chunk[1:]
        nulls = chunk.count(b"\x00")
        if nulls > len(chunk) * 0.3:
            s = chunk.decode("utf-16-le", "ignore")
        else:
            try:
                s = chunk.decode("utf-8")
            except UnicodeDecodeError:
                try:
                    s = chunk.decode("gbk")
                except UnicodeDecodeError:
                    s = chunk.decode("utf-8", "ignore")
        out.append(s.replace("\x00", "").rstrip("\r"))
    return out


# ============================================================
# 5. 解析层
#    统一中间模型：
#    switch = {
#      "key": 大写交换机名,
#      "name": 交换机名,
#      "station": 站点（文件里的原始值）,
#      "line": 正线/试车线,
#      "switch_ip": 交换机IP,
#      "port_num": 端口总数,
#      "ports": {端口号(int): {"dev","ip","ips"}},
#      "src": 来源文件名,
#    }
# ============================================================
def _new_switch(name, station="", line=LINE_MAIN, switch_ip="", port_num=0, src=""):
    return {
        "key": clean_val(name).upper(),
        "name": clean_val(name),
        "station": clean_val(station),
        "line": line,
        "switch_ip": clean_val(switch_ip),
        "port_num": port_num,
        "ports": {},
        "src": src,
    }


def parse_switch_port_rows(rows, line_label, src_name, station_default="", linenos=None):
    """解析「交换机 + 端口」平表（xlsx 或 NMSConfig.INI 的 [SwitchAndPort] 段）。

    linenos：可选，与 rows 等长的真实文件行号，用于自查报告定位。
    返回 {"switches": {...}, "entries": [...], "dups": [...]}
    """
    header_idx = None
    for i, row in enumerate(rows[:300]):
        ups = [clean_val(c).upper().replace(" ", "") for c in row]
        if "SWITCHID" in ups or "SWITCH_ID" in ups:
            header_idx = i
            break
    if header_idx is None:
        raise ValueError(f"{src_name}：未找到 'SwitchID' 表头，不是有效的 DCS 数据表")

    headers = [clean_val(c).upper().replace(" ", "") for c in rows[header_idx]]

    def col_of(*cands):
        for cand in cands:
            key = cand.upper().replace(" ", "")
            for i, h in enumerate(headers):
                if h == key:
                    return i
        return None

    c_sid      = col_of("SwitchID", "Switch_ID", "交换机编号", "交换机ID")
    c_name     = col_of("SwitchName", "Switch_Name", "交换机名称", "主机名")
    c_station  = col_of("Station", "车站", "集中区", "站名")
    c_network  = col_of("NetworkName", "Network_Name", "网络名称", "网络")
    c_swip     = col_of("SwitchIP", "Switch_IP", "交换机IP")
    c_portnum  = col_of("PortNum", "PortNbr", "Port_Nbr", "端口数")
    c_portname = col_of("PortName", "Port_Name", "端口名称")
    c_portid   = col_of("PortID", "Port_ID", "端口号")
    c_porttype = col_of("PortType", "Port_Type", "端口类型")
    c_portdev  = col_of("PortDev", "Port_Dev", "端口设备", "设备名称")
    c_portip   = col_of("PortIP", "Port_IP", "设备IP")

    if c_sid is None:
        raise ValueError(f"{src_name}：缺少必需的 SwitchID（交换机编号）列")
    if c_portid is None:
        raise ValueError(f"{src_name}：缺少必需的 PortID（端口号）列")

    switches = {}
    entries = []
    port_occ = {}

    for ri in range(header_idx + 1, len(rows)):
        row = rows[ri]
        row_no = linenos[ri] if linenos else ri + 1

        def cell(c):
            if c is None or c >= len(row):
                return ""
            return clean_val(row[c])

        first = cell(c_sid)
        if first.startswith("["):
            break
        if first == "":
            continue
        sid_s = first[:-2] if first.endswith(".0") else first
        if not sid_s.lstrip("-").isdigit():
            continue

        name = cell(c_name)
        station = cell(c_station) or station_default
        key = clean_val(name).upper()

        if key not in switches:
            pn_raw = cell(c_portnum)
            try:
                pn = int(float(pn_raw)) if pn_raw else 0
            except Exception:
                pn = 0
            switches[key] = _new_switch(name, station, line_label, cell(c_swip), pn, src_name)

        sw = switches[key]
        if not sw["station"]:
            sw["station"] = station
        if not sw["switch_ip"]:
            sw["switch_ip"] = cell(c_swip)

        pid = port_key(cell(c_portid))
        dev = cell(c_portdev)
        ip_raw = cell(c_portip)
        ips = split_ip_cell(ip_raw)
        entries.append({"sw": sw["name"], "sid": sid_s, "port": pid, "dev": dev,
                        "ip": ip_raw, "ips": ips, "row": row_no})

        if pid == "":
            continue
        pkey = (sid_s, pid)
        port_occ.setdefault(pkey, []).append(
            {"row": row_no, "sw": sw["name"], "dev": dev})
        if len(port_occ[pkey]) > 1:
            # 重复端口：保留首次出现的记录，其余仅用于自查详情列出
            continue
        sw["ports"][pid] = {"dev": dev, "ip": ips[0] if ips else "",
                            "ips": ips, "ip_raw": ip_raw}

    dups = []
    for (sid_s, pid), occ in port_occ.items():
        if len(occ) > 1:
            dups.append({"sid": sid_s, "port": pid, "sw": occ[0]["sw"],
                         "row": occ[0]["row"], "items": occ})

    for sw in switches.values():
        # 文件里声明了 PortNum（端口总数）时保留原值，供自查校验端口号是否越界；
        # 仅当 PortNum 列缺失/为空/非正数时，才用实际出现的最大端口号兜底。
        if sw["ports"] and sw["port_num"] <= 0:
            mx = max(_port_sort(p)[1] for p in sw["ports"])
            try:
                mx = int(mx)
            except Exception:
                mx = 0
            if sw["port_num"] < mx:
                sw["port_num"] = mx

    if not switches:
        raise ValueError(f"{src_name}：未解析到任何交换机（请检查 SwitchID / PortID 列）")
    return {"switches": switches, "entries": entries, "dups": dups}


def parse_switch_port_xlsx(path, line_label, src_name=None):
    src_name = src_name or os.path.basename(path)
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        best = None
        for ws in wb.worksheets:
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            try:
                res = parse_switch_port_rows(rows, line_label, f"{src_name}/{ws.title}")
            except ValueError:
                continue
            if best is None or len(res["switches"]) > len(best["switches"]):
                best = res
        if best is None:
            raise ValueError(f"{src_name}：未找到含 'SwitchID' 表头的工作表")
        return best
    finally:
        wb.close()


def read_nms_rows(path):
    """读取 NMSConfig.INI 的 [SwitchAndPort] 段，返回 (二维 rows, 对应文件行号)。"""
    lines = read_text_lines(path)
    start = None
    for i, l in enumerate(lines):
        if l.strip().lower() == "[switchandport]":
            start = i
            break
    if start is None:
        raise ValueError(f"{os.path.basename(path)}：未找到 [SwitchAndPort] 段")

    rows = []
    linenos = []
    i = start + 1
    n = len(lines)
    while i < n:
        s = lines[i].strip()
        if not s:
            i += 1
            continue
        if s.startswith("["):
            break
        # 数量行：纯数字 + 可选 //注释
        if re.match(r"^\d+\s*(//.*)?$", s) and not rows:
            i += 1
            continue
        rows.append(split_fields(lines[i]))
        linenos.append(i + 1)
        i += 1
    if not rows:
        raise ValueError(f"{os.path.basename(path)}：[SwitchAndPort] 段没有数据")
    return rows, linenos


def parse_nmsconfig_ini(path, line_label=None):
    src = os.path.basename(path)
    rows, linenos = read_nms_rows(path)

    def detect_line(station):
        s = clean_val(station).upper()
        if s.startswith("SHD") or "试车" in s:
            return LINE_TEST
        return LINE_MAIN

    # 先用正线标签解析，之后按站点回填真实线路
    res = parse_switch_port_rows(rows, line_label or LINE_MAIN, src, linenos=linenos)
    if line_label is None:
        for sw in res["switches"].values():
            sw["line"] = detect_line(sw["station"])
    return res


def parse_neconfig_ini(path):
    """解析 NEConfigData.ini 的 [Switch] 段。"""
    src = os.path.basename(path)
    lines = read_text_lines(path)
    idx = None
    for i, l in enumerate(lines):
        if l.strip().lower() == "[switch]":
            idx = i
            break
    if idx is None:
        raise ValueError(f"{src}：未找到 [Switch] 段")

    i = idx + 1
    n = len(lines)
    while i < n and not lines[i].strip():
        i += 1
    if i < n and re.match(r"^\d+\s*(//.*)?$", lines[i].strip()):
        i += 1
    while i < n and not lines[i].strip():
        i += 1
    if i >= n:
        raise ValueError(f"{src}：[Switch] 段内容为空")

    header = [h.upper().replace(" ", "") for h in split_fields(lines[i])]

    def col_of(*cands):
        for cand in cands:
            for k, h in enumerate(header):
                if h == cand.upper().replace(" ", ""):
                    return k
        return None

    c_no     = col_of("NO")
    c_type   = col_of("TYPE")
    c_host   = col_of("HOSTNAME", "NAME")
    c_name   = col_of("NAME")
    c_ip     = col_of("IP")
    c_net    = col_of("NET")
    c_st     = col_of("STATION")
    c_nmsno  = col_of("NMSNO")
    c_port   = col_of("PORTNBR")
    c_acc    = col_of("ACCESSHOSTID")

    if c_no is None or c_host is None:
        raise ValueError(f"{src}：[Switch] 表头缺少 NO / HOSTNAME 列")

    entries = []
    i += 1
    while i < n:
        line = lines[i]
        s = line.strip()
        if not s:
            i += 1
            continue
        if s.startswith("["):
            break
        f = split_fields(line)
        if not f or not f[0].isdigit():
            break

        def g(c):
            return f[c] if (c is not None and c < len(f)) else ""

        entries.append({
            "no": int(f[0]),
            "type": g(c_type),
            "hostname": g(c_host),
            "name": g(c_name),
            "ip": g(c_ip),
            "net": g(c_net),
            "station": g(c_st),
            "nmsno": g(c_nmsno),
            "port_num": g(c_port),
            "access": g(c_acc),
            "row": i + 1,
        })
        i += 1

    if not entries:
        raise ValueError(f"{src}：[Switch] 段未解析到任何交换机")
    return {"src": src, "entries": entries}


def parse_relation_ini(path):
    """解析 SwitchAndPortRelationConfigData.ini（按交换机编号分段）。"""
    src = os.path.basename(path)
    lines = read_text_lines(path)
    n = len(lines)
    sections = {}
    order = []
    cur = None
    i = 0
    while i < n:
        s = lines[i].strip()
        m = re.match(r"^(\d+)\s*//\s*(.*)$", s)
        if m:
            no = int(m.group(1))
            cur = {
                "no": no,
                "station": m.group(2).strip(),
                "count": None,
                "entries": [],
                "ports": {},
                "row": i + 1,
            }
            sections[no] = cur
            order.append(no)
            i += 1
            while i < n and not lines[i].strip():
                i += 1
            if i < n and re.match(r"^\d+\s*$", lines[i].strip()):
                cur["count"] = int(lines[i].strip())
                i += 1
            continue

        if cur is not None and s:
            if re.match(r"^\[", s):
                cur = None
                i += 1
                continue
            f = split_fields(lines[i])
            p = f[0].strip() if f else ""
            if p.isdigit():
                pid = int(p)
                dev = f[1].strip() if len(f) > 1 else ""
                cur["entries"].append({"port": pid, "dev": dev, "row": i + 1})
                if pid not in cur["ports"]:
                    cur["ports"][pid] = dev
        i += 1

    if not sections:
        raise ValueError(f"{src}：未解析到任何交换机分段")
    return {"src": src, "sections": sections, "order": order}


def parse_ip_plan_records(path):
    """解析 IP地址规划表，返回记录列表：
        {"sw": 交换机名, "sheet": 表名, "row": 行号, "port_raw": 原始端口,
         "port": int 或 None（非纯数字端口，如 G3 / 1-1 / 2-3（光））,
         "equip": Equipment 设备名, "ips": [ip, ...]}

    每张车站表的结构：
        行1: HostName | SW-XXX-RED | IP Address ...   HostName | SW-XXX-BLUE | ...
        行2: Equipment | Port | IP Address | Subnet Mask | 网关 | 目标网络地址 | VLAN
        行3+: 设备名 | 端口号(可能带「（光）」) | IP(可能带「（OMC）」) | ...
    端口为空但 IP 有值的行视为上一个端口的续行（多 IP）。
    """
    records = []
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            sheet = ws.title.strip()
            rows = [[clean_val(c) for c in r] for r in ws.iter_rows(values_only=True)]
            if not rows:
                continue

            # 一张表里纵向堆了多个区块（RED/BLUE、ATS-1/ATS-2、MSS…），
            # 每个区块都以一行 "HostName" 开头，先收集所有锚点。
            anchors = []
            for ri, row in enumerate(rows):
                for ci, v in enumerate(row):
                    if v.upper() == "HOSTNAME":
                        anchors.append((ri, ci))
            if not anchors:
                continue

            for ai, (ri, ci) in enumerate(anchors):
                row = rows[ri]
                sw = ""
                for cj in range(ci + 1, min(ci + 4, len(row))):
                    if row[cj]:
                        sw = row[cj]
                        break
                if not sw:
                    continue

                hdr = ri + 1
                if hdr >= len(rows):
                    continue

                pcol = icol = ecol = None
                for cj in range(ci, min(ci + 5, len(rows[hdr]))):
                    h = rows[hdr][cj].upper()
                    if h == "EQUIPMENT":
                        ecol = cj
                    if h == "PORT":
                        pcol = cj
                    elif pcol is not None and icol is None and "IP" in h:
                        icol = cj
                if pcol is None:
                    continue
                if icol is None:
                    icol = pcol + 1
                if ecol is None:
                    ecol = max(0, pcol - 1)

                # 区块结束行 = 下一个位于表头之后的 HostName 锚点
                end = len(rows)
                for rj2, _cj2 in anchors[ai + 1:]:
                    if rj2 > hdr:
                        end = rj2
                        break

                last_rec = None
                for rj in range(hdr + 1, end):
                    r = rows[rj]
                    pv = r[pcol] if pcol < len(r) else ""
                    iv = r[icol] if icol < len(r) else ""
                    ev = r[ecol] if ecol < len(r) else ""
                    if not pv and not iv:
                        continue
                    if not pv:
                        # 续行：只有 IP，归属上一个端口（多 IP 设备）
                        if last_rec is not None:
                            for ip in extract_ips(iv):
                                if ip not in last_rec["ips"]:
                                    last_rec["ips"].append(ip)
                        continue
                    # 纯数字端口（可带「（光）」后缀）可直接按端口号匹配；
                    # G3、1-1、2-3（光）等槽位端口 port 记为 None，后续按设备名匹配
                    m = re.match(r"^(\d+)\s*(?:[（(]\s*光\s*[）)])?$", pv)
                    rec = {
                        "sw": sw,
                        "sheet": sheet,
                        "row": rj + 1,
                        "port_raw": pv,
                        "port": int(m.group(1)) if m else None,
                        "equip": ev,
                        "ips": extract_ips(iv),
                    }
                    records.append(rec)
                    last_rec = rec
    finally:
        wb.close()
    return records


def parse_ip_plan_xlsx(path):
    """解析 IP地址规划表：返回 {(交换机名大写, 端口int): [ip, ...]}（仅纯数字端口）。"""
    result = {}
    for rec in parse_ip_plan_records(path):
        if rec["port"] is None:
            continue
        key = (rec["sw"].upper(), rec["port"])
        lst = result.setdefault(key, [])
        for ip in rec["ips"]:
            if ip not in lst:
                lst.append(ip)
    return result


def canon_switch_name(name):
    """交换机名归一：去掉站码中多余的 Z（如 SW-BSZ-RED 与 SW-BS-RED 视为同一台）。"""
    parts = clean_val(name).upper().split("-")
    if len(parts) >= 3 and parts[0] == "SW":
        parts[1] = parts[1].replace("Z", "")
    return "-".join(parts)


_DEV_KEYWORDS = ("ATS", "控制", "信号", "维修")


def _norm_dev_name(s):
    s = clean_val(s).upper()
    return re.sub(r"[\s\-_（）()/／]", "", s)


def _dev_name_variants(s):
    """设备名归一后的变体集合（去掉 ATS/控制/信号/维修 等修饰词）。"""
    out = {s}
    for kw in _DEV_KEYWORDS:
        for x in list(out):
            if kw in x:
                out.add(x.replace(kw, ""))
    return {x for x in out if x}


_DEV_TYPE_WORDS = ("打印机", "防火墙", "服务器")


def _dev_match_score(a_vars, b_vars):
    """设备名匹配打分：完全相等 > 变体相等 > 包含（取最长公共片段长度）。"""
    if a_vars & b_vars:
        return (3, 100)
    best = 0
    for a in a_vars:
        for b in b_vars:
            if a and b and (a in b or b in a):
                # 一方带“打印机/防火墙/服务器”而另一方不带，视为不同设备，不做包含匹配
                if any((w in a) != (w in b) for w in _DEV_TYPE_WORDS):
                    continue
                L = min(len(a), len(b))
                if L >= 2:
                    best = max(best, L)
    return (1, best) if best else None


def match_equip_to_port(equip, ports):
    """按规划表 Equipment 名在端口关系 {端口: 设备名} 中找唯一匹配端口。

    找不到或匹配到多个端口（无法唯一确定）时返回 None。
    """
    eq_vars = _dev_name_variants(_norm_dev_name(equip))
    if not eq_vars:
        return None
    scored = []
    for pid, dev in ports.items():
        dv = _dev_name_variants(_norm_dev_name(dev))
        if not dv:
            continue
        sc = _dev_match_score(eq_vars, dv)
        if sc:
            scored.append((sc, pid))
    if not scored:
        return None
    scored.sort(reverse=True)
    top = scored[0][0]
    tops = [pid for sc, pid in scored if sc == top]
    if len(tops) == 1:
        return tops[0]
    return None


# ============================================================
# 6. 自查
# ============================================================
def detect_file_kind(path):
    low = str(path).lower()
    if low.endswith(".ini") or low.endswith(".txt"):
        lines = read_text_lines(path)
        for l in lines[:6000]:
            s = l.strip().lower()
            if s == "[switch]":
                return "NE"
            if s == "[switchandport]":
                return "NMS"
        for l in lines:
            if re.match(r"^\s*\d+\s*//", l):
                return "REL"
        return "INI_UNKNOWN"

    wb = load_workbook(path, read_only=True, data_only=True)
    saw_hostname = False
    try:
        for ws in wb.worksheets:
            for ri, row in enumerate(ws.iter_rows(values_only=True)):
                vals = [clean_val(c) for c in row]
                ups = [v.upper().replace(" ", "") for v in vals]
                if "SWITCHID" in ups:
                    return "FLAT"
                if "交换机1" in vals:
                    return "TOPO"
                if "HOSTNAME" in ups:
                    saw_hostname = True
                if ri > 8:
                    break
    finally:
        wb.close()
    if saw_hostname:
        return "IPPLAN"
    return "XLSX_UNKNOWN"


def _parse_topology_xlsx(path):
    """原有 9 列拓扑表：交换机1/IP1/端口1/勾选1/设备/勾选2/交换机2/IP2/端口2"""
    entries = []
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            sheet = ws.title.strip()
            for ri, row in enumerate(ws.iter_rows(values_only=True)):
                if len(row) < 9:
                    continue
                sw1 = clean_val(row[0]); ip1 = clean_val(row[1])
                p1  = clean_val(row[2]); c1  = clean_val(row[3])
                dev = clean_val(row[4]); c2  = clean_val(row[5])
                sw2 = clean_val(row[6]); ip2 = clean_val(row[7])
                p2  = clean_val(row[8])
                if sw1 == "交换机1":
                    continue
                if c1 == "1" and sw1 and p1:
                    entries.append({"sheet": sheet, "sw": sw1, "port": port_key(p1),
                                    "dev": dev, "ip": ip1, "row": ri + 1})
                if c2 == "1" and sw2 and p2:
                    entries.append({"sheet": sheet, "sw": sw2, "port": port_key(p2),
                                    "dev": dev, "ip": ip2, "row": ri + 1})
    finally:
        wb.close()
    return entries


def _sc_row(rows, file, row, sw, port, item, detail, level):
    rows.append({
        "file": file,
        "row": row,
        "switch": clean_val(sw),
        "port": clean_val(port),
        "item": item,
        "detail": detail,
        "level": level,
    })


def _row_sort_key(r):
    try:
        return (0, int(float(r)))
    except Exception:
        return (1, str(r))


def _fmt_rows_join(rows):
    """把多个行号合并成 33/45/78 形式（按行号数值排序、去重）。"""
    uniq = []
    for r in rows:
        s = clean_val(r)
        if s != "" and s not in uniq:
            uniq.append(s)
    return "/".join(sorted(uniq, key=_row_sort_key))


def _dup_detail(title, items):
    """重复类检查的统一详情格式。

    items: [(行号, 对象描述), ...]
    输出：
        {title}（行号：33/45/78）：
        33行 对象1；
        45行 对象2；
        78行 对象3
    """
    items = sorted(items, key=lambda x: _row_sort_key(x[0]))
    rows_str = _fmt_rows_join([r for r, _ in items])
    parts = []
    for i, (r, text) in enumerate(items):
        s = f"{clean_val(r)}行"
        if clean_val(text):
            s += f" {clean_val(text)}"
        parts.append(s + ("；" if i < len(items) - 1 else ""))
    return f"{title}（行号：{rows_str}）：\n" + "\n".join(parts)


def _norm_dev_name(s):
    """设备名归一：去掉全部空白并转大写，用于判断是否同名。"""
    return re.sub(r"\s+", "", clean_val(s)).upper()


def _report_dev_dups(rows, fname, sw_label, groups, title_prefix=""):
    """报告同一交换机下重复的端口设备名。

    groups: {归一设备名: [(行号, 端口, 原始设备名), ...]}
    """
    for key in sorted(groups):
        uses = groups[key]
        if len(uses) <= 1:
            continue
        uses = sorted(uses, key=lambda x: (_row_sort_key(x[0]), _row_sort_key(x[1])))
        dev_name = clean_val(uses[0][2]) or key
        items = [(r, f"端口{clean_val(p)}" if clean_val(p) != "" else "")
                 for r, p, _d in uses]
        detail = _dup_detail(
            f"{title_prefix}{sw_label} 下端口设备名 {dev_name} 重复出现", items)
        ports = [p for _r, p, _d in uses]
        _sc_row(rows, fname, _fmt_rows_join([r for r, _, _ in uses]),
                sw_label, _fmt_rows_join(ports), "端口设备名重复",
                detail, SC_ERROR)


def _check_ip_duplicates(rows, file, items):
    """items: [(sw, port, ip, dev, row)]

    同一 IP 被「不同设备」使用才算冲突；
    同一台设备经多个端口接入（交换机互联、双归属冗余）是正常现象，不报。
    """
    by_ip = {}
    for sw, port, ip, dev, row in items:
        if not ip or ip == "0.0.0.0" or not is_valid_ipv4(ip):
            continue
        by_ip.setdefault(ip, []).append((sw, port, clean_val(dev), row))
    for ip, uses in sorted(by_ip.items()):
        # 设备名做去空格、转大写归一，避免 "Firewall A (SUN)" 与 "Firewall A(SUN)" 误判
        devs = {re.sub(r"\s+", "", d).upper() for _, _, d, _ in uses if d}
        if len(devs) > 1:
            uses = sorted(uses, key=lambda x: x[3])
            parts = [f"{row}行 {s}/端口{p}→{d or '(空)'}"
                     for s, p, d, row in uses]
            detail = (f"{ip} 被不同设备使用：\n"
                      + "\n".join(x + ("；" if i < len(parts) - 1 else "")
                                  for i, x in enumerate(parts)))
            _sc_row(rows, file, uses[0][3], uses[0][0], uses[0][1],
                    "IP 冲突", detail, SC_WARN)


def _check_flat(rows, path, data, kind_label):
    fname = os.path.basename(path)
    switches = data["switches"]
    entries = data["entries"]

    # 端口号重复：同一 SwitchID 下不能出现重复端口（不同 SwitchID 可出现相同端口号）
    for d in data["dups"]:
        occ = d.get("items") or [{"row": d["row"], "sw": d["sw"], "dev": ""}]
        items = [(o["row"], f"{o['sw']}（{o['dev']}）" if clean_val(o.get("dev")) else o["sw"])
                 for o in occ]
        detail = _dup_detail(
            f"SwitchID {d['sid']} 下端口 {d['port']} 重复出现", items)
        _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                d["sw"], d["port"], "端口号重复", detail, SC_ERROR)

    ip_items = []
    sw_first_row = {}
    dev_occ = {}
    for e in entries:
        sw = e["sw"]; port = e["port"]; dev = e["dev"]; row = e["row"]
        ip_raw = e.get("ip", "")
        ips = e.get("ips") or []
        k = clean_val(sw).upper()
        if k and k not in sw_first_row:
            sw_first_row[k] = row
        dkey = _norm_dev_name(dev)
        if k and dkey:
            rec = dev_occ.setdefault(k, {"name": clean_val(sw), "devs": {}})
            rec["devs"].setdefault(dkey, []).append((row, port, clean_val(dev)))
        if not clean_val(sw):
            _sc_row(rows, fname, row, sw, port, "字段缺失", "交换机名为空", SC_ERROR)
        if port == "":
            _sc_row(rows, fname, row, sw, port, "字段缺失", "端口号为空或非数字", SC_WARN)
        if not clean_val(dev):
            _sc_row(rows, fname, row, sw, port, "字段缺失", "设备名为空", SC_WARN)
        if port != "":
            sw_rec = switches.get(clean_val(sw).upper())
            pn = sw_rec["port_num"] if sw_rec else 0
            try:
                p_int = int(port)
            except Exception:
                p_int = None
            if p_int is not None:
                if p_int < 1:
                    _sc_row(rows, fname, row, sw, port, "端口号越界",
                            f"端口号 {p_int} 小于 1", SC_ERROR)
                elif pn and p_int > pn:
                    _sc_row(rows, fname, row, sw, port, "端口号越界",
                            f"端口号 {p_int} 超出交换机端口数 {pn}", SC_ERROR)
        bad = [x for x in ips if not is_valid_ipv4(x)]
        if bad:
            _sc_row(rows, fname, row, sw, port, "IP 格式错误",
                    f"端口IP「{ip_raw}」中含非法地址：{', '.join(bad)}", SC_ERROR)
        for x in ips:
            ip_items.append((sw, port, x, dev, row))

    # 端口设备名重复：同一交换机下不能有同名端口设备
    for sk in sorted(dev_occ):
        rec = dev_occ[sk]
        _report_dev_dups(rows, fname, rec["name"], rec["devs"])

    # 交换机级检查
    # 规则：不同的 SwitchID 不能使用相同的 SwitchName
    name_ids = {}
    for e in entries:
        nm = clean_val(e.get("sw", ""))
        sid = clean_val(e.get("sid", ""))
        if not nm or sid == "":
            continue
        rec = name_ids.setdefault(nm.upper(), {"name": nm, "ids": {}})
        rec["ids"].setdefault(sid, []).append(e.get("row", ""))
    for key in sorted(name_ids):
        rec = name_ids[key]
        if len(rec["ids"]) > 1:
            items = []
            for sid, rws in rec["ids"].items():
                items.append((min(rws, key=_row_sort_key), f"SwitchID={sid}"))
            detail = _dup_detail(
                f"SwitchName {rec['name']} 对应不同 SwitchID", items)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                    rec["name"], "", "交换机名重复", detail, SC_ERROR)

    seen_name = {}
    swip_occ = {}
    for key, sw in switches.items():
        if not sw["name"]:
            _sc_row(rows, fname, "", "", "", "字段缺失", "存在交换机名为空的记录", SC_ERROR)
            continue
        if key in seen_name:
            _sc_row(rows, fname, "", sw["name"], "", "交换机名重复",
                    f"交换机名 {sw['name']} 重复出现", SC_ERROR)
        seen_name[key] = True
        ip = sw["switch_ip"]
        if ip and not is_valid_ipv4(ip):
            _sc_row(rows, fname, "", sw["name"], "", "IP 格式错误",
                    f"交换机IP「{ip}」不是合法 IPv4", SC_ERROR)
        if ip and is_valid_ipv4(ip):
            swip_occ.setdefault(ip, []).append(
                (sw_first_row.get(key, ""), sw["name"]))
        if not ip:
            _sc_row(rows, fname, "", sw["name"], "", "字段缺失", "交换机IP为空", SC_WARN)

    for ip in sorted(swip_occ):
        uses = swip_occ[ip]
        if len(uses) > 1:
            detail = _dup_detail(f"交换机IP {ip} 被多台交换机使用", uses)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in uses]),
                    "、".join(n for _, n in uses), "", "交换机IP重复",
                    detail, SC_WARN)

    _check_ip_duplicates(rows, fname, ip_items)


def _check_ne(rows, path, data):
    fname = os.path.basename(path)
    no_occ = {}
    name_occ = {}
    ip_occ = {}
    for e in data["entries"]:
        no = e["no"]; name = e["hostname"]; ip = e["ip"]; row = e["row"]
        if not clean_val(name):
            _sc_row(rows, fname, row, f"NO={no}", "", "字段缺失", "HOSTNAME 为空", SC_ERROR)
        if ip and not is_valid_ipv4(ip):
            _sc_row(rows, fname, row, name, "", "IP 格式错误",
                    f"交换机IP「{ip}」不是合法 IPv4", SC_ERROR)
        if not ip:
            _sc_row(rows, fname, row, name, "", "字段缺失", "交换机IP为空", SC_WARN)
        pn = e["port_num"]
        if not pn or not str(pn).isdigit():
            _sc_row(rows, fname, row, name, "", "字段缺失",
                    f"PortNbr「{pn}」为空或非数字", SC_WARN)
        no_occ.setdefault(no, []).append((row, name))
        key = clean_val(name).upper()
        if key:
            name_occ.setdefault(key, []).append((row, name, no))
        if ip and is_valid_ipv4(ip):
            ip_occ.setdefault(ip, []).append((row, name))

    for no in sorted(no_occ, key=_row_sort_key):
        uses = no_occ[no]
        if len(uses) > 1:
            items = [(r, f"SwitchName={n}") for r, n in uses]
            detail = _dup_detail(f"交换机编号 {no} 重复出现", items)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                    uses[0][1], "", "编号重复", detail, SC_ERROR)

    for key in sorted(name_occ):
        uses = name_occ[key]
        if len(uses) > 1:
            items = [(r, f"NO={no}") for r, _n, no in uses]
            detail = _dup_detail(
                f"交换机名 {uses[0][1]} 重复出现", items)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                    uses[0][1], "", "交换机名重复", detail, SC_ERROR)

    for ip in sorted(ip_occ):
        uses = ip_occ[ip]
        if len(uses) > 1:
            detail = _dup_detail(f"交换机IP {ip} 被多台交换机使用", uses)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in uses]),
                    "、".join(dict.fromkeys(n for _, n in uses)), "",
                    "交换机IP重复", detail, SC_WARN)


def _check_rel(rows, path, rel, ne_map):
    fname = os.path.basename(path)
    for no in rel["order"]:
        sec = rel["sections"][no]
        sw_name = ne_map.get(no, {}).get("hostname") or f"NO={no}"
        pn = ne_map.get(no, {}).get("port_num")
        try:
            pn = int(pn)
        except Exception:
            pn = 0

        port_occ = {}
        dev_occ = {}
        for e in sec["entries"]:
            p = e["port"]; row = e["row"]
            port_occ.setdefault(p, []).append((row, clean_val(e["dev"])))
            dkey = _norm_dev_name(e["dev"])
            if dkey:
                dev_occ.setdefault(dkey, []).append((row, p, clean_val(e["dev"])))
            if not clean_val(e["dev"]):
                _sc_row(rows, fname, row, sw_name, p, "字段缺失", "设备名为空", SC_WARN)
            if p < 1:
                _sc_row(rows, fname, row, sw_name, p, "端口号越界", f"端口号 {p} 小于 1", SC_ERROR)
            elif pn and p > pn:
                _sc_row(rows, fname, row, sw_name, p, "端口号越界",
                        f"端口号 {p} 超出交换机端口数 {pn}", SC_ERROR)

        for p, uses in port_occ.items():
            if len(uses) > 1:
                items = [(r, d if d else "(设备名为空)") for r, d in uses]
                detail = _dup_detail(
                    f"交换机 {sw_name} 下端口 {p} 重复出现", items)
                _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                        sw_name, p, "端口号重复", detail, SC_ERROR)

        # 端口设备名重复：同一交换机下不能有同名端口设备
        _report_dev_dups(rows, fname, sw_name, dev_occ)

        if sec["count"] is not None and sec["count"] != len(sec["entries"]):
            _sc_row(rows, fname, sec["row"], sw_name, "", "数量声明不符",
                    f"声明 {sec['count']} 个端口，实际 {len(sec['entries'])} 个", SC_WARN)


def _check_ne_rel_cross(rows, ne_path, ne, rel_path, rel):
    ne_map = {e["no"]: e for e in ne["entries"]}
    ne_name = os.path.basename(ne_path)
    rel_name = os.path.basename(rel_path)

    for no, e in ne_map.items():
        if no not in rel["sections"]:
            _sc_row(rows, rel_name, "", e["hostname"], "", "两文件不对应",
                    f"{ne_name} 中有交换机 {e['hostname']}（NO={no}），端口关系文件中没有该分段",
                    SC_ERROR)
    for no in rel["order"]:
        if no not in ne_map:
            _sc_row(rows, rel_name, rel["sections"][no]["row"],
                    rel["sections"][no]["station"] or f"NO={no}", "", "两文件不对应",
                    f"端口关系文件有 NO={no} 分段，但 {ne_name} 中没有该交换机编号", SC_ERROR)


def selfcheck_files(paths):
    """对当前文件区里已选的文件做自查，返回结果行列表。

    只检查文件本身（格式、重复、越界、缺失、互相对应性），不与 API / 数据库比对。
    """
    rows = []
    parsed = {"NE": [], "REL": [], "FLAT": []}

    for p in paths:
        fname = os.path.basename(p)
        try:
            kind = detect_file_kind(p)
        except Exception as e:
            _sc_row(rows, fname, "", "", "", "读取失败", str(e), SC_ERROR)
            continue

        try:
            if kind == "NE":
                data = parse_neconfig_ini(p)
                parsed["NE"].append((p, data))
                _check_ne(rows, p, data)
            elif kind == "REL":
                data = parse_relation_ini(p)
                parsed["REL"].append((p, data))
            elif kind == "NMS":
                data = parse_nmsconfig_ini(p)
                parsed["FLAT"].append((p, data))
                _check_flat(rows, p, data, "NMSConfig")
            elif kind == "FLAT":
                data = parse_switch_port_xlsx(p, LINE_MAIN)
                parsed["FLAT"].append((p, data))
                _check_flat(rows, p, data, "DCS数据表")
            elif kind == "TOPO":
                ents = _parse_topology_xlsx(p)
                _check_topo(rows, p, ents)
            elif kind == "IPPLAN":
                _check_ip_plan(rows, p)
            else:
                _sc_row(rows, fname, "", "", "", "无法识别格式",
                        "不是 NEConfigData.ini / SwitchAndPortRelationConfigData.ini / "
                        "NMSConfig.INI / DCS数据 xlsx / IP地址规划表", SC_ERROR)
        except Exception as e:
            _sc_row(rows, fname, "", "", "", "解析失败", str(e), SC_ERROR)

    # DCS 1 两个文件的对应性 + 端口越界
    if parsed["NE"] and parsed["REL"]:
        ne_path, ne = parsed["NE"][0]
        rel_path, rel = parsed["REL"][0]
        ne_map = {e["no"]: e for e in ne["entries"]}
        _check_ne_rel_cross(rows, ne_path, ne, rel_path, rel)
        _check_rel(rows, rel_path, rel, ne_map)
    elif parsed["REL"]:
        rel_path, rel = parsed["REL"][0]
        _check_rel(rows, rel_path, rel, {})

    # 多份平表之间（例如 Disney 正线 + 试车线）同名交换机，只提示不报错
    if len(parsed["FLAT"]) > 1:
        seen_sw = {}
        for p, d in parsed["FLAT"]:
            fname = os.path.basename(p)
            for key, sw in d["switches"].items():
                if key in seen_sw:
                    _sc_row(rows, fname, "", sw["name"], "", "交换机重名",
                            f"{seen_sw[key]} 与 {fname} 中都有交换机 {sw['name']}，"
                            f"比对时只保留先读到的一份", SC_INFO)
                else:
                    seen_sw[key] = fname

    return rows


def _check_ip_plan(rows, path):
    """IP地址规划表自查：端口号重复 / IP 格式错误 / 同一交换机内 IP 重复。"""
    fname = os.path.basename(path)
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        for ws in wb.worksheets:
            sheet = ws.title.strip()
            data = [[clean_val(c) for c in r] for r in ws.iter_rows(values_only=True)]
            if not data:
                continue

            anchors = []
            for ri, row in enumerate(data):
                for ci, v in enumerate(row):
                    if v.upper() == "HOSTNAME":
                        anchors.append((ri, ci))
            if not anchors:
                continue

            for ai, (ri, ci) in enumerate(anchors):
                row = data[ri]
                sw = ""
                for cj in range(ci + 1, min(ci + 4, len(row))):
                    if row[cj]:
                        sw = row[cj]
                        break
                if not sw:
                    _sc_row(rows, fname, ri + 1, "", "", "字段缺失",
                            f"{sheet}：HostName 后面没有交换机名", SC_WARN)
                    continue

                hdr = ri + 1
                if hdr >= len(data):
                    continue

                pcol = icol = None
                ecol = ci if clean_val(data[hdr][ci]).upper() == "EQUIPMENT" else None
                for cj in range(ci, min(ci + 4, len(data[hdr]))):
                    h = data[hdr][cj].upper()
                    if h == "PORT":
                        pcol = cj
                    elif pcol is not None and icol is None and "IP" in h:
                        icol = cj
                if pcol is None:
                    continue
                if icol is None:
                    icol = pcol + 1

                end = len(data)
                for rj2, _c in anchors[ai + 1:]:
                    if rj2 > hdr:
                        end = rj2
                        break

                last_port = None
                last_dev = ""
                port_occ = {}         # 端口号 -> [(行号, 设备名), ...]
                ip_devs = {}          # ip -> {设备名: 行号}
                dev_occ = {}          # 归一设备名 -> [(行号, 端口, 原始设备名)]
                for rj in range(hdr + 1, end):
                    r = data[rj]
                    pv = r[pcol] if pcol < len(r) else ""
                    iv = r[icol] if icol < len(r) else ""
                    if ecol is not None and ecol < len(r) and r[ecol]:
                        last_dev = r[ecol]
                    if not pv and not iv:
                        continue

                    ips = extract_ips(iv)
                    bad = [x for x in ips if not is_valid_ipv4(x)]
                    if bad:
                        _sc_row(rows, fname, rj + 1, sw, pv, "IP 格式错误",
                                f"{sheet}：{'、'.join(bad)} 不是合法 IPv4", SC_ERROR)

                    if not pv:
                        # 续行（只有 IP），归属上一个端口的设备
                        if last_port is not None:
                            for ip in ips:
                                ip_devs.setdefault(ip, {}).setdefault(last_dev, rj + 1)
                        continue

                    m = re.match(r"^(\d+)\s*(?:[（(]\s*光\s*[）)])?$", pv)
                    if not m:
                        last_port = None
                        continue
                    pid = int(m.group(1))
                    last_port = pid
                    dev_here = ""
                    if ecol is not None and ecol < len(r):
                        dev_here = clean_val(r[ecol])
                    port_occ.setdefault(pid, []).append(
                        (rj + 1, dev_here or clean_val(last_dev)))
                    dev_show = dev_here or clean_val(last_dev)
                    dkey = _norm_dev_name(dev_show)
                    if dkey:
                        dev_occ.setdefault(dkey, []).append((rj + 1, pid, dev_show))
                    for ip in ips:
                        ip_devs.setdefault(ip, {}).setdefault(last_dev, rj + 1)

                for pid, uses in port_occ.items():
                    if len(uses) > 1:
                        items = [(rn, d if d else "(设备名为空)") for rn, d in uses]
                        detail = _dup_detail(
                            f"{sheet}：交换机 {sw} 下端口 {pid} 重复出现", items)
                        _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                                sw, pid, "端口号重复", detail, SC_ERROR)

                # 端口设备名重复：同一交换机下不能有同名端口设备
                _report_dev_dups(rows, fname, sw, dev_occ, title_prefix=f"{sheet}：")

                # 同一交换机内一个 IP 被多个「不同设备名」使用才算冲突；
                # 主/备双机、同设备双上行口共用同一 IP 是正常的，不报
                def _dev_norm(s):
                    t = clean_val(s)
                    t = re.sub(r"[\s\-_]*[（(]?\s*(主用|备用|主机|备机|主|备)\s*[）)]?$", "", t)
                    return t.upper()

                for ip, devs in sorted(ip_devs.items()):
                    groups = {}
                    for d, rn in devs.items():
                        if d:
                            groups.setdefault(_dev_norm(d), []).append((d, rn))
                    if len(groups) > 1:
                        first = sorted(groups)[0]
                        name, row_no = sorted(groups[first], key=lambda x: x[1])[0]
                        uses = []
                        for _k, v in sorted(groups.items()):
                            for d, rn in sorted(v, key=lambda x: x[1]):
                                uses.append((rn, d))
                        parts = [f"{rn}行 {d}" for rn, d in uses]
                        detail = (f"{sheet}：{ip} 被交换机 {sw} 下的不同设备使用：\n"
                                  + "\n".join(x + ("；" if i < len(parts) - 1 else "")
                                              for i, x in enumerate(parts)))
                        _sc_row(rows, fname, row_no, sw, "", "IP 冲突",
                                detail, SC_WARN)
    finally:
        wb.close()


def _check_topo(rows, path, entries):
    fname = os.path.basename(path)
    port_occ = {}
    dev_occ = {}
    for e in entries:
        key = (clean_val(e["sw"]).upper(), e["port"])
        port_occ.setdefault(key, []).append(e)
        sw_key = clean_val(e["sw"]).upper()
        dkey = _norm_dev_name(e["dev"])
        if sw_key and dkey:
            rec = dev_occ.setdefault(
                (e["sheet"], sw_key),
                {"sheet": e["sheet"], "sw": clean_val(e["sw"]), "devs": {}})
            rec["devs"].setdefault(dkey, []).append(
                (e["row"], e["port"], clean_val(e["dev"])))
        if not clean_val(e["dev"]):
            _sc_row(rows, fname, e["row"], e["sw"], e["port"], "字段缺失",
                    f"{e['sheet']}：设备名为空", SC_WARN)
        if e["ip"] and not is_valid_ipv4(e["ip"]):
            _sc_row(rows, fname, e["row"], e["sw"], e["port"], "IP 格式错误",
                    f"{e['sheet']}：端口IP「{e['ip']}」不是合法 IPv4", SC_ERROR)

    for key, uses in port_occ.items():
        if len(uses) > 1:
            items = [(e["row"], clean_val(e["dev"]) or "(设备名为空)")
                     for e in uses]
            detail = _dup_detail(
                f"{uses[0]['sheet']}：交换机 {uses[0]['sw']} 下端口 "
                f"{uses[0]['port']} 重复出现", items)
            _sc_row(rows, fname, _fmt_rows_join([r for r, _ in items]),
                    uses[0]["sw"], uses[0]["port"], "端口号重复",
                    detail, SC_ERROR)

    # 端口设备名重复：同一交换机下不能有同名端口设备
    for key in sorted(dev_occ):
        rec = dev_occ[key]
        _report_dev_dups(rows, fname, rec["sw"], rec["devs"],
                         title_prefix=f"{rec['sheet']}：")


# ============================================================
# 6.5 数据文件格式化（把 ini 数据文件转成表格）
# ============================================================
def _fmt_pad_row(fields, n):
    """把一行字段裁剪/补齐到 n 列（都转成字符串）。"""
    vals = [clean_val(x) for x in fields[:n]]
    if len(vals) < n:
        vals += [""] * (n - len(vals))
    return vals


def format_ini_to_table(path):
    """把 DCS 1 / DCS 3-4 的数据文件转成表格数据。

    - NEConfigData.ini                     -> [Switch] 段，列头取 ini 里的列头
    - NMSConfig.INI                        -> [SwitchAndPort] 段，列头取 ini 里的列头
    - SwitchAndPortRelationConfigData.ini  -> 编号 / 站点 / 端口 / 设备名
    返回 {"headers": [...], "rows": [[...], ...], "kind": "..."}
    """
    src = os.path.basename(path)
    kind = detect_file_kind(path)

    if kind == "NE":
        lines = read_text_lines(path)
        idx = None
        for i, l in enumerate(lines):
            if l.strip().lower() == "[switch]":
                idx = i
                break
        if idx is None:
            raise ValueError(f"{src}：未找到 [Switch] 段")

        i = idx + 1
        n = len(lines)
        while i < n and not lines[i].strip():
            i += 1
        if i < n and re.match(r"^\d+\s*(//.*)?$", lines[i].strip()):
            i += 1
        while i < n and not lines[i].strip():
            i += 1
        if i >= n:
            raise ValueError(f"{src}：[Switch] 段内容为空")

        headers = [clean_val(x) for x in split_fields(lines[i])]
        while headers and headers[-1] == "":
            headers.pop()
        rows = []
        i += 1
        while i < n:
            s = lines[i].strip()
            if not s:
                i += 1
                continue
            if s.startswith("["):
                break
            f = split_fields(lines[i])
            if not f or not f[0].isdigit():
                break
            rows.append(_fmt_pad_row(f, len(headers)))
            i += 1
        return {"headers": headers, "rows": rows, "kind": "NE"}

    if kind == "NMS":
        raw, _linenos = read_nms_rows(path)
        headers = [clean_val(x) for x in raw[0]]
        while headers and headers[-1] == "":
            headers.pop()
        rows = [_fmt_pad_row(r, len(headers)) for r in raw[1:]]
        return {"headers": headers, "rows": rows, "kind": "NMS"}

    if kind == "REL":
        # 与 SwitchAndPortRelationConfigData.xlsx 形式一致：按 ini 原文件逐行转成两列，
        # 第一列=编号/数量/端口，第二列=//站点/设备名，空行也保留，不加表头
        lines = read_text_lines(path)
        rows = []
        for line in lines:
            if not line.strip():
                rows.append(["", ""])
                continue
            f = split_fields(line)
            rows.append(_fmt_pad_row(f, 2))
        return {"headers": ["编号/端口", "站点/设备名"], "rows": rows,
                "kind": "REL", "no_header": True}

    raise ValueError(
        f"{src}：该文件不支持格式化（仅支持 NEConfigData.ini、"
        f"NMSConfig.INI、SwitchAndPortRelationConfigData.ini）")


# ============================================================
# 7. 注册表缓存
# ============================================================
def reg_load_all():
    d = {}
    if winreg is None:
        return d
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
            i = 0
            while True:
                try:
                    name, val, _ = winreg.EnumValue(k, i)
                except OSError:
                    break
                d[name] = val
                i += 1
    except OSError:
        pass
    return d


def reg_save_all(d):
    if winreg is None:
        return
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_WRITE) as k:
            for name, val in d.items():
                if isinstance(val, bool):
                    winreg.SetValueEx(k, name, 0, winreg.REG_DWORD, int(val))
                else:
                    winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(val))
    except Exception:
        pass


def reg_delete_all():
    if winreg is None:
        return
    try:
        winreg.DeleteKey(winreg.HKEY_CURRENT_USER, REG_PATH)
    except Exception:
        pass


# ============================================================
# 8. 主界面
# ============================================================
class NMSCompareApp:
    def __init__(self, root):
        self.root = root
        self.root.title("DCS 拓扑数据校验工具 v4.0")
        self.root.geometry("1560x1000")
        self.set_window_icon()

        # ---- 变量 ----
        self.version_var = tk.StringVar(value=VER_TOPOLOGY)
        self.base_url_var = tk.StringVar(
            value="http://192.168.1.237/bdms/isim-backend/isim/indoorDevice/getDcsSwitchLink?stationNo=")
        self.db_host_var = tk.StringVar(value="192.168.1.237")
        self.db_port_var = tk.StringVar(value="3306")
        self.db_name_var = tk.StringVar(value="base")
        self.db_user_var = tk.StringVar(value="root")
        self.db_pass_var = tk.StringVar(value="mysql")
        self.status_var = tk.StringVar(value="就绪")

        # 各版本的文件路径
        self.topo_path_var = tk.StringVar()
        self.ne_path_var = tk.StringVar()
        self.rel_path_var = tk.StringVar()
        self.ip_path_var = tk.StringVar()
        self.nms_path_var = tk.StringVar()
        self.disney_main_var = tk.StringVar()
        self.disney_shd_var = tk.StringVar()

        self.show_success_var       = tk.BooleanVar(value=True)
        self.show_fail_var          = tk.BooleanVar(value=True)
        self.show_mismatch_var      = tk.BooleanVar(value=True)
        self.show_missing_json_var  = tk.BooleanVar(value=True)
        self.show_missing_excel_var = tk.BooleanVar(value=True)
        self.show_error_var         = tk.BooleanVar(value=True)
        self.show_duplicate_var     = tk.BooleanVar(value=True)
        self.show_invalid_ip_var    = tk.BooleanVar(value=True)

        # 条件筛选（与上面的状态勾选叠加，全部 AND）
        self.filter_kw_var      = tk.StringVar()
        self.filter_station_var = tk.StringVar(value=FILTER_ALL_STATION)
        self.filter_switch_var  = tk.StringVar(value=FILTER_ALL_SWITCH)
        self.filter_type_var    = tk.StringVar(value=FILTER_ALL_TYPE)
        # 列头排序状态
        self.sort_col = ""
        self.sort_desc = False
        self._filter_after_id = None

        self.stations = []
        # 拓扑表校验：{sheet: {(sw, port): {...}}}
        self.excel_data = {}
        # 其它版本：{交换机名大写: switch 记录}
        self.file_switches = {}
        # API 汇总：{交换机名大写: {"name","station","ports":{port:{"dev","ip"}}}}
        self.json_switches = {}
        self._api_loaded = False

        self.compare_workers = 8
        self._excel_station_index = {}
        self._excel_dups = {}
        self._thread_local = threading.local()

        self.results = []
        self.visible_results = []
        self.sc_results = []
        self._running = False
        self._ui_log_queue = queue.Queue(maxsize=20000)

        self._build_ui()
        self._load_registry()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(200, self._drain_ui_log)

    # ---------- 线程安全 UI 调度 ----------
    def _ui(self, fn, *args, **kwargs):
        try:
            self.root.after(0, lambda: fn(*args, **kwargs))
        except Exception:
            pass

    def _set_status(self, text):
        self._ui(self.status_var.set, text)

    def _set_progress(self, value=None, maximum=None):
        def _do():
            try:
                if maximum is not None:
                    self.progress.configure(maximum=maximum)
                if value is not None:
                    self.progress.configure(value=value)
            except Exception:
                pass
        self._ui(_do)

    def _get_session(self):
        s = getattr(self._thread_local, "session", None)
        if s is None:
            s = requests.Session()
            s.verify = False
            s.headers.update({"User-Agent": "TopologyCheck/4.0"})
            self._thread_local.session = s
        return s

    # ---------- 注册表 ----------
    def _load_registry(self):
        d = reg_load_all()
        if not d:
            return
        try:
            ver = str(d.get("version", VER_TOPOLOGY))
            if ver in VERSIONS:
                self.version_var.set(ver)
            self.base_url_var.set(str(d.get("base_url", self.base_url_var.get())))
            self.db_host_var.set(str(d.get("db_host", self.db_host_var.get())))
            self.db_port_var.set(str(d.get("db_port", self.db_port_var.get())))
            self.db_name_var.set(str(d.get("db_name", self.db_name_var.get())))
            self.db_user_var.set(str(d.get("db_user", self.db_user_var.get())))
            pw = str(d.get("db_pass_b64", ""))
            if pw:
                try:
                    self.db_pass_var.set(base64.b64decode(pw.encode()).decode("utf-8"))
                except Exception:
                    pass

            self.topo_path_var.set(str(d.get("topo_path", "")))
            self.ne_path_var.set(str(d.get("dcs1_ne", "")))
            self.rel_path_var.set(str(d.get("dcs1_rel", "")))
            self.ip_path_var.set(str(d.get("dcs1_ip", "")))
            self.nms_path_var.set(str(d.get("dcs34_nms", "")))
            self.disney_main_var.set(str(d.get("disney_main", "")))
            self.disney_shd_var.set(str(d.get("disney_shd", "")))

            for k, v in (("show_success", self.show_success_var),
                         ("show_fail", self.show_fail_var),
                         ("show_mismatch", self.show_mismatch_var),
                         ("show_missing_json", self.show_missing_json_var),
                         ("show_missing_excel", self.show_missing_excel_var),
                         ("show_error", self.show_error_var),
                         ("show_duplicate", self.show_duplicate_var),
                         ("show_invalid_ip", self.show_invalid_ip_var)):
                if k in d:
                    v.set(bool(int(d[k])))

            # 条件筛选（关键字 / 站点 / 交换机 / 对比项）
            self.filter_kw_var.set(str(d.get("filter_kw", "")))
            self.filter_station_var.set(str(d.get("filter_station", "") or FILTER_ALL_STATION))
            self.filter_switch_var.set(str(d.get("filter_switch", "") or FILTER_ALL_SWITCH))
            self.filter_type_var.set(str(d.get("filter_type", "") or FILTER_ALL_TYPE))
        except Exception:
            pass

        # 回填后重建文件区
        try:
            self._build_file_area()
        except Exception:
            pass
        try:
            self._refresh_fmt_files()
            self._update_fmt_tab_visibility()
        except Exception:
            pass
        self._log("已从注册表恢复上次的配置")

    def _save_registry(self):
        d = {
            "version": self.version_var.get(),
            "base_url": self.base_url_var.get(),
            "db_host": self.db_host_var.get(),
            "db_port": self.db_port_var.get(),
            "db_name": self.db_name_var.get(),
            "db_user": self.db_user_var.get(),
            "db_pass_b64": base64.b64encode(self.db_pass_var.get().encode("utf-8")).decode(),
            "topo_path": self.topo_path_var.get(),
            "dcs1_ne": self.ne_path_var.get(),
            "dcs1_rel": self.rel_path_var.get(),
            "dcs1_ip": self.ip_path_var.get(),
            "dcs34_nms": self.nms_path_var.get(),
            "disney_main": self.disney_main_var.get(),
            "disney_shd": self.disney_shd_var.get(),
            "show_success": self.show_success_var.get(),
            "show_fail": self.show_fail_var.get(),
            "show_mismatch": self.show_mismatch_var.get(),
            "show_missing_json": self.show_missing_json_var.get(),
            "show_missing_excel": self.show_missing_excel_var.get(),
            "show_error": self.show_error_var.get(),
            "show_duplicate": self.show_duplicate_var.get(),
            "show_invalid_ip": self.show_invalid_ip_var.get(),
            "filter_kw": self.filter_kw_var.get(),
            "filter_station": self.filter_station_var.get(),
            "filter_switch": self.filter_switch_var.get(),
            "filter_type": self.filter_type_var.get(),
        }
        reg_save_all(d)

    def on_close(self):
        try:
            self._save_registry()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    # ---------- UI ----------
    def set_window_icon(self):
        candidates = []
        if hasattr(sys, "_MEIPASS"):
            candidates.append(os.path.join(sys._MEIPASS, "Cjdowner-Cryptocurrency-Verify.ico"))
        candidates.append(os.path.join(APP_DIR, "Cjdowner-Cryptocurrency-Verify.ico"))
        candidates.append(os.path.join(os.path.abspath("."), "Cjdowner-Cryptocurrency-Verify.ico"))
        for p in candidates:
            try:
                if os.path.exists(p):
                    self.root.iconbitmap(p)
                    return
            except Exception:
                pass

    def _build_ui(self):
        # ===== 整体布局：左侧控制栏 + 右侧标签页 =====
        self.root.columnconfigure(0, weight=0, minsize=400)
        self.root.columnconfigure(1, weight=0)
        self.root.columnconfigure(2, weight=1)
        self.root.rowconfigure(0, weight=1)

        left = ttk.Frame(self.root, width=400)
        left.grid(row=0, column=0, sticky="nsew", padx=(10, 6), pady=10)
        left.grid_propagate(False)
        left.columnconfigure(0, weight=1)

        # ----- 左侧：版本选择 -----
        ver_box = ttk.LabelFrame(left, text="版本选择", padding=(10, 8))
        ver_box.pack(fill="x", pady=(0, 8))
        ver_box.columnconfigure(1, weight=1)
        ttk.Label(ver_box, text="版本:").grid(row=0, column=0, sticky="w", padx=(0, 8))
        self.version_combo = ttk.Combobox(ver_box, textvariable=self.version_var,
                                          values=VERSIONS, state="readonly", width=16)
        self.version_combo.grid(row=0, column=1, sticky="we")
        self.version_combo.bind("<<ComboboxSelected>>", self._on_version_changed)

        # ----- 左侧：配置 -----
        cfg = ttk.LabelFrame(left, text="配置", padding=(10, 8))
        cfg.pack(fill="x", pady=(0, 8))
        cfg.columnconfigure(1, weight=1)
        cfg.columnconfigure(3, weight=1)

        ttk.Label(cfg, text="API基础地址:").grid(row=0, column=0, sticky="w",
                                                padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.base_url_var).grid(
            row=0, column=1, columnspan=3, sticky="we", pady=3)

        ttk.Label(cfg, text="数据库主机:").grid(row=1, column=0, sticky="w",
                                                padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.db_host_var, width=12).grid(
            row=1, column=1, sticky="we", padx=(0, 8), pady=3)
        ttk.Label(cfg, text="数据库名:").grid(row=1, column=2, sticky="w",
                                             padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.db_name_var, width=12).grid(
            row=1, column=3, sticky="we", pady=3)

        ttk.Label(cfg, text="端口:").grid(row=2, column=0, sticky="w",
                                         padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.db_port_var, width=12).grid(
            row=2, column=1, sticky="we", padx=(0, 8), pady=3)
        ttk.Label(cfg, text="用户名:").grid(row=2, column=2, sticky="w",
                                           padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.db_user_var, width=12).grid(
            row=2, column=3, sticky="we", pady=3)

        ttk.Label(cfg, text="密码:").grid(row=3, column=0, sticky="w",
                                         padx=(0, 6), pady=3)
        ttk.Entry(cfg, textvariable=self.db_pass_var, width=12, show="*").grid(
            row=3, column=1, sticky="we", padx=(0, 8), pady=3)
        ttk.Button(cfg, text="连接", command=self._test_db_connection, width=8).grid(
            row=3, column=2, columnspan=2, sticky="e", pady=3)

        # ----- 左侧：文件（随版本变化） -----
        self.file_frame = ttk.LabelFrame(left, text="文件", padding=(10, 8))
        self.file_frame.pack(fill="x", pady=(0, 8))
        self._build_file_area()

        # ----- 左侧：操作按钮 -----
        btn = ttk.Frame(left)
        btn.pack(fill="x", pady=(2, 8))
        btn.columnconfigure(0, weight=1)
        btn.columnconfigure(1, weight=1)
        ttk.Button(btn, text="加载站点", command=self._load_stations_thread).grid(
            row=0, column=0, sticky="we", padx=(0, 4), pady=3)
        ttk.Button(btn, text="加载数据", command=self._load_data_thread).grid(
            row=0, column=1, sticky="we", padx=(4, 0), pady=3)
        ttk.Button(btn, text="自查文件", command=self._selfcheck_thread).grid(
            row=1, column=0, sticky="we", padx=(0, 4), pady=3)
        ttk.Button(btn, text="开始比对", command=self._start_compare_thread).grid(
            row=1, column=1, sticky="we", padx=(4, 0), pady=3)

        # ----- 左侧底部：进度条与状态 -----
        bottom = ttk.Frame(left)
        bottom.pack(side="bottom", fill="x")
        ttk.Label(bottom, text="进度条").pack(anchor="w")
        self.progress = ttk.Progressbar(bottom, mode="determinate")
        self.progress.pack(fill="x", pady=(2, 4))
        status_row = ttk.Frame(bottom)
        status_row.pack(fill="x")
        self.status_label = ttk.Label(status_row, textvariable=self.status_var,
                                      wraplength=270, justify="left")
        self.status_label.pack(side="left", fill="x", expand=True)
        ttk.Button(status_row, text="重置缓存", command=self._reset_registry).pack(side="right")

        # 左右分隔线
        ttk.Separator(self.root, orient="vertical").grid(
            row=0, column=1, sticky="ns", pady=6)

        # ===== 右侧标签页 =====
        right = ttk.Frame(self.root)
        right.grid(row=0, column=2, sticky="nsew", padx=(6, 10), pady=10)
        right.rowconfigure(0, weight=1)
        right.columnconfigure(0, weight=1)

        nb = ttk.Notebook(right)
        nb.grid(row=0, column=0, sticky="nsew")

        f1 = ttk.Frame(nb); nb.add(f1, text="日志")
        log_bar = ttk.Frame(f1)
        log_bar.pack(fill="x", padx=4, pady=(4, 0))
        ttk.Button(log_bar, text="清空日志", command=self._clear_log).pack(side="left")
        self.log_text = scrolledtext.ScrolledText(f1, wrap="word")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

        f2 = ttk.Frame(nb); nb.add(f2, text="站点列表")
        self.station_tree = ttk.Treeview(f2, columns=("no", "name"), show="headings")
        self.station_tree.heading("no", text="站点编号")
        self.station_tree.heading("name", text="站点名称")
        self.station_tree.column("no", width=140)
        self.station_tree.column("name", width=320)
        s2vsb = ttk.Scrollbar(f2, orient="vertical", command=self.station_tree.yview)
        self.station_tree.configure(yscrollcommand=s2vsb.set)
        s2vsb.pack(side="right", fill="y")
        self.station_tree.pack(side="left", fill="both", expand=True, padx=4, pady=4)

        f3 = ttk.Frame(nb); nb.add(f3, text="比对结果")

        # ----- 显示过滤勾选区（放在比对结果页内） -----
        filt = ttk.LabelFrame(f3, text="显示过滤（影响界面显示与导出）", padding=6)
        filt.pack(fill="x", padx=4, pady=(6, 3))

        ttk.Checkbutton(filt, text="显示成功（一致）", variable=self.show_success_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Separator(filt, orient="vertical").pack(side="left", fill="y", padx=4)
        ttk.Checkbutton(filt, text="显示失败", variable=self.show_fail_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ 值不一致", variable=self.show_mismatch_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ JSON 缺失", variable=self.show_missing_json_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ 文件缺失", variable=self.show_missing_excel_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ 错误", variable=self.show_error_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ 端口重复", variable=self.show_duplicate_var,
                        command=self._refresh_view).pack(side="left", padx=6)
        ttk.Checkbutton(filt, text="└ IP格式错误", variable=self.show_invalid_ip_var,
                        command=self._refresh_view).pack(side="left", padx=6)

        ttk.Button(filt, text="全选", command=self._select_all_filters).pack(side="right", padx=3)
        ttk.Button(filt, text="仅失败", command=self._only_fail_filters).pack(side="right", padx=3)
        ttk.Button(filt, text="仅成功", command=self._only_success_filters).pack(side="right", padx=3)

        # ----- 条件筛选栏（关键字 / 站点 / 交换机 / 对比项） -----
        cf = ttk.LabelFrame(f3, text="条件筛选（与上方勾选叠加，导出跟随）", padding=6)
        cf.pack(fill="x", padx=4, pady=3)

        ttk.Label(cf, text="关键字").pack(side="left", padx=(2, 2))
        ttk.Entry(cf, textvariable=self.filter_kw_var, width=26).pack(side="left", padx=(0, 12))

        ttk.Label(cf, text="站点").pack(side="left", padx=(2, 2))
        self.cb_station = ttk.Combobox(
            cf, textvariable=self.filter_station_var,
            values=[FILTER_ALL_STATION], width=16)
        self.cb_station.pack(side="left", padx=(0, 12))

        ttk.Label(cf, text="交换机").pack(side="left", padx=(2, 2))
        self.cb_switch = ttk.Combobox(
            cf, textvariable=self.filter_switch_var,
            values=[FILTER_ALL_SWITCH], width=24)
        self.cb_switch.pack(side="left", padx=(0, 12))

        ttk.Label(cf, text="对比项").pack(side="left", padx=(2, 2))
        self.cb_type = ttk.Combobox(
            cf, textvariable=self.filter_type_var,
            values=[FILTER_ALL_TYPE], width=14)
        self.cb_type.pack(side="left", padx=(0, 12))

        ttk.Button(cf, text="导出当前显示", command=self._export_results).pack(side="right", padx=3)
        ttk.Button(cf, text="清空筛选", command=self._clear_filters).pack(side="right", padx=3)

        # ----- 统计与表格 -----
        self.summary_var = tk.StringVar(value="比对结果：尚未执行")
        ttk.Label(f3, text="提示：双击单元格可查看完整内容", foreground="#666").pack(
            side="bottom", anchor="w", padx=4, pady=(0, 2))
        ttk.Label(f3, textvariable=self.summary_var).pack(
            side="bottom", anchor="w", padx=4, pady=(2, 0))

        table3 = ttk.Frame(f3)
        table3.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        rcols = ("station", "switch", "port", "type", "excel", "json", "status")
        headers = ["站点", "交换机", "端口", "对比项", "文件值", "接口值", "结果"]
        widths = [110, 200, 60, 110, 250, 250, 100]
        self.result_tree = ttk.Treeview(table3, columns=rcols, show="headings")
        for c, h, w in zip(rcols, headers, widths):
            self.result_tree.heading(c, text=h,
                                     command=lambda col=c: self._sort_by(col))
            self.result_tree.column(c, width=w, anchor="w")
        vsb = ttk.Scrollbar(table3, orient="vertical", command=self.result_tree.yview)
        self.result_tree.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.result_tree.pack(side="left", fill="both", expand=True)

        self.result_tree.tag_configure(ST_SUCCESS,       background="#e6ffe6")
        self.result_tree.tag_configure(ST_MISMATCH,      background="#ffd9d9")
        self.result_tree.tag_configure(ST_MISSING_JSON,  background="#ffe9b3")
        self.result_tree.tag_configure(ST_MISSING_EXCEL, background="#d9e6ff")
        self.result_tree.tag_configure(ST_ERROR,         background="#f0c0f0")
        self.result_tree.tag_configure(ST_DUPLICATE,     background="#ff4d4d", foreground="#ffffff")
        self.result_tree.tag_configure(ST_INVALID_IP,    background="#ffc000", foreground="#4d2600")

        # ===== 自查结果页 =====
        f4 = ttk.Frame(nb); nb.add(f4, text="自查结果")

        bar = ttk.Frame(f4)
        bar.pack(fill="x", padx=4, pady=(6, 3))
        ttk.Button(bar, text="自查当前文件", command=self._selfcheck_thread).pack(side="left", padx=3)
        ttk.Button(bar, text="导出自查结果", command=self._export_selfcheck).pack(side="left", padx=3)
        ttk.Button(bar, text="清空自查结果", command=self._clear_selfcheck).pack(side="left", padx=3)
        self.sc_summary_var = tk.StringVar(value="自查结果：尚未执行")
        ttk.Label(bar, textvariable=self.sc_summary_var).pack(side="left", padx=12)

        scols = ("no", "file", "row", "switch", "port", "item", "detail", "level")
        sheaders = ["#", "文件", "行", "交换机", "端口", "检查项", "详情", "级别"]
        swidths = [50, 190, 55, 190, 55, 120, 480, 60]
        # 自查表用独立样式，行高按详情里最多的换行行数动态调整（见 _apply_sc_rowheight）
        try:
            ttk.Style().configure("Sc.Treeview", rowheight=24)
        except Exception:
            pass
        ttk.Label(f4, text="提示：双击单元格可查看完整内容", foreground="#666").pack(
            side="bottom", anchor="w", padx=4, pady=(0, 2))
        table4 = ttk.Frame(f4)
        table4.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        self.sc_tree = ttk.Treeview(table4, columns=scols, show="headings",
                                    style="Sc.Treeview")
        for c, h, w in zip(scols, sheaders, swidths):
            self.sc_tree.heading(c, text=h)
            self.sc_tree.column(c, width=w, anchor="w")
        svsb = ttk.Scrollbar(table4, orient="vertical", command=self.sc_tree.yview)
        self.sc_tree.configure(yscrollcommand=svsb.set)
        svsb.pack(side="right", fill="y")
        self.sc_tree.pack(side="left", fill="both", expand=True)

        self.sc_tree.tag_configure("err",  background="#ffd9d9")
        self.sc_tree.tag_configure("warn", background="#ffe9b3")
        self.sc_tree.tag_configure("info", background="#d9e6ff")

        # 双击单元格弹窗查看完整内容
        self._bind_cell_detail(self.result_tree, rcols)
        self._bind_cell_detail(self.sc_tree, scols)

        # ===== 数据文件格式化页（仅 DCS 1 / DCS 3-4） =====
        f5 = ttk.Frame(nb); nb.add(f5, text="数据文件格式化")
        self.fmt_tab = f5

        fbar = ttk.Frame(f5)
        fbar.pack(fill="x", padx=4, pady=(6, 3))
        ttk.Label(fbar, text="文件").pack(side="left", padx=(2, 2))
        self.fmt_file_var = tk.StringVar()
        self.cb_fmt_file = ttk.Combobox(fbar, textvariable=self.fmt_file_var,
                                        state="readonly", width=36)
        self.cb_fmt_file.pack(side="left", padx=(0, 8))
        ttk.Button(fbar, text="格式化当前文件",
                   command=self._format_current_file).pack(side="left", padx=3)
        ttk.Button(fbar, text="导出为Excel",
                   command=self._export_format_table).pack(side="left", padx=3)
        self.fmt_summary_var = tk.StringVar(value="数据文件格式化：尚未生成")
        ttk.Label(f5, textvariable=self.fmt_summary_var).pack(
            anchor="w", padx=6, pady=(0, 2))

        ttk.Label(f5, text="提示：双击单元格可查看完整内容", foreground="#666").pack(
            side="bottom", anchor="w", padx=4, pady=(0, 2))
        self.fmt_table_frame = ttk.Frame(f5)
        self.fmt_table_frame.pack(fill="both", expand=True, padx=4, pady=(0, 4))
        self.fmt_tree = None
        self.fmt_headers = []
        self.fmt_rows = []
        self.fmt_title = ""
        self.fmt_no_header = False
        self._fmt_opts = []
        self._show_fmt_placeholder("尚无数据：请先在左侧选择文件，再点击「格式化当前文件」")

        self.notebook = nb
        self._refresh_fmt_files()
        self._update_fmt_tab_visibility()

        # 筛选条件变化时防抖刷新（下拉手输也走这里）
        for var in (self.filter_kw_var, self.filter_station_var,
                    self.filter_switch_var, self.filter_type_var):
            try:
                var.trace_add("write", self._schedule_refresh)
            except Exception:
                pass

    def _bind_cell_detail(self, tree, columns):
        """绑定双击单元格：弹窗显示该单元格的完整内容。"""
        tree.bind("<Double-1>",
                  lambda e, t=tree, cols=columns: self._show_cell_detail(e, t, cols))

    def _show_cell_detail(self, event, tree, columns):
        try:
            if tree.identify_region(event.x, event.y) != "cell":
                return
            rowid = tree.identify_row(event.y)
            colid = tree.identify_column(event.x)
            if not rowid or not colid.startswith("#"):
                return
            idx = int(colid[1:]) - 1
            if idx < 0 or idx >= len(columns):
                return
            col = columns[idx]
            val = tree.set(rowid, col)
            if val is None:
                return
            val = str(val)
            if not val.strip():
                return
            try:
                title = tree.heading(col, "text") or col
            except Exception:
                title = col
            title = str(title).replace(" ▼", "").replace(" ▲", "")
            self._cell_detail_popup(title, val)
        except Exception:
            pass
        return "break"

    def _cell_detail_popup(self, title, content):
        """只读弹窗：自动折行显示完整内容，可选中/复制，Esc 或关闭按钮退出。"""
        try:
            old = getattr(self, "_detail_win", None)
            if old is not None:
                try:
                    if old.winfo_exists():
                        old.destroy()
                except Exception:
                    pass

            win = tk.Toplevel(self.root)
            self._detail_win = win
            win.title(f"单元格内容 - {title}")
            win.transient(self.root)

            frm = ttk.Frame(win, padding=8)
            frm.pack(fill="both", expand=True)

            # 根据内容长度估算初始窗口大小
            n = len(content)
            has_nl = "\n" in content
            if n <= 40 and not has_nl:
                w, h, txt_h = 380, 150, 2
            elif n <= 140 and not has_nl:
                w, h, txt_h = 500, 200, 4
            else:
                w, h, txt_h = 640, 340, 12
            try:
                sw = self.root.winfo_screenwidth()
                sh = self.root.winfo_screenheight()
                w = min(w, max(320, sw - 80))
                h = min(h, max(160, sh - 120))
            except Exception:
                pass

            txt_frame = ttk.Frame(frm)
            txt_frame.pack(fill="both", expand=True)
            sb = ttk.Scrollbar(txt_frame, orient="vertical")
            txt = tk.Text(txt_frame, wrap="word", relief="solid", borderwidth=1,
                          padx=8, pady=6, height=txt_h, width=1,
                          yscrollcommand=sb.set)
            sb.configure(command=txt.yview)
            sb.pack(side="right", fill="y")
            txt.pack(side="left", fill="both", expand=True)
            txt.insert("1.0", content)
            txt.configure(state="disabled")

            btn_bar = ttk.Frame(frm)
            btn_bar.pack(fill="x", pady=(8, 0))
            copied_var = tk.StringVar(value="")

            def do_copy():
                try:
                    self.root.clipboard_clear()
                    self.root.clipboard_append(content)
                    self.root.update_idletasks()
                    copied_var.set("已复制到剪贴板")
                except Exception:
                    copied_var.set("复制失败")

            ttk.Button(btn_bar, text="复制", command=do_copy).pack(side="left")
            ttk.Label(btn_bar, textvariable=copied_var).pack(side="left", padx=8)
            ttk.Button(btn_bar, text="关闭", command=win.destroy).pack(side="right")
            win.bind("<Escape>", lambda e: win.destroy())

            try:
                win.update_idletasks()
                rx = self.root.winfo_rootx()
                ry = self.root.winfo_rooty()
                rw = max(1, self.root.winfo_width())
                rh = max(1, self.root.winfo_height())
                x = rx + max(0, (rw - w) // 2)
                y = ry + max(0, (rh - h) // 3)
                win.geometry(f"{w}x{h}+{x}+{y}")
            except Exception:
                win.geometry(f"{w}x{h}")

            try:
                win.grab_set()
                win.focus_set()
            except Exception:
                pass
        except Exception:
            pass

    def _schedule_refresh(self, *_args):
        """筛选输入防抖：200ms 内的连续输入只刷新一次。"""
        try:
            if self._filter_after_id is not None:
                self.root.after_cancel(self._filter_after_id)
        except Exception:
            pass
        try:
            self._filter_after_id = self.root.after(200, self._refresh_view)
        except Exception:
            self._filter_after_id = None

    # ---------- 文件区 ----------
    def _build_file_area(self):
        for w in self.file_frame.winfo_children():
            w.destroy()
        self.file_frame.columnconfigure(0, weight=1)
        self.file_frame.columnconfigure(1, weight=0)

        ver = self.version_var.get()
        r = 0

        def add_row(label, var, title, ftypes, auto_load=False):
            nonlocal r
            ttk.Label(self.file_frame, text=label, wraplength=345).grid(
                row=r, column=0, columnspan=2, sticky="w", padx=2, pady=(4, 1))
            r += 1
            ttk.Entry(self.file_frame, textvariable=var).grid(
                row=r, column=0, sticky="we", padx=(2, 4), pady=(0, 3))
            ttk.Button(self.file_frame, text="浏览...",
                       command=lambda: self._browse(var, title, ftypes, auto_load)).grid(
                row=r, column=1, sticky="e", padx=(0, 2), pady=(0, 3))
            r += 1

        if ver == VER_TOPOLOGY:
            add_row("拓扑表 Excel:", self.topo_path_var, "选择拓扑表 Excel",
                    [("Excel 文件", "*.xlsx")], auto_load=True)
        elif ver == VER_DCS1:
            add_row("配置文件 NEConfigData.ini:", self.ne_path_var, "选择 NEConfigData.ini",
                    [("INI 文件", "*.ini"), ("所有文件", "*.*")])
            add_row("端口关系 SwitchAndPortRelationConfigData.ini:", self.rel_path_var,
                    "选择 SwitchAndPortRelationConfigData.ini",
                    [("INI 文件", "*.ini"), ("所有文件", "*.*")])
            add_row("IP 地址规划表（可选）:", self.ip_path_var, "选择 IP地址规划表",
                    [("Excel 文件", "*.xlsx")])
        elif ver == VER_DCS34:
            add_row("NMSConfig.INI:", self.nms_path_var, "选择 NMSConfig.INI",
                    [("INI 文件", "*.ini"), ("所有文件", "*.*")])
        else:
            add_row("正线 xlsx:", self.disney_main_var, "选择正线 DCS 数据表",
                    [("Excel 文件", "*.xlsx")])
            add_row("试车线 xlsx:", self.disney_shd_var, "选择试车线 DCS 数据表",
                    [("Excel 文件", "*.xlsx")])

    def _on_version_changed(self, event=None):
        self._build_file_area()
        self.excel_data = {}
        self.file_switches = {}
        self.json_switches = {}
        self._api_loaded = False
        self.results = []
        self._refresh_view()
        try:
            self._refresh_fmt_files()
            self._update_fmt_tab_visibility()
        except Exception:
            pass
        self._save_registry()
        self._log(f"版本已切换为：{self.version_var.get()}，请重新加载数据")

    def _browse(self, var, title, ftypes, auto_load=False):
        p = filedialog.askopenfilename(title=title, filetypes=ftypes)
        if not p:
            return
        var.set(p)
        self._save_registry()
        if auto_load:
            self._load_data_thread()

    # ---------- 过滤 ----------
    def _select_all_filters(self):
        for v in (self.show_success_var, self.show_fail_var, self.show_mismatch_var,
                  self.show_missing_json_var, self.show_missing_excel_var,
                  self.show_error_var, self.show_duplicate_var, self.show_invalid_ip_var):
            v.set(True)
        self._refresh_view()

    def _only_fail_filters(self):
        self.show_success_var.set(False)
        for v in (self.show_fail_var, self.show_mismatch_var, self.show_missing_json_var,
                  self.show_missing_excel_var, self.show_error_var,
                  self.show_duplicate_var, self.show_invalid_ip_var):
            v.set(True)
        self._refresh_view()

    def _only_success_filters(self):
        self.show_success_var.set(True)
        self.show_fail_var.set(False)
        self._refresh_view()

    def _clear_filters(self):
        """清空条件筛选（不动状态勾选）。"""
        self.filter_kw_var.set("")
        self.filter_station_var.set(FILTER_ALL_STATION)
        self.filter_switch_var.set(FILTER_ALL_SWITCH)
        self.filter_type_var.set(FILTER_ALL_TYPE)
        self._refresh_view()

    def _refresh_filter_options(self):
        """按当前比对结果重建 站点 / 交换机 / 对比项 下拉选项。"""
        stations = {clean_val(r.get("station", "")) for r in self.results}
        switches = {clean_val(r.get("switch", "")) for r in self.results}
        types    = {clean_val(r.get("type", "")) for r in self.results}
        for s in (stations, switches, types):
            s.discard("")
        # 还没比对时，站点下拉至少能列出已加载的站点
        if not stations and self.stations:
            stations = {clean_val(n) for _no, n in self.stations if clean_val(n)}

        def apply(cb, all_label, values):
            if cb is None:
                return
            try:
                cb["values"] = [all_label] + sorted(values)
            except Exception:
                pass

        apply(getattr(self, "cb_station", None), FILTER_ALL_STATION, stations)
        apply(getattr(self, "cb_switch", None), FILTER_ALL_SWITCH, switches)
        apply(getattr(self, "cb_type", None), FILTER_ALL_TYPE, types)

    def _pass_status_filter(self, status):
        if status == ST_SUCCESS:
            return self.show_success_var.get()
        if not self.show_fail_var.get():
            return False
        if status == ST_MISMATCH:       return self.show_mismatch_var.get()
        if status == ST_MISSING_JSON:   return self.show_missing_json_var.get()
        if status == ST_MISSING_EXCEL:  return self.show_missing_excel_var.get()
        if status == ST_ERROR:          return self.show_error_var.get()
        if status == ST_DUPLICATE:      return self.show_duplicate_var.get()
        if status == ST_INVALID_IP:     return self.show_invalid_ip_var.get()
        return True

    @staticmethod
    def _contains(value, needle):
        """不区分大小写的包含匹配。"""
        n = clean_val(needle).strip().lower()
        if not n:
            return True
        return n in clean_val(value).lower()

    def _cond_of(self, var, all_label):
        """取条件值；为「全部」或空时返回空串。"""
        v = clean_val(var.get()).strip()
        if not v or v == all_label:
            return ""
        return v

    def _pass_cond_filter(self, r):
        """关键字 / 站点 / 交换机 / 对比项，全部满足才通过。"""
        st = self._cond_of(self.filter_station_var, FILTER_ALL_STATION)
        if st and not self._contains(r.get("station", ""), st):
            return False
        sw = self._cond_of(self.filter_switch_var, FILTER_ALL_SWITCH)
        if sw and not self._contains(r.get("switch", ""), sw):
            return False
        tp = self._cond_of(self.filter_type_var, FILTER_ALL_TYPE)
        if tp and clean_val(r.get("type", "")).strip().lower() != tp.lower():
            return False

        kw = clean_val(self.filter_kw_var.get()).strip().lower()
        if kw:
            status = r.get("status", ST_SUCCESS)
            blob = " ".join((
                clean_val(r.get("station", "")), clean_val(r.get("switch", "")),
                clean_val(r.get("port", "")), clean_val(r.get("type", "")),
                clean_val(r.get("excel", "")), clean_val(r.get("json", "")),
                STATUS_LABEL.get(status, status),
            )).lower()
            for token in kw.split():
                if token not in blob:
                    return False
        return True

    def _pass_filter(self, r):
        if not self._pass_status_filter(r.get("status", ST_SUCCESS)):
            return False
        return self._pass_cond_filter(r)

    # ---------- 列头排序 ----------
    def _sort_by(self, col):
        """点一次升序 → 再点降序 → 第三次恢复原始顺序。"""
        if self.sort_col == col:
            if not self.sort_desc:
                self.sort_desc = True
            else:
                self.sort_col = ""
                self.sort_desc = False
        else:
            self.sort_col = col
            self.sort_desc = False
        self._update_heading_marks()
        self._refresh_view()

    def _update_heading_marks(self):
        for c in RESULT_COLUMNS:
            text = RESULT_HEADERS.get(c, c)
            if c == self.sort_col:
                text += " ▼" if self.sort_desc else " ▲"
            try:
                self.result_tree.heading(c, text=text)
            except Exception:
                pass

    def _sorted_results(self, rows):
        """按当前排序列排序；端口按数字排，非数字端口固定排在最后。"""
        col = self.sort_col
        if not col:
            return rows
        desc = self.sort_desc
        if col == "port":
            def pnum(r):
                s = clean_val(r.get("port", "")).strip()
                return int(s) if s.isdigit() else None
            nums = [r for r in rows if pnum(r) is not None]
            others = [r for r in rows if pnum(r) is None]
            nums.sort(key=pnum, reverse=desc)
            return nums + others
        if col == "status":
            keyfn = lambda r: STATUS_LABEL.get(r.get("status", ""), "")
        else:
            keyfn = lambda r: clean_val(r.get(col, ""))
        return sorted(rows, key=keyfn, reverse=desc)

    def _after_compare_ui(self):
        """比对结束后的界面刷新：先重建筛选下拉，再刷新表格。"""
        self._refresh_filter_options()
        self._refresh_view()
        if self.results and not self.visible_results:
            self._log("提示：当前勾选/筛选条件下没有可显示的记录，"
                      "可点「全选」或「清空筛选」恢复")

    def _refresh_view(self):
        self._filter_after_id = None
        try:
            for i in self.result_tree.get_children():
                self.result_tree.delete(i)

            self.visible_results = [r for r in self.results if self._pass_filter(r)]
            # 排序结果直接写回 visible_results，导出顺序与界面一致
            self.visible_results = self._sorted_results(self.visible_results)

            for r in self.visible_results:
                tag = r.get("status", ST_SUCCESS)
                self.result_tree.insert(
                    "", "end",
                    values=(r.get("station", ""), r.get("switch", ""), r.get("port", ""),
                            r.get("type", ""), r.get("excel", ""), r.get("json", ""),
                            STATUS_LABEL.get(tag, tag)),
                    tags=(tag,))

            cnt = {ST_SUCCESS: 0, ST_MISMATCH: 0, ST_MISSING_JSON: 0,
                   ST_MISSING_EXCEL: 0, ST_ERROR: 0, ST_DUPLICATE: 0, ST_INVALID_IP: 0}
            for r in self.results:
                s = r.get("status", ST_SUCCESS)
                cnt[s] = cnt.get(s, 0) + 1

            total = len(self.results)
            fail_total = sum(cnt.get(s, 0) for s in FAIL_STATUSES)

            conds = []
            kw = clean_val(self.filter_kw_var.get()).strip()
            if kw:
                conds.append(f'关键字“{kw}”')
            for var, label, all_label in (
                    (self.filter_station_var, "站点", FILTER_ALL_STATION),
                    (self.filter_switch_var, "交换机", FILTER_ALL_SWITCH),
                    (self.filter_type_var, "对比项", FILTER_ALL_TYPE)):
                v = self._cond_of(var, all_label)
                if v:
                    conds.append(f"{label}={v}")
            cond_txt = ("  筛选：" + "、".join(conds)) if conds else ""
            sort_txt = ""
            if self.sort_col:
                sort_txt = (f"  排序：{RESULT_HEADERS.get(self.sort_col, self.sort_col)}"
                            f"{'↓' if self.sort_desc else '↑'}")

            self.summary_var.set(
                f"全部 {total} 条  |  一致 {cnt[ST_SUCCESS]}  |  失败 {fail_total}  "
                f"（不一致 {cnt[ST_MISMATCH]}，JSON缺失 {cnt[ST_MISSING_JSON]}，"
                f"文件缺失 {cnt[ST_MISSING_EXCEL]}，端口重复 {cnt[ST_DUPLICATE]}，"
                f"IP格式错误 {cnt[ST_INVALID_IP]}，错误 {cnt[ST_ERROR]}）  "
                f"|  当前显示 {len(self.visible_results)} 条"
                + cond_txt + sort_txt
            )
        except Exception:
            pass

    # ---------- 日志 ----------
    def _log(self, msg):
        try:
            self._ui_log_queue.put_nowait(msg)
        except Exception:
            pass

    def _drain_ui_log(self):
        batch = []
        try:
            while True:
                try:
                    batch.append(self._ui_log_queue.get_nowait())
                except queue.Empty:
                    break
        except Exception:
            pass

        if batch:
            ts = datetime.now().strftime("%H:%M:%S")
            text = "".join(f"[{ts}] {m}\n" for m in batch)
            try:
                self.log_text.insert("end", text)
                self.log_text.see("end")
            except Exception:
                pass

        try:
            self.root.after(200, self._drain_ui_log)
        except Exception:
            pass

    def _clear_log(self):
        try:
            self.log_text.delete("1.0", "end")
        except Exception:
            pass

    def _reset_registry(self):
        if not messagebox.askyesno("确认", "清空注册表里保存的配置（版本、文件路径、连接参数、过滤项）？"):
            return
        reg_delete_all()
        messagebox.showinfo("提示", "已清空缓存，重启程序后生效")

    # ---------- 站点 ----------
    def _test_db_connection(self):
        """连接按钮：用当前配置区参数测试数据库连接。"""
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return
        threading.Thread(target=self._do_test_db_connection, daemon=True).start()

    def _do_test_db_connection(self):
        self._running = True
        try:
            self._set_status("正在测试数据库连接...")
            self._log("测试数据库连接 ...")
            conn = pymysql.connect(
                host=self.db_host_var.get().strip(),
                port=int(self.db_port_var.get().strip() or "3306"),
                user=self.db_user_var.get().strip(),
                password=self.db_pass_var.get().strip(),
                database=self.db_name_var.get().strip(),
                charset="utf8mb4",
                connect_timeout=5,
            )
            try:
                with conn.cursor() as cur:
                    cur.execute("select 1")
                    cur.fetchone()
            finally:
                conn.close()
            self._log("数据库连接成功")
            self._set_status("数据库连接成功")
            self._ui(messagebox.showinfo, "连接成功", "数据库连接成功")
        except Exception as e:
            self._log(f"数据库连接失败：{e}")
            self._set_status("数据库连接失败")
            self._ui(messagebox.showerror, "连接失败", str(e))
        finally:
            self._running = False

    def _load_stations_thread(self):
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return
        threading.Thread(target=self._load_stations, daemon=True).start()

    def _load_stations(self):
        self._running = True
        try:
            self._set_status("正在读取站点...")
            self._log("连接数据库读取 dic_station ...")
            conn = pymysql.connect(
                host=self.db_host_var.get().strip(),
                port=int(self.db_port_var.get().strip() or "3306"),
                user=self.db_user_var.get().strip(),
                password=self.db_pass_var.get().strip(),
                database=self.db_name_var.get().strip(),
                charset="utf8mb4",
                connect_timeout=10,
            )
            try:
                with conn.cursor() as cur:
                    cur.execute("select station_no, station_name from dic_station")
                    rows = cur.fetchall()
            finally:
                conn.close()

            self.stations = [(str(r[0]), str(r[1])) for r in rows]
            self._log(f"共读取到 {len(self.stations)} 个站点")

            def _fill():
                try:
                    for i in self.station_tree.get_children():
                        self.station_tree.delete(i)
                    for no, name in self.stations:
                        self.station_tree.insert("", "end", values=(no, name))
                except Exception:
                    pass
            self._ui(_fill)
            self._set_status(f"站点加载完成：{len(self.stations)} 个")
        except Exception as e:
            self._log(f"读取站点失败：{e}")
            self._ui(messagebox.showerror, "数据库错误", str(e))
        finally:
            self._running = False

    # ---------- 数据加载 ----------
    def _load_data_thread(self):
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return
        ver = self.version_var.get()
        if ver == VER_TOPOLOGY:
            path = self.topo_path_var.get().strip()
            if not path:
                p = filedialog.askopenfilename(title="选择拓扑表 Excel",
                                               filetypes=[("Excel 文件", "*.xlsx")])
                if not p:
                    return
                self.topo_path_var.set(p)
                path = p
            if not os.path.exists(path):
                messagebox.showerror("错误", f"文件不存在：{path}")
                return
            threading.Thread(target=self._load_excel, args=(path,), daemon=True).start()
        else:
            threading.Thread(target=self._load_files, daemon=True).start()

    def _load_excel(self, path):
        """原有拓扑表读取逻辑（9 列，按 sheet 分站点）。"""
        self._running = True
        try:
            self._set_status("正在读取拓扑表...")
            self._log(f"读取拓扑表：{path}")
            if not path.lower().endswith(".xlsx"):
                raise ValueError("轻量版仅支持 .xlsx 拓扑表，请将 .xls 另存为 .xlsx 后再加载。")

            wb = load_workbook(path, read_only=True, data_only=True)
            excel_data = {}
            excel_dups = {}
            excel_bad_ip = {}

            try:
                for ws in wb.worksheets:
                    sheet_name = ws.title.strip()
                    if sheet_name in ("设备类型状态表", "NMSConfig"):
                        continue

                    ports = {}
                    dups = set()
                    bad_ips = set()
                    for row in ws.iter_rows(values_only=True):
                        if len(row) < 9:
                            continue

                        sw1 = clean_val(row[0]); ip1 = clean_val(row[1])
                        p1 = clean_val(row[2]); c1 = clean_val(row[3])
                        dev = clean_val(row[4]); c2 = clean_val(row[5])
                        sw2 = clean_val(row[6]); ip2 = clean_val(row[7])
                        p2 = clean_val(row[8])

                        if sw1 == "交换机1":
                            continue

                        if c1 == "1" and sw1 and p1:
                            key = (sw1, p1)
                            if key in ports:
                                dups.add(key)
                            else:
                                ports[key] = {"dev": dev, "ip": ip1}
                            if ip1 and not is_valid_ipv4(ip1):
                                bad_ips.add((sw1, p1, ip1))

                        if c2 == "1" and sw2 and p2:
                            key = (sw2, p2)
                            if key in ports:
                                dups.add(key)
                            else:
                                ports[key] = {"dev": dev, "ip": ip2}
                            if ip2 and not is_valid_ipv4(ip2):
                                bad_ips.add((sw2, p2, ip2))

                    if ports:
                        excel_data[sheet_name] = ports
                        if dups:
                            excel_dups[sheet_name] = dups
                            self._log(f"  · {sheet_name}：{len(ports)} 个端口，"
                                      f"发现 {len(dups)} 个重复端口")
                        else:
                            self._log(f"  · {sheet_name}：{len(ports)} 个端口")
                        if bad_ips:
                            excel_bad_ip[sheet_name] = bad_ips
                            self._log(f"    ⚠ {sheet_name}：发现 {len(bad_ips)} 个"
                                      f"格式非法的 IP")
            finally:
                wb.close()

            self.excel_data = excel_data
            self.file_switches = {}

            index = {}
            dup_index = {}
            for k, v in excel_data.items():
                k0 = k.strip()
                k_alt = k0.replace("站", "")
                index[k0] = v
                index[k_alt] = v
                d = excel_dups.get(k)
                if d:
                    dup_index[k0] = d
                    dup_index[k_alt] = d
            self._excel_station_index = index
            self._excel_dups = dup_index

            dup_total = sum(len(d) for d in excel_dups.values())
            bad_ip_total = sum(len(d) for d in excel_bad_ip.values())

            msg_parts = [f"共 {len(excel_data)} 个站点"]
            if dup_total:
                msg_parts.append(f"{len(excel_dups)} 个 sheet 存在重复端口（合计 {dup_total} 个）")
            if bad_ip_total:
                msg_parts.append(f"{len(excel_bad_ip)} 个 sheet 存在非法 IP（合计 {bad_ip_total} 个）")

            summary = "，".join(msg_parts)
            self._log(f"拓扑表加载完成：{summary}")
            self._set_status(f"拓扑表加载完成：{summary}")
        except Exception as e:
            self._log(f"读取拓扑表失败：{e}")
            self._ui(messagebox.showerror, "Excel 错误", str(e))
        finally:
            self._running = False

    def _load_files(self):
        """按版本读取 ini / xlsx 并构建统一模型。"""
        self._running = True
        ver = self.version_var.get()
        try:
            self._set_status(f"正在读取 {ver} 数据文件...")
            self.file_switches = {}
            self.json_switches = {}
            self._api_loaded = False

            if ver == VER_DCS1:
                self._load_dcs1()
            elif ver == VER_DCS34:
                self._load_dcs34()
            elif ver == VER_DISNEY:
                self._load_disney()
            else:
                raise ValueError("当前版本不支持该加载方式")

            self._log(f"数据文件加载完成：{len(self.file_switches)} 台交换机，"
                      f"合计 {sum(len(s['ports']) for s in self.file_switches.values())} 个端口")
            self._set_status(f"数据文件加载完成：{len(self.file_switches)} 台交换机")
        except Exception as e:
            self._log(f"读取数据文件失败：{e}")
            self._ui(messagebox.showerror, "读取失败", str(e))
        finally:
            self._running = False

    def _load_dcs1(self):
        ne_path = self.ne_path_var.get().strip()
        rel_path = self.rel_path_var.get().strip()
        ip_path = self.ip_path_var.get().strip()

        if not ne_path or not os.path.exists(ne_path):
            raise ValueError("请先选择 NEConfigData.ini")
        if not rel_path or not os.path.exists(rel_path):
            raise ValueError("请先选择 SwitchAndPortRelationConfigData.ini")

        self._log(f"读取配置文件：{ne_path}")
        ne = parse_neconfig_ini(ne_path)
        self._log(f"  解析到 {len(ne['entries'])} 台交换机")

        self._log(f"读取端口关系：{rel_path}")
        rel = parse_relation_ini(rel_path)
        self._log(f"  解析到 {len(rel['order'])} 个交换机分段")

        ip_records = []
        if ip_path and os.path.exists(ip_path):
            self._log(f"读取 IP 地址规划表：{ip_path}")
            ip_records = parse_ip_plan_records(ip_path)
            self._log(f"  解析到 {len(ip_records)} 条 IP 规划记录")
        else:
            self._log("  ⚠ 未选择 IP 地址规划表，DCS 1 的端口 IP 将为空（IP 不参与比对）")

        # 交换机名解析：精确匹配优先；找不到时忽略站码中多余的 Z（SW-BSZ-RED → SW-BS-RED）
        ne_keys = {clean_val(e["hostname"]).upper() for e in ne["entries"]
                   if clean_val(e["hostname"])}
        canon_map = {}
        for k in ne_keys:
            canon_map.setdefault(canon_switch_name(k), k)

        def _resolve_sw(pname):
            pk = clean_val(pname).upper()
            if pk in ne_keys:
                return pk
            return canon_map.get(canon_switch_name(pk))

        plan_by_key = {}
        unresolved_plan = set()
        for rec in ip_records:
            rk = _resolve_sw(rec["sw"])
            if not rk:
                unresolved_plan.add(rec["sw"])
                continue
            plan_by_key.setdefault(rk, []).append(rec)
        if unresolved_plan:
            names = sorted(unresolved_plan)
            self._log(f"  ⚠ IP 规划表中有 {len(names)} 台交换机在配置文件中找不到：{names[:10]}")

        switches = {}
        miss_ip = 0
        cnt_port = 0
        cnt_equip = 0
        cnt_unmatched = 0
        with_ip = 0
        for e in ne["entries"]:
            name = e["hostname"]
            key = clean_val(name).upper()
            if not key:
                continue
            try:
                pn = int(e["port_num"])
            except Exception:
                pn = 0
            sw = _new_switch(name, e["station"], LINE_MAIN, e["ip"], pn,
                             os.path.basename(ne_path))
            sw["no"] = e["no"]

            sec = rel["sections"].get(e["no"])
            if sec:
                # 先按端口号匹配；端口号对不上（G3/1-1/2-3（光）等槽位端口）时
                # 再按规划表 Equipment 名与端口关系里的设备名匹配
                port_ips = {}
                for rec in plan_by_key.get(key, []):
                    if not rec["ips"]:
                        continue
                    pid = None
                    if rec["port"] is not None and rec["port"] in sec["ports"]:
                        pid = rec["port"]
                        cnt_port += 1
                    else:
                        pid = match_equip_to_port(rec["equip"], sec["ports"])
                        if pid is not None:
                            if pid in port_ips:
                                # 该端口已被其他规划记录占用，避免两台不同设备挤到同一端口
                                cnt_unmatched += 1
                                continue
                            cnt_equip += 1
                    if pid is None:
                        cnt_unmatched += 1
                        continue
                    lst = port_ips.setdefault(pid, [])
                    for ip in rec["ips"]:
                        if ip not in lst:
                            lst.append(ip)

                for pid, dev in sec["ports"].items():
                    ips = port_ips.get(pid, [])
                    if not ips:
                        miss_ip += 1
                    else:
                        with_ip += 1
                    sw["ports"][pid] = {
                        "dev": dev,
                        "ip": ips[0] if ips else "",
                        "ips": ips,
                    }
            switches[key] = sw

        # 端口关系里存在、但配置文件里没有的编号
        extra = [no for no in rel["order"] if no not in {x["no"] for x in ne["entries"]}]
        if extra:
            self._log(f"  ⚠ 端口关系文件里有 {len(extra)} 个编号在配置文件中不存在：{extra[:10]}")

        self.file_switches = switches
        if ip_records:
            self._log(f"  IP 匹配：按端口号 {cnt_port} 条，按设备名 {cnt_equip} 条，"
                      f"未匹配 {cnt_unmatched} 条；共 {with_ip} 个端口带 IP")
        if miss_ip:
            self._log(f"  ⚠ 有 {miss_ip} 个端口在 IP 规划表中没有对应 IP")

    def _load_dcs34(self):
        path = self.nms_path_var.get().strip()
        if not path or not os.path.exists(path):
            raise ValueError("请先选择 NMSConfig.INI")
        self._log(f"读取 NMSConfig.INI：{path}")
        res = parse_nmsconfig_ini(path)
        self.file_switches = res["switches"]
        for sw in self.file_switches.values():
            self._log(f"  · {sw['name']}（{sw['station']}）：{len(sw['ports'])} 个端口")

    def _load_disney(self):
        main = self.disney_main_var.get().strip()
        shd = self.disney_shd_var.get().strip()
        if not main and not shd:
            raise ValueError("请至少选择一个 DCS 数据表（正线 / 试车线）")

        switches = {}
        for path, line in ((main, LINE_MAIN), (shd, LINE_TEST)):
            if not path:
                continue
            if not os.path.exists(path):
                raise ValueError(f"文件不存在：{path}")
            self._log(f"读取{'正线' if line == LINE_MAIN else '试车线'}数据：{path}")
            res = parse_switch_port_xlsx(path, line)
            for key, sw in res["switches"].items():
                if key in switches:
                    self._log(f"  ⚠ 交换机名重复：{sw['name']}，已保留先读取的一条")
                    continue
                switches[key] = sw
            self._log(f"  · {len(res['switches'])} 台交换机")

        self.file_switches = switches

    # ---------- 比对 ----------
    def _start_compare_thread(self):
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return
        if not self.stations:
            messagebox.showwarning("提示", "请先加载站点")
            return
        ver = self.version_var.get()
        if ver == VER_TOPOLOGY:
            if not self.excel_data:
                messagebox.showwarning("提示", "请先加载拓扑表")
                return
        else:
            if not self.file_switches:
                messagebox.showwarning("提示", "请先加载数据文件")
                return
        if not self.base_url_var.get().strip():
            messagebox.showwarning("提示", "请填写 API 基础地址")
            return
        threading.Thread(target=self._compare_all, daemon=True).start()

    def _compare_all(self):
        if self.version_var.get() == VER_TOPOLOGY:
            return self._compare_all_legacy()
        return self._compare_all_by_switch()

    # ===== 拓扑表校验：原有逻辑 =====
    def _compare_all_legacy(self):
        self._running = True
        self.results = []
        total = len(self.stations)
        self._set_progress(value=0, maximum=total)
        base_url = self.base_url_var.get().strip()

        def _clear_tree():
            try:
                for i in self.result_tree.get_children():
                    self.result_tree.delete(i)
            except Exception:
                pass
        self._ui(_clear_tree)

        try:
            self._log(f"开始比对（拓扑表校验），共 {total} 个站点；并发数 {self.compare_workers}")
            completed = 0

            def worker(item):
                no, name = item
                try:
                    res, log_msg = self._compare_one_station(no, name, base_url)
                    return no, name, res, log_msg, None
                except Exception as e:
                    return no, name, [{
                        "station": name, "switch": "", "port": "",
                        "type": "异常", "excel": "", "json": str(e),
                        "status": ST_ERROR,
                    }], f"[{name}] 比对异常：{e}", e

            workers = min(max(1, self.compare_workers), max(1, total))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="compare") as executor:
                futures = [executor.submit(worker, item) for item in self.stations]
                for future in as_completed(futures):
                    no, name, res, log_msg, exc = future.result()
                    self.results.extend(res)
                    completed += 1
                    if log_msg:
                        self._log(log_msg)
                    if exc is not None:
                        self._log(f"[{name}] 比对异常：{exc}")
                    if completed == total or completed == 1 or completed % 5 == 0:
                        self._set_progress(value=completed)
                        self._set_status(f"正在比对 [{completed}/{total}]，并发 {workers}")

            self._ui(self._after_compare_ui)
            self._log(f"比对完成，全部记录 {len(self.results)} 条")
            self._set_status(f"比对完成：{total} 个站点，全部记录 {len(self.results)} 条")
        except Exception as e:
            self._log(f"批量比对异常：{e}")
            self._ui(messagebox.showerror, "比对错误", str(e))
        finally:
            self._running = False

    def _find_excel_station(self, station_name):
        index = self._excel_station_index
        if station_name in index:
            return station_name, index[station_name]
        alt = station_name.replace("站", "")
        if alt in index:
            return alt, index[alt]
        return None, None

    def _compare_one_station(self, station_no, station_name, base_url):
        results = []
        url = build_api_url(base_url, station_no)

        try:
            session = self._get_session()
            resp = session.get(url, timeout=30)
            resp.encoding = "utf-8"
            data = resp.json()
        except Exception as e:
            results.append({
                "station": station_name, "switch": "", "port": "", "type": "API请求",
                "excel": "", "json": f"请求失败: {e}", "status": ST_ERROR,
            })
            return results, ""

        if data.get("code") != 200:
            results.append({
                "station": station_name, "switch": "", "port": "", "type": "API返回",
                "excel": "", "json": f"code={data.get('code')} msg={data.get('msg')}",
                "status": ST_ERROR,
            })
            return results, ""

        json_ports = {}
        json_dups = set()
        for group in (data.get("data") or []):
            for child in (group.get("child") or []):
                dev_name = child.get("name", "")
                link_to = str(child.get("linkTo", ""))

                if "1" in link_to:
                    sw = clean_val(child.get("switch1Name", ""))
                    p = clean_val(child.get("port1", ""))
                    ip = clean_val(child.get("ip1", ""))
                    if sw and p:
                        key = (sw, p)
                        if key in json_ports:
                            json_dups.add(key)
                        else:
                            json_ports[key] = {"dev": dev_name, "ip": ip}

                if "2" in link_to:
                    sw = clean_val(child.get("switch2Name", ""))
                    p = clean_val(child.get("port2", ""))
                    ip = clean_val(child.get("ip2", ""))
                    if sw and p:
                        key = (sw, p)
                        if key in json_ports:
                            json_dups.add(key)
                        else:
                            json_ports[key] = {"dev": dev_name, "ip": ip}

        matched_name, excel_ports = self._find_excel_station(station_name)
        excel_dups = self._excel_dups.get(matched_name, set()) if matched_name else set()

        if excel_ports is None:
            results.append({
                "station": station_name, "switch": "", "port": "", "type": "站点",
                "excel": "拓扑表无此站点", "json": "", "status": ST_MISSING_EXCEL,
            })
            for key in sorted(json_dups, key=lambda x: (x[0], _port_sort(x[1]))):
                sw, port = key
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "端口重复(JSON)",
                    "excel": "", "json": f"端口 {port} 在交换机 {sw} 下重复出现",
                    "status": ST_DUPLICATE,
                })
            for key, jp in sorted(json_ports.items(),
                                  key=lambda x: (x[0][0], _port_sort(x[0][1]))):
                sw, port = key
                j_ip = jp.get("ip", "")
                if j_ip and not is_valid_ipv4(j_ip):
                    results.append({
                        "station": station_name, "switch": sw, "port": port,
                        "type": "IP格式(JSON)", "excel": "", "json": j_ip,
                        "status": ST_INVALID_IP,
                    })
            return results, ""

        all_keys = set(excel_ports.keys()) | set(json_ports.keys())
        diff_count = 0
        ok_count = 0
        bad_ip_count = 0

        for key in sorted(all_keys, key=lambda x: (x[0], _port_sort(x[1]))):
            sw, port = key
            ep = excel_ports.get(key)
            jp = json_ports.get(key)

            if ep and not jp:
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "端口/设备",
                    "excel": fmt_dev_ip(ep['dev'], ep['ip']),
                    "json": "缺失", "status": ST_MISSING_JSON,
                })
                diff_count += 1
                continue

            if jp and not ep:
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "端口/设备",
                    "excel": "缺失",
                    "json": fmt_dev_ip(jp['dev'], jp['ip']),
                    "status": ST_MISSING_EXCEL,
                })
                diff_count += 1
                continue

            port_ok = True

            if ep["dev"] != jp["dev"]:
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "设备名",
                    "excel": fmt_dev_ip(ep["dev"], ep["ip"]),
                    "json": fmt_dev_ip(jp["dev"], jp["ip"]),
                    "status": ST_MISMATCH,
                })
                diff_count += 1
                port_ok = False

            e_ip, j_ip = ep["ip"], jp["ip"]
            e_ip_bad = bool(e_ip) and not is_valid_ipv4(e_ip)
            j_ip_bad = bool(j_ip) and not is_valid_ipv4(j_ip)

            if e_ip_bad or j_ip_bad:
                bad_sides = []
                if e_ip_bad:
                    bad_sides.append("文件")
                if j_ip_bad:
                    bad_sides.append("JSON")
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": f"IP格式({'+'.join(bad_sides)})",
                    "excel": fmt_dev_ip(ep["dev"], e_ip),
                    "json": fmt_dev_ip(jp["dev"], j_ip),
                    "status": ST_INVALID_IP,
                })
                diff_count += 1
                bad_ip_count += 1
                port_ok = False
            elif (e_ip and j_ip and e_ip != j_ip
                  and e_ip != "0.0.0.0" and j_ip != "0.0.0.0"):
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "IP",
                    "excel": fmt_dev_ip(ep["dev"], e_ip),
                    "json": fmt_dev_ip(jp["dev"], j_ip),
                    "status": ST_MISMATCH,
                })
                diff_count += 1
                port_ok = False

            if port_ok:
                results.append({
                    "station": station_name, "switch": sw, "port": port,
                    "type": "端口/设备",
                    "excel": fmt_dev_ip(ep['dev'], ep['ip']),
                    "json": fmt_dev_ip(jp['dev'], jp['ip']),
                    "status": ST_SUCCESS,
                })
                ok_count += 1

        for key in sorted(excel_dups, key=lambda x: (x[0], _port_sort(x[1]))):
            sw, port = key
            results.append({
                "station": station_name, "switch": sw, "port": port,
                "type": "端口重复(文件)",
                "excel": f"端口 {port} 在交换机 {sw} 下重复出现", "json": "",
                "status": ST_DUPLICATE,
            })
            diff_count += 1

        for key in sorted(json_dups, key=lambda x: (x[0], _port_sort(x[1]))):
            sw, port = key
            results.append({
                "station": station_name, "switch": sw, "port": port,
                "type": "端口重复(JSON)",
                "excel": "", "json": f"端口 {port} 在交换机 {sw} 下重复出现",
                "status": ST_DUPLICATE,
            })
            diff_count += 1

        log_msg = f"[{station_name}] 一致 {ok_count} 条，差异 {diff_count} 条"
        if bad_ip_count:
            log_msg += f"，其中 IP 格式错误 {bad_ip_count} 条"
        return results, log_msg

    # ===== DCS 1 / DCS 3-4 / Disney：按交换机名全局匹配 =====
    def _fetch_station_links(self, station_no, station_name, base_url):
        """拉单个站点的 API。

        返回 (station_name, links, boards, error)：
          links  —— [(交换机名, 端口, 设备名, 端口IP), ...]（来自 group.child）
          boards —— [(交换机名, 交换机IP), ...]（来自 group.switchBoard）
        """
        url = build_api_url(base_url, station_no)
        try:
            session = self._get_session()
            resp = session.get(url, timeout=30)
            resp.encoding = "utf-8"
            data = resp.json()
        except Exception as e:
            return station_name, [], [], f"请求失败: {e}"

        if data.get("code") != 200:
            return station_name, [], [], f"code={data.get('code')} msg={data.get('msg')}"

        links = []
        boards = []
        for group in (data.get("data") or []):
            # 交换机本体（名称 + 管理 IP）
            for board in (group.get("switchBoard") or []):
                bname = clean_val(board.get("name", ""))
                bip = clean_val(board.get("ip", ""))
                if bname:
                    boards.append((bname, bip))

            for child in (group.get("child") or []):
                dev_name = child.get("name", "")
                link_to = str(child.get("linkTo", ""))
                if "1" in link_to:
                    links.append((clean_val(child.get("switch1Name", "")),
                                  port_key(child.get("port1", "")),
                                  dev_name,
                                  clean_val(child.get("ip1", ""))))
                if "2" in link_to:
                    links.append((clean_val(child.get("switch2Name", "")),
                                  port_key(child.get("port2", "")),
                                  dev_name,
                                  clean_val(child.get("ip2", ""))))
        return station_name, links, boards, None

    def _compare_all_by_switch(self):
        self._running = True
        self.results = []
        total = len(self.stations)
        self._set_progress(value=0, maximum=total)
        base_url = self.base_url_var.get().strip()

        def _clear_tree():
            try:
                for i in self.result_tree.get_children():
                    self.result_tree.delete(i)
            except Exception:
                pass
        self._ui(_clear_tree)

        try:
            self._log(f"开始比对（按交换机名匹配），共 {total} 个站点；并发数 {self.compare_workers}")

            json_switches = {}
            json_dups = set()
            api_only_names = []
            completed = 0

            def worker(item):
                no, name = item
                try:
                    return self._fetch_station_links(no, name, base_url)
                except Exception as e:
                    return name, [], [], f"异常: {e}"

            workers = min(max(1, self.compare_workers), max(1, total))
            with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="api") as executor:
                futures = [executor.submit(worker, item) for item in self.stations]
                for future in as_completed(futures):
                    station_name, links, boards, err = future.result()
                    completed += 1
                    if err:
                        self._log(f"[{station_name}] API 失败：{err}")
                        self.results.append({
                            "station": station_name, "switch": "", "port": "",
                            "type": "API请求", "excel": "", "json": err,
                            "status": ST_ERROR,
                        })

                    # 交换机本体：名称 + 管理 IP（兼容 (名, IP) 元组与 {"name","ip"} 字典）
                    for b in boards:
                        if isinstance(b, dict):
                            bname, bip = b.get("name", ""), b.get("ip", "")
                        elif isinstance(b, (tuple, list)) and len(b) >= 2:
                            bname, bip = b[0], b[1]
                        else:
                            continue
                        bkey = clean_val(bname).upper()
                        if not bkey:
                            continue
                        rec = json_switches.get(bkey)
                        if rec is None:
                            rec = {"name": bname, "station": station_name,
                                   "ip": "", "ports": {}}
                            json_switches[bkey] = rec
                        if bip and not rec["ip"]:
                            rec["ip"] = clean_val(bip)

                    for sw_name, p, dev, ip in links:
                        key = clean_val(sw_name).upper()
                        if not key or p == "":
                            continue
                        rec = json_switches.get(key)
                        if rec is None:
                            rec = {"name": sw_name, "station": station_name,
                                   "ip": "", "ports": {}}
                            json_switches[key] = rec
                        if p in rec["ports"]:
                            json_dups.add((sw_name, p))
                            continue
                        rec["ports"][p] = {"dev": dev, "ip": ip}

                    if completed == total or completed == 1 or completed % 5 == 0:
                        self._set_progress(value=completed)
                        self._set_status(f"正在拉取 API [{completed}/{total}]")

            self.json_switches = json_switches
            self._api_loaded = True
            with_ip = sum(1 for r in json_switches.values() if r.get("ip"))
            self._log(f"API 汇总完成：{len(json_switches)} 台交换机"
                      f"（其中 {with_ip} 台带交换机 IP）")

            # ---- 逐交换机比对（先比交换机本体，再比端口） ----
            ok = 0
            diff = 0
            sw_ok = 0
            sw_skip_ip = 0

            def _norm_name(s):
                return re.sub(r"[\s\-_]", "", clean_val(s).upper())

            json_norm = {}
            for jr in json_switches.values():
                json_norm.setdefault(_norm_name(jr["name"]), jr["name"])

            for key in sorted(self.file_switches.keys()):
                fs = self.file_switches[key]
                js = json_switches.get(key)

                if js is None:
                    hint = ""
                    near = json_norm.get(_norm_name(fs["name"]))
                    if near and near != fs["name"]:
                        hint = f"（API 中有相近名称 {near}，仅大小写/空格/连字符不同）"
                    self.results.append({
                        "station": fs["station"], "switch": fs["name"], "port": "",
                        "type": "交换机",
                        "excel": fmt_dev_ip(fs["name"], fs.get("switch_ip", "")),
                        "json": "API 中没有" + hint, "status": ST_MISSING_JSON,
                    })
                    diff += 1
                    continue

                station = js["station"] or fs["station"]

                # ---- 交换机级：交换机 IP ----
                f_ip = clean_val(fs.get("switch_ip", ""))
                j_ip = clean_val(js.get("ip", ""))
                f_bad = bool(f_ip) and not is_valid_ipv4(f_ip)
                j_bad = bool(j_ip) and not is_valid_ipv4(j_ip)
                if f_bad or j_bad:
                    sides = "+".join(s for s, b in (("文件", f_bad), ("JSON", j_bad)) if b)
                    self.results.append({
                        "station": station, "switch": fs["name"], "port": "",
                        "type": f"交换机IP格式({sides})",
                        "excel": f_ip or "(空)", "json": j_ip or "(空)",
                        "status": ST_INVALID_IP,
                    })
                    diff += 1
                elif f_ip and j_ip and f_ip != j_ip:
                    self.results.append({
                        "station": station, "switch": fs["name"], "port": "",
                        "type": "交换机IP", "excel": f_ip, "json": j_ip,
                        "status": ST_MISMATCH,
                    })
                    diff += 1
                elif not f_ip or not j_ip:
                    sw_skip_ip += 1
                else:
                    sw_ok += 1
                ports = set(fs["ports"].keys()) | set(js["ports"].keys())
                for p in sorted(ports, key=_port_sort):
                    fp = fs["ports"].get(p)
                    jp = js["ports"].get(p)

                    # 文件侧 IP 统一取 ips 全部（多个用 | 连接），用于展示与比对
                    f_ips = []
                    f_dev = ""
                    if fp:
                        f_ips = fp.get("ips") or ([fp["ip"]] if fp["ip"] else [])
                        f_dev = fp.get("dev", "")
                    f_ip = "|".join(f_ips)
                    j_dev = jp.get("dev", "") if jp else ""
                    j_ip = jp.get("ip", "") if jp else ""

                    if fp and not jp:
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": "端口/设备",
                            "excel": fmt_dev_ip(f_dev, f_ip),
                            "json": "缺失", "status": ST_MISSING_JSON,
                        })
                        diff += 1
                        continue

                    if jp and not fp:
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": "端口/设备", "excel": "缺失",
                            "json": fmt_dev_ip(j_dev, j_ip),
                            "status": ST_MISSING_EXCEL,
                        })
                        diff += 1
                        continue

                    port_ok = True

                    if clean_val(f_dev) != clean_val(j_dev):
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": "设备名",
                            "excel": fmt_dev_ip(f_dev, f_ip),
                            "json": fmt_dev_ip(j_dev, j_ip),
                            "status": ST_MISMATCH,
                        })
                        diff += 1
                        port_ok = False

                    f_bad = bool(f_ip) and not all(is_valid_ipv4(x) for x in f_ips)
                    j_bad = bool(j_ip) and not is_valid_ipv4(j_ip)

                    if f_bad or j_bad:
                        bad_sides = []
                        if f_bad:
                            bad_sides.append("文件")
                        if j_bad:
                            bad_sides.append("JSON")
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": f"IP格式({'+'.join(bad_sides)})",
                            "excel": fmt_dev_ip(f_dev, f_ip),
                            "json": fmt_dev_ip(j_dev, j_ip),
                            "status": ST_INVALID_IP,
                        })
                        diff += 1
                        port_ok = False
                    elif f_ips and j_ip and j_ip not in f_ips and j_ip != "0.0.0.0":
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": "IP",
                            "excel": fmt_dev_ip(f_dev, f_ip),
                            "json": fmt_dev_ip(j_dev, j_ip),
                            "status": ST_MISMATCH,
                        })
                        diff += 1
                        port_ok = False

                    if port_ok:
                        self.results.append({
                            "station": station, "switch": fs["name"], "port": p,
                            "type": "端口/设备",
                            "excel": fmt_dev_ip(fp['dev'], f_ip),
                            "json": fmt_dev_ip(jp['dev'], j_ip),
                            "status": ST_SUCCESS,
                        })
                        ok += 1

            for sw_name, p in sorted(json_dups, key=lambda x: (x[0], _port_sort(x[1]))):
                self.results.append({
                    "station": "", "switch": sw_name, "port": p,
                    "type": "端口重复(JSON)",
                    "excel": "", "json": f"端口 {p} 在交换机 {sw_name} 下重复出现",
                    "status": ST_DUPLICATE,
                })
                diff += 1

            for key, js in json_switches.items():
                if key not in self.file_switches:
                    api_only_names.append(js["name"])
            # 交换机级：API 有、文件里没有 → 逐台列出（可用「文件缺失」过滤隐藏）
            for name in sorted(api_only_names):
                self.results.append({
                    "station": "", "switch": name, "port": "",
                    "type": "交换机", "excel": "缺失",
                    "json": fmt_dev_ip(name, json_switches[clean_val(name).upper()].get("ip", "")),
                    "status": ST_MISSING_EXCEL,
                })
                diff += 1

            if api_only_names:
                self._log(f"交换机级：API 侧有 {len(api_only_names)} 台交换机不在文件中"
                          f"（例如 {', '.join(api_only_names[:5])}）")
            self._log(f"交换机级：IP 一致 {sw_ok} 台，"
                      f"IP 差异/格式错误已列出；"
                      f"{sw_skip_ip} 台因一方 IP 为空跳过比对")

            self._ui(self._after_compare_ui)
            self._log(f"比对完成：一致 {ok} 条，差异 {diff} 条，"
                      f"合计 {len(self.results)} 条记录")
            self._set_status(f"比对完成：一致 {ok}，差异 {diff}")
        except Exception as e:
            self._log(f"批量比对异常：{e}")
            self._ui(messagebox.showerror, "比对错误", str(e))
        finally:
            self._running = False

    # ---------- 自查 ----------
    def _collect_current_paths(self):
        """按当前版本收集文件区里已选的文件。

        返回 (files, missing)：
          files   —— [(标签, 路径), ...]，只含已填写的
          missing —— [标签, ...]，必填但没填的
        """
        ver = self.version_var.get()
        if ver == VER_TOPOLOGY:
            spec = [("拓扑表 Excel", self.topo_path_var.get().strip(), True)]
        elif ver == VER_DCS1:
            spec = [("NEConfigData.ini", self.ne_path_var.get().strip(), True),
                    ("SwitchAndPortRelationConfigData.ini",
                     self.rel_path_var.get().strip(), True),
                    ("IP地址规划表", self.ip_path_var.get().strip(), False)]
        elif ver == VER_DCS34:
            spec = [("NMSConfig.INI", self.nms_path_var.get().strip(), True)]
        else:
            spec = [("正线 xlsx", self.disney_main_var.get().strip(), False),
                    ("试车线 xlsx", self.disney_shd_var.get().strip(), False)]

        files, missing = [], []
        for label, path, required in spec:
            if path:
                files.append((label, path))
            elif required:
                missing.append(label)
        return files, missing

    def _selfcheck_thread(self):
        """自查当前文件区里已选的文件本身，不再二次选文件、不与任何外部数据比对。"""
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return

        files, missing = self._collect_current_paths()
        if missing:
            messagebox.showwarning(
                "提示", "请先在文件区选择：" + "、".join(missing))
            return
        if not files:
            messagebox.showwarning(
                "提示", f"当前版本（{self.version_var.get()}）还没有选择任何数据文件")
            return

        bad = [f"{label}（{path}）" for label, path in files if not os.path.exists(path)]
        if bad:
            messagebox.showwarning("提示", "以下文件不存在：\n" + "\n".join(bad))
            return

        paths = [path for _label, path in files]
        threading.Thread(target=self._do_selfcheck, args=(paths,), daemon=True).start()

    def _do_selfcheck(self, paths):
        self._running = True
        try:
            self._set_status("正在自查...")
            self._log(f"开始自查 {len(paths)} 个文件（仅检查文件本身）")
            for p in paths:
                self._log(f"  · {p}")

            rows = selfcheck_files(paths)
            self.sc_results = rows

            def _fill():
                try:
                    for i in self.sc_tree.get_children():
                        self.sc_tree.delete(i)
                    for idx, r in enumerate(rows, 1):
                        tag = {"错误": "err", "警告": "warn", "提示": "info"}.get(r["level"], "")
                        self.sc_tree.insert(
                            "", "end",
                            values=(idx, r["file"], r["row"], r["switch"],
                                    r["port"], r["item"], r["detail"], r["level"]),
                            tags=((tag,) if tag else ()))
                    self._apply_sc_rowheight(rows)
                except Exception:
                    pass
            self._ui(_fill)

            cnt = {SC_ERROR: 0, SC_WARN: 0, SC_INFO: 0}
            for r in rows:
                cnt[r["level"]] = cnt.get(r["level"], 0) + 1

            summary = (f"自查结果：共 {len(rows)} 条  |  错误 {cnt[SC_ERROR]}  |  "
                       f"警告 {cnt[SC_WARN]}  |  提示 {cnt[SC_INFO]}")
            if not rows:
                summary += "  （文件本身未发现问题）"
            self._ui(self.sc_summary_var.set, summary)
            self._log(summary)
            self._set_status(summary)
            self._ui(lambda: self.notebook.select(3))
        except Exception as e:
            self._log(f"自查失败：{e}")
            self._ui(messagebox.showerror, "自查错误", str(e))
        finally:
            self._running = False

    def _apply_sc_rowheight(self, rows):
        """自查表按详情中的最大行数调整整表行高，避免多行详情只显示第一行。

        ttk.Treeview 的行高是整表统一的，不能按行单独设置，因此取当前结果里
        详情换行最多的行数；上限 8 行，超出部分可双击弹窗查看完整内容。
        """
        max_lines = 1
        for r in rows or []:
            detail = str(r.get("detail", "") or "")
            max_lines = max(max_lines, detail.count("\n") + 1)
        max_lines = min(max_lines, 8)
        try:
            from tkinter import font as tkfont
            lh = tkfont.nametofont("TkDefaultFont").metrics("linespace")
            if not lh or lh < 10:
                lh = 18
        except Exception:
            lh = 18
        rh = max(24, max_lines * lh + 6)
        try:
            ttk.Style().configure("Sc.Treeview", rowheight=rh)
        except Exception:
            pass

    def _clear_selfcheck(self):
        self.sc_results = []
        try:
            for i in self.sc_tree.get_children():
                self.sc_tree.delete(i)
        except Exception:
            pass
        self._apply_sc_rowheight([])
        self.sc_summary_var.set("自查结果：尚未执行")

    # ---------- 数据文件格式化 ----------
    def _fmt_options_for_version(self):
        """当前版本可格式化的文件：[(下拉显示名, 路径变量)]。"""
        ver = self.version_var.get()
        if ver == VER_DCS1:
            return [("NEConfigData.ini", self.ne_path_var),
                    ("SwitchAndPortRelationConfigData.ini", self.rel_path_var)]
        if ver == VER_DCS34:
            return [("NMSConfig.INI", self.nms_path_var)]
        return []

    def _update_fmt_tab_visibility(self):
        """仅 DCS 1 / DCS 3-4 显示「数据文件格式化」标签页，其余版本隐藏。"""
        if not hasattr(self, "fmt_tab") or not hasattr(self, "notebook"):
            return
        enabled = self.version_var.get() in (VER_DCS1, VER_DCS34)
        try:
            if enabled:
                self.notebook.tab(self.fmt_tab, state="normal")
            else:
                if self.notebook.select() == str(self.fmt_tab):
                    self.notebook.select(0)
                self.notebook.tab(self.fmt_tab, state="hidden")
        except Exception:
            pass

    def _refresh_fmt_files(self):
        """按版本刷新文件下拉，并清空上一版本生成的表格。"""
        if not hasattr(self, "cb_fmt_file"):
            return
        opts = self._fmt_options_for_version()
        self._fmt_opts = opts
        labels = [x[0] for x in opts]
        try:
            self.cb_fmt_file.configure(values=labels)
        except Exception:
            pass
        if self.fmt_file_var.get() not in labels:
            self.fmt_file_var.set(labels[0] if labels else "")
        self.fmt_headers = []
        self.fmt_rows = []
        self.fmt_title = ""
        self.fmt_no_header = False
        self._show_fmt_placeholder("尚无数据：请先在左侧选择文件，再点击「格式化当前文件」")
        self.fmt_summary_var.set("数据文件格式化：尚未生成")

    def _show_fmt_placeholder(self, text):
        """清空格式化页表格，显示占位提示。"""
        try:
            if getattr(self, "fmt_tree", None) is not None:
                try:
                    self.fmt_tree.destroy()
                except Exception:
                    pass
                self.fmt_tree = None
            for w in self.fmt_table_frame.winfo_children():
                w.destroy()
            ttk.Label(self.fmt_table_frame, text=text,
                      foreground="#666").pack(pady=30)
        except Exception:
            pass

    def _format_current_file(self):
        if self._running:
            messagebox.showwarning("提示", "当前有任务正在执行")
            return
        ver = self.version_var.get()
        if ver not in (VER_DCS1, VER_DCS34):
            messagebox.showwarning(
                "提示", "「数据文件格式化」仅适用于 DCS 1 与 DCS 3-4 版本")
            return
        label = self.fmt_file_var.get()
        var = next((v for l, v in self._fmt_opts if l == label), None)
        if var is None:
            messagebox.showwarning("提示", "请先选择要格式化的文件")
            return
        path = var.get().strip()
        if not path:
            messagebox.showwarning("提示", f"请先在左侧文件区选择 {label}")
            return
        if not os.path.exists(path):
            messagebox.showwarning("提示", f"文件不存在：\n{path}")
            return

        self._set_status(f"正在格式化 {label} ...")
        try:
            tbl = format_ini_to_table(path)
        except Exception as e:
            self._log(f"格式化失败：{e}")
            self._set_status("格式化失败")
            messagebox.showerror("格式化错误", str(e))
            return

        self.fmt_title = label
        self.fmt_headers = tbl["headers"]
        self.fmt_rows = tbl["rows"]
        self.fmt_no_header = bool(tbl.get("no_header"))
        self._render_fmt_table()
        summary = (f"数据文件格式化：{label}  共 {len(self.fmt_rows)} 行 × "
                   f"{len(self.fmt_headers)} 列")
        self.fmt_summary_var.set(summary)
        self._log(summary + f"（{path}）")
        self._set_status(f"已格式化：{len(self.fmt_rows)} 行")

    def _render_fmt_table(self):
        """按当前 headers 重建表格（列随文件变化）。"""
        try:
            if getattr(self, "fmt_tree", None) is not None:
                try:
                    self.fmt_tree.destroy()
                except Exception:
                    pass
                self.fmt_tree = None
        except Exception:
            pass
        for w in self.fmt_table_frame.winfo_children():
            w.destroy()

        headers = self.fmt_headers
        rows = self.fmt_rows
        if not headers:
            return

        cols = [f"c{i}" for i in range(len(headers))]
        show = "" if getattr(self, "fmt_no_header", False) else "headings"
        tree = ttk.Treeview(self.fmt_table_frame, columns=cols, show=show)
        for i, (c, h) in enumerate(zip(cols, headers)):
            longest = len(str(h))
            for r in rows[:2000]:
                if i < len(r):
                    longest = max(longest, len(str(r[i])))
            px = min(360, max(70, longest * 11 + 18))
            tree.heading(c, text=h)
            tree.column(c, width=px, minwidth=50, anchor="w", stretch=False)

        ysb = ttk.Scrollbar(self.fmt_table_frame, orient="vertical", command=tree.yview)
        xsb = ttk.Scrollbar(self.fmt_table_frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=ysb.set, xscrollcommand=xsb.set)
        ysb.pack(side="right", fill="y")
        xsb.pack(side="bottom", fill="x")
        tree.pack(side="left", fill="both", expand=True)

        for r in rows:
            vals = [r[i] if i < len(r) else "" for i in range(len(headers))]
            tree.insert("", "end", values=vals)

        tree.bind("<Double-1>",
                  lambda e, t=tree: self._show_cell_detail(e, t, self.fmt_headers))
        self.fmt_tree = tree

    def _export_format_table(self):
        if not self.fmt_rows:
            messagebox.showinfo("提示", "请先生成格式化表格，再导出")
            return
        base = self.fmt_title or "格式化数据"
        for suf in (".ini", ".INI", ".txt", ".TXT"):
            if base.endswith(suf):
                base = base[:-len(suf)]
                break
        p = filedialog.asksaveasfilename(
            title="导出格式化表格",
            defaultextension=".xlsx",
            filetypes=[("Excel 文件", "*.xlsx")],
            initialfile=f"{base}_格式化.xlsx",
        )
        if not p:
            return
        try:
            headers = self.fmt_headers
            rows = self.fmt_rows
            no_header = getattr(self, "fmt_no_header", False)
            wb = Workbook()
            ws = wb.active
            ws.title = "格式化数据"
            # 端口关系文件以 ini 为准，不写表头，第一行就是数据；
            # 数字写成数值、空单元格留空，与 SwitchAndPortRelationConfigData.xlsx 形式一致
            if not no_header:
                ws.append(headers)
            for r in rows:
                vals = []
                for i in range(len(headers)):
                    v = r[i] if i < len(r) else ""
                    if no_header:
                        s = clean_val(v)
                        if s == "":
                            vals.append(None)
                        elif s.lstrip("-").isdigit():
                            vals.append(int(s))
                        else:
                            vals.append(s)
                    else:
                        vals.append(v)
                ws.append(vals)
            for ci in range(1, len(headers) + 1):
                longest = 0 if no_header else len(str(headers[ci - 1]))
                for r in rows:
                    if ci - 1 < len(r):
                        longest = max(longest, len(str(r[ci - 1])))
                ws.column_dimensions[get_column_letter(ci)].width = min(50, max(10, longest * 2 + 2))
            align = Alignment(vertical="center")
            for row in ws.iter_rows(min_row=1, max_row=ws.max_row,
                                    max_col=len(headers)):
                for cell in row:
                    cell.alignment = align
            if not no_header:
                bold = Font(bold=True)
                for cell in ws[1]:
                    cell.font = bold
                ws.freeze_panes = "A2"
            wb.save(p)
            wb.close()
            self._log(f"格式化表格已导出（{len(rows)} 行）：{p}")
            messagebox.showinfo("导出成功", f"已导出 {len(rows)} 行到：\n{p}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    def _export_selfcheck(self):
        if not self.sc_results:
            messagebox.showinfo("提示", "自查结果为空，无内容可导出")
            return
        p = filedialog.asksaveasfilename(
            title="导出自查结果",
            defaultextension=".xlsx",
            filetypes=[("Excel 文件", "*.xlsx"), ("CSV 文件", "*.csv")],
            initialfile=f"自查结果_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
        )
        if not p:
            return
        try:
            headers = ["文件", "行号", "交换机", "端口", "检查项", "详情", "级别"]
            if p.lower().endswith(".csv"):
                with open(p, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    w.writerow(headers)
                    for r in self.sc_results:
                        w.writerow([r["file"], r["row"], r["switch"], r["port"],
                                    r["item"], r["detail"], r["level"]])
            else:
                wb = Workbook()
                ws = wb.active
                ws.title = "自查结果"
                ws.append(headers)
                for r in self.sc_results:
                    ws.append([r["file"], r["row"], r["switch"], r["port"],
                               r["item"], r["detail"], r["level"]])
                widths = [26, 7, 26, 7, 18, 72, 7]
                for ci, wd in enumerate(widths, 1):
                    ws.column_dimensions[get_column_letter(ci)].width = wd
                align = Alignment(wrap_text=True, vertical="top")
                for row in ws.iter_rows(min_row=1, max_row=ws.max_row,
                                        max_col=len(headers)):
                    for cell in row:
                        cell.alignment = align
                wb.save(p)
                wb.close()
            self._log(f"自查结果已导出（{len(self.sc_results)} 条）：{p}")
            messagebox.showinfo("导出成功", f"已导出 {len(self.sc_results)} 条到：\n{p}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))

    # ---------- 导出比对结果 ----------
    def _export_results(self):
        if not self.visible_results:
            messagebox.showinfo("提示", "当前显示为空，无内容可导出")
            return
        p = filedialog.asksaveasfilename(
            title="导出当前显示结果",
            defaultextension=".xlsx",
            filetypes=[("Excel 文件", "*.xlsx"), ("CSV 文件", "*.csv")],
            initialfile=f"拓扑比对结果_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx",
        )
        if not p:
            return
        try:
            headers = ["站点", "交换机", "端口", "对比项", "文件值", "接口值", "结果"]

            def row_of(r):
                return [r.get("station", ""), r.get("switch", ""), r.get("port", ""),
                        r.get("type", ""), r.get("excel", ""), r.get("json", ""),
                        STATUS_LABEL.get(r.get("status", ""), r.get("status", ""))]

            if p.lower().endswith(".csv"):
                with open(p, "w", newline="", encoding="utf-8-sig") as f:
                    writer = csv.writer(f)
                    writer.writerow(headers)
                    for r in self.visible_results:
                        writer.writerow(row_of(r))
            else:
                wb = Workbook()
                ws = wb.active
                ws.title = "比对结果"
                ws.append(headers)
                for r in self.visible_results:
                    ws.append(row_of(r))
                wb.save(p)
                wb.close()
            self._log(f"结果已导出（{len(self.visible_results)} 条）：{p}")
            messagebox.showinfo("导出成功", f"已导出 {len(self.visible_results)} 条到：\n{p}")
        except Exception as e:
            messagebox.showerror("导出失败", str(e))


# ============================================================
# 9. 入口
# ============================================================
def main():
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    try:
        root = tk.Tk()
    except Exception as e:
        _show_fatal(
            f"Tk() 初始化失败：\n{e}\n\n"
            f"常见原因：\n"
            f"  1) 打包时 tcl/tk 数据未收集，加 --collect-data tk\n"
            f"  2) 杀软拦截了临时解包目录"
        )
        return

    # 窗口左上角图标（打包后从 _MEIPASS 取，源码运行时从脚本同目录取）
    try:
        _ico_dir = getattr(sys, "_MEIPASS", APP_DIR)
        _ico = os.path.join(_ico_dir, "Cjdowner-Cryptocurrency-Verify.ico")
        if os.path.exists(_ico):
            root.iconbitmap(_ico)
    except Exception:
        pass

    def _tk_exc_hook(exc_type, exc_val, exc_tb):
        try:
            traceback.print_exception(exc_type, exc_val, exc_tb, file=sys.__stderr__)
        except Exception:
            pass
    root.report_callback_exception = _tk_exc_hook

    try:
        NMSCompareApp(root)
    except Exception as e:
        _show_fatal(f"界面初始化失败：\n{e}")
        return

    try:
        root.mainloop()
    except Exception:
        pass


if __name__ == "__main__":
    main()
