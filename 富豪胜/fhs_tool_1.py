import sys
import socket
import configparser
import json
import re
import queue
import threading
from pathlib import Path
from datetime import datetime, timedelta

import tkinter as tk
from tkinter import ttk, messagebox, filedialog

# ==================== 默认模板 ====================
DEFAULT_TEMPLATE = """<DIAG_Meldung>
  <DIAG_Meldung_Event>
    <sequenceNumber>1</sequenceNumber>
    <elementName>ST0101</elementName>
    <elementType>TRACKSECTION</elementType>
    <elementDomain>NX</elementDomain>
    <elementStatus>error</elementStatus>
    <messageType>206</messageType>
    <messageCategory>error</messageCategory>
    <raiseTime>2026-12-07T07:47:11.000Z</raiseTime>
    <sendTime>2026-12-07T07:47:11.592Z</sendTime>
    <keyValue><key>errorCode</key><value>132</value></keyValue>
    <keyValue><key>errorKey</key><value>303069002</value></keyValue>
    <keyValue><key>errorDetail</key><value>test alarm by ai</value></keyValue>
    <keyValue><key>channelNumber</key><value>1</value></keyValue>
    <keyValue><key>boardType</key><value>1</value></keyValue>
  </DIAG_Meldung_Event>
</DIAG_Meldung>"""

# 模板标签 -> 批量行字段
CORE_MAP = {
    "sequenceNumber": "seq",
    "elementName": "name",
    "elementType": "type",
    "elementDomain": "domain",
    "elementStatus": "status",
    "raiseTime": "raise",
    "sendTime": "send",
}

# 域预设值（下拉可编辑，支持任意自定义）
PRESETS = {
    "elementType": ["TRACKSECTION", "SIGNAL", "POINT", "CROSSING", "AXLECOUNTER", "COUNTINGHEAD"],
    "elementStatus": ["ok", "error", "warning", "unknown"],
    "messageType": ["206", "200", "100", "1"],
    "messageCategory": ["error", "warning", "ok", "info", "unknown"],
    "elementDomain": ["NX", "Bhf_Nord", "Train station Linz"],
}


# ==================== 模板解析与渲染 ====================
class TNode:
    __slots__ = ("tag", "attrs", "children", "text_raw", "text", "fid")

    def __init__(self, tag, attrs=""):
        self.tag = tag
        self.attrs = attrs
        self.children = []
        self.text_raw = ""
        self.text = ""
        self.fid = None


class TemplateField:
    def __init__(self, fid, tag, default, core_key, node):
        self.fid = fid
        self.tag = tag
        self.default = default
        self.core_key = core_key
        self.node = node


class TemplateModel:
    def __init__(self):
        self.roots = []
        self.fields = []
        self.kv_nodes = []
        self.kv_values = []


def _xml_unescape(s):
    return (s.replace("&lt;", "<").replace("&gt;", ">")
             .replace("&quot;", '"').replace("&apos;", "'")
             .replace("&amp;", "&"))


def _xml_escape(s):
    return (str(s).replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _finalize_leaf(node):
    if not node.children:
        node.text = _xml_unescape(node.text_raw.strip())


def parse_template(text):
    """容错解析 XML 模板：自动补全未闭合标签、兼容首尾不匹配、支持任意自定义域。"""
    clean = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    clean = re.sub(r"<\?.*?\?>", "", clean, flags=re.S)
    token_re = re.compile(
        r"<(/?)([A-Za-z_][\w:.\-]*)((?:(?:\"[^\"]*\"|'[^']*'|[^>\"'])*?))(/?)>",
        re.S
    )
    roots = []
    stack = []
    unmatched_closes = []
    pos = 0

    for m in token_re.finditer(clean):
        seg = clean[pos:m.start()]
        pos = m.end()
        if stack:
            stack[-1].text_raw += seg
        closing, tag, attrs, selfclose = m.group(1), m.group(2), m.group(3), m.group(4)
        if closing:
            idx = None
            for j in range(len(stack) - 1, -1, -1):
                if stack[j].tag == tag:
                    idx = j
                    break
            if idx is None:
                # 多出来的闭合标签：视为包裹根节点的外层标签（修复模板粘贴不完整）
                unmatched_closes.append(tag)
            else:
                while len(stack) - 1 >= idx:
                    _finalize_leaf(stack.pop())
            continue

        node = TNode(tag, attrs.strip())
        if stack:
            stack[-1].children.append(node)
        else:
            roots.append(node)
        if selfclose:
            _finalize_leaf(node)
        else:
            stack.append(node)

    while stack:
        _finalize_leaf(stack.pop())

    # 用多余的闭合标签反向包裹成完整根节点
    for tag in reversed(unmatched_closes):
        wrapper = TNode(tag)
        wrapper.children = roots
        roots = [wrapper]

    model = TemplateModel()
    model.roots = roots

    def walk(node):
        if node.tag.lower() in ("keyvalue", "key_value"):
            model.kv_nodes.append(node)
            if node.children:
                k = ""
                v = ""
                for ch in node.children:
                    if ch.children:
                        continue
                    if ch.tag.lower() == "key":
                        k = ch.text
                    elif ch.tag.lower() == "value":
                        v = ch.text
                model.kv_values.append([k, v])
            return
        if not node.children:
            fid = f"f{len(model.fields)}"
            node.fid = fid
            model.fields.append(
                TemplateField(fid, node.tag, node.text or "", CORE_MAP.get(node.tag), node)
            )
        else:
            for ch in node.children:
                walk(ch)

    for root in roots:
        walk(root)

    return model


def render_template(model, values, kvs):
    if model is None:
        return ""
    out = []
    kv_ids = {id(n) for n in model.kv_nodes}
    first_kv = model.kv_nodes[0] if model.kv_nodes else None

    def emit_kvs(tag, level):
        ind = "  " * level
        for k, v in kvs:
            out.append(f"{ind}<{tag}>")
            out.append(f"{ind}  <key>{_xml_escape(k)}</key>")
            out.append(f"{ind}  <value>{_xml_escape(v)}</value>")
            out.append(f"{ind}</{tag}>")

    def emit(node, level):
        ind = "  " * level
        if id(node) in kv_ids:
            if node is first_kv:
                emit_kvs(node.tag, level)
            return
        attrs = (" " + node.attrs) if node.attrs else ""
        if not node.children:
            val = values.get(node.fid, "")
            out.append(f"{ind}<{node.tag}{attrs}>{_xml_escape(val)}</{node.tag}>")
        else:
            out.append(f"{ind}<{node.tag}{attrs}>")
            for ch in node.children:
                emit(ch, level + 1)
            # 模板中没有 keyValue 占位时，将 KV 追加到根节点末尾
            if (not model.kv_nodes) and kvs and node is model.roots[0]:
                emit_kvs("keyValue", level + 1)
            out.append(f"{ind}</{node.tag}>")

    for root in model.roots:
        emit(root, 0)
    return "\n".join(out)


# ==================== 后台 TCP 发送 ====================
def _now_str():
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def _connect_socket(client_ip, server_ip, port):
    """建立 TCP 连接：client_ip 非空时绑定本地源网卡地址，再连接 Server IP。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(5)
    if client_ip:
        try:
            sock.bind((client_ip, 0))
        except OSError as e:
            sock.close()
            raise RuntimeError(f"Client IP 绑定失败（请检查本机是否存在该网卡地址 {client_ip}）: {e}") from e
    try:
        sock.connect((server_ip, port))
    except Exception:
        sock.close()
        raise
    return sock


def _send_job(q, client_ip, ip, port, xml_list):
    total = len(xml_list)
    for i, xml in enumerate(xml_list):
        q.put(("progress", i + 1, total))
        try:
            with _connect_socket(client_ip, ip, port) as sock:
                sock.sendall(xml.encode('utf-8'))
            q.put(("result", True, f"[{i+1}/{total}] 发送成功"))
        except Exception as e:
            q.put(("result", False, f"[{i+1}/{total}] 失败: {e}"))
            q.put(("error", ip, port, str(e)))
            break
    q.put(("done",))


def _auto_send_job(q, client_ip, ip, port, snap, stop_event):
    """按 errorKey 列表遍历：每个 errorKey 先依次发送所有元素 error，再依次发送所有元素 ok（携当前 errorKey）。"""
    model = snap["model"]
    base_values = snap["base_values"]
    items = snap["items"]
    base_kvs = snap["kvs"]
    error_keys = snap["error_keys"]
    status_fid = snap["status_fid"]
    time_fids = snap["time_fids"]
    msg_interval = snap["msg_interval"]
    key_interval = snap["key_interval"]

    total = len(error_keys) * 2 * len(items)
    step = 0
    for ki, key in enumerate(error_keys):
        for phase in ("error", "ok"):
            for idx, item in enumerate(items):
                if stop_event.is_set():
                    q.put(("status", "自动发送已停止"))
                    q.put(("done",))
                    return
                vals = dict(base_values)
                for f in model.fields:
                    if f.core_key and f.core_key in item:
                        vals[f.fid] = item[f.core_key]
                if status_fid is not None:
                    vals[status_fid] = phase
                ts = _now_str()
                for fid in time_fids:
                    vals[fid] = ts

                kvs = [list(p) for p in base_kvs]
                found = False
                for p in kvs:
                    if str(p[0]).strip().lower() in ("errorkey", "error_key"):
                        p[1] = key
                        found = True
                if not found:
                    kvs.append(["errorKey", key])

                xml = render_template(model, vals, kvs)
                step += 1
                name = str(item.get("name", ""))
                label = f"errorKey={key} [{phase}] {name}"
                q.put(("status", f"自动发送 {step}/{total} {label}"))
                try:
                    with _connect_socket(client_ip, ip, port) as sock:
                        sock.sendall(xml.encode('utf-8'))
                    q.put(("result", True, f"{label} 发送成功"))
                except Exception as e:
                    q.put(("result", False, f"{label} 发送失败: {e}"))
                    q.put(("error", ip, port, str(e)))
                    q.put(("done",))
                    return

                is_last_of_key = (phase == "ok" and idx == len(items) - 1)
                if not is_last_of_key and msg_interval > 0:
                    if stop_event.wait(msg_interval):
                        q.put(("status", "自动发送已停止"))
                        q.put(("done",))
                        return

        if ki < len(error_keys) - 1 and key_interval > 0:
            if stop_event.wait(key_interval):
                q.put(("status", "自动发送已停止"))
                q.put(("done",))
                return
    q.put(("status", "自动发送完成"))
    q.put(("done",))


# ==================== 导入对话框（保留 INI 文件读取） ====================
class ImportDialog(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("批量导入")
        self.geometry("540x500")
        self.minsize(420, 380)
        self.transient(parent)
        self.grab_set()
        self.result = None

        ttk.Label(
            self,
            text="支持 INI 文件导入，或手动粘贴内容：\n[轨道区段\\1] → TRACKSECTION\n[计数磁头\\1] → COUNTINGHEAD",
            justify="left", padding=(10, 10)
        ).pack(anchor="w")

        btn_row = ttk.Frame(self, padding=(10, 0, 10, 4))
        btn_row.pack(fill="x")
        ttk.Button(btn_row, text="打开 INI 文件", command=self.open_ini_file).pack(side="left")

        text_frame = ttk.Frame(self, padding=(10, 4, 10, 4))
        text_frame.pack(fill="both", expand=True)
        text_frame.columnconfigure(0, weight=1)
        text_frame.rowconfigure(0, weight=1)
        self.text_edit = tk.Text(
            text_frame, wrap="none", height=10,
            bg="#f9f9fb", fg="#2c3e50", insertbackground="#2c3e50",
            relief="flat", highlightthickness=1,
            highlightbackground="#d1d5db", highlightcolor="#4a90d9",
            font=("Consolas", 10)
        )
        ys = ttk.Scrollbar(text_frame, orient="vertical", command=self.text_edit.yview)
        self.text_edit.configure(yscrollcommand=ys.set)
        self.text_edit.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")

        opt_row = ttk.Frame(self, padding=(10, 4, 10, 4))
        opt_row.pack(fill="x")
        ttk.Label(opt_row, text="组名:").pack(side="left")
        self.group_mode_combo = ttk.Combobox(
            opt_row, state="readonly", width=10,
            values=["作为域", "作为前缀", "忽略"]
        )
        self.group_mode_combo.current(0)
        self.group_mode_combo.pack(side="left", padx=(6, 0))

        self.auto_var = tk.BooleanVar(master=self, value=True)
        ttk.Checkbutton(self, text="自动识别类型", variable=self.auto_var).pack(anchor="w", padx=10, pady=(4, 0))
        self.replace_var = tk.BooleanVar(master=self, value=True)
        ttk.Checkbutton(self, text="替换现有列表", variable=self.replace_var).pack(anchor="w", padx=10, pady=(2, 0))

        btns = ttk.Frame(self, padding=(10, 8, 10, 10))
        btns.pack(fill="x")
        ttk.Button(btns, text="取消", command=self.destroy).pack(side="right")
        ttk.Button(btns, text="导入", command=self._ok).pack(side="right", padx=(0, 8))

    def _ok(self):
        self.result = (
            self.get_import_items(),
            self.group_mode_combo.current(),
            bool(self.auto_var.get()),
            bool(self.replace_var.get()),
        )
        self.destroy()

    def open_ini_file(self):
        file_path = filedialog.askopenfilename(
            parent=self, title="选择 INI 配置文件",
            filetypes=[("INI 文件", "*.ini"), ("所有文件", "*.*")]
        )
        if not file_path:
            return
        try:
            config = configparser.ConfigParser()
            config.optionxform = str
            content = None
            for enc in ('utf-8', 'gbk', 'gb2312', 'latin-1'):
                try:
                    with open(file_path, 'r', encoding=enc) as f:
                        content = f.read()
                    break
                except UnicodeDecodeError:
                    continue
            if content is None:
                messagebox.showwarning("读取失败", "无法识别文件编码", parent=self)
                return
            config.read_string(content)

            lines = []
            for section in config.sections():
                if section == "接口设置":
                    continue
                lines.append(f"[{section}]")
                items = config.items(section)
                total = None
                for k, v in items:
                    if k.strip().lower() == "总数":
                        total = v.strip()
                        break
                if total:
                    lines.append(f"总数={total}")
                for k, v in items:
                    if k.strip().lower() == "总数" or not k.strip():
                        continue
                    lines.append(f"{k.strip()}={v.strip()}")
                lines.append("")

            self.text_edit.delete("1.0", "end")
            self.text_edit.insert("1.0", "\n".join(lines))
        except Exception as e:
            messagebox.showwarning("读取失败", f"无法读取 INI 文件：{e}", parent=self)

    def get_import_items(self):
        raw = self.text_edit.get("1.0", "end-1c")
        lines = raw.splitlines()
        items = []
        group = ""
        for line in lines:
            line = line.strip()
            if not line:
                continue
            if line.startswith('[') and line.endswith(']'):
                group = line[1:-1].strip()
                continue
            if line.startswith('总数='):
                continue
            if '=' in line:
                name = line.split('=', 1)[1].strip()
            else:
                name = line
            if not name:
                continue
            etype = "TRACKSECTION"
            gl = group.lower()
            if any(k in gl for k in ["轨道区段", "track"]):
                etype = "TRACKSECTION"
            elif any(k in gl for k in ["计数磁头", "计轴", "counting"]):
                etype = "COUNTINGHEAD"
            items.append((name, group, etype))
        return items


# ==================== 主界面 ====================
class DiagTool:
    def __init__(self, root):
        self.root = root
        self.model = None
        self.kv_items = []
        self.batch_items = []
        self.single_vars = {}
        self.extra_vars = {}
        self.batch_vars = []
        self._updating_kv = False
        self._updating_batch = False
        self._rebuilding = False
        self._send_queue = None
        self._send_error = None
        self._current_send_auto = False
        self._auto_stop_event = None

        self._build_ui()
        self._load_config()
        self.on_mode_changed()
        self.root.protocol("WM_DELETE_WINDOW", self.on_close)

    # ---------- 样式与布局 ----------
    def _setup_style(self):
        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(".", font=("Microsoft YaHei UI", 10), background="#ffffff", foreground="#2c3e50")
        style.configure("TFrame", background="#ffffff")
        style.configure("TLabel", background="#ffffff", foreground="#2c3e50")
        style.configure("TLabelframe", background="#ffffff", bordercolor="#dcdde1", relief="solid", borderwidth=1)
        style.configure("TLabelframe.Label", background="#ffffff", foreground="#2c3e50",
                        font=("Microsoft YaHei UI", 10, "bold"))
        style.configure("TButton", padding=(10, 4))
        style.configure("Send.TButton", background="#4a90d9", foreground="#ffffff", padding=(10, 6))
        style.map("Send.TButton",
                  background=[("active", "#6fa3e0"), ("disabled", "#b2bec3")],
                  foreground=[("disabled", "#ffffff")])
        style.configure("Toolbutton", padding=(14, 5), background="#f0f2f5")
        style.map("Toolbutton",
                  background=[("selected", "#4a90d9"), ("active", "#e2e8f0")],
                  foreground=[("selected", "#ffffff")])
        style.configure("TableHead.TLabel", font=("Microsoft YaHei UI", 9, "bold"), background="#ffffff")
        self.root.configure(bg="#f5f6fa")

    def _make_text(self, parent, height=8, state="normal"):
        frame = ttk.Frame(parent)
        frame.columnconfigure(0, weight=1)
        frame.rowconfigure(0, weight=1)
        text = tk.Text(
            frame, height=height, wrap="none", state=state,
            bg="#f9f9fb", fg="#2c3e50", insertbackground="#2c3e50",
            relief="flat", highlightthickness=1,
            highlightbackground="#d1d5db", highlightcolor="#4a90d9",
            font=("Consolas", 10), padx=6, pady=4
        )
        ys = ttk.Scrollbar(frame, orient="vertical", command=text.yview)
        text.configure(yscrollcommand=ys.set)
        text.grid(row=0, column=0, sticky="nsew")
        ys.grid(row=0, column=1, sticky="ns")
        return frame, text

    def _build_ui(self):
        root = self.root
        root.title("富豪胜协议工具")
        root.geometry("1180x800")
        root.minsize(800, 600)
        self._setup_style()
        root.columnconfigure(0, weight=1)
        root.rowconfigure(1, weight=1)

        top = ttk.Frame(root, padding=(8, 6, 8, 0))
        top.grid(row=0, column=0, sticky="ew")
        self.mode_var = tk.StringVar(master=root, value="single")
        ttk.Radiobutton(top, text="单报文", variable=self.mode_var, value="single",
                        style="Toolbutton", command=self.on_mode_changed).pack(side="left", padx=(0, 4))
        ttk.Radiobutton(top, text="批量模式", variable=self.mode_var, value="batch",
                        style="Toolbutton", command=self.on_mode_changed).pack(side="left")

        self.paned = ttk.Panedwindow(root, orient="horizontal")
        self.paned.grid(row=1, column=0, sticky="nsew", padx=8, pady=6)
        left = ttk.Frame(self.paned, padding=(0, 0, 4, 0))
        right = ttk.Frame(self.paned, padding=(4, 0, 0, 0))
        self.paned.add(left, weight=3)
        self.paned.add(right, weight=2)
        self._build_left(left)
        self._build_right(right)

        self.status_var = tk.StringVar(master=root, value="就绪")
        ttk.Label(root, textvariable=self.status_var, relief="sunken", anchor="w",
                  padding=(6, 3)).grid(row=2, column=0, sticky="ew")

    def _build_left(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(1, weight=1)

        # ---- 模板编辑区 ----
        tpl_group = ttk.Labelframe(parent, text="报文模板（可直接粘贴/编辑 XML 样例，点击应用）", padding=6)
        tpl_group.grid(row=0, column=0, sticky="ew", pady=(0, 6))
        tpl_group.columnconfigure(0, weight=1)
        tpl_frame, self.template_text = self._make_text(tpl_group, height=8)
        tpl_frame.grid(row=0, column=0, sticky="ew")
        self.template_text.insert("1.0", DEFAULT_TEMPLATE)

        tpl_btns = ttk.Frame(tpl_group)
        tpl_btns.grid(row=1, column=0, sticky="ew", pady=(4, 0))
        ttk.Button(tpl_btns, text="应用模板", command=lambda: self.apply_template()).pack(side="left")
        ttk.Button(tpl_btns, text="载入模板", command=self.load_template_file).pack(side="left", padx=(4, 0))
        ttk.Button(tpl_btns, text="恢复示例", command=self.reset_template).pack(side="right")

        # ---- 可滚动主体区 ----
        holder = ttk.Frame(parent)
        holder.grid(row=1, column=0, sticky="nsew")
        holder.columnconfigure(0, weight=1)
        holder.rowconfigure(0, weight=1)
        self.canvas = tk.Canvas(holder, bg="#ffffff", highlightthickness=0)
        vbar = ttk.Scrollbar(holder, orient="vertical", command=self.canvas.yview)
        self.canvas.configure(yscrollcommand=vbar.set)
        self.canvas.grid(row=0, column=0, sticky="nsew")
        vbar.grid(row=0, column=1, sticky="ns")
        self.scroll_inner = ttk.Frame(self.canvas)
        self._scroll_win = self.canvas.create_window((0, 0), window=self.scroll_inner, anchor="nw")
        self.scroll_inner.bind("<Configure>",
                               lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.bind("<Configure>",
                         lambda e: self.canvas.itemconfigure(self._scroll_win, width=e.width))

        self.stack_frame = ttk.Frame(self.scroll_inner)
        self.stack_frame.pack(fill="x")
        self.stack_frame.columnconfigure(0, weight=1)
        self.stack_frame.rowconfigure(0, weight=1)
        self.single_panel = self._build_single_panel(self.stack_frame)
        self.batch_panel = self._build_batch_panel(self.stack_frame)
        self.single_panel.grid(row=0, column=0, sticky="nsew")
        self.batch_panel.grid(row=0, column=0, sticky="nsew")

        # ---- 模板自定义域（单报文/批量共用） ----
        self.extra_group = ttk.Labelframe(self.scroll_inner, text="模板自定义域（单报文 / 批量共用）", padding=6)
        self.extra_form_frame = ttk.Frame(self.extra_group)
        self.extra_form_frame.pack(fill="x")
        self.extra_form_frame.columnconfigure(1, weight=1)
        self.extra_group.pack(fill="x", pady=(6, 0))

        # ---- Key-Value（单报文/批量共用） ----
        self.kv_group = ttk.Labelframe(self.scroll_inner, text="Key-Value（单报文 / 批量共用）", padding=6)
        self.kv_group.pack(fill="x", pady=(6, 0))
        self.kv_rows_frame = ttk.Frame(self.kv_group)
        self.kv_rows_frame.pack(fill="x")
        self.kv_rows_frame.columnconfigure(1, weight=1)
        ttk.Button(self.kv_group, text="添加 Key-Value", command=self.add_kv).pack(anchor="w", pady=(4, 0))

    def _build_single_panel(self, parent):
        panel = ttk.Labelframe(parent, text="单报文（核心域）", padding=6)
        self.single_form_frame = ttk.Frame(panel)
        self.single_form_frame.pack(fill="x")
        self.single_form_frame.columnconfigure(1, weight=1)
        return panel

    def _build_batch_panel(self, parent):
        panel = ttk.Labelframe(parent, text="批量编辑（核心域）", padding=6)

        bar1 = ttk.Frame(panel)
        bar1.pack(fill="x", pady=(0, 4))
        ttk.Label(bar1, text="时间偏移(s):").pack(side="left")
        self.offset_var = tk.StringVar(master=self.root, value="10")
        ttk.Entry(bar1, textvariable=self.offset_var, width=6).pack(side="left", padx=(4, 4))
        ttk.Button(bar1, text="应用", command=self.apply_time_offset).pack(side="left")
        ttk.Label(bar1, text="偏移不为0时使用", foreground="#8b95a5").pack(side="left", padx=(6, 0))
        ttk.Button(bar1, text="删除选中", command=self.delete_selected_batch).pack(side="right")
        ttk.Button(bar1, text="导入", command=self.open_import_dialog).pack(side="right", padx=(0, 4))
        ttk.Button(bar1, text="添加", command=self.add_batch_row).pack(side="right", padx=(0, 4))

        bar2 = ttk.Frame(panel)
        bar2.pack(fill="x", pady=(0, 4))
        ttk.Label(bar2, text="批量状态:").pack(side="left")
        self.batch_status_var = tk.StringVar(master=self.root, value="error")
        status_combo = ttk.Combobox(
            bar2, textvariable=self.batch_status_var,
            values=PRESETS["elementStatus"], state="readonly", width=10
        )
        status_combo.pack(side="left", padx=(6, 0))
        status_combo.bind("<<ComboboxSelected>>", self.on_batch_status_changed)

        err_row = ttk.Frame(panel)
        err_row.pack(fill="x", pady=(0, 4))
        ttk.Label(err_row, text="errorKey列表\n(逗号/空格/换行分隔):", justify="left").pack(side="left", anchor="n")
        err_text_frame = ttk.Frame(err_row)
        err_text_frame.pack(side="left", fill="x", expand=True, padx=(6, 0))
        self.error_keys_text = tk.Text(
            err_text_frame, height=3, wrap="word",
            bg="#f9f9fb", fg="#2c3e50", insertbackground="#2c3e50",
            relief="flat", highlightthickness=1,
            highlightbackground="#d1d5db", highlightcolor="#4a90d9",
            font=("Consolas", 10), padx=4, pady=2
        )
        self.error_keys_text.pack(fill="x")

        int_row = ttk.Frame(panel)
        int_row.pack(fill="x", pady=(0, 4))
        ttk.Label(int_row, text="报文间隔(ms):").pack(side="left")
        self.msg_interval_var = tk.StringVar(master=self.root, value="0")
        ttk.Entry(int_row, textvariable=self.msg_interval_var, width=6).pack(side="left", padx=(4, 10))
        ttk.Label(int_row, text="errorKey组间间隔(ms):").pack(side="left")
        self.key_interval_var = tk.StringVar(master=self.root, value="1000")
        ttk.Entry(int_row, textvariable=self.key_interval_var, width=7).pack(side="left", padx=(4, 0))

        self.batch_table_frame = ttk.Frame(panel)
        self.batch_table_frame.pack(fill="x")
        return panel

    def _build_right(self, parent):
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)

        # ---- XML 预览 ----
        preview_group = ttk.Labelframe(parent, text="XML 预览", padding=6)
        preview_group.grid(row=0, column=0, sticky="nsew", pady=(0, 6))
        preview_group.columnconfigure(0, weight=1)
        preview_group.rowconfigure(0, weight=1)
        prev_frame, self.xml_preview = self._make_text(preview_group, height=20, state="disabled")
        prev_frame.grid(row=0, column=0, sticky="nsew")
        ttk.Button(preview_group, text="复制 XML", command=self.copy_xml).grid(row=1, column=0, sticky="ew", pady=(4, 0))

        # ---- TCP 发送 ----
        send_group = ttk.Labelframe(parent, text="TCP 发送", padding=6)
        send_group.grid(row=1, column=0, sticky="ew", pady=(0, 6))
        addr = ttk.Frame(send_group)
        addr.pack(fill="x")
        addr.columnconfigure(1, weight=1)
        ttk.Label(addr, text="Client IP:").grid(row=0, column=0, sticky="w")
        self.client_ip_var = tk.StringVar(master=self.root, value="")
        ttk.Entry(addr, textvariable=self.client_ip_var).grid(
            row=0, column=1, columnspan=3, sticky="ew", padx=(4, 0), pady=(0, 3)
        )
        ttk.Label(addr, text="Server IP:").grid(row=1, column=0, sticky="w")
        self.ip_var = tk.StringVar(master=self.root, value="127.0.0.1")
        ttk.Entry(addr, textvariable=self.ip_var).grid(row=1, column=1, sticky="ew", padx=(4, 8))
        ttk.Label(addr, text="端口:").grid(row=1, column=2, sticky="w")
        self.port_var = tk.StringVar(master=self.root, value="1070")
        ttk.Entry(addr, textvariable=self.port_var, width=7).grid(row=1, column=3, sticky="w", padx=(4, 0))
        ttk.Label(addr, text="Client IP 留空=系统默认网卡；填写则绑定该本机源 IP 发送",
                  foreground="#8b95a5").grid(row=2, column=0, columnspan=4, sticky="w", pady=(3, 0))

        self.send_btn_frame = ttk.Frame(send_group)
        self.send_btn_frame.pack(fill="x", pady=(6, 0))
        self.btn_send_single = ttk.Button(
            self.send_btn_frame, text="发送当前报文", style="Send.TButton", command=self.send_tcp
        )
        self.btn_batch_send = ttk.Button(
            self.send_btn_frame, text="批量发送全部", style="Send.TButton", command=self.batch_send_tcp
        )

        self.auto_btn_frame = ttk.Frame(send_group)
        self.btn_auto_send = ttk.Button(
            self.auto_btn_frame, text="自动发送", style="Send.TButton", command=self.auto_send_tcp
        )
        self.btn_auto_stop = ttk.Button(
            self.auto_btn_frame, text="停止", command=self.stop_auto_send, state="disabled"
        )
        self.btn_auto_send.pack(side="left", fill="x", expand=True, padx=(0, 4))
        self.btn_auto_stop.pack(side="left")

        # ---- 发送历史 ----
        hist_group = ttk.Labelframe(parent, text="发送历史", padding=6)
        hist_group.grid(row=2, column=0, sticky="ew")
        hist_group.columnconfigure(0, weight=1)
        hist_frame, self.history_text = self._make_text(hist_group, height=5, state="disabled")
        hist_frame.grid(row=0, column=0, sticky="ew")
        ttk.Button(hist_group, text="清空", command=self.clear_history).grid(row=1, column=0, sticky="w", pady=(4, 0))

    # ---------- 配置读写 ----------
    def _config_path(self):
        return Path(__file__).with_name("fhs_tool_config.json")

    def _load_config(self):
        data = {}
        path = self._config_path()
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        self.client_ip_var.set(str(data.get("client_ip", "") or ""))
        self.ip_var.set(str(data.get("server_ip", data.get("ip", "127.0.0.1"))))
        self.port_var.set(str(data.get("port", "1070")))
        tpl = data.get("template")
        if not tpl or not str(tpl).strip():
            tpl = DEFAULT_TEMPLATE
        self.template_text.delete("1.0", "end")
        self.template_text.insert("1.0", str(tpl))
        kv = data.get("kvs", None)
        restore_kv = None
        if isinstance(kv, list):
            restore_kv = [[str(x[0]), str(x[1])] for x in kv
                          if isinstance(x, (list, tuple)) and len(x) >= 2]
        self.apply_template(restore_kv=restore_kv)

        if "error_keys" in data and data.get("error_keys") is not None:
            err_text = str(data.get("error_keys"))
        else:
            err_text = ", ".join(self._template_error_keys())
        self.error_keys_text.delete("1.0", "end")
        self.error_keys_text.insert("1.0", err_text)
        self.msg_interval_var.set(str(data.get("msg_interval_ms", "0")))
        self.key_interval_var.set(str(data.get("key_interval_ms", "1000")))

    def _template_error_keys(self):
        keys = []
        for k, v in self.kv_items:
            if str(k).strip().lower() in ("errorkey", "error_key") and v not in keys:
                keys.append(v)
        return keys

    def _save_config(self):
        data = {
            "client_ip": self.client_ip_var.get().strip(),
            "server_ip": self.ip_var.get().strip(),
            "ip": self.ip_var.get().strip(),
            "port": self.port_var.get().strip(),
            "template": self.template_text.get("1.0", "end-1c"),
            "kvs": self.kv_items,
            "error_keys": self.error_keys_text.get("1.0", "end-1c"),
            "msg_interval_ms": self.msg_interval_var.get().strip(),
            "key_interval_ms": self.key_interval_var.get().strip(),
        }
        try:
            self._config_path().write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception:
            pass

    def on_close(self):
        self._save_config()
        self.root.destroy()

    # ---------- 模板应用与字段构建 ----------
    def apply_template(self, restore_kv=None):
        text = self.template_text.get("1.0", "end-1c").strip()
        if not text:
            messagebox.showwarning("提示", "模板内容为空", parent=self.root)
            return
        try:
            model = parse_template(text)
        except Exception as e:
            messagebox.showwarning("模板解析失败", str(e), parent=self.root)
            return
        if not model.fields and not model.kv_nodes:
            messagebox.showwarning("模板解析失败", "未识别到任何 XML 域，请检查模板内容", parent=self.root)
            return

        old_vals = {}
        for fid, var in self.single_vars.items():
            old_vals[fid] = var.get()
        for fid, var in self.extra_vars.items():
            old_vals[fid] = var.get()

        self.model = model
        if restore_kv is not None:
            self.kv_items = [list(x) for x in restore_kv]
        else:
            self.kv_items = [list(x) for x in model.kv_values]

        self.rebuild_field_widgets(old_vals)
        self.populate_kv_table()
        self.update_batch_table()
        self.update_xml_preview()
        self.status_var.set("模板已应用")

    def rebuild_field_widgets(self, old_vals=None):
        old_vals = old_vals or {}
        self._rebuilding = True
        try:
            self.single_vars = {}
            self.extra_vars = {}
            for w in self.single_form_frame.winfo_children():
                w.destroy()
            for w in self.extra_form_frame.winfo_children():
                w.destroy()

            core = [f for f in self.model.fields if f.core_key]
            extra = [f for f in self.model.fields if not f.core_key]

            for row, f in enumerate(core):
                self._add_field_row(self.single_form_frame, row, f, old_vals, self.single_vars)
            for row, f in enumerate(extra):
                self._add_field_row(self.extra_form_frame, row, f, old_vals, self.extra_vars)

            if extra:
                self.extra_group.pack(fill="x", pady=(6, 0), before=self.kv_group)
            else:
                self.extra_group.pack_forget()
        finally:
            self._rebuilding = False

    def _add_field_row(self, parent, row, field, old_vals, store):
        ttk.Label(parent, text=f"{field.tag}:").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=3
        )
        var = tk.StringVar(master=self.root, value=str(old_vals.get(field.fid, field.default)))
        preset = PRESETS.get(field.tag)
        if preset:
            w = ttk.Combobox(parent, textvariable=var, values=preset)
        else:
            w = ttk.Entry(parent, textvariable=var)
        w.grid(row=row, column=1, sticky="ew", pady=3)
        var.trace_add("write", lambda *a: self.update_xml_preview())
        store[field.fid] = var

    def load_template_file(self):
        file_path = filedialog.askopenfilename(
            parent=self.root, title="选择模板文件",
            filetypes=[("XML / 文本", "*.xml *.txt"), ("所有文件", "*.*")]
        )
        if not file_path:
            return
        try:
            content = None
            for enc in ('utf-8-sig', 'utf-8', 'gbk', 'gb2312', 'latin-1'):
                try:
                    with open(file_path, 'r', encoding=enc) as f:
                        content = f.read()
                    break
                except UnicodeDecodeError:
                    continue
            if content is None:
                messagebox.showwarning("读取失败", "无法识别文件编码", parent=self.root)
                return
            self.template_text.delete("1.0", "end")
            self.template_text.insert("1.0", content)
            self.apply_template()
        except Exception as e:
            messagebox.showwarning("读取失败", f"无法读取模板文件：{e}", parent=self.root)

    def reset_template(self):
        self.template_text.delete("1.0", "end")
        self.template_text.insert("1.0", DEFAULT_TEMPLATE)
        self.apply_template()

    # ---------- Key-Value 表格 ----------
    def populate_kv_table(self):
        self._updating_kv = True
        try:
            for w in self.kv_rows_frame.winfo_children():
                w.destroy()
            for i, (k, v) in enumerate(self.kv_items):
                kv = tk.StringVar(master=self.root, value=str(k))
                vv = tk.StringVar(master=self.root, value=str(v))
                ttk.Entry(self.kv_rows_frame, textvariable=kv, width=20).grid(
                    row=i, column=0, sticky="ew", padx=(0, 4), pady=2
                )
                ttk.Entry(self.kv_rows_frame, textvariable=vv).grid(
                    row=i, column=1, sticky="ew", padx=(0, 4), pady=2
                )
                ttk.Button(self.kv_rows_frame, text="删除", width=5,
                           command=lambda idx=i: self.remove_kv(idx)).grid(row=i, column=2, sticky="w", pady=2)
                kv.trace_add("write", lambda *a, idx=i, var=kv: self._on_kv_var(idx, 0, var))
                vv.trace_add("write", lambda *a, idx=i, var=vv: self._on_kv_var(idx, 1, var))
            self.kv_rows_frame.columnconfigure(1, weight=1)
        finally:
            self._updating_kv = False

    def _on_kv_var(self, row, col, var):
        if self._updating_kv:
            return
        if 0 <= row < len(self.kv_items):
            self.kv_items[row][col] = var.get()
            self.update_xml_preview()

    def add_kv(self):
        self.kv_items.append(["newKey", "newValue"])
        self.populate_kv_table()
        self.update_xml_preview()

    def remove_kv(self, row):
        if 0 <= row < len(self.kv_items):
            del self.kv_items[row]
            self.populate_kv_table()
            self.update_xml_preview()

    # ---------- 批量表格 ----------
    def now_str(self):
        return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def template_default(self, core_key, fallback):
        if self.model:
            for f in self.model.fields:
                if f.core_key == core_key:
                    return f.default
        return fallback

    def add_batch_row(self, item=None):
        now = self.now_str()
        idx = len(self.batch_items)
        default = {
            "seq": str(100000 + idx),
            "name": f"G{1000 + idx}",
            "type": self.template_default("type", "TRACKSECTION"),
            "domain": self.template_default("domain", "Bhf_Nord"),
            "status": self.template_default("status", "error"),
            "raise": now,
            "send": now,
        }
        self.batch_items.append(item or default)
        self.update_batch_table()
        self.update_xml_preview()

    def update_batch_table(self):
        self._updating_batch = True
        try:
            for w in self.batch_table_frame.winfo_children():
                w.destroy()
            self.batch_vars = []
            weights = [0, 1, 2, 2, 1, 1, 2, 2]
            for c, wt in enumerate(weights):
                self.batch_table_frame.columnconfigure(c, weight=wt)

            self._batch_all_var = tk.BooleanVar(master=self.root, value=False)
            ttk.Checkbutton(self.batch_table_frame, variable=self._batch_all_var,
                            command=self.toggle_all_batch).grid(row=0, column=0, padx=2, pady=2)
            headers = ["sequenceNumber", "elementName", "elementType", "elementDomain",
                       "elementStatus", "raiseTime", "sendTime"]
            for c, h in enumerate(headers, start=1):
                ttk.Label(self.batch_table_frame, text=h, style="TableHead.TLabel").grid(
                    row=0, column=c, sticky="w", padx=2, pady=2
                )

            for i, item in enumerate(self.batch_items):
                r = i + 1
                check = tk.BooleanVar(master=self.root, value=False)
                ttk.Checkbutton(self.batch_table_frame, variable=check).grid(row=r, column=0, padx=2, pady=2)
                row_vars = {"check": check}
                specs = [
                    (1, "seq", "entry", None, 8),
                    (2, "name", "entry", None, 12),
                    (3, "type", "combo", PRESETS["elementType"], 15),
                    (4, "domain", "combo", PRESETS["elementDomain"], 12),
                    (5, "status", "combo", PRESETS["elementStatus"], 11),
                    (6, "raise", "entry", None, 21),
                    (7, "send", "entry", None, 21),
                ]
                for c, key, kind, opts, width in specs:
                    var = tk.StringVar(master=self.root, value=str(item.get(key, "")))
                    if kind == "combo":
                        w = ttk.Combobox(self.batch_table_frame, textvariable=var, values=opts, width=width)
                    else:
                        w = ttk.Entry(self.batch_table_frame, textvariable=var, width=width)
                    w.grid(row=r, column=c, sticky="ew", padx=2, pady=2)
                    var.trace_add(
                        "write",
                        lambda *a, rr=i, kk=key, vv=var: self.update_batch_field(rr, kk, vv.get())
                    )
                    row_vars[key] = var
                self.batch_vars.append(row_vars)
        finally:
            self._updating_batch = False

    def toggle_all_batch(self):
        state = self._batch_all_var.get()
        for row_vars in self.batch_vars:
            row_vars["check"].set(state)

    def update_batch_field(self, row, field, value):
        if self._updating_batch:
            return
        if 0 <= row < len(self.batch_items):
            self.batch_items[row][field] = value
            self.update_xml_preview()

    def on_batch_status_changed(self, event=None):
        if self._updating_batch:
            return
        text = self.batch_status_var.get()
        selected = [i for i, rv in enumerate(self.batch_vars) if rv["check"].get()]
        target = selected if selected else list(range(len(self.batch_items)))
        for i in target:
            if i < len(self.batch_items):
                self.batch_items[i]["status"] = text
        self.update_batch_table()
        self.update_xml_preview()
        self.status_var.set(f"状态已批量更新为 {text}")

    def delete_selected_batch(self):
        rows = [i for i, rv in enumerate(self.batch_vars) if rv["check"].get()]
        for i in reversed(rows):
            del self.batch_items[i]
        self.update_batch_table()
        self.update_xml_preview()

    def apply_time_offset(self):
        try:
            off = float(self.offset_var.get())
        except Exception:
            messagebox.showwarning("错误", "请输入有效数字", parent=self.root)
            return
        future = datetime.now() + timedelta(seconds=off)
        nt = future.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        for item in self.batch_items:
            item["raise"] = nt
            item["send"] = nt
        self.update_batch_table()
        self.update_xml_preview()

    def open_import_dialog(self):
        dlg = ImportDialog(self.root)
        self.root.wait_window(dlg)
        if not dlg.result:
            return
        items, group_mode, auto, replace = dlg.result
        now = self.now_str()
        new_items = []
        for name, group, etype in items:
            domain = self.template_default("domain", "Bhf_Nord")
            if group_mode == 0 and group:
                domain = group
            elif group_mode == 1 and group:
                name = f"{group}_{name}"
            final_type = etype if auto else self.template_default("type", "TRACKSECTION")
            new_items.append({
                "seq": str(100000 + len(new_items)), "name": name,
                "type": final_type, "domain": domain,
                "status": self.template_default("status", "error"),
                "raise": now, "send": now,
            })
        if replace:
            self.batch_items = new_items
        else:
            self.batch_items.extend(new_items)
        self.update_batch_table()
        self.batch_status_var.set("error")
        self.update_xml_preview()

    # ---------- 报文生成 ----------
    def get_extra_values(self):
        return {fid: var.get() for fid, var in self.extra_vars.items()}

    def get_single_values(self):
        vals = {}
        if self.model:
            for f in self.model.fields:
                vals[f.fid] = f.default
            vals.update(self.get_extra_values())
        for fid, var in self.single_vars.items():
            vals[fid] = var.get()
        return vals

    def get_batch_values(self, item):
        vals = {}
        if self.model:
            for f in self.model.fields:
                vals[f.fid] = f.default
        vals.update(self.get_extra_values())
        if self.model:
            for f in self.model.fields:
                if f.core_key and f.core_key in item:
                    vals[f.fid] = item[f.core_key]
        return vals

    def get_single_xml(self):
        if self.model is None:
            return ""
        return render_template(self.model, self.get_single_values(), self.kv_items)

    def get_batch_xmls(self):
        if self.model is None:
            return []
        return [render_template(self.model, self.get_batch_values(it), self.kv_items)
                for it in self.batch_items]

    def update_xml_preview(self):
        if self._rebuilding or self.model is None:
            return
        if self.mode_var.get() == "single":
            xml = self.get_single_xml()
        else:
            xmls = self.get_batch_xmls()
            xml = "\n------\n".join(xmls) if xmls else "批量列表为空"
        self.xml_preview.configure(state="normal")
        self.xml_preview.delete("1.0", "end")
        self.xml_preview.insert("1.0", xml)
        self.xml_preview.configure(state="disabled")

    # ---------- 发送控制 ----------
    def send_tcp(self):
        if self.mode_var.get() == "single":
            xml = self.get_single_xml()
            if not xml:
                messagebox.showwarning("提示", "无报文", parent=self.root)
                return
            self._start_send_thread([xml])
        else:
            xmls = self.get_batch_xmls()
            if not xmls:
                messagebox.showwarning("提示", "无报文", parent=self.root)
                return
            self._start_send_thread([xmls[0]])

    def batch_send_tcp(self):
        if self.mode_var.get() == "single":
            return
        xml_list = self.get_batch_xmls()
        if not xml_list:
            return
        self._start_send_thread(xml_list)

    def auto_send_tcp(self):
        if self.model is None:
            messagebox.showwarning("提示", "模板尚未解析", parent=self.root)
            return
        if not self.batch_items:
            messagebox.showwarning("提示", "批量列表为空，请先添加元素", parent=self.root)
            return
        error_keys = self.parse_error_keys()
        if not error_keys:
            messagebox.showwarning("提示", "请先填写 errorKey 列表", parent=self.root)
            return
        status_field = next((f for f in self.model.fields if f.core_key == "status"), None)
        if status_field is None:
            messagebox.showwarning("提示", "模板缺少 elementStatus 域，无法按 error/ok 两阶段自动发送",
                                   parent=self.root)
            return
        try:
            msg_ms = float(self.msg_interval_var.get().strip() or "0")
            key_ms = float(self.key_interval_var.get().strip() or "0")
        except Exception:
            messagebox.showwarning("错误", "发送间隔必须为数字（毫秒）", parent=self.root)
            return
        if msg_ms < 0 or key_ms < 0:
            messagebox.showwarning("错误", "发送间隔不能为负数", parent=self.root)
            return
        target = self._get_send_target()
        if target is None:
            return
        client_ip, ip, port = target

        base_vals = {}
        for f in self.model.fields:
            base_vals[f.fid] = f.default
        base_vals.update(self.get_extra_values())
        snapshot = {
            "model": self.model,
            "base_values": base_vals,
            "items": [dict(it) for it in self.batch_items],
            "kvs": [list(p) for p in self.kv_items],
            "error_keys": error_keys,
            "status_fid": status_field.fid,
            "time_fids": [f.fid for f in self.model.fields if f.core_key in ("raise", "send")],
            "msg_interval": msg_ms / 1000.0,
            "key_interval": key_ms / 1000.0,
        }

        self._send_error = None
        self._current_send_auto = True
        self._set_sending_state(True, auto=True)
        self.status_var.set("自动发送中...")
        q = queue.Queue()
        self._send_queue = q
        stop_event = threading.Event()
        self._auto_stop_event = stop_event
        threading.Thread(target=_auto_send_job,
                         args=(q, client_ip, ip, port, snapshot, stop_event), daemon=True).start()
        self.root.after(50, lambda: self._poll_send_queue(q))

    def stop_auto_send(self):
        if self._auto_stop_event is not None:
            self._auto_stop_event.set()
            self.status_var.set("正在停止...")
            self.btn_auto_stop.configure(state="disabled")

    def parse_error_keys(self):
        raw = self.error_keys_text.get("1.0", "end-1c")
        return [p for p in re.split(r"[\s,，;；]+", raw.strip()) if p]

    def _set_sending_state(self, sending, auto=False):
        state = "disabled" if sending else "normal"
        self.btn_send_single.configure(state=state)
        self.btn_batch_send.configure(state=state)
        self.btn_auto_send.configure(state=state)
        self.btn_auto_stop.configure(state="normal" if (sending and auto) else "disabled")

    def _get_send_target(self):
        client_ip = self.client_ip_var.get().strip()
        server_ip = self.ip_var.get().strip()
        if not server_ip:
            messagebox.showwarning("错误", "请填写 Server IP", parent=self.root)
            return None
        try:
            port = int(self.port_var.get().strip())
        except Exception:
            messagebox.showwarning("错误", "端口必须为数字", parent=self.root)
            return None
        if not (0 < port < 65536):
            messagebox.showwarning("错误", "端口必须在 1~65535 之间", parent=self.root)
            return None
        return client_ip, server_ip, port

    def _start_send_thread(self, xml_list):
        target = self._get_send_target()
        if target is None:
            return
        client_ip, ip, port = target
        self._send_error = None
        self._current_send_auto = False
        self._auto_stop_event = None
        self._set_sending_state(True, auto=False)
        self.status_var.set("正在发送...")
        q = queue.Queue()
        self._send_queue = q
        threading.Thread(target=_send_job, args=(q, client_ip, ip, port, xml_list), daemon=True).start()
        self.root.after(50, lambda: self._poll_send_queue(q))

    def _poll_send_queue(self, q):
        finished = False
        try:
            while True:
                msg = q.get_nowait()
                kind = msg[0]
                if kind == "progress":
                    self.status_var.set(f"发送 {msg[1]}/{msg[2]}...")
                elif kind == "status":
                    self.status_var.set(msg[1])
                elif kind == "result":
                    target = "自动发送" if self._current_send_auto else "发送"
                    self.add_history(target, msg[2])
                elif kind == "error":
                    self._send_error = (msg[1], msg[2], msg[3])
                elif kind == "done":
                    finished = True
        except queue.Empty:
            pass
        if finished:
            self._set_sending_state(False)
            self._auto_stop_event = None
            if self._current_send_auto:
                if self._send_error:
                    self.status_var.set("发送失败")
            else:
                self.status_var.set("就绪")
            if self._send_error:
                ip, port, err = self._send_error
                self._send_error = None
                messagebox.showwarning("发送失败", f"发送到 {ip}:{port} 失败\n{err}", parent=self.root)
        else:
            self.root.after(50, lambda: self._poll_send_queue(q))

    # ---------- 其他工具方法 ----------
    def add_history(self, target, msg):
        self.history_text.configure(state="normal")
        self.history_text.insert("end", f"[{datetime.now().strftime('%H:%M:%S')}] {target} - {msg}\n")
        self.history_text.see("end")
        self.history_text.configure(state="disabled")

    def clear_history(self):
        self.history_text.configure(state="normal")
        self.history_text.delete("1.0", "end")
        self.history_text.configure(state="disabled")

    def copy_xml(self):
        self.root.clipboard_clear()
        self.root.clipboard_append(self.xml_preview.get("1.0", "end-1c"))
        self.status_var.set("已复制 XML")

    def on_mode_changed(self):
        if self.mode_var.get() == "single":
            self.single_panel.tkraise()
            self.btn_batch_send.pack_forget()
            self.auto_btn_frame.pack_forget()
            self.btn_send_single.pack(fill="x")
        else:
            self.batch_panel.tkraise()
            self.btn_send_single.pack_forget()
            self.btn_batch_send.pack(fill="x")
            self.auto_btn_frame.pack(fill="x", pady=(4, 0))
        self.update_xml_preview()


def main():
    root = tk.Tk()
    DiagTool(root)
    root.mainloop()


if __name__ == "__main__":
    main()
