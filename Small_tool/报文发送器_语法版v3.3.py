# -*- coding: utf-8 -*-
r"""
UDP / TCP Server / TCP Client 十六进制报文发送工具  v3.3

界面布局（三栏）：
  Area 1（左）   协议配置：UDP / TCP Server / TCP Client 三选一，发送设置与发送按钮
  Area 2（中上） 报文区域：编辑报文模板
  Area 3（中下） 日志区：发送日志 + TCP Server 收到的数据都在这里
  Area 4（右）   报文模板列表区：读取 exe/脚本同级目录下“报文模板”文件夹（可多级子目录）

v3.3 变更（后续追加 TR / LT 指令、TCP Client）：
  TCP Client：① 配置区可选“TCP Client”，填目标 IP/端口（本机 IP/端口可留空或 0 = 系统分配），
             点“连接”主动连服务器；收到的数据打到日志区，发送与 UDP/TCP Server 同一套按钮。
  发送按钮：只有“发送”一个按钮——勾选“持续发送”则循环发送（再点变“停止发送”），
           不勾选则点一次发一包（原来的“发送一次”按钮已去掉）。
  LT 指令：{} 内列表随机（不参与 L 的顺序级联）——
             {02 LT(1,2,3)}  每次发包从 1/2/3 里随机取一个
             {02 LT}         从“编辑 L 列表”的全局列表里随机取
             {02 LT(1,2,3@5)} 每 5 秒换一个随机值，期间保持不变
  UDP 接收默认常开（无需按钮）：程序启动即按“本机 IP:本机端口”绑定并持续收包，
             收到的数据以“收 ip:port (nB): HEX”打到日志区；本机 IP/端口改动后自动重绑。
             发送与接收共用同一个 socket，源端口即本机端口。

  日志区新增两个按钮——
    ① 格式化报文：去掉 # 注释与 {} [] 语法，还原成纯十六进制字节流打印到日志（不推进 L/P 计数）；
    TR 指令：{} 内 2 字节及以上字段做“范围变化 + 字节反转”（小端），如 {00 20 TR(0,30)}，
             与 T 共用“编辑 T 范围”的全局范围；格式化/帧长度按实际发出的字节计算。
    ② 计算帧长度：先格式化，再按字节数给出 4 字节十六进制长度（如 5 字节 → 00 00 00 05）。
       模板里若用 ( ... ) 圈出某一段（可跨行），只统计括号内的字节数；没圈括号就统计整段。
       日志里同时给出“低位在前”的写法，方便填 帧内容长度(低位在前) 这类字段。

v3.2 变更：
  1. 配置不再写注册表，改为 exe 同级的“报文发送器.ini”（首次运行自动从注册表迁移一次）；
     报文内容里的换行以 \n 形式存在 ini 里（避免 ini 多行值把 # 开头的注释行吃掉）。
  2. 日志同时写入 exe 同级 logs\YYYY-MM-DD_HHMMSS.txt，退出时自动完成保存；超过 30 天的旧日志自动清理。
  3. UDP 本机 IP / 目标 IP 改为下拉框，候选值来自 ini；退出时把新输入的 IP 自动补进 ini。
  4. 报文区支持 Alt+拖动 列选择（块选择），Alt+Shift+点击 扩展块；
     块内可直接输入字符做“列插入/列覆盖”，也可 Ctrl+C / Ctrl+X / Delete 按整列处理。

多报文分隔符：
  <br>  （不区分大小写，也接受 <BR>、<br/>）
  CB 00 01 02
  <br>
  CA 00 01 03
  一轮发送会把这些段各自建包、连续发出（UDP = 多个独立数据报，TCP = 多次 sendall）。
  每段独立解析 {} / []；L 的顺序级联在所有段之间统一排队。

指令说明：
  {} 内：HEX + 可选指令
    {02 T(0,30)}      随机，十进制闭区间
    {02 T}            随机，使用“编辑 T 范围”的全局范围；未设置则字段满量程
    {00 20 TR(0,30)}  随机 + 字节反转：值 0~30 变化，发出时低字节在前
                      即 00 00 / 01 00 … 1E 00（2 字节及以上可用，共用全局范围）
    {00 20 TR}        随机 + 字节反转，使用“编辑 T 范围”的全局范围
    {02 P}            自增，满量程后回 0
    {02 P(100)}       自增，最大值 100，到 100 后回初始字节值
    {02 L(55,255,33)} 按内联列表循环
    {02 L(1,2,3@5)}   按内联列表循环，每 5 秒切换一格
    {02 L(1,2,3@5,stop)} 按内联列表，走完最后一格后停止发送
    {02 L(1,2,3@5,loop)} 按内联列表循环
    {02 L}            使用“编辑 L 列表”的全局列表 + 全局秒数 + 全局到尽头设置
    {02 LT(1,2,3)}    列表随机：每次发包从 1/2/3 里随机取（不参与 L 的顺序级联）
    {02 LT}           列表随机：从“编辑 L 列表”的全局列表里随机取
    {02 LT(1,2,3@5)}  列表随机，每 5 秒换一个值，期间保持不变

  L 顺序（级联，像里程表）：
    {00 L1(0,1,2)} {00 L2(2,3,4)}
      L2 每发一包走一格；L2 这一圈走完，L1 才进一格：
      00 02 / 00 03 / 00 04 / 01 02 / 01 03 / 01 04 / 02 02 / 02 03 / 02 04
      序号小的变化更慢。不写序号时按报文出现顺序自动排序（越靠右越快）。
      完全相同的定义（同样的值 / 秒数 / 到尽头 / 序号）共用一个游标。

  到尽头：
    loop = 走完回到第一个值
    stop = 所有组合走完一遍后停止发送
           多级级联时，L1 × L2 × … 全部组合走完才算结束。

  编辑 L 列表的三种生成方式：
    ① 自行填写列表   手动输入数值
    ② 按bit位（单bit）1,2,4,8…（2 的幂），可用“起始bit”指定从哪一位开始
    ③ 按bit位（逐位累进）2^(n+1)-1 递增，n 从起始bit 起：
                      起始 0、4 位 → 1,3,7,15；起始 2、6 位 → 7,15,31,63,127,255
    字节数决定 bit 上限：1 字节 → bit 0~7，2 字节 → bit 0~15，依次类推。

    勾选“列表值反转”：
      · 单bit          → 只是把列表倒序：4 位 → 8,4,2,1
      · 逐位累进       → 换成“全 1 逐位关位”语义，值 = 全 1 基准值 - (2^n - 1)，
                         n 从 起始bit+1 起、共“位数”个：
                         1 字节、8 位 → 254, 252, 248, 240, 224, 192, 128, 0
      · 逐位累进 + 勾“从 FF 开始” → n 从 0 起，序列最前面多一个全 1：
                         1 字节、8 位 → FF, FE, FC, F8, F0, E0, C0, 80
                         2 字节、8 位 → FFFE, FFFC, FFF8, FFF0, FFE0, FFC0, FF80, FF00
      · 手动填写       → 直接把编辑框里的列表倒序（所见即所得）

  [] 内：HEX 时间戳 + 可选修饰符
    [6A DB 23 E4]        4 字节秒级时间戳（实时）
    [6A DB 23 E4 -8]     秒级时间戳减 8 小时
    [6A DB 23 E4 +8]     秒级时间戳加 8 小时
    [6A DB 23 E4 R]      秒级时间戳反转字节
    [1A 09 1A 10 00 1A]  6 字节年月日时分秒（21 世纪，年份偏移 2000）
    6 字节同样支持 +/-N 与 R；+/-N 做完整日期运算。
    +/-N 与 R 二选一，同时出现报错。

配置保存在注册表 HKEY_CURRENT_USER\Software\UdpHexSender 下。
"""

import os
import sys
import tkinter as tk
from tkinter import ttk, messagebox
import socket
import threading
import time
import random
import re
import queue
import datetime
import configparser
import json

try:
    import ctypes
    from ctypes import wintypes
except Exception:      # 非 Windows / 裁剪环境
    ctypes = None
    wintypes = None

REG_PATH = r"Software\UdpHexSender"          # 仅用于首次迁移旧配置

CONFIG_FILENAME = "报文发送器.ini"
LOG_DIR_NAME = "logs"
LOG_KEEP_DAYS = 30

# 旧注册表键 → (ini 段, ini 键)
INI_KEY_MAP = {
    "ui.geometry": ("界面", "窗口位置"),
    "ui.protocol": ("界面", "协议"),
    "ui.topmost": ("界面", "始终置顶"),

    "common.template": ("报文", "内容"),
    "common.t_min": ("报文", "T范围最小"),
    "common.t_max": ("报文", "T范围最大"),
    "common.list_values": ("报文", "L列表"),
    "common.list_hold": ("报文", "L保持秒"),
    "common.list_mode": ("报文", "L到尽头"),
    "common.list_gen_mode": ("报文", "L生成方式"),
    "common.list_gen_bytes": ("报文", "L字节数"),
    "common.list_gen_start": ("报文", "L起始bit"),
    "common.list_gen_bits": ("报文", "L位数"),
    "common.list_gen_rev": ("报文", "L值反转"),
    "common.list_gen_ff": ("报文", "L从FF开始"),

    "udp.local_ip": ("UDP", "本机IP"),
    "udp.local_port": ("UDP", "本机端口"),
    "udp.target_ip": ("UDP", "目标IP"),
    "udp.target_port": ("UDP", "目标端口"),
    "udp.interval": ("UDP", "发送间隔"),
    "udp.continuous": ("UDP", "持续发送"),
    "udp.local_ip_list": ("UDP", "本机IP候选"),
    "udp.target_ip_list": ("UDP", "目标IP候选"),

    "tcp.local_ip": ("TCP", "监听IP"),
    "tcp.local_port": ("TCP", "监听端口"),
    "tcp.interval": ("TCP", "发送间隔"),
    "tcp.continuous": ("TCP", "持续发送"),

    "tcpclient.target_ip": ("TCP客户端", "目标IP"),
    "tcpclient.target_port": ("TCP客户端", "目标端口"),
    "tcpclient.local_ip": ("TCP客户端", "本机IP"),
    "tcpclient.local_port": ("TCP客户端", "本机端口"),
    "tcpclient.interval": ("TCP客户端", "发送间隔"),
    "tcpclient.continuous": ("TCP客户端", "持续发送"),
}


class Settings:
    """ini 配置读写（替代注册表）。

    - 值一律按字符串存取；中文键名可读。
    - 多行文本（报文内容）用 JSON 转义成一行，避免 ini 多行值把以 # 开头的注释行当注释吞掉。
    """

    def __init__(self, path):
        self.path = path
        self.cp = configparser.ConfigParser(interpolation=None)
        self.cp.optionxform = str          # 保留键名大小写
        self.existed = os.path.isfile(path)
        if self.existed:
            try:
                self.cp.read(path, encoding="utf-8-sig")
            except Exception:
                pass

    def get(self, section, key, default=None):
        try:
            return self.cp.get(section, key)
        except Exception:
            return default

    def set(self, section, key, value):
        if not self.cp.has_section(section):
            self.cp.add_section(section)
        value = str(value)
        if self.cp.get(section, key, fallback=None) != value:
            self.cp.set(section, key, value)

    def save(self):
        if os.path.dirname(self.path):
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            f.write("; 报文发送器 v3.3 配置文件，可直接用记事本修改\n")
            f.write("; 报文内容里的换行以 \\n 形式存储；IP 候选用英文逗号分隔\n\n")
            self.cp.write(f)

# L 列表生成方式
GEN_MODE_MANUAL = "manual"
GEN_MODE_SINGLE = "single"
GEN_MODE_CUMULATIVE = "cumulative"

# <br> 分隔符
BR_SPLIT_RE = re.compile(r"<\s*br\s*/?\s*>", re.IGNORECASE)

def find_paren_spans(text):
    """找出“长度括注”里包着的内容（可跨行）。

    只认 {} / [] 之外的括号：{00 20 TR(0,30)} 里的 (0,30) 是 TR 的参数，
    不能当成“要计长度的部分”。返回内容列表；括号未闭合则忽略未闭合那段。
    """
    spans = []
    depth = 0              # 处于 {} 或 [] 内的深度
    start = None
    for i, ch in enumerate(text):
        if ch in "{[":
            depth += 1
        elif ch in "}]":
            if depth > 0:
                depth -= 1
        elif depth == 0:
            if ch == "(":
                if start is None:
                    start = i + 1
            elif ch == ")" and start is not None:
                spans.append(text[start:i])
                start = None
    return spans

TEMPLATE_DIR_NAME = "报文模板"


# ============================================================
# 路径 / 图标
# ============================================================

def app_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def template_root_dir():
    return os.path.join(app_base_dir(), TEMPLATE_DIR_NAME)


def _get_icon_path():
    icon_name = "Benzlee-Free-Christmas-Paper-airplane.ico"
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    else:
        base = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base, icon_name)


ICON_PATH = _get_icon_path()


def apply_app_icon(window):
    try:
        window.iconbitmap(default=ICON_PATH)
    except Exception:
        try:
            window.iconbitmap(ICON_PATH)
        except Exception:
            pass


def show_dialog_centered(win, parent, width=None, height=None):
    """弹窗已 withdraw 时调用：按内容/指定尺寸居中到父窗口后一次性显示。"""
    try:
        win.update_idletasks()
        ww = width if width is not None else win.winfo_reqwidth()
        wh = height if height is not None else win.winfo_reqheight()

        parent.update_idletasks()
        pw = parent.winfo_width()
        ph = parent.winfo_height()
        if pw <= 1:
            pw = parent.winfo_reqwidth()
        if ph <= 1:
            ph = parent.winfo_reqheight()
        px = parent.winfo_rootx()
        py = parent.winfo_rooty()

        x = max(0, px + (pw - ww) // 2)
        y = max(0, py + (ph - wh) // 2)
        win.geometry(f"{ww}x{wh}+{x}+{y}")
        win.deiconify()
        try:
            win.wait_visibility()
        except tk.TclError:
            return
        try:
            win.grab_set()
        except tk.TclError:
            pass
    except Exception:
        try:
            win.deiconify()
            win.grab_set()
        except Exception:
            pass


try:
    import winreg
except ImportError:
    winreg = None


# ============================================================
# 撤销支持
# ============================================================

def enable_entry_undo(entry, var):
    """给 ttk.Entry + StringVar 加多级 Ctrl+Z 撤销。"""
    history = [var.get()]
    lock = [False]

    def on_write(*_args):
        if lock[0]:
            return
        new = var.get()
        if new != history[-1]:
            history.append(new)

    def undo(_event=None):
        if len(history) >= 2:
            history.pop()
            last = history[-1]
            lock[0] = True
            try:
                var.set(last)
            finally:
                lock[0] = False
        return "break"

    var.trace_add("write", on_write)
    entry.bind("<Control-z>", undo)
    entry.bind("<Control-Z>", undo)


def enable_text_undo(text):
    """给 tk.Text 加 Ctrl+Z 撤销（需 undo=True）。"""
    def undo(_event=None):
        try:
            text.edit_undo()
        except tk.TclError:
            pass
        return "break"

    text.bind("<Control-z>", undo)
    text.bind("<Control-Z>", undo)


def norm_newlines(text):
    """把 CRLF / 单独的 CR 统一成 LF。

    必须做这一步：Tk 的 Text 控件只认 \\n 为换行，会把 \\r 当普通字符留着；
    而 Tk 在 Windows 上写剪贴板时又把每个 \\n 扩成 \\r\\n，于是复制出去变成
    \\r\\r\\n —— 粘到 Notepad++ 会多出空行、粘到部分 IM 里不换行。
    """
    if not text:
        return text
    return text.replace("\r\n", "\n").replace("\r", "\n")


def read_text_file(path):
    """读文本文件，自动识别 UTF-8 / UTF-8-BOM / GBK；换行统一成 \\n。"""
    with open(path, "rb") as f:
        raw = f.read()
    text = None
    for enc in ("utf-8-sig", "utf-8", "gbk", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        text = raw.decode("utf-8", "replace")
    return norm_newlines(text)


# ---------------- 窗口几何（兼容负坐标 / 拉回屏幕内） ----------------

_GEOMETRY_RE = re.compile(r"^\s*(\d+)x(\d+)([+-])\s*(-?\d+)([+-])\s*(-?\d+)\s*$")


def parse_geometry(geo):
    """解析 Tk 的 geometry 字符串（如 1618x900-1046+165），返回 (w, h, x, y)；
    解析失败返回 None，绝不抛异常。

    兼容三种坐标写法：
      +100       正偏移
      -100       负偏移（虚拟屏幕左/上方，或多屏副屏）
      +-1046     Tk 自己也会这样输出（+ 号后面带负号）；旧版正则把 '+-1046'
                 整个交给 int() 才导致启动崩溃，这里把符号和数值分开处理。
    """
    if not geo:
        return None
    mm = _GEOMETRY_RE.match(str(geo))
    if not mm:
        return None
    try:
        w = int(mm.group(1))
        h = int(mm.group(2))
        x = int(mm.group(4))
        y = int(mm.group(6))
        if mm.group(3) == "-":
            x = -abs(x)
        # group(3)/(5) 为 '+' 时：后面的数字可能自带负号（+-1046），int() 已是负数
        if mm.group(5) == "-":
            y = -abs(y)
    except (TypeError, ValueError):
        return None
    return w, h, x, y


def format_geometry(w, h, x, y):
    """规范成 Tk 标准写法：1618x900-1046+165（负号不写成 +-）。"""
    return f"{int(w)}x{int(h)}{int(x):+d}{int(y):+d}"


def virtual_screen_rect():
    """所有显示器合起来的虚拟屏幕范围 (vx, vy, vw, vh)；
    拿不到（非 Windows 等）返回 None。"""
    if ctypes is None:
        return None
    try:
        sm = ctypes.windll.user32.GetSystemMetrics
        sm.argtypes = [ctypes.c_int]
        sm.restype = ctypes.c_int
        vx, vy = int(sm(76)), int(sm(77))   # SM_XVIRTUALSCREEN / SM_YVIRTUALSCREEN
        vw, vh = int(sm(78)), int(sm(79))   # SM_CXVIRTUALSCREEN / SM_CYVIRTUALSCREEN
        if vw > 0 and vh > 0:
            return vx, vy, vw, vh
    except Exception:
        pass
    return None


def clamp_geometry(w, h, x, y, bounds, min_w=200, min_h=150,
                   pad_left=0, pad_top=0, pad_right=0, pad_bottom=0):
    """把窗口 (w, h, x, y) 夹回虚拟屏幕 bounds=(vx, vy, vw, vh) 内。

    w/h 是 Tk geometry 的客户区尺寸（与 root.geometry() 一致）；pad_* 是
    标题栏/边框相对客户区多占的像素（见 window_frame_pads）：
      可见外框 = [x + pad_left, x + pad_left + w + pad_right] ×
                 [y + pad_top,  y + pad_top  + h + pad_bottom]
    超出屏幕的宽/高先缩到可见范围大小，再把位置夹回屏内；非法输入返回 None。
    """
    vx, vy, vw, vh = bounds
    if vw <= 0 or vh <= 0:
        return None
    try:
        w, h = int(w), int(h)
        x, y = int(x), int(y)
        pad_left, pad_top = int(pad_left), int(pad_top)
        pad_right, pad_bottom = int(pad_right), int(pad_bottom)
    except (TypeError, ValueError):
        return None
    max_w = max(1, vw - pad_left - pad_right)
    max_h = max(1, vh - pad_top - pad_bottom)
    w = max(min(int(min_w), max_w), min(w, max_w))
    h = max(min(int(min_h), max_h), min(h, max_h))
    x = max(vx, min(x, vx + vw - pad_left - (w + pad_right)))
    y = max(vy, min(y, vy + vh - pad_top - (h + pad_bottom)))
    return w, h, x, y


def window_frame_pads(root):
    """量当前窗口可见外框相对 Tk geometry 的额外占用 (左, 上, 右, 下)。

    用 DWM 的“扩展边框”GetWindowRect 不含 Win10/11 的透明阴影边，量出来的
    就是眼睛看到的窗口范围。量不到（未映射 / 非 Windows）返回全 0。
    必须在 root.update_idletasks() 之后调用。
    """
    if ctypes is None or wintypes is None:
        return 0, 0, 0, 0
    try:
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        get_attr = dwmapi.DwmGetWindowAttribute
        get_attr.argtypes = [wintypes.HWND, wintypes.DWORD,
                             ctypes.c_void_p, wintypes.DWORD]
        get_attr.restype = ctypes.c_long

        hwnd = root.winfo_id()
        parent = user32.GetParent(wintypes.HWND(hwnd)) or hwnd
        ext = wintypes.RECT()
        hr = get_attr(wintypes.HWND(parent), 9,   # DWMWA_EXTENDED_FRAME_BOUNDS
                      ctypes.byref(ext), ctypes.sizeof(ext))
        if hr != 0:
            return 0, 0, 0, 0
        ew, eh = ext.right - ext.left, ext.bottom - ext.top
        w, h = root.winfo_width(), root.winfo_height()
        if ew <= 0 or eh <= 0 or w <= 0 or h <= 0:
            return 0, 0, 0, 0
        # 可见左 = geometry x + pad_left，可见宽 = ext_w = w + pad_right
        # （即 pad_right = ew - w；pad_left 是几何 x 到可见左边的系统透明边）
        pad_left = int(ext.left - root.winfo_x())
        pad_top = int(ext.top - root.winfo_y())
        pad_right = int(ew - w)
        pad_bottom = int(eh - h)
        # 防脏数据：装饰像素不会为负，也不会超过 200
        if any(v < -8 or v > 200 for v in (pad_left, pad_top, pad_right, pad_bottom)):
            return 0, 0, 0, 0
        return pad_left, pad_top, max(0, pad_right), max(0, pad_bottom)
    except Exception:
        return 0, 0, 0, 0


# ============================================================
# 报文解析
# ============================================================

# 指令：T / TR / P / L / LT，L 后面允许跟序号（L1 / L2 …）
# TR = 范围随机 + 字节反转（小端），必须 2 字节及以上
# LT = 列表随机（内联列表或全局 L 列表），不参与 L 的顺序级联
INSTR_RE = re.compile(r'([Tt][Rr]|[Ll][Tt]|[TtPpLl])(\d*)(?:\(([^)]*)\))?\s*$')

# 报文里的“区块”起始符：{ 变量区 / [ 时间戳区
DELIM_RE = re.compile(r"[{\[]")


class SequenceFinished(Exception):
    """L 顺序序列已走完（“到尽头”为停止时）。"""


def strip_comments(text: str) -> str:
    """去掉 #...# 注释：每行独立配对，未闭合则丢弃行尾。

    用 split("#") 取偶数段（C 级实现），比逐字符扫描快很多；
    "##"、 "#  #" 这类空注释天然等价于“不注释”，无需额外合并处理。
    """
    if "#" not in text:
        return text
    out = []
    for line in text.splitlines():
        if "#" in line:
            out.append("".join(line.split("#")[0::2]))
        else:
            out.append(line)
    return "\n".join(out)


_HEX_RUN_RE = re.compile(r"[0-9a-fA-F]+")
# 时间戳里除十六进制与空白以外的字符（用于快速校验）
_TS_BAD_RE = re.compile(r"[^0-9a-fA-F\s]")


def parse_hex_tokens(text: str):
    """取出全部十六进制片段（长度 1 的忽略，奇数长度报错）。"""
    runs = _HEX_RUN_RE.findall(text)
    if not runs:
        return []
    tokens = [t for t in runs if len(t) > 1]
    for tok in tokens:
        if len(tok) & 1:
            raise ValueError(
                f"十六进制字符数不是偶数: {tok!r}\n"
                "请检查 #...# 内是否混入说明文字，或 # 是否成对闭合。"
            )
    return tokens


def hex_tokens_to_bytes(tokens):
    """批量转字节：拼接后一次 bytes.fromhex（比逐字节 int 快一个量级）。"""
    if not tokens:
        return b""
    return bytes.fromhex("".join(tokens))


def text_to_bytes(text):
    """一步到位：hex 文本 → bytes。

    快路径：删掉空白后直接 bytes.fromhex（C 级，绝大多数模板走这里）；
    含中文/标点等非十六进制字符时退回逐段提取。
    """
    if not text:
        return b""
    try:
        return bytes.fromhex(text)      # fromhex 本身会忽略空白
    except ValueError:
        pass

    runs = _HEX_RUN_RE.findall(text)
    tokens = [t for t in runs if len(t) > 1]
    for tok in tokens:
        if len(tok) & 1:
            raise ValueError(
                f"十六进制字符数不是偶数: {tok!r}\n"
                "请检查 #...# 内是否混入说明文字，或 # 是否成对闭合。"
            )
    if not tokens:
        return b""
    return bytes.fromhex("".join(tokens))


def parse_numeric_args(args_str, expected_len, name):
    if args_str is None:
        return None
    items = [x.strip() for x in args_str.split(",") if x.strip()]
    if len(items) != expected_len:
        raise ValueError(f"{name} 括号内需要 {expected_len} 个参数")
    try:
        return tuple(int(x, 10) for x in items)
    except ValueError:
        raise ValueError(f"{name} 参数必须是十进制整数")


def parse_l_args(args_str):
    if args_str is None:
        return None
    s = args_str.strip()
    if not s:
        raise ValueError("L 括号内参数不能为空")

    parts = s.split(",")
    mode = None
    last = parts[-1].strip().lower()
    if last in ("stop", "loop"):
        mode = last
        parts = parts[:-1]
        if not parts:
            raise ValueError("L 只写了 stop/loop，缺少列表值")

    rest = ",".join(parts)

    if "@" in rest:
        list_part, hold_part = rest.split("@", 1)
        try:
            hold = float(hold_part.strip())
        except ValueError:
            raise ValueError(f"L 秒数无效: {hold_part!r}")
        if hold < 0:
            raise ValueError("L 秒数不能为负")
        list_strs = list_part.split(",")
    else:
        hold = None
        list_strs = rest.split(",")

    try:
        vals = tuple(int(x.strip(), 10) for x in list_strs if x.strip())
    except ValueError:
        raise ValueError(f"L 列表值必须是十进制整数: {list_strs!r}")

    if not vals:
        raise ValueError("L 列表不能为空")
    if any(v < 0 for v in vals):
        raise ValueError("L 列表值必须是非负整数")

    return (vals, hold, mode)


def compile_template(template: str, var_offset=0):
    """把一段报文编译成 parts；var_offset 用于多段报文时让字段序号连续。

    用正则跳到下一个 { 或 [ ，不再逐字符扫描（大模板快 2~3 倍）；
    孤立的 } 当作普通字符忽略，避免以前那种死循环。
    """
    text = strip_comments(template)
    parts = []
    var_idx = var_offset
    pos = 0
    total = len(text)

    while pos < total:
        m = DELIM_RE.search(text, pos)
        begin = m.start() if m else total
        if begin > pos:
            b = text_to_bytes(text[pos:begin])
            if b:
                parts.append(("fixed", b))
        if not m:
            break

        if text[begin] == "{":
            end = text.find("}", begin + 1)
            if end < 0:
                raise ValueError("未找到匹配的 }")
            content = text[begin + 1:end]

            mm = INSTR_RE.search(content)
            level = None
            if mm:
                hex_part = content[:mm.start()]
                instr = mm.group(1).lower()
                level_str = mm.group(2)
                args_str = mm.group(3)
                if level_str:
                    if instr != "l":
                        raise ValueError(
                            f"{instr.upper()} 不支持序号写法，"
                            "只有 L 支持 L1 / L2 顺序标记"
                        )
                    level = int(level_str)
            else:
                hex_part = content
                instr = None
                args_str = None

            b = text_to_bytes(hex_part)
            if not b:
                raise ValueError("{} 内没有有效的十六进制字节")
            nbytes = len(b)
            init_value = int.from_bytes(b, "big")

            if instr in ("t", "tr"):
                name = "TR" if instr == "tr" else "T"
                args = parse_numeric_args(args_str, 2, name)
                if instr == "tr" and nbytes < 2:
                    raise ValueError(
                        f"TR 用于 2 字节及以上的字段，当前只有 {nbytes} 字节"
                        "（单字节反转没有意义，请用 T）"
                    )
                if args is not None:
                    if args[0] < 0:
                        raise ValueError(f"{name} 范围不能为负")
                    if args[0] > args[1]:
                        raise ValueError(f"{name} 范围最小值不能大于最大值")
            elif instr == "p":
                args = parse_numeric_args(args_str, 1, "P")
                if args is not None:
                    if args[0] < 0:
                        raise ValueError("P 最大值不能为负")
                    if init_value > args[0]:
                        raise ValueError(
                            f"P 初始值 {init_value} 超出最大值 {args[0]}"
                        )
            elif instr in ("l", "lt"):
                args = parse_l_args(args_str)
            else:
                args = None

            parts.append(("var", nbytes, var_idx, instr, args, init_value, level))
            var_idx += 1
            pos = end + 1

        else:  # "["
            end = text.find("]", begin + 1)
            if end < 0:
                raise ValueError("未找到匹配的 ]")
            content = text[begin + 1:end].strip()

            reverse = False
            offset_hours = 0
            mm = re.search(r"(\s+)([+-]\d+|[Rr])\s*$", content)
            if mm:
                mod = mm.group(2)
                content = content[:mm.start()].strip()
                if mod in ("R", "r"):
                    reverse = True
                else:
                    offset_hours = int(mod)

            if _TS_BAD_RE.search(content):
                raise ValueError(f"时间戳内包含非法字符: {content!r}")

            b = text_to_bytes(content)
            if len(b) not in (4, 6):
                raise ValueError(f"时间戳字节数必须为 4 或 6，当前 {len(b)} 字节")
            parts.append(("ts", len(b), reverse, offset_hours))
            pos = end + 1

    return parts


def split_segments(text):
    """按 <br> 切分成多段报文，去掉空白段。

    先整段去注释再切分：注释里的 <br> 不当作分隔符，且只去一次注释（省一半开销）。
    """
    stripped = strip_comments(text or "")
    return [raw for raw in BR_SPLIT_RE.split(stripped) if raw.strip()]


def compile_segments(text):
    """返回 [parts, parts, …]，多段之间字段序号连续（L 级联统一排队）。"""
    stripped = strip_comments(text or "")
    segments = []
    idx = 0
    for raw in BR_SPLIT_RE.split(stripped):
        if not raw.strip():
            continue
        parts = compile_template(raw, var_offset=idx)
        idx += sum(1 for p in parts if p[0] == "var")
        if parts:
            segments.append(parts)
    if not segments:
        raise ValueError("报文为空或没有有效十六进制内容")
    return segments


def _resolve_l_slots(parts, list_values, list_hold, list_mode):
    """
    把报文里所有 L 字段归并成“游标槽位”。
    返回 (slots, field_slot)
    完全相同的定义共用一个槽位（同一个游标，取值同步）。
    """
    slots = {}
    field_slot = {}
    auto_seq = 0
    seen = 0

    for part in parts:
        if part[0] != "var" or part[3] != "l":
            continue
        _, _n, idx, _instr, args, _init, level = part

        if args is None:
            if not list_values:
                raise ValueError("存在 {.. L} 但全局 L 列表为空，请先编辑 L 列表")
            vals = tuple(list_values)
            hold = float(list_hold)
            mode = list_mode
        else:
            lv, lh, lm = args
            vals = tuple(lv)
            hold = float(list_hold) if lh is None else float(lh)
            mode = list_mode if lm is None else lm

        if level is None:
            key = (vals, hold, mode, None)
        else:
            key = (vals, hold, mode, level)

        if key not in slots:
            if level is not None:
                eff_level = level
            else:
                auto_seq += 1
                eff_level = auto_seq
            slots[key] = {
                "list": list(vals),
                "hold": hold,
                "mode": mode,
                "level": eff_level,
                "seen": seen,
            }
            seen += 1

        field_slot[idx] = key

    return slots, field_slot


def _resolve_lt_lists(parts, list_values, list_hold):
    """LT 字段的候选列表：内联优先，没写括号就用全局 L 列表（含全局保持秒数）。"""
    out = {}
    for part in parts:
        if part[0] != "var" or part[3] != "lt":
            continue
        _, _n, idx, _instr, args, _init, _level = part
        if args is None:
            if not list_values:
                raise ValueError("存在 {.. LT} 但全局 L 列表为空，请先编辑 L 列表")
            vals, hold = tuple(list_values), float(list_hold)
        else:
            lv, lh, _lm = args
            vals = tuple(lv)
            hold = float(list_hold) if lh is None else float(lh)

        # 编译期就把越界值挑出来，别等随机抽中才报错
        n = part[1]
        maxv = (1 << (8 * n)) - 1
        bad = [v for v in vals if v < 0 or v > maxv]
        if bad:
            raise ValueError(
                f"LT 列表值 {bad[0]} 超出 {n} 字节字段可表示范围 0~{maxv}")
        out[idx] = (vals, hold)
    return out


def _update_l_positions(slots, counters):
    """
    按“里程表”推进：排好序后越靠后的槽位变化越快。
    序列走完（停止模式）时抛 SequenceFinished。
    """
    ordered = sorted(slots.values(), key=lambda s: (s["level"], s["seen"]))
    total = 1
    for s in ordered:
        total *= len(s["list"])
    finite = any(s["mode"] == "stop" for s in ordered)
    fastest_hold = ordered[-1]["hold"] if ordered else 0.0

    tick = int(counters.get("l_tick", 0))
    advance = True

    if fastest_hold > 0:
        now = time.time()
        last = counters.get("l_tick_time")
        if last is None:
            counters["l_tick_time"] = now
        elif now - last >= fastest_hold:
            tick += 1
            counters["l_tick_time"] = now
        advance = False
    else:
        counters.pop("l_tick_time", None)

    counters["l_tick"] = tick

    if finite and tick >= total:
        counters["l_tick"] = 0
        counters.pop("l_tick_time", None)
        raise SequenceFinished(f"L 列表已走完（共 {total} 种组合），发送结束")

    strides_rev = []
    stride = 1
    for s in reversed(ordered):
        strides_rev.append(stride)
        stride *= len(s["list"])
    strides = list(reversed(strides_rev))

    for s, st in zip(ordered, strides):
        s["pos"] = (tick // st) % len(s["list"])

    if advance:
        counters["l_tick"] = tick + 1


def _build_segment(parts, counters, slots, field_slot, t_range, dry=False,
                   lt_lists=None):
    out = bytearray()
    lt_lists = lt_lists or {}

    for part in parts:
        kind = part[0]
        if kind == "fixed":
            out.extend(part[1])

        elif kind == "var":
            _, n, idx, instr, args, init_value, _level = part
            maxv = (1 << (8 * n)) - 1

            if instr is None or instr in ("t", "tr"):
                name = "TR" if instr == "tr" else "T"
                if instr and args is not None:
                    lo, hi = args
                elif t_range is not None:    # TR 与 T 共用“编辑 T 范围”的全局范围
                    lo, hi = t_range
                else:
                    lo, hi = 0, maxv
                if lo < 0 or hi > maxv:
                    raise ValueError(
                        f"{name} 范围 {lo}~{hi} 超出 {n} 字节字段可表示范围 0~{maxv}"
                    )
                if lo > hi:
                    raise ValueError(f"{name} 范围最小值不能大于最大值")
                if dry:                      # 格式化预览：随机字段用初始值，便于复现
                    base = init_value
                    if instr == "tr":        # TR 的初始值按“发出去的字节”解释
                        base = int.from_bytes(
                            init_value.to_bytes(n, "big"), "little")
                    v = min(max(base, lo), hi)
                else:
                    v = random.randint(lo, hi)
                b = v.to_bytes(n, "big")
                out.extend(b[::-1] if instr == "tr" else b)   # TR：低字节在前

            elif instr == "p":
                key = f"p_{idx}"
                v = counters.get(key, init_value)
                if args is not None:
                    max_val = args[0]
                    if v > max_val:
                        v = init_value
                    next_v = v + 1
                    if next_v > max_val:
                        next_v = init_value
                else:
                    next_v = (v + 1) % (maxv + 1)
                counters[key] = next_v
                out.extend(v.to_bytes(n, "big"))

            elif instr == "l":
                g = slots[field_slot[idx]]
                v = g["list"][g["pos"]]
                if v < 0 or v > maxv:
                    raise ValueError(
                        f"L 列表值 {v} 超出 {n} 字节字段可表示范围 0~{maxv}"
                    )
                out.extend(v.to_bytes(n, "big"))

            elif instr == "lt":
                vals, hold = lt_lists[idx]
                if not vals:
                    raise ValueError("LT 候选列表为空")
                if dry:                       # 格式化预览：取模板里的初始值
                    v = init_value if init_value in vals else vals[0]
                elif hold > 0:
                    # 带秒数时，同一个时间片内保持同一个随机值
                    slot = int(time.time() // hold)
                    key = f"lt_{idx}"
                    st = counters.get(key)
                    if isinstance(st, tuple) and st[0] == slot:
                        v = st[1]
                    else:
                        v = random.choice(vals)
                        counters[key] = (slot, v)
                else:
                    v = random.choice(vals)
                if v < 0 or v > maxv:
                    raise ValueError(
                        f"LT 列表值 {v} 超出 {n} 字节字段可表示范围 0~{maxv}"
                    )
                out.extend(v.to_bytes(n, "big"))

        elif kind == "ts":
            _, n, reverse, offset_hours = part
            if n == 4:
                v = (int(time.time()) + offset_hours * 3600) & 0xFFFFFFFF
                b = v.to_bytes(4, "big")
                out.extend(b[::-1] if reverse else b)
            else:
                dt = datetime.datetime.now() + datetime.timedelta(hours=offset_hours)
                fields = [dt.year - 2000, dt.month, dt.day,
                          dt.hour, dt.minute, dt.second]
                if any(x < 0 or x > 255 for x in fields):
                    raise ValueError("时间戳字段超出 0~255 范围")
                b = bytes(fields)
                out.extend(b[::-1] if reverse else b)

    return bytes(out)


def build_payloads(segments, counters, list_values=None, list_hold=0,
                   t_range=None, list_mode="loop", dry=False):
    """多段报文统一推进 L 游标，再逐段建包，返回 [bytes, bytes, …]。

    dry=True 用于“格式化预览”：T 字段取初始值，不产生随机结果。
    """
    flat = [p for parts in segments for p in parts]
    slots, field_slot = _resolve_l_slots(flat, list_values or [], list_hold, list_mode)
    lt_lists = _resolve_lt_lists(flat, list_values or [], list_hold)
    if slots:
        _update_l_positions(slots, counters)

    return [_build_segment(parts, counters, slots, field_slot, t_range, dry,
                           lt_lists)
            for parts in segments]


def build_payload(parts, counters, list_values=None, list_hold=0,
                  t_range=None, list_mode="loop", dry=False):
    """单段报文的便捷入口。"""
    return build_payloads([parts], counters, list_values, list_hold,
                          t_range, list_mode, dry)[0]


def hex_preview(payload: bytes, limit: int = 256) -> str:
    shown = payload[:limit].hex(" ").upper()
    if len(payload) > limit:
        shown += f" ...（省略 {len(payload) - limit} 字节）"
    return shown


# ============================================================
# 进制 / 时间转换（①配置区“进制转换”面板用）
# ============================================================

CONV_TIME_FMT = "%Y-%m-%d %H:%M:%S"
CONV_TIME_FMTS = (
    "%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S",
    "%Y-%m-%d %H:%M", "%Y/%m/%d %H:%M",
    "%Y%m%d%H%M%S", "%Y-%m-%d", "%Y/%m/%d",
)
CONV_MAX_TIME = 253402300799        # 9999-12-31 23:59:59


def conv_parse_int(text, base):
    """2/10/16 进制文本 → 整数。允许空格、下划线、逗号、0x/0b 前缀与正负号。"""
    s = (text or "").strip().replace(" ", "").replace("_", "")
    s = s.replace(",", "").replace("，", "")
    neg = False
    if s[:1] in ("+", "-"):
        neg = s[0] == "-"
        s = s[1:]
    low = s.lower()
    if base == 16 and low.startswith("0x"):
        s = s[2:]
    elif base == 2 and low.startswith("0b"):
        s = s[2:]
    if not s:
        raise ValueError("内容为空")
    try:
        v = int(s, base)
    except ValueError:
        name = {2: "2进制", 10: "10进制", 16: "16进制"}[base]
        raise ValueError(f"不是有效的{name}数：{text.strip()}")
    return -v if neg else v


def conv_format_int(value, base):
    if base == 16:
        return conv_format_hex(value)
    if base == 2:
        return ("-" if value < 0 else "") + format(abs(value), "b")
    return str(value)


def conv_format_hex(value):
    """按字节分组的大写十六进制，如 6A DB 23 E4（值不变，只影响显示）。"""
    h = format(abs(value), "X")
    if len(h) % 2:
        h = "0" + h
    body = " ".join(h[i:i + 2] for i in range(0, len(h), 2))
    return ("-" if value < 0 else "") + body


def conv_format_time(value):
    """秒级时间戳 → '2026-12-02 09:39:27'（本机时区）；超出范围返回空串。"""
    if value < 0 or value > CONV_MAX_TIME:
        return ""
    try:
        return time.strftime(CONV_TIME_FMT, time.localtime(value))
    except (OSError, OverflowError, ValueError):
        return ""


def conv_parse_time(text):
    """'2026-12-02 09:39:27' 这类文本（或纯数字时间戳）→ 秒级时间戳。"""
    s = (text or "").strip()
    if not s:
        raise ValueError("内容为空")
    if s.isdigit() and len(s) >= 9:        # 直接当时间戳
        return int(s)
    for fmt in CONV_TIME_FMTS:
        try:
            return int(time.mktime(time.strptime(s, fmt)))
        except ValueError:
            continue
    raise ValueError("时间格式无法识别，示例：2026-12-02 09:39:27")


def conv_value_bytes(value):
    """值的字节数（用于提示“4 字节大端”）。"""
    if value == 0:
        return 1
    return max(1, (value.bit_length() + 7) // 8)


def parse_hold_seconds(text: str) -> float:
    try:
        v = float((text or "0").strip() or "0")
    except ValueError:
        raise ValueError("列表保持时间必须是数字（秒）")
    if v < 0:
        raise ValueError("列表保持时间不能为负")
    return v


def build_bit_list(gen_mode, total_bits, start_bit, count, reverse=False,
                   from_ff=False):
    """
    按 bit 位生成列表。
      gen_mode=single     → 只有 1 个 bit 为 1：1,2,4,8（从 start_bit 起）
      gen_mode=cumulative → 2 的 (n+1) 次方减 1 递增，n 从起始 bit 开始
    reverse=True 且 cumulative → “全 1 逐位关位”：值 = 全 1 基准值 - (2^n - 1)，
        n 从 起始bit+1 起共 count 个；from_ff=True 时 n 从 0 起（最前面多一个全 1）。
    """
    if total_bits <= 0:
        raise ValueError("字节数必须大于 0")
    if count < 1:
        raise ValueError("位数至少为 1")
    if start_bit < 0 or start_bit >= total_bits:
        raise ValueError(f"起始 bit 必须在 0~{total_bits - 1}")

    if gen_mode == GEN_MODE_SINGLE:
        if start_bit + count > total_bits:
            raise ValueError(
                f"起始 bit {start_bit} + 位数 {count} 超出 bit 0~{total_bits - 1}")
        vals = [1 << (start_bit + i) for i in range(count)]
        return vals[::-1] if reverse else vals

    if reverse:
        base = (1 << total_bits) - 1
        n0 = 0 if from_ff else start_bit + 1
        n_last = n0 + count - 1
        if n_last > total_bits:
            raise ValueError(
                f"从 n={n0} 起共 {count} 个值，最大指数 {n_last} 超出上限 {total_bits}"
                f"（{total_bits} 位字段最多能关到 0）"
            )
        return [base - ((1 << n) - 1) for n in range(n0, n0 + count)]

    if start_bit + count > total_bits:
        raise ValueError(
            f"起始 bit {start_bit} + 位数 {count} 超出 bit 0~{total_bits - 1}")
    return [(1 << (start_bit + k)) - 1 for k in range(1, count + 1)]


def detect_l_widths(template_text):
    """返回报文里所有“使用全局列表”的 {.. L} 字段字节数（多段合并）。"""
    if not template_text:
        return []
    widths = []
    for raw in split_segments(template_text) or [template_text]:
        try:
            parts = compile_template(raw)
        except Exception:
            continue
        for p in parts:
            if p[0] == "var" and p[3] == "l" and p[4] is None:
                widths.append(p[1])
    return widths


# ============================================================
# 编辑 L 列表弹窗
# ============================================================

class LListDialog:
    def __init__(self, parent, tpl_getter, on_save,
                 list_values, hold_str, list_mode, gen_state, sel_getter=None):
        self.parent = parent
        self.tpl_getter = tpl_getter
        self.on_save = on_save
        self.list_values = list(list_values or [])
        self.hold_str = hold_str
        self.list_mode = list_mode or "loop"
        self.gen_state = dict(gen_state or {})
        self.sel_getter = sel_getter

        self.win = None
        self.detected = []
        self.sel_bytes = 0

    # ---------------- 生命周期 ----------------

    def is_open(self):
        try:
            return self.win is not None and self.win.winfo_exists()
        except tk.TclError:
            return False

    def focus(self):
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass

    def close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
        self.win = None

    # ---------------- 构建界面 ----------------

    def open(self):
        win = tk.Toplevel(self.parent)
        win.withdraw()
        self.win = win
        apply_app_icon(win)
        win.title("编辑 L 全局列表")
        win.transient(self.parent.winfo_toplevel())
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)

        self.rev_var = tk.BooleanVar(
            value=str(self.gen_state.get("rev", "0")).lower() in ("1", "true"))

        body = ttk.Frame(win)
        body.pack(fill="both", expand=True, padx=10, pady=8)

        # ---- ① 生成方式 ----
        gen = ttk.LabelFrame(body, text="① 生成方式")
        gen.pack(fill="x")

        self.gen_var = tk.StringVar(
            value=self.gen_state.get("mode") or GEN_MODE_MANUAL)
        ttk.Radiobutton(
            gen, text="自行填写列表（在下面直接输入数值）",
            variable=self.gen_var, value=GEN_MODE_MANUAL,
            command=self._on_gen_mode,
        ).grid(row=0, column=0, columnspan=6, sticky="w", padx=10, pady=(6, 0))
        ttk.Radiobutton(
            gen, text="按bit位（单bit）：每个值只有 1 个 bit 为 1，如 4 位 → 1, 2, 4, 8",
            variable=self.gen_var, value=GEN_MODE_SINGLE,
            command=self._on_gen_mode,
        ).grid(row=1, column=0, columnspan=6, sticky="w", padx=10, pady=(4, 0))
        ttk.Radiobutton(
            gen, text="按bit位（逐位累进）：值 = 2^(n+1)-1，n 从起始bit 起，如起始0、4位 → 1, 3, 7, 15",
            variable=self.gen_var, value=GEN_MODE_CUMULATIVE,
            command=self._on_gen_mode,
        ).grid(row=2, column=0, columnspan=6, sticky="w", padx=10, pady=(4, 0))

        self.param = ttk.Frame(gen)
        self.param.grid(row=3, column=0, columnspan=6, sticky="ew",
                        padx=16, pady=(8, 8))

        ttk.Label(self.param, text="字节数").grid(row=0, column=0, sticky="w")
        self.bytes_var = tk.StringVar(
            value=str(self.gen_state.get("bytes") or "1"))
        self.entry_bytes = ttk.Entry(
            self.param, textvariable=self.bytes_var, width=5)
        self.entry_bytes.grid(row=0, column=1, sticky="w", padx=(4, 6))
        self.range_var = tk.StringVar(value="")
        ttk.Label(self.param, textvariable=self.range_var,
                  foreground="gray").grid(row=0, column=2, sticky="w",
                                          padx=(0, 10))
        self.btn_detect = ttk.Button(
            self.param, text="按报文填入", width=11, command=self._use_template_width)
        self.btn_detect.grid(row=0, column=3, padx=(0, 4))
        self.btn_sel = ttk.Button(
            self.param, text="取选中字节", width=11, command=self._use_selection_width)
        self.btn_sel.grid(row=0, column=4)

        bits_row = ttk.Frame(self.param)
        bits_row.grid(row=1, column=0, columnspan=5, sticky="w", pady=(6, 0))
        ttk.Label(bits_row, text="起始bit").pack(side="left")
        self.start_var = tk.StringVar(
            value=str(self.gen_state.get("start") or "0"))
        self.entry_start = ttk.Entry(
            bits_row, textvariable=self.start_var, width=5)
        self.entry_start.pack(side="left", padx=(4, 18))
        ttk.Label(bits_row, text="位数").pack(side="left")
        self.bits_var = tk.StringVar(
            value=str(self.gen_state.get("bits") or "4"))
        self.entry_bits = ttk.Entry(
            bits_row, textvariable=self.bits_var, width=5)
        self.entry_bits.pack(side="left", padx=(4, 0))

        self.preview_var = tk.StringVar(value="")
        ttk.Label(self.param, textvariable=self.preview_var,
                  foreground="#1a5fb4", wraplength=560,
                  justify="left").grid(row=2, column=0, columnspan=5,
                                       sticky="w", pady=(6, 0))
        self.tip_var = tk.StringVar(value="")
        ttk.Label(self.param, textvariable=self.tip_var, foreground="gray",
                  wraplength=560, justify="left").grid(
            row=3, column=0, columnspan=5, sticky="w", pady=(2, 0))

        # ---- ② 列表值 ----
        lf = ttk.LabelFrame(body, text="② 列表值（可手动修改；一行一个，或逗号/空格分隔）")
        lf.pack(fill="both", expand=True, pady=(8, 0))
        rev_row = ttk.Frame(lf)
        rev_row.pack(fill="x", anchor="w", padx=8, pady=(6, 0))
        ttk.Checkbutton(
            rev_row, text="列表值反转（倒序，如 1, 3, 7 → 7, 3, 1）",
            variable=self.rev_var,
            command=self._on_rev_toggle,
        ).pack(side="left")
        self.ff_var = tk.BooleanVar(
            value=str(self.gen_state.get("ff", "0")).lower() in ("1", "true"))
        ff_row = ttk.Frame(lf)
        ff_row.pack(fill="x", anchor="w", padx=8, pady=(2, 0))
        self.chk_ff = ttk.Checkbutton(
            ff_row, text="从 FF 开始（仅“逐位累进+反转”生效：FF, FE, FC, F8 …）",
            variable=self.ff_var, command=self._on_ff_toggle,
        )
        self.chk_ff.pack(side="left")

        box_frame = ttk.Frame(lf)
        box_frame.pack(fill="both", expand=True, padx=6, pady=6)
        self.box = tk.Text(box_frame, height=12, width=54, font=("Consolas", 10),
                           undo=True, autoseparators=True, maxundo=-1)
        vscroll = ttk.Scrollbar(box_frame, orient="vertical",
                                command=self.box.yview)
        self.box.configure(yscrollcommand=vscroll.set)
        self.box.pack(side="left", fill="both", expand=True)
        vscroll.pack(side="right", fill="y")
        if self.list_values:
            self.box.insert("1.0", "\n".join(map(str, self.list_values)))
        enable_text_undo(self.box)

        # ---- ③ 切换与结束 ----
        of = ttk.LabelFrame(body, text="③ 切换与结束")
        of.pack(fill="x", pady=(8, 0))
        ttk.Label(
            of,
            text="列表保持(秒)：0 = 每发一包切换；>0 = 每 N 秒推进一格（期间重复发送当前组合）",
        ).grid(row=0, column=0, columnspan=4, sticky="w", padx=10, pady=(6, 0))
        self.hold_var = tk.StringVar(value=self.hold_str or "0")
        self.entry_hold = ttk.Entry(of, textvariable=self.hold_var, width=10)
        self.entry_hold.grid(row=1, column=0, sticky="w", padx=10, pady=(2, 8))
        enable_entry_undo(self.entry_hold, self.hold_var)

        ttk.Label(of, text="到尽头：").grid(row=2, column=0, sticky="w", padx=10)
        self.mode_var = tk.StringVar(value=self.list_mode)
        ttk.Radiobutton(of, text="循环（走完回到第一个值）",
                        variable=self.mode_var, value="loop").grid(
            row=2, column=1, sticky="w", padx=(0, 12))
        ttk.Radiobutton(of, text="停止（所有组合走完一遍后停止发送）",
                        variable=self.mode_var, value="stop").grid(
            row=2, column=2, sticky="w")
        ttk.Label(
            of,
            text="顺序级联时：L1 × L2 × … 的全部组合走完才算结束",
            foreground="gray",
        ).grid(row=3, column=0, columnspan=4, sticky="w", padx=10, pady=(4, 8))

        row = ttk.Frame(body)
        row.pack(fill="x", pady=(10, 0))
        ttk.Button(row, text="确定", width=10, command=self._save).pack(side="right")
        ttk.Button(row, text="取消", width=10, command=self.close).pack(
            side="right", padx=6)

        # 报文宽度提示（选中内容在弹窗弹出后可能失效，这里先快照）
        if self.sel_getter is not None:
            try:
                self.sel_bytes = int(self.sel_getter() or 0)
            except Exception:
                self.sel_bytes = 0
        try:
            self.detected = detect_l_widths(self.tpl_getter() or "")
        except Exception:
            self.detected = []
        self._update_template_tip()

        for v in (self.bytes_var, self.start_var, self.bits_var):
            v.trace_add("write", lambda *_: self._on_param_change())
        self._on_gen_mode()

        show_dialog_centered(win, self.parent.winfo_toplevel())

    # ---------------- 生成方式 ----------------

    def _update_template_tip(self):
        uniq = sorted(set(self.detected))
        if not uniq:
            self.tip_var.set(
                "提示：报文里暂未找到使用全局列表的 {.. L} 字段，可手动填写字节数，"
                "或先点“按报文填入”。")
        elif len(uniq) == 1:
            self.tip_var.set(
                f"提示：报文里的 {{.. L}} 字段为 {uniq[0]} 字节"
                f"（bit 0~{uniq[0] * 8 - 1}）。")
        else:
            self.tip_var.set(
                "提示：报文里的 {.. L} 字段宽度不一致（"
                + " / ".join(f"{w} 字节" for w in uniq)
                + "），请按需填写字节数。")

    def _ff_active(self):
        """“从 FF 开始”只在 逐位累进 + 列表值反转 时生效。"""
        return (self.gen_var.get() == GEN_MODE_CUMULATIVE
                and bool(self.rev_var.get()))

    def _refresh_param_states(self):
        bit_mode = self.gen_var.get() in (GEN_MODE_SINGLE, GEN_MODE_CUMULATIVE)
        state = "normal" if bit_mode else "disabled"
        for w in (self.entry_bytes, self.entry_bits, self.btn_detect, self.btn_sel):
            try:
                w.configure(state=state)
            except Exception:
                pass
        start_state = "disabled" if (self._ff_active() and self.ff_var.get()) else state
        try:
            self.entry_start.configure(state=start_state)
        except Exception:
            pass
        try:
            self.chk_ff.configure(state="normal" if self._ff_active() else "disabled")
            if not self._ff_active():
                self.ff_var.set(False)
        except Exception:
            pass

    def _on_gen_mode(self, *_):
        self._refresh_param_states()
        self._update_range_hint()
        if self.gen_var.get() in (GEN_MODE_SINGLE, GEN_MODE_CUMULATIVE):
            self._fill_from_bits()
        else:
            self.preview_var.set("")

    def _on_ff_toggle(self):
        self._refresh_param_states()
        if self.gen_var.get() in (GEN_MODE_SINGLE, GEN_MODE_CUMULATIVE):
            self._fill_from_bits()

    def _update_range_hint(self):
        try:
            nb = int(self.bytes_var.get().strip() or "1")
        except ValueError:
            self.range_var.set("字节数无效")
            return
        if not 1 <= nb <= 16:
            self.range_var.set("字节数 1~16")
            return
        total = nb * 8
        self.range_var.set(f"bit 0~{total - 1}，字段最大值 {2 ** total - 1}")

    def _on_param_change(self):
        self._update_range_hint()
        if self.gen_var.get() in (GEN_MODE_SINGLE, GEN_MODE_CUMULATIVE):
            self._fill_from_bits()

    def _bit_params(self):
        try:
            nb = int(self.bytes_var.get().strip() or "1")
        except ValueError:
            raise ValueError("字节数必须是整数")
        if not 1 <= nb <= 16:
            raise ValueError("字节数范围 1~16")
        try:
            start = int(self.start_var.get().strip() or "0")
        except ValueError:
            raise ValueError("起始 bit 必须是整数")
        try:
            count = int(self.bits_var.get().strip() or "0")
        except ValueError:
            raise ValueError("位数必须是整数")
        total = nb * 8
        if start < 0 or start >= total:
            raise ValueError(f"起始 bit 范围 0~{total - 1}")
        if count < 1:
            raise ValueError("位数至少为 1")
        return total, start, count

    def _fill_from_bits(self):
        try:
            total, start, count = self._bit_params()
            from_ff = self._ff_active() and bool(self.ff_var.get())
            vals = build_bit_list(self.gen_var.get(), total, start, count,
                                  reverse=bool(self.rev_var.get()),
                                  from_ff=from_ff)
        except ValueError as e:
            self.preview_var.set(f"参数错误：{e}")
            return

        self.box.delete("1.0", "end")
        self.box.insert("1.0", "\n".join(map(str, vals)))

        hexw = max(2, (total + 3) // 4)
        head = ", ".join(f"{v}(0x{v:0{hexw}X})" for v in vals[:4])
        more = f" …（共 {len(vals)} 个值）" if len(vals) > 4 else f"（共 {len(vals)} 个值）"
        if from_ff:
            self.preview_var.set("预览（从 FF 起逐位关位）：" + head + more)
        elif self.gen_var.get() == GEN_MODE_CUMULATIVE and self.rev_var.get():
            self.preview_var.set("预览（逐位关位）：" + head + more)
        else:
            self.preview_var.set("预览：" + head + more)

    def _use_template_width(self):
        try:
            self.detected = detect_l_widths(self.tpl_getter() or "")
        except Exception:
            self.detected = []
        self._update_template_tip()
        if not self.detected:
            messagebox.showinfo(
                "提示", "报文里没有找到使用全局列表的 {.. L} 字段。",
                parent=self.win)
            return
        uniq = sorted(set(self.detected))
        self.bytes_var.set(str(uniq[-1]))

    def _use_selection_width(self):
        n = self.sel_bytes
        if not n and self.sel_getter is not None:
            try:
                n = int(self.sel_getter() or 0)
            except Exception:
                n = 0
        if not n:
            self.tip_var.set(
                "没有取到选中内容：请先在报文里框选一段十六进制字节，"
                "再点“编辑 L 列表”打开这个窗口。")
            return
        if n > 16:
            self.tip_var.set(f"选中的内容有 {n} 字节，超出支持范围 1~16 字节。")
            return
        self.bytes_var.set(str(n))
        self.tip_var.set(f"已按选中的 {n} 字节填入（bit 0~{n * 8 - 1}）。")

    # ---------------- 反转 / 保存 ----------------

    def _read_box_values(self):
        raw = self.box.get("1.0", "end-1c")
        tokens = re.split(r"[\s,，/;；、]+", raw)
        vals = []
        for t in tokens:
            t = t.strip()
            if not t:
                continue
            try:
                vals.append(int(t, 10))
            except ValueError:
                raise ValueError(f"无法解析的列表值: {t!r}")
        return vals

    def _write_box_values(self, vals):
        self.box.delete("1.0", "end")
        self.box.insert("1.0", "\n".join(map(str, vals)))

    def _on_rev_toggle(self):
        """勾选/取消“列表值反转”：bit 模式重新生成，手动模式直接倒序现有内容。"""
        if self.gen_var.get() in (GEN_MODE_SINGLE, GEN_MODE_CUMULATIVE):
            self._refresh_param_states()
            self._fill_from_bits()
            return
        try:
            vals = self._read_box_values()
        except ValueError as e:
            self.rev_var.set(not self.rev_var.get())
            self.tip_var.set(f"无法反转：{e}")
            return
        if not vals:
            return
        vals.reverse()
        self._write_box_values(vals)
        self.tip_var.set("已反转列表顺序：" + ", ".join(map(str, vals[:10]))
                         + (" …" if len(vals) > 10 else ""))

    def _save(self):
        try:
            vals = self._read_box_values()
            if not vals:
                raise ValueError("请至少输入一个数字")
            if any(v < 0 for v in vals):
                raise ValueError("列表数字必须是非负整数")
            parse_hold_seconds(self.hold_var.get())

            gen_state = {
                "mode": self.gen_var.get(),
                "bytes": self.bytes_var.get().strip() or "1",
                "start": self.start_var.get().strip() or "0",
                "bits": self.bits_var.get().strip() or "4",
                "rev": "1" if self.rev_var.get() else "0",
                "ff": "1" if (self._ff_active() and self.ff_var.get()) else "0",
            }
            self.on_save(vals,
                         self.hold_var.get().strip() or "0",
                         self.mode_var.get() or "loop",
                         gen_state)
            self.close()
        except ValueError as e:
            messagebox.showerror("列表格式错误", str(e), parent=self.win)
            try:
                self.win.grab_set()
            except tk.TclError:
                pass


# ============================================================
# 编辑 T 范围弹窗
# ============================================================

class TRangeDialog:
    def __init__(self, parent, t_range, on_save):
        self.parent = parent
        self.t_range = t_range
        self.on_save = on_save
        self.win = None

    def is_open(self):
        try:
            return self.win is not None and self.win.winfo_exists()
        except tk.TclError:
            return False

    def focus(self):
        try:
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
        except Exception:
            pass

    def close(self):
        try:
            self.win.grab_release()
        except Exception:
            pass
        try:
            self.win.destroy()
        except Exception:
            pass
        self.win = None

    def open(self):
        win = tk.Toplevel(self.parent)
        win.withdraw()
        self.win = win
        apply_app_icon(win)
        win.title("编辑 T 全局范围")
        win.transient(self.parent.winfo_toplevel())
        win.resizable(False, False)
        win.protocol("WM_DELETE_WINDOW", self.close)

        ttk.Label(
            win,
            text="未设置时按字段满量程处理（1 字节 0~255、2 字节 0~65535…）。",
        ).pack(anchor="w", padx=10, pady=(10, 4))
        ttk.Label(win, text="最小值").pack(anchor="w", padx=10)
        lo_var = tk.StringVar(value=str(self.t_range[0]) if self.t_range else "")
        lo_entry = ttk.Entry(win, textvariable=lo_var, width=18)
        lo_entry.pack(anchor="w", padx=10, pady=2)
        enable_entry_undo(lo_entry, lo_var)
        ttk.Label(win, text="最大值").pack(anchor="w", padx=10)
        hi_var = tk.StringVar(value=str(self.t_range[1]) if self.t_range else "")
        hi_entry = ttk.Entry(win, textvariable=hi_var, width=18)
        hi_entry.pack(anchor="w", padx=10, pady=2)
        enable_entry_undo(hi_entry, hi_var)

        def save():
            lo_s = lo_var.get().strip()
            hi_s = hi_var.get().strip()
            if not lo_s and not hi_s:
                self.on_save(None)
                self.close()
                return
            try:
                lo = int(lo_s)
                hi = int(hi_s)
            except ValueError:
                messagebox.showerror("错误", "范围必须是整数", parent=win)
                return
            if lo < 0 or hi < 0:
                messagebox.showerror("错误", "范围必须是非负整数", parent=win)
                return
            if lo > hi:
                messagebox.showerror("错误", "最小值不能大于最大值", parent=win)
                return
            self.on_save((lo, hi))
            self.close()

        row = ttk.Frame(win)
        row.pack(fill="x", padx=10, pady=8)
        ttk.Button(row, text="确定", command=save).pack(side="right")
        ttk.Button(row, text="取消", command=self.close).pack(side="right", padx=6)

        show_dialog_centered(win, self.parent.winfo_toplevel())


# ============================================================
# 报文模板树（Area 4）
# ============================================================

class TemplatePanel(ttk.Frame):
    def __init__(self, parent, on_apply, log_func):
        super().__init__(parent)
        self.on_apply = on_apply
        self.log_func = log_func
        self.root_dir = template_root_dir()
        self.node_path = {}
        self.order = []

        self.path_var = tk.StringVar(value=self.root_dir)
        self.hint_var = tk.StringVar(value="")

        self.build_ui()
        self.scan()

    def build_ui(self):
        head = ttk.Frame(self)
        head.pack(fill="x")
        ttk.Label(head, text="模板目录：", foreground="gray").pack(side="left")
        ttk.Label(head, textvariable=self.path_var, foreground="#555",
                  wraplength=240, justify="left").pack(side="left", fill="x",
                                                      expand=True)

        tree_frame = ttk.Frame(self)
        tree_frame.pack(fill="both", expand=True, pady=(4, 0))

        style_name = "Template.Treeview"
        style = ttk.Style(self)
        try:
            style.configure(style_name, rowheight=22)
            style.map(style_name,
                      background=[("selected", "#1565C0")],
                      foreground=[("selected", "#FFFFFF")])
        except Exception:
            pass

        self.tree = ttk.Treeview(tree_frame, show="tree",
                                 selectmode="extended",
                                 style=style_name)
        yscroll = ttk.Scrollbar(tree_frame, orient="vertical",
                                command=self.tree.yview)
        self.tree.configure(yscrollcommand=yscroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")

        self.tree.tag_configure("dir", foreground="#333333")
        self.tree.tag_configure("file", foreground="#0D47A1")
        self.tree.bind("<<TreeviewSelect>>", self._on_selection_changed)

        btn_row = ttk.Frame(self)
        btn_row.pack(fill="x", pady=(6, 0))
        ttk.Button(btn_row, text="刷新", width=7,
                   command=self.scan).pack(side="left", anchor="n")
        ttk.Button(btn_row, text="打开目录", width=9,
                   command=self.open_template_dir).pack(
            side="left", padx=(6, 0), anchor="n")
        ttk.Label(btn_row, text="点选即填入｜Ctrl 多选",
                  foreground="gray", wraplength=110, justify="left").pack(
            side="left", padx=(8, 0))

        ttk.Label(self, textvariable=self.hint_var, foreground="gray",
                  wraplength=230, justify="left").pack(fill="x", pady=(4, 0))

    # ---------------- 扫描 ----------------

    def scan(self):
        # 记住刷新前哪些目录是展开的，刷新后恢复
        open_dirs = set()
        for item, path in self.node_path.items():
            try:
                if ("dir" in self.tree.item(item, "tags")
                        and self.tree.item(item, "open")):
                    open_dirs.add(path)
            except tk.TclError:
                pass

        self.root_dir = template_root_dir()
        self.path_var.set(self.root_dir)
        self.node_path.clear()
        self.order = []
        self.tree.delete(*self.tree.get_children())

        if not os.path.isdir(self.root_dir):
            try:
                os.makedirs(self.root_dir, exist_ok=True)
            except Exception:
                self.hint_var.set(
                    f"未找到“{TEMPLATE_DIR_NAME}”文件夹，且无法创建。\n"
                    f"路径：{self.root_dir}")
                return
            self.hint_var.set(
                f"已创建空的“{TEMPLATE_DIR_NAME}”文件夹，把 txt 模板放进去后点“刷新”。\n"
                f"路径：{self.root_dir}")
            return

        count = [0]

        def add_dir(parent_item, path, depth):
            try:
                entries = sorted(os.listdir(path))
            except OSError:
                return
            for name in entries:
                full = os.path.join(path, name)
                if os.path.isdir(full):
                    item = self.tree.insert(
                        parent_item, "end", text=name,
                        open=(full in open_dirs), tags=("dir",))
                    self.node_path[item] = full
                    add_dir(item, full, depth + 1)
                elif name.lower().endswith(".txt"):
                    item = self.tree.insert(
                        parent_item, "end", text=name, tags=("file",))
                    self.node_path[item] = full
                    self.order.append(full)
                    count[0] += 1

        add_dir("", self.root_dir, 0)

        if count[0] == 0:
            self.hint_var.set("还没有 .txt 模板，放进去后点“刷新”。")
        else:
            self.hint_var.set(f"共 {count[0]} 个模板")

    # ---------------- 打开模板目录 ----------------

    def open_template_dir(self):
        """用资源管理器打开模板目录（不存在则先创建）。"""
        self.root_dir = template_root_dir()
        try:
            if not os.path.isdir(self.root_dir):
                os.makedirs(self.root_dir, exist_ok=True)
        except Exception as e:
            self.log_func(f"[模板] 无法创建目录 {self.root_dir}：{e}")
            messagebox.showerror(
                "打开失败",
                f"模板目录不存在，且无法创建：\n{self.root_dir}\n\n{e}",
                parent=self.winfo_toplevel())
            return

        opener = getattr(os, "startfile", None)
        if opener is None:                       # 非 Windows 兜底
            messagebox.showinfo("模板目录", self.root_dir,
                                parent=self.winfo_toplevel())
            return
        try:
            opener(self.root_dir)
        except Exception as e:
            self.log_func(f"[模板] 无法打开目录 {self.root_dir}：{e}")
            messagebox.showerror(
                "打开失败",
                f"无法用资源管理器打开：\n{self.root_dir}\n\n{e}",
                parent=self.winfo_toplevel())
            return
        self.log_func(f"已打开模板目录：{self.root_dir}")
        self.hint_var.set(f"已打开：{self.root_dir}")

    # ---------------- 选择 ----------------

    def _selected_files(self):
        sel = set(self.tree.selection())
        files = []
        for item, path in self.node_path.items():
            if item in sel and os.path.isfile(path):
                files.append(path)
        order_idx = {p: i for i, p in enumerate(self.order)}
        files.sort(key=lambda p: order_idx.get(p, 1 << 30))
        return files

    def _on_selection_changed(self, _event=None):
        """选中文件即填入报文区（点到目录或清空选择时不动作）。"""
        files = self._selected_files()
        if not files:
            return
        self.apply_files(files, quiet=True)

    def apply_selected(self):
        return self.apply_files(self._selected_files())

    def apply_files(self, files, quiet=False):
        if not files:
            if not quiet:
                messagebox.showinfo("提示", "请先在列表里选中至少一个 .txt 模板。",
                                    parent=self.winfo_toplevel())
            return None

        texts = []
        for path in files:
            try:
                t = read_text_file(path).strip()
            except Exception as e:
                messagebox.showerror("读取失败", f"{path}\n{e}",
                                     parent=self.winfo_toplevel())
                return None
            if t:
                texts.append(t)

        if not texts:
            if not quiet:
                messagebox.showinfo("提示", "选中的模板内容为空。",
                                    parent=self.winfo_toplevel())
            return None

        content = "\n<br>\n".join(texts)
        self.on_apply(content, files)
        self.hint_var.set(f"已填入 {len(texts)} 个模板（详见日志）")
        return content


# ============================================================
# 标题栏「置顶」按钮
# ============================================================

class TitleBarPin:
    """在系统标题栏“最小化”左侧浮一个图钉，点击切换窗口始终置顶。

    不改系统标题栏：用一个 overrideredirect + 透明色的小窗贴在标题栏上，
    只有图钉图形本身接收点击，其余区域点击穿透；窗口移动/缩放/最大化时跟随，
    主窗口不在前台或最小化时自动隐藏。
    """

    TRANSPARENT_KEY = "#010203"
    BUTTONS_TOTAL_DIP = 138     # 最小化/最大化/关闭 三个按钮的总宽（100% DPI 下 46×3）
    W_DIP, H_DIP = 26, 26       # 按钮占位（100% DPI 下 26×26）
    GAP_DIP = 4
    ICON_DIP = 24               # 图标显示边长；图片会等比缩放到这个尺寸内
    IMAGE_NAMES = ("置顶.png", "pin.png", "置顶图标.png", "topmost.png")

    def __init__(self, root, pinned=False, on_change=None):
        self.root = root
        self.pinned = bool(pinned)
        self.on_change = on_change
        self.user32 = None
        self.win = None
        self.canvas = None
        self.hover = False
        self.visible = False
        self.scale = 1.0
        self._after_id = None
        self.photo = None
        self.img_path = None

        if ctypes is None:
            return
        try:
            self.user32 = ctypes.windll.user32
        except Exception:
            self.user32 = None
            return

        self._create()
        self._apply_state()
        self.root.bind("<Configure>", self._on_root_configure, add="+")
        self._after_id = self.root.after(150, self._tick)

    # ---------------- 构建 ----------------

    def _create(self):
        win = tk.Toplevel(self.root)
        win.withdraw()
        win.overrideredirect(True)
        try:
            win.attributes("-topmost", True)
        except Exception:
            pass
        transparent_ok = True
        try:
            win.attributes("-transparentcolor", self.TRANSPARENT_KEY)
        except Exception:
            transparent_ok = False
        bg = self.TRANSPARENT_KEY if transparent_ok else "#f0f0f0"

        self.scale = self._dpi()
        w, h = self._size()
        self.canvas = tk.Canvas(win, width=w, height=h, bg=bg,
                                highlightthickness=0, bd=0)
        self.canvas.pack()
        self.canvas.configure(cursor="hand2")
        self.canvas.bind("<Button-1>", self._on_click)
        self.canvas.bind("<Enter>", self._on_enter)
        self.canvas.bind("<Leave>", self._on_leave)
        self.win = win
        self.photo = self._load_icon()
        self._draw()

    def _dpi(self):
        try:
            v = self.root.winfo_fpixels("1i") / 96.0
            return v if 0.5 <= v <= 4 else 1.0
        except Exception:
            return 1.0

    def _size(self):
        s = self.scale
        return max(14, round(self.W_DIP * s)), max(12, round(self.H_DIP * s))

    # ---------------- 绘制 ----------------

    # ---------------- 图标图片 ----------------

    def _icon_target(self):
        return max(10, round(self.ICON_DIP * self.scale))

    def _icon_candidates(self):
        """exe/脚本同级的候选图标：先按固定文件名，再兜底匹配 *pin*.png / 置顶*.png。"""
        base = app_base_dir()
        paths = [os.path.join(base, n) for n in self.IMAGE_NAMES]
        try:
            for name in sorted(os.listdir(base)):
                low = name.lower()
                if not low.endswith(".png"):
                    continue
                if "pin" in low or name.startswith("置顶"):
                    paths.append(os.path.join(base, name))
        except OSError:
            pass
        out, seen = [], set()
        for path in paths:
            if path not in seen:
                seen.add(path)
                out.append(path)
        return out

    def _load_icon(self):
        """优先用同级目录里的图钉图片；找不到或读不了则返回 None（用内置画法）。"""
        for path in self._icon_candidates():
            if not os.path.isfile(path):
                continue
            photo = self._load_scaled(path, self._icon_target())
            if photo is not None:
                self.img_path = path
                return photo
        return None

    def _load_scaled(self, path, target):
        """等比缩放到 target 边长内：有 PIL 用 LANCZOS，没有就整数倍降采样。"""
        try:
            from PIL import Image, ImageTk
            im = Image.open(path)
            im = im.convert("RGBA")
            w, h = im.size
            if max(w, h) != target:
                f = target / float(max(w, h))
                im = im.resize((max(1, round(w * f)), max(1, round(h * f))),
                               Image.LANCZOS)
            return ImageTk.PhotoImage(im, master=self.root)
        except Exception:
            pass
        try:
            img = tk.PhotoImage(file=path, master=self.root)
        except Exception:
            return None
        w, h = img.width(), img.height()
        if w > target or h > target:
            f = max(1, min(w // target, h // target))
            if f >= 2:
                try:
                    img = img.subsample(f, f)
                except Exception:
                    pass
        return img

    # ---------------- 绘制 ----------------

    def _draw(self):
        if self.canvas is None:
            return
        c = self.canvas
        c.delete("all")
        s = self.scale
        w, h = self._size()

        # 置顶时铺一层浅蓝底，作为“已钉住”的状态提示
        if self.pinned:
            c.create_rectangle(0, 0, w, h, fill="#D9E8FB", outline="")

        if self.photo is not None:
            c.create_image(w // 2, h // 2, image=self.photo)
            return

        if self.pinned:
            color = "#1565C0"
        elif self.hover:
            color = "#333333"
        else:
            color = "#8C8C8C"

        # 内置画法：宽扁帽 → 收窄钉身 → 细针（整体在按钮内居中）
        cx = w / 2.0
        glyph_h = 14.6 * s
        top = (h - glyph_h) / 2.0
        cap_top = top
        cap_bot = top + 3.2 * s
        body_bot = top + 7.4 * s
        needle_bot = top + glyph_h
        cap_half = 6.4 * s
        body_half = 2.2 * s
        c.create_rectangle(cx - cap_half, cap_top, cx + cap_half, cap_bot,
                           fill=color, outline=color)
        c.create_polygon(cx - cap_half, cap_bot, cx + cap_half, cap_bot,
                         cx + body_half, body_bot, cx - body_half, body_bot,
                         fill=color, outline=color)
        c.create_line(cx, body_bot, cx, needle_bot,
                      fill=color, width=max(1, round(1.2 * s)))

    # ---------------- 位置 ----------------

    def _root_hwnd(self):
        try:
            return self.user32.GetAncestor(self.root.winfo_id(), 2)  # GA_ROOT
        except Exception:
            return 0

    def _win_hwnd(self):
        try:
            return self.user32.GetAncestor(self.win.winfo_id(), 2)
        except Exception:
            return 0

    def _window_rect(self, hwnd):
        if not hwnd:
            return None
        try:
            rect = wintypes.RECT()
            if not self.user32.GetWindowRect(hwnd, ctypes.byref(rect)):
                return None
            return rect.left, rect.top, rect.right, rect.bottom
        except Exception:
            return None

    def _place(self):
        if self.win is None:
            return
        rect = self._window_rect(self._root_hwnd())
        if rect is None:
            return
        s = self._dpi()
        if abs(s - self.scale) > 0.01:
            self.scale = s
            w, h = self._size()
            self.canvas.configure(width=w, height=h)
            self.photo = self._load_icon()
            self._draw()

        w, h = self._size()
        left, top, right, bottom = rect
        border_r = max(0, right - (self.root.winfo_rootx() + self.root.winfo_width()))
        vis_top = max(0, top)       # 最大化时外框顶部在屏幕外
        cap_h = self.root.winfo_rooty() - vis_top
        if cap_h <= 4:
            cap_h = round(31 * s)
        btn_total = round(self.BUTTONS_TOTAL_DIP * s)
        x = right - border_r - btn_total - round(self.GAP_DIP * s) - w
        y = vis_top + max(0, (cap_h - h) // 2)
        try:
            self.win.geometry(f"{w}x{h}+{x}+{y}")
        except Exception:
            pass

    def _on_root_configure(self, _event=None):
        if self.visible:
            self._place()

    # ---------------- 显示 / 隐藏 ----------------

    def _hide(self):
        if self.win is not None and self.visible:
            try:
                self.win.withdraw()
            except Exception:
                pass
            self.visible = False

    def _tick(self):
        self._after_id = None
        if self.win is None:
            return
        try:
            self._update_visibility()
        except Exception:
            pass
        try:
            self._after_id = self.root.after(150, self._tick)
        except Exception:
            pass

    def _update_visibility(self):
        try:
            state = self.root.state()
        except Exception:
            self._hide()
            return
        if state in ("iconic", "withdrawn"):
            self._hide()
            return

        root_hwnd = self._root_hwnd()
        fg = self.user32.GetForegroundWindow()
        mine = fg and (fg == root_hwnd or fg == self._win_hwnd())
        # 未置顶时只在主窗口位于前台才显示；已置顶时窗口一直可见，图钉保持可见便于随时取消
        if not mine and not self.pinned:
            self._hide()
            return

        self._place()
        if not self.visible:
            try:
                self.win.deiconify()
            except Exception:
                return
            self.visible = True
        try:
            self.win.lift()     # 主窗口置顶时也要保证图钉压在标题栏之上
        except Exception:
            pass

    # ---------------- 交互 ----------------

    def _on_enter(self, _event=None):
        self.hover = True
        self._draw()

    def _on_leave(self, _event=None):
        self.hover = False
        self._draw()

    def _on_click(self, _event=None):
        self.toggle()
        return "break"

    def toggle(self):
        self.set(not self.pinned)

    def set(self, pinned):
        self.pinned = bool(pinned)
        self._apply_state()
        self._draw()
        if self.on_change is not None:
            try:
                self.on_change(self.pinned)
            except Exception:
                pass

    def _apply_state(self):
        try:
            self.root.attributes("-topmost", True if self.pinned else False)
        except Exception:
            pass

    def destroy(self):
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
            self._after_id = None
        if self.win is not None:
            try:
                self.win.destroy()
            except Exception:
                pass
            self.win = None


# ============================================================
# 主窗口
# ============================================================

class App:
    def __init__(self, root):
        self.root = root
        root.title("报文发送器 v3.3 语法版")
        apply_app_icon(root)

        # ---- 配置（ini）与日志文件 ----
        self.cfg = Settings(os.path.join(app_base_dir(), CONFIG_FILENAME))
        if not self.cfg.existed:
            self._migrate_from_registry()
        self.log_file = None
        self.log_path = None
        self._init_log_file()

        # 共享设置
        self.t_range = None
        self.list_values = []
        self.list_mode = "loop"
        self.l_gen_state = {"mode": GEN_MODE_MANUAL, "bytes": "1",
                            "start": "0", "bits": "4", "rev": "0", "ff": "0"}
        self._dlg_l_list = None
        self._dlg_t_range = None

        # 协议运行态
        self.counters = {"udp": {}, "tcp": {}, "tcpclient": {}}
        self.udp_thread = None
        self.udp_stop = threading.Event()
        self.sent_count = 0

        # UDP 常驻 socket：收 + 发共用（接收默认开启，不需要开关按钮）
        self.udp_sock = None
        self.udp_sock_key = None            # 当前绑定的 (本机IP, 本机端口)
        self.udp_recv_thread = None
        self.udp_recv_stop = threading.Event()
        self.udp_recv_gen = 0               # 绑定代次：重绑后旧线程自动退出
        self._udp_rebind_after_id = None
        self._udp_fail_key = None           # 上次绑定失败的键，避免重复刷日志

        self.server_socket = None
        self.accept_thread = None
        self.server_stop = threading.Event()
        self.clients = {}
        self.client_lock = threading.Lock()
        self.client_counter = 0
        self.tcp_thread = None
        self.tcp_stop = threading.Event()
        self.tcp_sent = 0

        # TCP Client（主动连接服务器）
        self.tc_cli_sock = None
        self.tc_cli_recv_thread = None
        self.tc_cli_stop = threading.Event()        # 连接级：断开时置位
        self.tc_cli_thread = None
        self.tc_cli_send_stop = threading.Event()   # 发送级：停止发送时置位
        self.tc_cli_sent = 0
        self._tc_cli_closing = False

        self.ui_queue = queue.Queue()
        self._poll_after_id = None
        self._schedule_poll()
        self._seg_after_id = None
        self._seg_cache = (None, None)
        self._log_buf = []
        self._log_after_id = None
        self.block = None                 # 列选择：(anchor, cursor) 都是 (行, 字符列)
        self._last_click = None           # 普通点击留下的位置，供 Alt+Shift 点击当锚点
        self.udp_local_ip_list = []
        self.udp_target_ip_list = []

        # 变量
        self.var_proto = tk.StringVar(value="udp")
        self.var_list_hold = tk.StringVar(value="0")
        self.status_var = tk.StringVar(value="就绪")
        self.seg_var = tk.StringVar(value="当前无有效报文")

        self.var_udp_local_ip = tk.StringVar(value="0.0.0.0")
        self.var_udp_local_port = tk.StringVar(value="0")
        self.var_udp_target_ip = tk.StringVar(value="127.0.0.1")
        self.var_udp_target_port = tk.StringVar(value="9000")
        self.var_udp_interval = tk.StringVar(value="1000")
        self.var_udp_continuous = tk.BooleanVar(value=False)
        self.udp_recv_status_var = tk.StringVar(value="接收未开启")

        self.var_tcp_ip = tk.StringVar(value="0.0.0.0")
        self.var_tcp_port = tk.StringVar(value="8000")
        self.var_tcp_interval = tk.StringVar(value="1000")
        self.var_tcp_continuous = tk.BooleanVar(value=False)
        self.var_client = tk.StringVar()
        self.tcp_status_var = tk.StringVar(value="未连接")
        self.btn_conn_text = tk.StringVar(value="连接")

        self.var_tc_cli_ip = tk.StringVar(value="127.0.0.1")
        self.var_tc_cli_port = tk.StringVar(value="9000")
        self.var_tc_cli_local_ip = tk.StringVar(value="")
        self.var_tc_cli_local_port = tk.StringVar(value="0")
        self.var_tc_cli_interval = tk.StringVar(value="1000")
        self.var_tc_cli_continuous = tk.BooleanVar(value=False)
        self.tc_cli_status_var = tk.StringVar(value="未连接")
        self.btn_tc_cli_text = tk.StringVar(value="连接")

        self.build_ui()
        # 点右上角 X 也要走 on_close：保存配置、写退出日志、关闭 UDP socket
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.load_config()
        self.refresh_client_list()
        self._on_proto_change()
        self._update_seg_label()
        self._on_template_modified(reset=True)

        # UDP 接收默认常开：启动即绑定，本机 IP/端口改动后自动重绑
        self.var_udp_local_ip.trace_add("write", self._schedule_udp_rebind)
        self.var_udp_local_port.trace_add("write", self._schedule_udp_rebind)
        self.ensure_udp_socket()

        # 标题栏“置顶”图钉（失败则静默跳过，不影响主功能）
        self.pin = None
        try:
            self.pin = TitleBarPin(
                self.root,
                pinned=(self.load_setting("ui.topmost", "0") == "1"),
                on_change=self._on_pin_changed,
            )
        except Exception:
            self.pin = None

    def _on_pin_changed(self, pinned):
        self.save_setting("ui.topmost", "1" if pinned else "0")
        if pinned:
            self.status_var.set("已置顶：窗口将始终显示在最前（再点图钉取消）")
        else:
            self.status_var.set("已取消置顶")
        self.autosave()

    # ---------------- 队列 / 日志 ----------------

    def _schedule_poll(self):
        try:
            self._poll_after_id = self.root.after(50, self._poll_queue)
        except Exception:
            self._poll_after_id = None

    def _poll_queue(self):
        while True:
            try:
                fn, args = self.ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                fn(*args)
            except Exception:
                pass
        self._schedule_poll()

    def ui_call(self, fn, *args):
        self.ui_queue.put((fn, args))

    def log(self, msg):
        """日志先进缓冲区，120ms 批量刷新一次；同时立刻写进日志文件。"""
        try:
            line = time.strftime("%H:%M:%S ") + msg
            self._log_buf.append(line)
            if self.log_file is not None:
                self.log_file.write(line + "\n")
        except Exception:
            return
        if self._log_after_id is None:
            try:
                self._log_after_id = self.root.after(120, self._flush_log)
            except Exception:
                self._log_after_id = None

    def _flush_log(self):
        self._log_after_id = None
        if not self._log_buf:
            return
        chunk = "\n".join(self._log_buf) + "\n"
        self._log_buf.clear()
        try:
            self.txt_log.insert("end", chunk)
            self.txt_log.see("end")
            line_count = int(self.txt_log.index("end-1c").split(".")[0])
            if line_count > 800:
                self.txt_log.delete("1.0", "401.0")
        except Exception:
            pass

    def clear_log(self):
        self._log_buf.clear()
        try:
            self.txt_log.delete("1.0", "end")
        except Exception:
            pass

    # ---------------- 界面 ----------------

    def _ip_combo(self, parent, var):
        """可输入可下拉的 IP 选择框。"""
        cb = ttk.Combobox(parent, textvariable=var, width=14, values=[])
        enable_entry_undo(cb, var)
        return cb

    def _refresh_ip_combos(self):
        try:
            self.combo_udp_local_ip.configure(values=self.udp_local_ip_list)
            self.combo_udp_target_ip.configure(values=self.udp_target_ip_list)
        except Exception:
            pass

    @staticmethod
    def _split_list(text):
        return [x.strip() for x in (text or "").split(",") if x.strip()]

    @staticmethod
    def _merge_ip(lst, ip, limit=20):
        """把 ip 放到候选列表最前（去重，最多 limit 条）。"""
        ip = (ip or "").strip()
        if not ip:
            return
        if ip in lst:
            lst.remove(ip)
        lst.insert(0, ip)
        del lst[limit:]

    def _entry(self, parent, var, **kwargs):
        e = ttk.Entry(parent, textvariable=var, **kwargs)
        enable_entry_undo(e, var)
        return e

    def build_ui(self):
        outer = ttk.Frame(self.root)
        outer.pack(fill="both", expand=True, padx=6, pady=6)

        outer.columnconfigure(0, weight=0, minsize=330)
        outer.columnconfigure(1, weight=1)
        outer.columnconfigure(2, weight=0, minsize=270)
        outer.rowconfigure(0, weight=3)
        outer.rowconfigure(1, weight=1)

        # ---------- Area 1 ----------
        area1 = ttk.LabelFrame(outer, text="① 配置")
        area1.grid(row=0, column=0, rowspan=2, sticky="nsew", padx=(0, 6))
        self.build_area1(area1)

        # ---------- Area 2 ----------
        area2 = ttk.LabelFrame(
            outer,
            text="② 报文区域（# # 注释｜{..} 变化值｜[..] 时间戳｜<br> 分隔多报文）")
        area2.grid(row=0, column=1, sticky="nsew", pady=(0, 6))
        self.build_area2(area2)

        # ---------- Area 3 ----------
        area3 = ttk.LabelFrame(outer, text="③ 日志")
        area3.grid(row=1, column=1, sticky="nsew")
        self.build_area3(area3)

        # ---------- Area 4 ----------
        area4 = ttk.LabelFrame(outer, text="④ 报文模板")
        area4.grid(row=0, column=2, rowspan=2, sticky="nsew", padx=(6, 0))
        self.template_panel = TemplatePanel(
            area4,
            on_apply=self.on_template_applied,
            log_func=self.log,
        )
        self.template_panel.pack(fill="both", expand=True, padx=6, pady=6)

    def build_area1(self, parent):
        proto_row = ttk.Frame(parent)
        proto_row.pack(fill="x", padx=8, pady=(8, 4))
        ttk.Label(proto_row, text="协议：").pack(side="left")
        ttk.Radiobutton(proto_row, text="UDP", value="udp",
                        variable=self.var_proto,
                        command=self._on_proto_change).pack(side="left")
        ttk.Radiobutton(proto_row, text="TCP Server", value="tcp",
                        variable=self.var_proto,
                        command=self._on_proto_change).pack(
            side="left", padx=(6, 0))
        ttk.Radiobutton(proto_row, text="TCP Client", value="tcpclient",
                        variable=self.var_proto,
                        command=self._on_proto_change).pack(
            side="left", padx=(6, 0))

        self.proto_holder = ttk.Frame(parent)
        self.proto_holder.pack(fill="x", padx=8)
        self.proto_holder.columnconfigure(0, weight=1)

        # --- UDP 配置 ---
        self.udp_frame = ttk.Frame(self.proto_holder)
        grid = self.udp_frame
        ttk.Label(grid, text="本机 IP").grid(row=0, column=0, sticky="w", pady=3)
        self.combo_udp_local_ip = self._ip_combo(grid, self.var_udp_local_ip)
        self.combo_udp_local_ip.grid(row=0, column=1, sticky="ew",
                                    padx=(4, 0), pady=3)
        ttk.Label(grid, text="本机端口").grid(row=1, column=0, sticky="w", pady=3)
        self._entry(grid, self.var_udp_local_port, width=16).grid(
            row=1, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Label(grid, text="目标 IP").grid(row=2, column=0, sticky="w", pady=3)
        self.combo_udp_target_ip = self._ip_combo(grid, self.var_udp_target_ip)
        self.combo_udp_target_ip.grid(row=2, column=1, sticky="ew",
                                     padx=(4, 0), pady=3)
        ttk.Label(grid, text="目标端口").grid(row=3, column=0, sticky="w", pady=3)
        self._entry(grid, self.var_udp_target_port, width=16).grid(
            row=3, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Label(grid, text="发送间隔(ms)").grid(row=4, column=0, sticky="w", pady=3)
        self._entry(grid, self.var_udp_interval, width=16).grid(
            row=4, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Checkbutton(grid, text="持续发送", variable=self.var_udp_continuous).grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(grid, textvariable=self.udp_recv_status_var).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        grid.columnconfigure(1, weight=1)

        # --- TCP Server 配置 ---
        self.tcp_frame = ttk.Frame(self.proto_holder)
        g2 = self.tcp_frame
        ttk.Label(g2, text="监听 IP").grid(row=0, column=0, sticky="w", pady=3)
        self._entry(g2, self.var_tcp_ip, width=16).grid(
            row=0, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Label(g2, text="监听端口").grid(row=1, column=0, sticky="w", pady=3)
        self._entry(g2, self.var_tcp_port, width=16).grid(
            row=1, column=1, sticky="ew", padx=(4, 0), pady=3)

        conn_row = ttk.Frame(g2)
        conn_row.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.btn_conn = ttk.Button(conn_row, textvariable=self.btn_conn_text,
                                   width=10, command=self.on_button_conn)
        self.btn_conn.pack(side="left")
        ttk.Label(conn_row, textvariable=self.tcp_status_var).pack(
            side="left", padx=(8, 0))

        ttk.Label(g2, text="客户端").grid(row=3, column=0, sticky="w", pady=(6, 3))
        self.combo_clients = ttk.Combobox(g2, textvariable=self.var_client,
                                          values=[], width=16, state="readonly")
        self.combo_clients.grid(row=3, column=1, sticky="ew", padx=(4, 0),
                                pady=(6, 3))
        ttk.Button(g2, text="刷新", width=6, command=self.refresh_client_list).grid(
            row=4, column=1, sticky="e", pady=(0, 3))

        ttk.Label(g2, text="发送间隔(ms)").grid(row=5, column=0, sticky="w", pady=3)
        self._entry(g2, self.var_tcp_interval, width=16).grid(
            row=5, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Checkbutton(g2, text="持续发送", variable=self.var_tcp_continuous).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        g2.columnconfigure(1, weight=1)

        # --- TCP Client 配置 ---
        self.tc_cli_frame = ttk.Frame(self.proto_holder)
        g3 = self.tc_cli_frame
        ttk.Label(g3, text="目标 IP").grid(row=0, column=0, sticky="w", pady=3)
        self._entry(g3, self.var_tc_cli_ip, width=16).grid(
            row=0, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Label(g3, text="目标端口").grid(row=1, column=0, sticky="w", pady=3)
        self._entry(g3, self.var_tc_cli_port, width=16).grid(
            row=1, column=1, sticky="ew", padx=(4, 0), pady=3)

        ttk.Label(g3, text="本机 IP").grid(row=2, column=0, sticky="w", pady=3)
        self._entry(g3, self.var_tc_cli_local_ip, width=16).grid(
            row=2, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Label(g3, text="本机端口").grid(row=3, column=0, sticky="w", pady=3)
        self._entry(g3, self.var_tc_cli_local_port, width=16).grid(
            row=3, column=1, sticky="ew", padx=(4, 0), pady=3)

        row_conn = ttk.Frame(g3)
        row_conn.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.btn_tc_cli = ttk.Button(row_conn, textvariable=self.btn_tc_cli_text,
                                     width=10, command=self.on_button_client_conn)
        self.btn_tc_cli.pack(side="left")
        ttk.Label(row_conn, textvariable=self.tc_cli_status_var).pack(
            side="left", padx=(8, 0))

        ttk.Label(g3, text="发送间隔(ms)").grid(row=5, column=0, sticky="w", pady=3)
        self._entry(g3, self.var_tc_cli_interval, width=16).grid(
            row=5, column=1, sticky="ew", padx=(4, 0), pady=3)
        ttk.Checkbutton(g3, text="持续发送",
                        variable=self.var_tc_cli_continuous).grid(
            row=6, column=0, columnspan=2, sticky="w", pady=(4, 0))
        ttk.Label(g3, text="本机 IP / 端口留空或 0 表示由系统分配",
                  foreground="gray", wraplength=220, justify="left").grid(
            row=7, column=0, columnspan=2, sticky="w", pady=(2, 0))
        g3.columnconfigure(1, weight=1)

        # --- 共享：T/L 与发送 ---
        ttk.Separator(parent, orient="horizontal").pack(fill="x", padx=8, pady=10)

        tl_row = ttk.Frame(parent)
        tl_row.pack(fill="x", padx=8)
        ttk.Button(tl_row, text="编辑 T 范围", command=self.edit_t_range).pack(
            side="left")
        ttk.Button(tl_row, text="编辑 L 列表", command=self.edit_l_list).pack(
            side="left", padx=6)

        send_row = ttk.Frame(parent)
        send_row.pack(fill="x", padx=8, pady=(8, 0))
        self.btn_send = ttk.Button(send_row, text="发送", width=12,
                                   command=self.on_send)
        self.btn_send.pack(side="left")

        ttk.Label(parent, textvariable=self.status_var, foreground="#0D47A1",
                  wraplength=300, justify="left").pack(fill="x", padx=8, pady=(8, 0))

        ttk.Label(
            parent,
            text="提示：<br> 分隔的每一段各自建包、连续发出；L 的顺序级联在所有段之间统一排队。",
            foreground="gray", wraplength=300, justify="left",
        ).pack(fill="x", padx=8, pady=(8, 8))

        self.build_conv(parent)

    # ---------------- 进制转换 ----------------

    def build_conv(self, parent):
        """① 配置区底部：2 / 10 / 16 进制与格式化时间互转。"""
        box = ttk.LabelFrame(parent, text="进制转换")
        box.pack(fill="x", padx=8, pady=(0, 8))

        grid = ttk.Frame(box)
        grid.pack(fill="x", padx=4, pady=(6, 2))
        grid.columnconfigure(1, weight=1)

        self._conv_busy = True          # 初始化期间不触发联动
        self.conv_vars = {
            "bin": tk.StringVar(), "dec": tk.StringVar(),
            "hex": tk.StringVar(), "time": tk.StringVar(),
        }
        self.conv_entries = {}
        rows = (("2进制", "bin"), ("10进制", "dec"),
                ("16进制", "hex"), ("格式化时间", "time"))
        for i, (label, key) in enumerate(rows):
            ttk.Label(grid, text=label).grid(row=i, column=0, sticky="w", pady=1)
            # 2 进制 32 位最长，字号小一号才能一屏显示完
            ent = ttk.Entry(grid, textvariable=self.conv_vars[key],
                            font=("Consolas", 7 if key == "bin" else 9))
            ent.grid(row=i, column=1, sticky="ew", padx=(4, 0), pady=1)
            enable_entry_undo(ent, self.conv_vars[key])
            ent.bind("<Return>", lambda e, k=key: self._conv_commit(k))
            ent.bind("<KP_Enter>", lambda e, k=key: self._conv_commit(k))
            ent.bind("<FocusOut>", lambda e, k=key: self._conv_commit(k))
            self.conv_vars[key].trace_add(
                "write", lambda *a, k=key: self._conv_live(k))
            self.conv_entries[key] = ent

        ttk.Button(grid, text="现在", width=5,
                   command=self._conv_now).grid(
            row=3, column=2, padx=(4, 0))

        self.conv_msg = tk.StringVar(value="")
        ttk.Label(box, textvariable=self.conv_msg, foreground="gray",
                  wraplength=250, justify="left").pack(
            fill="x", padx=8, pady=(0, 6))

        self._conv_busy = False
        self._conv_now()

    def _conv_parse(self, key):
        txt = self.conv_vars[key].get().strip()
        if not txt:
            return None
        if key == "time":
            return conv_parse_time(txt)
        return conv_parse_int(txt, {"bin": 2, "dec": 10, "hex": 16}[key])

    def _conv_fill(self, value, src):
        """把 value 写进除 src 以外的三个框。"""
        self._conv_busy = True
        try:
            if src != "bin":
                self.conv_vars["bin"].set(conv_format_int(value, 2))
            if src != "dec":
                self.conv_vars["dec"].set(conv_format_int(value, 10))
            if src != "hex":
                self.conv_vars["hex"].set(conv_format_int(value, 16))
            if src != "time":
                self.conv_vars["time"].set(conv_format_time(value))
        finally:
            self._conv_busy = False
        self._conv_note(value)

    def _conv_note(self, value):
        hexs = conv_format_hex(value)
        if value < 0:
            self.conv_msg.set(f"{hexs}（负数：时间戳不适用）")
            return
        t = conv_format_time(value)
        if t:
            self.conv_msg.set(f"{conv_value_bytes(value)} 字节大端：{hexs}")
        else:
            self.conv_msg.set(f"{conv_value_bytes(value)} 字节：{hexs}"
                              "（超出时间范围）")

    def _conv_live(self, key):
        """边输入边更新另外三格；解析不了就静默等待，不打断输入。"""
        if getattr(self, "_conv_busy", False):
            return
        try:
            value = self._conv_parse(key)
        except ValueError:
            return
        if value is not None:
            self._conv_fill(value, key)

    def _conv_commit(self, key):
        """回车 / 离开输入框：换算一次，并把当前框规范化。"""
        txt = self.conv_vars[key].get().strip()
        if not txt:
            return
        try:
            value = self._conv_parse(key)
        except ValueError as e:
            self.conv_msg.set(str(e))      # 保留原输入，只提示
            return
        if value is None:
            return
        self._conv_fill(value, key)
        self._conv_busy = True
        try:
            if key == "time":
                t = conv_format_time(value)
                if t:
                    self.conv_vars["time"].set(t)
            else:
                base = {"bin": 2, "dec": 10, "hex": 16}[key]
                self.conv_vars[key].set(conv_format_int(value, base))
        finally:
            self._conv_busy = False

    def _conv_now(self):
        value = int(time.time())
        self._conv_fill(value, "time")
        self._conv_busy = True
        try:
            self.conv_vars["time"].set(conv_format_time(value))
        finally:
            self._conv_busy = False

    def build_area2(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x", padx=6, pady=(4, 0))
        ttk.Label(bar, textvariable=self.seg_var, foreground="#555").pack(side="left")
        ttk.Button(bar, text="清空", width=6,
                   command=self.clear_template).pack(side="right")
        ttk.Label(bar, text="Alt+拖动 = 列选择（块内可直接输入）",
                  foreground="gray").pack(side="right", padx=(0, 10))

        text_frame = ttk.Frame(parent)
        text_frame.pack(fill="both", expand=True, padx=6, pady=(2, 6))
        self.txt_template = tk.Text(text_frame, wrap="char",
                                    font=("Consolas", 10),
                                    undo=True, autoseparators=True, maxundo=300)
        yscroll = ttk.Scrollbar(text_frame, orient="vertical",
                                command=self.txt_template.yview)
        self.txt_template.configure(yscrollcommand=yscroll.set)
        self.txt_template.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        enable_text_undo(self.txt_template)
        self.txt_template.bind("<<Modified>>", self._on_template_modified)

        # 列选择（块选择）高亮与事件
        self.txt_template.tag_configure("block_sel", background="#BBDEFB")
        self.txt_template.bind("<ButtonPress-1>", self._on_text_click, add="+")
        self.txt_template.bind("<Alt-ButtonPress-1>", self._on_block_press, add="+")
        self.txt_template.bind("<Alt-B1-Motion>", self._on_block_drag, add="+")
        self.txt_template.bind("<Alt-ButtonRelease-1>", self._on_block_release, add="+")
        self.txt_template.bind("<Alt-Shift-ButtonPress-1>", self._on_block_extend, add="+")
        self.txt_template.bind("<KeyPress>", self._on_text_key, add="+")

    def build_area3(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x", padx=6, pady=(4, 0))
        ttk.Button(bar, text="清空日志", width=10,
                   command=self.clear_log).pack(side="right")
        ttk.Button(bar, text="计算帧长度", width=11,
                   command=self.calc_frame_length).pack(side="right", padx=(0, 6))
        ttk.Button(bar, text="格式化报文", width=11,
                   command=self.format_message).pack(side="right", padx=(0, 6))
        ttk.Label(bar, text="格式化不推进 L/P 计数", foreground="gray").pack(
            side="left")

        log_frame = ttk.Frame(parent)
        log_frame.pack(fill="both", expand=True, padx=6, pady=(2, 6))
        self.txt_log = tk.Text(log_frame, height=8, wrap="word",
                               font=("Consolas", 9),
                               undo=True, autoseparators=True, maxundo=100)
        yscroll = ttk.Scrollbar(log_frame, orient="vertical",
                                command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=yscroll.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        enable_text_undo(self.txt_log)
        self.txt_log.bind("<<Copy>>", self._clean_copy, add="+")

    # ---------------- 格式化 / 帧长度 ----------------

    def _preview_payloads(self):
        """按当前报文生成一份“预览用”的字节流：不推进 L/P 计数，T 用初始值。"""
        segments = self._get_segments()
        list_hold = parse_hold_seconds(self.var_list_hold.get())
        proto = self.var_proto.get()
        counters = dict(self.counters.get(proto, {}))
        try:
            return build_payloads(segments, counters, self.list_values,
                                  list_hold, self.t_range, self.list_mode,
                                  dry=True)
        except SequenceFinished:
            # 序列已走完：从第一格重新算一遍（只用于预览）
            counters = {}
            return build_payloads(segments, counters, self.list_values,
                                  list_hold, self.t_range, self.list_mode,
                                  dry=True)

    def format_message(self):
        """去掉 # 注释与 {} [] 语法，输出纯十六进制字节流到日志。"""
        try:
            payloads = self._preview_payloads()
        except ValueError as e:
            messagebox.showerror("报文解析失败", str(e), parent=self.root)
            return

        n = len(payloads)
        if n == 1:
            self.log(f"[格式化] 共 {len(payloads[0])} 字节: "
                     f"{hex_preview(payloads[0], 512)}")
        else:
            for i, p in enumerate(payloads, 1):
                self.log(f"[格式化 {i}/{n}] 共 {len(p)} 字节: "
                         f"{hex_preview(p, 512)}")
        self.status_var.set(f"已格式化 {n} 段报文")

    @staticmethod
    def _len4(size):
        """4 字节长度：大端为主，同时给出低位在前的写法（部分协议用这种）。"""
        big = size.to_bytes(4, "big").hex(" ").upper()
        little = size.to_bytes(4, "little").hex(" ").upper()
        if big == little:
            return big
        return f"{big}（低位在前：{little}）"

    @staticmethod
    def _byte_width(text):
        """一段报文语法会占多少字节（不需要具体取值）。"""
        n = 0
        for part in compile_template(text):
            n += len(part[1]) if part[0] == "fixed" else part[1]
        return n

    def _paren_byte_count(self, raw_segment):
        """模板里用 (...) 圈出的部分有多少字节；没有括号返回 None。"""
        text = strip_comments(raw_segment)
        spans = find_paren_spans(text)
        if not spans:
            return None
        return sum(self._byte_width(x) for x in spans)

    def calc_frame_length(self):
        """先格式化，再给出 4 字节十六进制长度。

        模板里若用 (...) 圈了某一段，只统计括号内的字节数（用于“帧内容长度”
        这类只算部分内容的协议）；没圈括号就统计整段报文。
        """
        try:
            payloads = self._preview_payloads()
        except ValueError as e:
            messagebox.showerror("报文解析失败", str(e), parent=self.root)
            return

        raws = split_segments(self.txt_template.get("1.0", "end-1c"))
        n = len(payloads)
        total = 0
        for i, p in enumerate(payloads, 1):
            raw = raws[i - 1] if i - 1 < len(raws) else ""
            inner = self._paren_byte_count(raw)
            if inner is None:
                size, tag = len(p), "整段"
            else:
                size, tag = inner, "括号内"
            total += size
            text = self._len4(size)
            if n == 1:
                self.log(f"[帧长度] {tag} {size} 字节 -> {text}")
            else:
                self.log(f"[帧长度 {i}/{n}] {tag} {size} 字节 -> {text}")
        if n > 1:
            self.log(f"[帧长度 合计] {total} 字节 -> {self._len4(total)}"
                     f"（{n} 段）")
        self.status_var.set(
            f"帧长度：{total.to_bytes(4, 'big').hex(' ').upper()}（{total} 字节）")

    # ---------------- 报文区辅助 ----------------

    def clear_template(self):
        self._clear_block()
        self.txt_template.delete("1.0", "end")
        self._update_seg_label()

    def _on_template_modified(self, _event=None, reset=False):
        try:
            if reset:
                self.txt_template.edit_modified(False)
                self._update_seg_label()
                return
            if not self.txt_template.edit_modified():
                return
            self.txt_template.edit_modified(False)
        except Exception:
            return
        # 输入停顿 300ms 后再统计段数，避免每敲一个键就全文解析一遍
        if self._seg_after_id is not None:
            try:
                self.root.after_cancel(self._seg_after_id)
            except Exception:
                pass
        self._seg_after_id = self.root.after(300, self._update_seg_label)

    def _update_seg_label(self):
        if self._seg_after_id is not None:
            try:
                self.root.after_cancel(self._seg_after_id)
            except Exception:
                pass
            self._seg_after_id = None
        text = self.txt_template.get("1.0", "end-1c")
        if not text.strip():
            self.seg_var.set("当前无有效报文")
            return
        if len(text) > 200_000:
            # 大报文：不做完整的去注释解析，只粗略数一下 <br>
            n = sum(1 for raw in BR_SPLIT_RE.split(text) if raw.strip())
            if n > 1:
                self.seg_var.set(f"当前 {n} 段报文（约 {len(text) // 1000}K 字符）")
            else:
                self.seg_var.set(f"当前 1 段报文（约 {len(text) // 1000}K 字符）")
            return
        try:
            n = len(split_segments(text))
        except Exception:
            n = 0
        if n <= 1:
            self.seg_var.set("当前 1 段报文" if n else "当前无有效报文")
        else:
            self.seg_var.set(f"当前 {n} 段报文（<br> 分隔，一轮全部发出）")

    def _get_segments(self):
        """编译结果缓存：报文没改动就不重复解析（大模板每次能省 100ms 以上）。"""
        text = self.txt_template.get("1.0", "end-1c")
        cached_text, cached = self._seg_cache
        if cached is not None and cached_text == text:
            return cached
        segs = compile_segments(text)
        self._seg_cache = (text, segs)
        return segs

    # ---------------- 列选择 / 列插入 ----------------

    def _idx_at(self, event):
        """鼠标位置 → (行, 字符列)。"""
        idx = self.txt_template.index(f"@{event.x},{event.y}")
        line, col = idx.split(".")
        return int(line), int(col)

    def _line_len(self, line):
        try:
            return int(self.txt_template.index(f"{line}.end").split(".")[1])
        except Exception:
            return 0

    def _block_range(self):
        if not self.block:
            return None
        (l0, c0), (l1, c1) = self.block["anchor"], self.block["cursor"]
        if (l0, c0) > (l1, c1):
            (l0, c0), (l1, c1) = (l1, c1), (l0, c0)
        lo, hi = (c0, c1) if c0 <= c1 else (c1, c0)
        return l0, lo, l1, hi

    def _draw_block(self):
        t = self.txt_template
        t.tag_remove("block_sel", "1.0", "end")
        rng = self._block_range()
        if not rng:
            return
        l0, lo, l1, hi = rng
        for ln in range(l0, l1 + 1):
            end = self._line_len(ln)
            a = min(lo, end)
            b = min(hi, end)
            if b <= a and lo < end:       # 零宽（列光标）→ 画一个字宽示意
                b = min(a + 1, end)
            if b > a:
                t.tag_add("block_sel", f"{ln}.{a}", f"{ln}.{b}")

    def _clear_block(self):
        if self.block:
            self.block = None
            try:
                self.txt_template.tag_remove("block_sel", "1.0", "end")
            except Exception:
                pass

    # ---- 鼠标 ----

    def _on_text_click(self, event):
        """普通点击：退出块选择，并记下位置（之后 Alt+Shift 点击可用它当起点）。"""
        if event.state & 0x20000:          # Alt（如绑定未命中的兜底）
            return self._on_block_press(event)
        if self.block:
            self._clear_block()
        try:
            self._last_click = self._idx_at(event)
        except Exception:
            self._last_click = None
        return None

    def _on_block_press(self, event):
        line, col = self._idx_at(event)
        self._last_click = (line, col)
        self.txt_template.tag_remove("sel", "1.0", "end")
        self.block = {"anchor": (line, col), "cursor": (line, col)}
        try:
            self.txt_template.mark_set("insert", f"{line}.{col}")
        except Exception:
            pass
        self._draw_block()
        return "break"

    def _on_block_drag(self, event):
        if not self.block:
            return self._on_block_press(event)
        self.block["cursor"] = self._idx_at(event)
        self._draw_block()
        return "break"

    def _on_block_release(self, event):
        if self.block:
            self.block["cursor"] = self._idx_at(event)
            self._draw_block()
        return "break"

    def _on_block_extend(self, event):
        """Alt+Shift+点击：从锚点扩到点击处。

        锚点优先用已存在的块起点；没有块时用上一次普通点击的位置
        （对应需求里的“先点起点，再 Alt+Shift 点终点”）。
        """
        line, col = self._idx_at(event)
        if not self.block:
            anchor = self._last_click if self._last_click else (line, col)
            self.block = {"anchor": anchor, "cursor": (line, col)}
        else:
            self.block["cursor"] = (line, col)
        self._draw_block()
        return "break"

    # ---- 键盘 ----

    def _block_texts(self):
        rng = self._block_range()
        if not rng:
            return [], None
        l0, lo, l1, hi = rng
        parts = []
        for ln in range(l0, l1 + 1):
            end = min(hi, self._line_len(ln))
            parts.append(self.txt_template.get(f"{ln}.{lo}", f"{ln}.{end}")
                         if end > lo else "")
        return parts, rng

    def _block_copy(self):
        parts, _ = self._block_texts()
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(norm_newlines("\n".join(parts)))
        except Exception:
            pass

    # ---- 剪贴板：统一换行符，避免复制出去变成 \r\r\n ----

    def _clean_copy(self, event=None):
        """复制时把 \r\n / \r 统一成 \n 再写剪贴板。

        Tk 在 Windows 上写剪贴板会把每个 \n 扩成 \r\n；若控件里残留 \r，
        粘到 Notepad++ 会多空行、粘到企业微信会不换行。
        """
        w = event.widget if event is not None else self.txt_template
        try:
            if not w.tag_ranges("sel"):
                return "break"
            txt = w.get("sel.first", "sel.last")
        except tk.TclError:
            return "break"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(norm_newlines(txt))
        except Exception:
            return None
        return "break"

    def _clean_paste(self, event=None):
        """粘贴时同样统一换行符，防止外部 CRLF 文本把 \r 带进控件。"""
        w = event.widget if event is not None else self.txt_template
        try:
            txt = self.root.clipboard_get()
        except Exception:
            return "break"
        txt = norm_newlines(txt)
        try:
            w.edit_separator()
            if w.tag_ranges("sel"):
                w.delete("sel.first", "sel.last")
            w.insert("insert", txt)
            w.edit_separator()
            w.see("insert")
        except Exception:
            pass
        return "break"

    def _clean_cut(self, event=None):
        """剪切同样规范化换行符。"""
        w = event.widget if event is not None else self.txt_template
        try:
            if not w.tag_ranges("sel"):
                return "break"
            txt = w.get("sel.first", "sel.last")
        except tk.TclError:
            return "break"
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(norm_newlines(txt))
            w.edit_separator()
            w.delete("sel.first", "sel.last")
            w.edit_separator()
        except Exception:
            pass
        return "break"

    def _block_delete_content(self, rng):
        l0, lo, l1, hi = rng
        t = self.txt_template
        for ln in range(l1, l0 - 1, -1):
            end = min(hi, self._line_len(ln))
            if end > lo:
                t.delete(f"{ln}.{lo}", f"{ln}.{end}")

    def _block_cut(self):
        parts, rng = self._block_texts()
        if rng is None:
            return
        self._block_copy()
        t = self.txt_template
        t.edit_separator()
        self._block_delete_content(rng)
        t.edit_separator()
        l0, lo, l1, _hi = rng
        self.block = {"anchor": (l0, lo), "cursor": (l1, lo)}
        self._draw_block()

    def _block_insert(self, txt):
        """把字符同时插到每一行的同一列（列插入/列覆盖）。"""
        rng = self._block_range()
        if not rng:
            return
        l0, lo, l1, hi = rng
        if l0 == l1:                       # 单行按普通输入处理
            self._clear_block()
            self.txt_template.insert("insert", txt)
            return
        t = self.txt_template
        t.edit_separator()
        self._block_delete_content(rng)    # 有选区时先覆盖掉
        for ln in range(l0, l1 + 1):
            try:
                t.insert(f"{ln}.{lo}", txt)
            except Exception:
                pass
        t.edit_separator()
        shift = len(txt)
        self.block = {"anchor": (l0, lo + shift), "cursor": (l1, lo + shift)}
        try:
            t.mark_set("insert", f"{l1}.{lo + shift}")
            t.see(f"{l1}.{lo}")
        except Exception:
            pass
        self._draw_block()

    def _block_delete(self, left=False):
        rng = self._block_range()
        if not rng:
            return
        l0, lo, l1, hi = rng
        t = self.txt_template
        t.edit_separator()
        if hi > lo:
            self._block_delete_content(rng)
            self.block = {"anchor": (l0, lo), "cursor": (l1, lo)}
        elif left and lo > 0:
            for ln in range(l1, l0 - 1, -1):
                try:
                    t.delete(f"{ln}.{lo - 1}", f"{ln}.{lo}")
                except Exception:
                    pass
            self.block = {"anchor": (l0, lo - 1), "cursor": (l1, lo - 1)}
        t.edit_separator()
        self._draw_block()

    def _on_text_key(self, event):
        ks = event.keysym
        state = event.state

        # 没有块选择时接管复制/粘贴/剪切：统一换行符后再走剪贴板。
        # （不能绑 <<Copy>> 虚拟事件——它会把下面这套 <KeyPress> 处理顶掉）
        if not self.block:
            if state & 0x4:
                low = ks.lower()
                if low == "c":
                    self._clean_copy(event)
                    return "break"
                if low == "v":
                    self._clean_paste(event)
                    return "break"
                if low == "x":
                    self._clean_cut(event)
                    return "break"
            return None

        if ks == "Escape":
            self._clear_block()
            return "break"
        if ks in ("Left", "Right", "Up", "Down", "Home", "End",
                  "Prior", "Next", "Tab"):
            self._clear_block()
            return None
        if ks == "BackSpace":
            self._block_delete(left=True)
            return "break"
        if ks == "Delete":
            self._block_delete()
            return "break"
        if state & 0x4:                    # Ctrl+…
            low = ks.lower()
            if low == "c":
                self._block_copy()
                return "break"
            if low == "x":
                self._block_cut()
                return "break"
            if low in ("v", "a", "z", "y"):
                self._clear_block()
                return None
            return None
        ch = event.char
        if ch and ch.isprintable():
            self._block_insert(ch)
            return "break"
        return None

    def on_template_applied(self, content, files):
        self._clear_block()
        self.txt_template.delete("1.0", "end")
        self.txt_template.insert("1.0", content)
        self._update_seg_label()
        self.log(f"已从模板填充 {len(files)} 个文件：" +
                 "、".join(os.path.basename(p) for p in files))
        self.status_var.set(f"已填充 {len(files)} 个模板")
        self.autosave()

    def _get_selected_bytes(self, text_widget):
        try:
            if not text_widget.tag_ranges("sel"):
                return 0
            raw = text_widget.get("sel.first", "sel.last")
        except tk.TclError:
            return 0
        try:
            tokens = parse_hex_tokens(strip_comments(raw))
            return len(hex_tokens_to_bytes(tokens))
        except Exception:
            return 0

    # ---------------- 协议切换 ----------------

    def _on_proto_change(self):
        frames = {"udp": self.udp_frame, "tcp": self.tcp_frame,
                  "tcpclient": self.tc_cli_frame}
        for frame in frames.values():
            frame.grid_remove()
        frames.get(self.var_proto.get(), self.udp_frame).grid(
            row=0, column=0, sticky="ew")
        self._refresh_send_buttons()

    def _refresh_send_buttons(self):
        proto = self.var_proto.get()
        if proto == "udp":
            running = self.udp_thread is not None and self.udp_thread.is_alive()
        elif proto == "tcp":
            running = self.tcp_thread is not None and self.tcp_thread.is_alive()
        else:
            running = (self.tc_cli_thread is not None
                       and self.tc_cli_thread.is_alive())
        if running:
            self.btn_send.config(text="停止发送")
        else:
            self.btn_send.config(text="发送", state="normal")

    # ---------------- T 范围 / L 列表 ----------------

    def edit_t_range(self):
        dlg = self._dlg_t_range
        if dlg is not None and dlg.is_open():
            dlg.focus()
            return

        def on_save(new_range):
            self.t_range = new_range
            if new_range is None:
                self.log("已清除 T 全局范围（按字段满量程）")
            else:
                self.log(f"已设置 T 全局范围 {new_range[0]}~{new_range[1]}")
            self.autosave()

        self._dlg_t_range = TRangeDialog(self.root, self.t_range, on_save)
        self._dlg_t_range.open()

    def edit_l_list(self):
        dlg = self._dlg_l_list
        if dlg is not None and dlg.is_open():
            dlg.focus()
            return

        self._dlg_l_list = LListDialog(
            parent=self.root,
            tpl_getter=lambda: self.txt_template.get("1.0", "end-1c"),
            on_save=self._on_l_saved,
            list_values=self.list_values,
            hold_str=self.var_list_hold.get(),
            list_mode=self.list_mode,
            gen_state=self.l_gen_state,
            sel_getter=lambda: self._get_selected_bytes(self.txt_template),
        )
        self._dlg_l_list.open()

    def _on_l_saved(self, vals, hold_str, mode, gen_state):
        self.list_values = vals
        self.var_list_hold.set(hold_str)
        self.list_mode = mode
        self.l_gen_state = gen_state
        self.reset_l_counters()
        self.log(f"已设置 L 全局列表，共 {len(vals)} 个值，保持 {float(hold_str)} 秒，"
                 f"{'循环' if mode == 'loop' else '走完即停'}")
        self.autosave()

    def reset_l_counters(self):
        for d in self.counters.values():
            for k in [k for k in d if k.startswith(("l_", "lt_"))]:
                del d[k]

    # ---------------- 发送公共 ----------------

    def _current_conf(self):
        proto = self.var_proto.get()
        if proto == "udp":
            return (self.var_udp_interval.get(), self.var_udp_continuous.get())
        if proto == "tcp":
            return (self.var_tcp_interval.get(), self.var_tcp_continuous.get())
        return (self.var_tc_cli_interval.get(), self.var_tc_cli_continuous.get())

    def _parse_interval(self, text):
        try:
            v = int((text or "").strip() or "1000")
        except ValueError:
            raise ValueError("发送间隔必须是整数毫秒")
        return max(1, v)

    def _prepare_send(self):
        segments = self._get_segments()
        list_hold = parse_hold_seconds(self.var_list_hold.get())
        _iv, continuous = self._current_conf()
        return segments, list_hold, continuous

    def on_send(self):
        proto = self.var_proto.get()
        if proto == "udp":
            self.udp_send()
        elif proto == "tcp":
            self.tcp_send()
        else:
            self.tc_cli_send()

    # ---------------- UDP ----------------

    def get_udp_conf(self):
        local_ip = self.var_udp_local_ip.get().strip() or "0.0.0.0"
        try:
            local_port = int(self.var_udp_local_port.get().strip() or "0")
        except ValueError:
            raise ValueError("本机端口必须是整数")
        if not 0 <= local_port <= 65535:
            raise ValueError("本机端口范围 0~65535")

        target_ip = self.var_udp_target_ip.get().strip()
        if not target_ip:
            raise ValueError("目标 IP 不能为空")

        try:
            target_port = int(self.var_udp_target_port.get().strip())
        except ValueError:
            raise ValueError("目标端口必须是整数")
        if not 1 <= target_port <= 65535:
            raise ValueError("目标端口范围 1~65535")

        interval = self._parse_interval(self.var_udp_interval.get())
        return local_ip, local_port, target_ip, target_port, interval

    # ---- UDP 常驻接收（默认开启，没有开关按钮） ----

    def _udp_target_key(self):
        """当前“本机 IP/端口”对应的绑定键；端口非法时返回 None。"""
        ip = self.var_udp_local_ip.get().strip() or "0.0.0.0"
        txt = self.var_udp_local_port.get().strip() or "0"
        try:
            port = int(txt)
        except ValueError:
            return None
        if not 0 <= port <= 65535:
            return None
        return ip, port

    def _udp_set_status(self, text):
        try:
            self.udp_recv_status_var.set(text)
        except Exception:
            pass

    def ensure_udp_socket(self):
        """保证常驻 UDP socket 已按当前本机 IP/端口绑定并开始收包。

        返回可用的 socket；绑定失败返回 None（发送侧会自动退回临时 socket）。
        """
        key = self._udp_target_key()
        if key is None:
            if self.udp_sock is not None:
                self.close_udp_socket()
            self._udp_set_status("接收未开启（本机端口无效）")
            return None
        if key[0].count(".") != 3:
            # 正在逐字输入 IP 时不反复尝试绑定、不刷错误日志
            if self.udp_sock is not None:
                self.close_udp_socket(quiet=True)
            self._udp_set_status("接收未开启（本机 IP 无效）")
            return None
        if self.udp_sock is not None and self.udp_sock_key == key:
            return self.udp_sock

        self.close_udp_socket(quiet=True)
        ip, port = key
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.bind((ip, port))
        except Exception as e:
            try:
                sock.close()
            except Exception:
                pass
            self._udp_set_status("接收未开启（端口被占用）")
            if self._udp_fail_key != key:
                self._udp_fail_key = key
                self.log(f"[系统] UDP 绑定 {ip}:{port} 失败：{e}")
            return None

        self._udp_fail_key = None
        self.udp_sock = sock
        self.udp_sock_key = key
        self.udp_recv_gen += 1
        gen = self.udp_recv_gen
        self.udp_recv_stop.clear()
        self.udp_recv_thread = threading.Thread(
            target=self.udp_recv_loop, args=(sock, gen), daemon=True)
        self.udp_recv_thread.start()

        real_port = sock.getsockname()[1]
        if port == 0:
            self._udp_set_status(f"接收中 {ip}:{real_port}（端口自动分配）")
        else:
            self._udp_set_status(f"接收中 {ip}:{real_port}")
        self.log(f"[系统] UDP 接收已开启 {ip}:{real_port}")
        return sock

    def udp_recv_loop(self, sock, gen):
        while gen == self.udp_recv_gen and not self.udp_recv_stop.is_set():
            try:
                data, addr = sock.recvfrom(65535)
            except OSError:
                break
            except Exception:
                break
            if gen != self.udp_recv_gen:
                break
            self.ui_call(
                self.log,
                f"收 {addr[0]}:{addr[1]} ({len(data)}B): {hex_preview(data)}")

    def close_udp_socket(self, quiet=False):
        self.udp_recv_gen += 1
        self.udp_recv_stop.set()
        sock = self.udp_sock
        self.udp_sock = None
        self.udp_sock_key = None
        self.udp_recv_thread = None
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass
        if not quiet:
            self._udp_set_status("接收未开启")
            self.log("[系统] UDP 接收已停止")

    def _udp_send_socket(self):
        """发送用 socket：优先复用常驻 socket，绑定失败时退回临时 socket。

        工作线程里只复用已绑定的 socket，不在子线程操作 Tk（绑定由主线程负责）。
        """
        if threading.current_thread() is threading.main_thread():
            sock = self.ensure_udp_socket()
            if sock is not None:
                return sock, False
            return socket.socket(socket.AF_INET, socket.SOCK_DGRAM), True
        sock = self.udp_sock
        if sock is not None and self.udp_sock_key == self._udp_target_key():
            return sock, False
        return socket.socket(socket.AF_INET, socket.SOCK_DGRAM), True

    def _schedule_udp_rebind(self, *_args):
        """本机 IP / 端口改动后延迟 500ms 重绑，避免逐键触发。"""
        if self._udp_rebind_after_id is not None:
            try:
                self.root.after_cancel(self._udp_rebind_after_id)
            except Exception:
                pass
        try:
            self._udp_rebind_after_id = self.root.after(
                500, self._do_udp_rebind)
        except Exception:
            self._udp_rebind_after_id = None

    def _do_udp_rebind(self):
        self._udp_rebind_after_id = None
        if self.udp_thread is not None and self.udp_thread.is_alive():
            # 发送中不换 socket，避免打断发送循环；停发后自动应用
            self.log("[系统] 正在发送，UDP 接收端口将在停止发送后生效")
            return
        try:
            self.ensure_udp_socket()
        except Exception:
            pass

    def udp_send(self):
        if self.udp_thread is not None and self.udp_thread.is_alive():
            self.udp_stop.set()
            self.btn_send.config(state="disabled", text="停止中...")
            return

        try:
            local_ip, local_port, target_ip, target_port, interval = self.get_udp_conf()
            segments, list_hold, continuous = self._prepare_send()
            self.sent_count = 0
            self.udp_stop.clear()

            if continuous:
                self.reset_l_counters()
                self.btn_send.config(text="停止发送")
                self.udp_thread = threading.Thread(
                    target=self.udp_loop,
                    args=(segments, local_ip, local_port, target_ip,
                          target_port, interval, list_hold),
                    daemon=True)
                self.udp_thread.start()
            else:
                try:
                    payloads = build_payloads(
                        segments, self.counters["udp"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    self.reset_l_counters()
                    self.log(f"{e}；已重置，下次发送从第一个组合开始")
                    messagebox.showinfo(
                        "列表已走完",
                        f"{e}\n已重置，下次发送会从第一个组合重新开始。",
                        parent=self.root)
                    self.status_var.set("L 列表已走完")
                    return

                sock, tmp = self._udp_send_socket()
                try:
                    for i, p in enumerate(payloads, 1):
                        sock.sendto(p, (target_ip, target_port))
                        self.log(f"发送 [{i}/{len(payloads)}] {len(p)} 字节: "
                                 f"{hex_preview(p)}")
                finally:
                    if tmp:
                        try:
                            sock.close()
                        except Exception:
                            pass
                self.sent_count = len(payloads)
                self.status_var.set(
                    f"已发送 {len(payloads)} 包（{len(segments)} 段报文）")
        except Exception as e:
            self.udp_stop.set()
            self._refresh_send_buttons()
            messagebox.showerror("错误", str(e))

    def udp_loop(self, segments, local_ip, local_port, target_ip,
                 target_port, interval, list_hold):
        sock, tmp = self._udp_send_socket()

        seq_done = False
        cycle = 0
        try:
            while not self.udp_stop.is_set():
                try:
                    payloads = build_payloads(
                        segments, self.counters["udp"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    seq_done = True
                    msg = str(e)
                    self.ui_call(self.log, msg)
                    break
                except Exception as e:
                    msg = str(e)
                    self.ui_call(self.log, f"发送中止：{msg}")
                    self.ui_call(lambda msg=msg: messagebox.showerror(
                        "发送中止", msg, parent=self.root))
                    break

                cycle += 1
                for i, p in enumerate(payloads, 1):
                    sock.sendto(p, (target_ip, target_port))
                    self.sent_count += 1
                    if cycle == 1:
                        idx, total, ln, data = i, len(payloads), len(p), hex_preview(p)
                        self.ui_call(
                            self.log,
                            f"发送 [{idx}/{total}] {ln} 字节: {data}")
                if cycle == 1 and len(payloads) > 1:
                    self.ui_call(self.log, f"每轮 {len(payloads)} 段报文，"
                                           f"间隔 {interval}ms 循环")

                cnt = self.sent_count
                self.ui_call(
                    lambda cnt=cnt: self.status_var.set(
                        f"持续发送中：已发送 {cnt} 包（每轮 {len(payloads)} 段）"))
                self.udp_stop.wait(interval / 1000.0)
        finally:
            if tmp:
                try:
                    sock.close()
                except Exception:
                    pass
            self.ui_call(self.finish_udp, seq_done)

    def finish_udp(self, seq_done=False):
        self.udp_thread = None
        self.sent_count = getattr(self, "sent_count", 0)
        self._refresh_send_buttons()
        # 发送期间改过本机端口的话，停发后在这里应用
        try:
            self.ensure_udp_socket()
        except Exception:
            pass
        if seq_done:
            self.status_var.set(f"列表已走完，共发送 {self.sent_count} 包（已停止）")
        else:
            self.status_var.set(f"已停止，共发送 {self.sent_count} 包")

    # ---------------- TCP Server ----------------

    def on_button_conn(self):
        if self.server_socket is None:
            self.start_server()
        else:
            self.stop_server()

    def start_server(self):
        ip = self.var_tcp_ip.get().strip() or "0.0.0.0"
        try:
            port = int(self.var_tcp_port.get().strip())
        except ValueError:
            messagebox.showerror("错误", "监听端口必须是整数")
            return
        if not 0 <= port <= 65535:
            messagebox.showerror("错误", "端口范围 0~65535")
            return

        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((ip, port))
            s.listen(10)
        except Exception as e:
            messagebox.showerror("监听失败", str(e))
            return

        self.server_socket = s
        self.server_stop.clear()
        self.btn_conn_text.set("关闭连接")
        self.tcp_status_var.set(f"监听中 {ip}:{port}，客户端 0")
        self.log(f"[系统] 开始监听 {ip}:{port}")

        self.accept_thread = threading.Thread(
            target=self.accept_loop, args=(s,), daemon=True)
        self.accept_thread.start()

    def accept_loop(self, sock):
        while not self.server_stop.is_set():
            try:
                conn, addr = sock.accept()
            except OSError:
                break
            except Exception:
                break

            with self.client_lock:
                self.client_counter += 1
                cid = self.client_counter
                self.clients[cid] = {"conn": conn, "addr": addr}

            t = threading.Thread(target=self.client_recv_loop,
                                 args=(cid, conn, addr), daemon=True)
            t.start()
            self.ui_call(self.on_client_connected, cid, addr)

    def on_client_connected(self, cid, addr):
        self.refresh_client_list()
        self.log(f"[系统] 客户端 #{cid} 已连接 {addr[0]}:{addr[1]}")
        with self.client_lock:
            n = len(self.clients)
        if self.server_socket is not None:
            self.tcp_status_var.set(f"监听中，客户端 {n}")

    def client_recv_loop(self, cid, conn, addr):
        while not self.server_stop.is_set():
            try:
                data = conn.recv(65535)
            except OSError:
                break
            except Exception:
                break
            if not data:
                break
            hexstr = hex_preview(data)
            self.ui_call(self.log_recv, cid, addr, hexstr, len(data))

        try:
            conn.close()
        except Exception:
            pass
        with self.client_lock:
            self.clients.pop(cid, None)
        self.ui_call(self.on_client_disconnected, cid, addr)

    def log_recv(self, cid, addr, hexstr, nbytes):
        self.log(f"收 #{cid} {addr[0]}:{addr[1]} ({nbytes}B): {hexstr}")

    def on_client_disconnected(self, cid, addr):
        self.refresh_client_list()
        self.log(f"[系统] 客户端 #{cid} 已断开 {addr[0]}:{addr[1]}")
        with self.client_lock:
            n = len(self.clients)
        if self.server_socket is not None:
            self.tcp_status_var.set(f"监听中，客户端 {n}")

    def stop_server(self):
        was_active = self.server_socket is not None or bool(self.clients)
        self.server_stop.set()

        if self.tcp_thread is not None and self.tcp_thread.is_alive():
            self.tcp_stop.set()

        s = self.server_socket
        self.server_socket = None
        if s is not None:
            try:
                s.close()
            except Exception:
                pass

        with self.client_lock:
            clients = list(self.clients.items())
            self.clients.clear()
        for _cid, info in clients:
            try:
                info["conn"].close()
            except Exception:
                pass

        self.btn_conn_text.set("连接")
        self.tcp_status_var.set("未连接")
        self.var_client.set("")
        self.combo_clients["values"] = []

        if was_active:
            self.log("[系统] 已关闭连接")

    def refresh_client_list(self):
        with self.client_lock:
            items = list(self.clients.items())
        values = [f"#{cid} {info['addr'][0]}:{info['addr'][1]}" for cid, info in items]
        self.combo_clients["values"] = values
        cur = self.var_client.get()
        if values and cur not in values:
            self.var_client.set(values[0])
        elif not values:
            self.var_client.set("")

    def _selected_cid(self):
        sel = self.var_client.get().strip()
        if not sel:
            messagebox.showwarning("提示", "请先选择客户端")
            return None
        try:
            cid = int(sel.split(" ")[0].lstrip("#"))
        except Exception:
            messagebox.showerror("错误", "客户端选择无效")
            return None
        with self.client_lock:
            if cid not in self.clients:
                messagebox.showerror("错误", "客户端已断开")
                return None
        return cid

    def tcp_send(self):
        if self.tcp_thread is not None and self.tcp_thread.is_alive():
            self.tcp_stop.set()
            self.btn_send.config(state="disabled", text="停止中...")
            return

        cid = self._selected_cid()
        if cid is None:
            return

        try:
            segments, list_hold, continuous = self._prepare_send()
            interval = self._parse_interval(self.var_tcp_interval.get())
            self.tcp_sent = 0
            self.tcp_stop.clear()

            if continuous:
                self.reset_l_counters()
                self.btn_send.config(text="停止发送")
                self.tcp_thread = threading.Thread(
                    target=self.tcp_loop,
                    args=(segments, cid, interval, list_hold),
                    daemon=True)
                self.tcp_thread.start()
            else:
                try:
                    payloads = build_payloads(
                        segments, self.counters["tcp"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    self.reset_l_counters()
                    self.log(f"[系统] {e}；已重置，下次发送从第一个组合开始")
                    messagebox.showinfo(
                        "列表已走完",
                        f"{e}\n已重置，下次发送会从第一个组合重新开始。",
                        parent=self.root)
                    self.status_var.set("L 列表已走完")
                    return

                with self.client_lock:
                    info = self.clients.get(cid)
                if info is None:
                    raise RuntimeError("客户端已断开")
                for i, p in enumerate(payloads, 1):
                    info["conn"].sendall(p)
                    addr = info["addr"]
                    self.log(f"发 #{cid} {addr[0]}:{addr[1]} "
                             f"[{i}/{len(payloads)}] ({len(p)}B): {hex_preview(p)}")
                self.tcp_sent = len(payloads)
                self.status_var.set(
                    f"已发送 {len(payloads)} 包（{len(segments)} 段报文）")
        except Exception as e:
            self.tcp_stop.set()
            self._refresh_send_buttons()
            messagebox.showerror("发送失败", str(e))

    def tcp_loop(self, segments, cid, interval, list_hold):
        seq_done = False
        cycle = 0
        while not self.tcp_stop.is_set():
            with self.client_lock:
                info = self.clients.get(cid)
            if info is None:
                self.ui_call(self.log, "[系统] 客户端已断开，停止持续发送")
                break
            try:
                try:
                    payloads = build_payloads(
                        segments, self.counters["tcp"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    seq_done = True
                    msg = str(e)
                    self.ui_call(self.log, f"[系统] {msg}")
                    break
                except Exception as e:
                    msg = str(e)
                    self.ui_call(self.log, f"[系统] 发送中止：{msg}")
                    self.ui_call(lambda msg=msg: messagebox.showerror(
                        "发送中止", msg, parent=self.root))
                    break

                cycle += 1
                addr = info["addr"]
                for i, p in enumerate(payloads, 1):
                    info["conn"].sendall(p)
                    self.tcp_sent += 1
                    hexstr = hex_preview(p)
                    ln = len(p)
                    self.ui_call(
                        self.log,
                        f"发 #{cid} {addr[0]}:{addr[1]} [{i}/{len(payloads)}] "
                        f"({ln}B): {hexstr}")
                cnt = self.tcp_sent
                self.ui_call(
                    self.status_var.set,
                    f"持续发送中：已发送 {cnt} 包（每轮 {len(payloads)} 段）")
            except Exception as e:
                self.ui_call(self.log, f"[系统] 发送失败: {e}")
                break
            self.tcp_stop.wait(interval / 1000.0)
        self.ui_call(self.finish_tcp, seq_done)

    def finish_tcp(self, seq_done=False):
        self.tcp_thread = None
        self._refresh_send_buttons()
        if seq_done:
            self.status_var.set(f"列表已走完，共发送 {self.tcp_sent} 包（已停止）")
        else:
            self.status_var.set(f"已停止，共发送 {self.tcp_sent} 包")

    # ---------------- TCP Client ----------------

    def on_button_client_conn(self):
        if self.tc_cli_sock is not None:
            self.disconnect_client()
        else:
            self.connect_client()

    def connect_client(self):
        ip = self.var_tc_cli_ip.get().strip()
        if not ip:
            messagebox.showerror("错误", "目标 IP 不能为空")
            return
        try:
            port = int(self.var_tc_cli_port.get().strip())
        except ValueError:
            messagebox.showerror("错误", "目标端口必须是整数")
            return
        if not 0 < port <= 65535:
            messagebox.showerror("错误", "目标端口范围 1~65535")
            return

        local_ip = self.var_tc_cli_local_ip.get().strip()
        try:
            local_port = int(self.var_tc_cli_local_port.get().strip() or "0")
        except ValueError:
            messagebox.showerror("错误", "本机端口必须是整数")
            return
        if not 0 <= local_port <= 65535:
            messagebox.showerror("错误", "本机端口范围 0~65535")
            return

        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.settimeout(5)
            if local_ip or local_port:          # 需要固定源端口时才绑定
                sock.bind((local_ip or "0.0.0.0", local_port))
            sock.connect((ip, port))
            sock.settimeout(None)
        except Exception as e:
            try:
                sock.close()
            except Exception:
                pass
            messagebox.showerror("连接失败", f"{ip}:{port}\n{e}")
            self.log(f"[系统] 连接 {ip}:{port} 失败: {e}")
            return

        self.tc_cli_sock = sock
        self._tc_cli_closing = False
        self.tc_cli_stop.clear()
        self.tc_cli_send_stop.clear()
        self.btn_tc_cli_text.set("断开")
        self.tc_cli_status_var.set(f"已连接 {ip}:{port}")
        self.log(f"[系统] TCP Client 已连接 {ip}:{port}")
        self.tc_cli_recv_thread = threading.Thread(
            target=self.tc_cli_recv_loop, args=(sock,), daemon=True)
        self.tc_cli_recv_thread.start()
        self._refresh_send_buttons()

    def tc_cli_recv_loop(self, sock):
        while not self.tc_cli_stop.is_set():
            try:
                data = sock.recv(65535)
            except OSError:
                break
            except Exception:
                break
            if not data:
                break
            self.ui_call(self.log, f"收 {len(data)}B: {hex_preview(data)}")
        self.ui_call(self.on_client_remote_closed)

    def on_client_remote_closed(self):
        if self._tc_cli_closing or self.tc_cli_sock is None:
            return
        self.disconnect_client(quiet=True, remote=True)

    def disconnect_client(self, quiet=False, remote=False):
        self._tc_cli_closing = True
        self.tc_cli_stop.set()
        self.tc_cli_send_stop.set()
        sock = self.tc_cli_sock
        self.tc_cli_sock = None
        if sock is not None:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except Exception:
                pass
            try:
                sock.close()
            except Exception:
                pass
        self.btn_tc_cli_text.set("连接")
        self.tc_cli_status_var.set("对端已断开" if remote else "未连接")
        if remote:
            self.log("[系统] 对端已断开连接")
            self.status_var.set("TCP Client：对端已断开")
        elif not quiet:
            self.log("[系统] 已断开 TCP Client 连接")
        self._tc_cli_closing = False
        self._refresh_send_buttons()

    def _tc_cli_ready(self):
        if self.tc_cli_sock is None:
            messagebox.showwarning("提示", "请先点“连接”建立 TCP 连接")
            return False
        return True

    def tc_cli_send(self):
        if self.tc_cli_thread is not None and self.tc_cli_thread.is_alive():
            self.tc_cli_send_stop.set()
            self.btn_send.config(state="disabled", text="停止中...")
            return
        if not self._tc_cli_ready():
            return

        try:
            segments, list_hold, continuous = self._prepare_send()
            interval = self._parse_interval(self.var_tc_cli_interval.get())
            self.tc_cli_sent = 0
            self.tc_cli_send_stop.clear()

            if continuous:
                self.reset_l_counters()
                self.btn_send.config(text="停止发送")
                self.tc_cli_thread = threading.Thread(
                    target=self.tc_cli_loop,
                    args=(segments, interval, list_hold), daemon=True)
                self.tc_cli_thread.start()
            else:
                try:
                    payloads = build_payloads(
                        segments, self.counters["tcpclient"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    self.reset_l_counters()
                    self.log(f"[系统] {e}；已重置，下次发送从第一个组合开始")
                    messagebox.showinfo(
                        "列表已走完",
                        f"{e}\n已重置，下次发送会从第一个组合重新开始。",
                        parent=self.root)
                    self.status_var.set("L 列表已走完")
                    return

                sock = self.tc_cli_sock
                if sock is None:
                    raise RuntimeError("连接已断开")
                for i, p in enumerate(payloads, 1):
                    sock.sendall(p)
                    self.log(f"发 [{i}/{len(payloads)}] ({len(p)}B): "
                             f"{hex_preview(p)}")
                self.tc_cli_sent = len(payloads)
                self.status_var.set(
                    f"已发送 {len(payloads)} 包（{len(segments)} 段报文）")
        except Exception as e:
            self.tc_cli_send_stop.set()
            self._refresh_send_buttons()
            messagebox.showerror("发送失败", str(e))

    def tc_cli_loop(self, segments, interval, list_hold):
        seq_done = False
        cycle = 0
        while not self.tc_cli_send_stop.is_set():
            sock = self.tc_cli_sock
            if sock is None:
                self.ui_call(self.log, "[系统] 连接已断开，停止持续发送")
                break
            try:
                try:
                    payloads = build_payloads(
                        segments, self.counters["tcpclient"], self.list_values,
                        list_hold, self.t_range, self.list_mode)
                except SequenceFinished as e:
                    seq_done = True
                    msg = str(e)
                    self.ui_call(self.log, f"[系统] {msg}")
                    break
                except Exception as e:
                    msg = str(e)
                    self.ui_call(self.log, f"[系统] 发送中止：{msg}")
                    self.ui_call(lambda msg=msg: messagebox.showerror(
                        "发送中止", msg, parent=self.root))
                    break

                cycle += 1
                for i, p in enumerate(payloads, 1):
                    sock.sendall(p)
                    self.tc_cli_sent += 1
                    if cycle == 1:          # 只打第一轮，避免刷屏
                        ln = len(p)
                        hs = hex_preview(p)
                        self.ui_call(
                            self.log,
                            f"发 [{i}/{len(payloads)}] ({ln}B): {hs}")
                cnt = self.tc_cli_sent
                self.ui_call(
                    self.status_var.set,
                    f"持续发送中：已发送 {cnt} 包（每轮 {len(payloads)} 段）")
            except Exception as e:
                self.ui_call(self.log, f"[系统] 发送失败: {e}")
                break
            self.tc_cli_send_stop.wait(interval / 1000.0)
        self.ui_call(self.finish_tc_cli, seq_done)

    def finish_tc_cli(self, seq_done=False):
        self.tc_cli_thread = None
        self._refresh_send_buttons()
        if seq_done:
            self.status_var.set(
                f"列表已走完，共发送 {self.tc_cli_sent} 包（已停止）")
        else:
            self.status_var.set(f"已停止，共发送 {self.tc_cli_sent} 包")

    # ---------------- 配置读写 ----------------

    def save_setting(self, name, value):
        """写一项配置（落到 ini；内存里改，退出时统一落盘）。"""
        sec, key = INI_KEY_MAP.get(name, ("其它", name))
        if name == "common.template":
            value = json.dumps(str(value), ensure_ascii=False)
        self.cfg.set(sec, key, value)

    def load_setting(self, name, default=""):
        """读一项配置；不存在的项返回 default。"""
        sec, key = INI_KEY_MAP.get(name, ("其它", name))
        raw = self.cfg.get(sec, key, None)
        if raw is None:
            return default
        if name == "common.template":
            raw = raw.strip()
            if raw.startswith('"'):
                try:
                    return json.loads(raw)
                except Exception:
                    return raw
            return raw
        return raw

    # ---------------- ini / 日志 ----------------

    def autosave(self):
        """关键操作后立刻把配置写回 ini，避免异常退出丢配置。"""
        try:
            self.save_config()
            self.cfg.save()
        except Exception:
            pass

    def _migrate_from_registry(self):
        """首次运行：把旧版注册表配置搬进 ini（注册表本身不动）。"""
        if winreg is None:
            return
        try:
            key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH)
        except OSError:
            return
        try:
            for old, (sec, name) in INI_KEY_MAP.items():
                try:
                    v = winreg.QueryValueEx(key, old)[0]
                except OSError:
                    continue
                if old == "common.template":
                    self.cfg.set(sec, name, json.dumps(str(v), ensure_ascii=False))
                else:
                    self.cfg.set(sec, name, v)
        finally:
            winreg.CloseKey(key)

    def _init_log_file(self):
        """每次启动生成一个新日志文件：exe 同级 logs\时间戳.txt"""
        base = os.path.join(app_base_dir(), LOG_DIR_NAME)
        try:
            os.makedirs(base, exist_ok=True)
            path = os.path.join(base, time.strftime("%Y-%m-%d_%H%M%S") + ".txt")
            self.log_file = open(path, "a", encoding="utf-8", buffering=1)
            self.log_path = path
        except Exception:
            self.log_file = None
            self.log_path = None
        self._cleanup_old_logs(base)
        if self.log_file is not None:
            try:
                self.log_file.write("==== 报文发送器 v3.3  %s ====\n"
                                    % time.strftime("%Y-%m-%d %H:%M:%S"))
                self.log_file.write("程序目录: %s\n配置文件: %s\n\n"
                                    % (app_base_dir(), self.cfg.path))
            except Exception:
                pass

    def _cleanup_old_logs(self, base):
        try:
            limit = time.time() - LOG_KEEP_DAYS * 86400
            for name in os.listdir(base):
                if not name.lower().endswith((".log", ".txt")):
                    continue
                full = os.path.join(base, name)
                try:
                    if os.path.getmtime(full) < limit:
                        os.remove(full)
                except OSError:
                    pass
        except OSError:
            pass

    def _load_common(self, suffix, default=""):
        """共享配置：优先 common.*，其次从旧版 udp.* / tcp.* 迁移。"""
        v = self.load_setting(f"common.{suffix}", None)
        if v not in (None, ""):
            return v
        for old in (f"udp.{suffix}", f"tcp.{suffix}"):
            v = self.load_setting(old, None)
            if v not in (None, ""):
                return v
        return default

    def load_config(self):
        # 窗口尺寸：优先恢复上次，其次按屏幕自适应；任何脏数据都不允许崩，
        # 并把窗口拉回虚拟屏幕内（上次被拖出屏幕 / 副屏被拔掉都能救回来）
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        vrect = virtual_screen_rect()
        if vrect is None:
            vrect = (0, 0, max(1, sw), max(1, sh))
        vx, vy, vw, vh = vrect

        dw = min(1320, max(1000, int(sw * 0.86)), vw)
        dh = min(900, max(680, int(sh * 0.84)), vh)
        min_w = min(1080, max(320, sw - 80), vw)
        min_h = min(640, max(240, sh - 120), vh)
        self.root.minsize(min_w, min_h)

        w, h, x, y = dw, dh, None, None
        parsed = parse_geometry(self.load_setting("ui.geometry", ""))
        if parsed is not None:
            gw, gh, gx, gy = parsed
            if gw >= 400 and gh >= 300:
                w, h, x, y = gw, gh, gx, gy
        if x is None:
            self.root.geometry(f"{min(w, vw)}x{min(h, vh)}")
        else:
            # 上次的坐标可能已经落在屏幕外（拖出黑边后退出 / 多屏改单屏）：
            # 先按原样摆一次，量出标题栏/边框占用的像素，再把整个可见外框夹回屏内；
            # 负坐标（左/上方副屏）合法则原样保留
            self.root.geometry(format_geometry(w, h, x, y))
            try:
                self.root.update_idletasks()
                pads = window_frame_pads(self.root)
            except Exception:
                pads = (0, 0, 0, 0)
            clamped = clamp_geometry(w, h, x, y, vrect, min_w, min_h, *pads)
            if clamped is not None:
                w, h, x, y = clamped
            self.root.geometry(format_geometry(w, h, x, y))

        proto = self.load_setting("ui.protocol", "udp")
        self.var_proto.set(proto if proto in ("udp", "tcp", "tcpclient") else "udp")

        # 共享模板 / T / L
        tpl = self._load_common("template", "")
        if tpl:
            self.txt_template.insert("1.0", norm_newlines(tpl))

        t_min = self._load_common("t_min", "")
        t_max = self._load_common("t_max", "")
        if t_min != "" and t_max != "":
            try:
                self.t_range = (int(t_min), int(t_max))
            except ValueError:
                self.t_range = None

        raw_list = self._load_common("list_values", "")
        try:
            self.list_values = [int(x) for x in raw_list.split(",") if x.strip()]
        except ValueError:
            self.list_values = []

        self.var_list_hold.set(self._load_common("list_hold", "0") or "0")
        self.list_mode = self._load_common("list_mode", "loop") or "loop"
        for k in ("mode", "bytes", "start", "bits", "rev", "ff"):
            val = self._load_common(f"list_gen_{k}", self.l_gen_state.get(k, ""))
            if val:
                self.l_gen_state[k] = val

        # UDP
        self.var_udp_local_ip.set(self.load_setting("udp.local_ip", "0.0.0.0"))
        self.var_udp_local_port.set(self.load_setting("udp.local_port", "0"))
        self.var_udp_target_ip.set(self.load_setting("udp.target_ip", "127.0.0.1"))
        self.var_udp_target_port.set(self.load_setting("udp.target_port", "9000"))
        self.var_udp_interval.set(self.load_setting("udp.interval", "1000"))
        self.var_udp_continuous.set(
            self.load_setting("udp.continuous", "0") == "1")

        # IP 下拉候选（ini 里没有的先补上当前值和两个常用值）
        self.udp_local_ip_list = self._split_list(
            self.load_setting("udp.local_ip_list", ""))
        self.udp_target_ip_list = self._split_list(
            self.load_setting("udp.target_ip_list", ""))
        for ip in ("127.0.0.1", "0.0.0.0"):
            self._merge_ip(self.udp_local_ip_list, ip)
        self._merge_ip(self.udp_local_ip_list, self.var_udp_local_ip.get())
        self._merge_ip(self.udp_target_ip_list, self.var_udp_target_ip.get())
        self._refresh_ip_combos()

        # TCP Server
        self.var_tcp_ip.set(self.load_setting("tcp.local_ip", "0.0.0.0"))
        self.var_tcp_port.set(self.load_setting("tcp.local_port", "8000"))
        self.var_tcp_interval.set(self.load_setting("tcp.interval", "1000"))
        self.var_tcp_continuous.set(
            self.load_setting("tcp.continuous", "0") == "1")

        # TCP Client
        self.var_tc_cli_ip.set(
            self.load_setting("tcpclient.target_ip", "127.0.0.1"))
        self.var_tc_cli_port.set(
            self.load_setting("tcpclient.target_port", "9000"))
        self.var_tc_cli_local_ip.set(
            self.load_setting("tcpclient.local_ip", ""))
        self.var_tc_cli_local_port.set(
            self.load_setting("tcpclient.local_port", "0"))
        self.var_tc_cli_interval.set(
            self.load_setting("tcpclient.interval", "1000"))
        self.var_tc_cli_continuous.set(
            self.load_setting("tcpclient.continuous", "0") == "1")

    def _save_geometry(self):
        """保存窗口几何：规范坐标并夹回屏幕内，避免把越界坐标或 +- 写法写回 ini。"""
        try:
            state = self.root.state()
        except Exception:
            state = ""
        if state == "iconic":
            return          # 最小化时 geometry 不可靠，保留上次的记录
        parsed = parse_geometry(self.root.geometry())
        if parsed is None:
            return
        w, h, x, y = parsed
        vrect = virtual_screen_rect()
        if vrect is None:
            vrect = (0, 0, max(1, self.root.winfo_screenwidth()),
                     max(1, self.root.winfo_screenheight()))
        pads = (0, 0, 0, 0)
        if state == "normal":
            try:
                self.root.update_idletasks()
                pads = window_frame_pads(self.root)
            except Exception:
                pads = (0, 0, 0, 0)
        clamped = clamp_geometry(w, h, x, y, vrect, 200, 150, *pads)
        if clamped is None:
            return
        w, h, x, y = clamped
        self.save_setting("ui.geometry", format_geometry(w, h, x, y))

    def save_config(self):
        try:
            self.root.update_idletasks()
            self._save_geometry()
        except Exception:
            pass
        self.save_setting("ui.protocol", self.var_proto.get())
        try:
            if self.pin is not None:
                self.save_setting("ui.topmost", "1" if self.pin.pinned else "0")
        except Exception:
            pass

        self.save_setting("common.template",
                          norm_newlines(self.txt_template.get("1.0", "end-1c")))
        if self.t_range is not None:
            self.save_setting("common.t_min", str(self.t_range[0]))
            self.save_setting("common.t_max", str(self.t_range[1]))
        else:
            self.save_setting("common.t_min", "")
            self.save_setting("common.t_max", "")
        self.save_setting("common.list_values",
                          ",".join(map(str, self.list_values)))
        self.save_setting("common.list_hold", self.var_list_hold.get().strip())
        self.save_setting("common.list_mode", self.list_mode)
        gs = self.l_gen_state or {}
        for k, d in (("mode", GEN_MODE_MANUAL), ("bytes", "1"), ("start", "0"),
                     ("bits", "4"), ("rev", "0"), ("ff", "0")):
            self.save_setting(f"common.list_gen_{k}", gs.get(k, d))

        self.save_setting("udp.local_ip", self.var_udp_local_ip.get().strip())
        self.save_setting("udp.local_port", self.var_udp_local_port.get().strip())
        self.save_setting("udp.target_ip", self.var_udp_target_ip.get().strip())
        self.save_setting("udp.target_port", self.var_udp_target_port.get().strip())
        self.save_setting("udp.interval", self.var_udp_interval.get().strip())
        self.save_setting("udp.continuous",
                          "1" if self.var_udp_continuous.get() else "0")

        # 本次用过的 IP 自动补进候选（退出时写回 ini）
        self._merge_ip(self.udp_local_ip_list, self.var_udp_local_ip.get())
        self._merge_ip(self.udp_target_ip_list, self.var_udp_target_ip.get())
        self.save_setting("udp.local_ip_list", ",".join(self.udp_local_ip_list))
        self.save_setting("udp.target_ip_list", ",".join(self.udp_target_ip_list))

        self.save_setting("tcp.local_ip", self.var_tcp_ip.get().strip())
        self.save_setting("tcp.local_port", self.var_tcp_port.get().strip())
        self.save_setting("tcp.interval", self.var_tcp_interval.get().strip())
        self.save_setting("tcp.continuous",
                          "1" if self.var_tcp_continuous.get() else "0")

        self.save_setting("tcpclient.target_ip",
                          self.var_tc_cli_ip.get().strip())
        self.save_setting("tcpclient.target_port",
                          self.var_tc_cli_port.get().strip())
        self.save_setting("tcpclient.local_ip",
                          self.var_tc_cli_local_ip.get().strip())
        self.save_setting("tcpclient.local_port",
                          self.var_tc_cli_local_port.get().strip())
        self.save_setting("tcpclient.interval",
                          self.var_tc_cli_interval.get().strip())
        self.save_setting("tcpclient.continuous",
                          "1" if self.var_tc_cli_continuous.get() else "0")

    # ---------------- 退出 ----------------

    def on_close(self):
        try:
            self.udp_stop.set()
            self.tcp_stop.set()
            self.server_stop.set()
            self.tc_cli_stop.set()
            self.tc_cli_send_stop.set()
        except Exception:
            pass
        try:
            if self._udp_rebind_after_id is not None:
                self.root.after_cancel(self._udp_rebind_after_id)
                self._udp_rebind_after_id = None
        except Exception:
            pass
        try:
            self.close_udp_socket(quiet=True)
        except Exception:
            pass
        try:
            self.disconnect_client(quiet=True)
        except Exception:
            pass
        try:
            self.log("==== 程序退出 ====")
            self._flush_log()
        except Exception:
            pass
        try:
            if self._poll_after_id is not None:
                self.root.after_cancel(self._poll_after_id)
                self._poll_after_id = None
        except Exception:
            pass
        try:
            if self.pin is not None:
                self.pin.destroy()
        except Exception:
            pass
        try:
            self.save_config()
        except Exception:
            pass
        try:
            if self.cfg is not None:
                self.cfg.save()          # ini 落盘
        except Exception:
            pass
        try:
            if self.log_file is not None:
                self.log_file.flush()
                self.log_file.close()
                self.log_file = None
        except Exception:
            pass
        try:
            if self.server_socket is not None:
                self.stop_server()
        except Exception:
            pass
        self.root.destroy()


# ============================================================
# 入口
# ============================================================

if __name__ == "__main__":
    root = tk.Tk()
    app = App(root)
    root.mainloop()
