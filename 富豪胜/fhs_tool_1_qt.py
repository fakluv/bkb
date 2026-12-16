import sys
import socket
import configparser
import json
import re
from datetime import datetime, timedelta
from PySide6.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
    QPushButton, QLabel, QComboBox, QLineEdit, QTextEdit, QTableWidget,
    QTableWidgetItem, QHeaderView, QCheckBox, QMessageBox, QTabBar,
    QGroupBox, QFormLayout, QSplitter, QStyleFactory, QDialog, QDateTimeEdit,
    QStackedWidget, QFileDialog, QScrollArea, QFrame
)
from PySide6.QtCore import (
    Qt, QDateTime, QSize, QTimer, QSettings, QThread, Signal
)

# ==================== 样式表 ====================
STYLE = """
QMainWindow { background-color: #f5f6fa; color: #2c3e50; }
QWidget { background-color: #ffffff; color: #2c3e50; font-family: "Segoe UI", "PingFang SC", "Microsoft YaHei"; }
QGroupBox {
    border: 1px solid #dcdde1; border-radius: 8px;
    margin-top: 8px; padding-top: 16px;
    font-weight: bold; color: #2c3e50; background-color: #ffffff;
}
QGroupBox::title { subcontrol-origin: margin; left: 12px; padding: 0 6px; }
QPushButton {
    background-color: #ffffff; color: #2c3e50; border: 1px solid #b2bec3;
    border-radius: 6px; padding: 6px 16px; font-weight: 500;
}
QPushButton:hover { background-color: #f1f2f6; border-color: #6c7a89; }
QPushButton#sendBtn {
    background-color: #4a90d9; color: white; border-color: #4a90d9;
}
QPushButton#sendBtn:hover { background-color: #6fa3e0; }
QLineEdit, QComboBox, QTextEdit {
    background-color: #f9f9fb; color: #2c3e50; border: 1px solid #d1d5db;
    border-radius: 4px; padding: 4px 8px;
}
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background-color: #ffffff; color: #2c3e50; selection-background-color: #e8eff5;
}
QTableWidget {
    background-color: #ffffff; gridline-color: #e2e6ed; alternate-background-color: #f8f9fc;
}
QHeaderView::section {
    background-color: #f0f2f5; color: #34495e; border: 1px solid #d1d5db;
    padding: 6px; font-weight: bold;
}
QTextEdit { font-family: "Cascadia Code", "Fira Code", monospace; }
QScrollArea { background: transparent; border: none; }
QTabBar {
    background: transparent;
    border-bottom: 1px solid #dcdde1;
}
QTabBar::tab {
    background: #f0f2f5; border: 1px solid #dcdde1;
    border-bottom: none;
    padding: 6px 20px; margin-right: 2px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    color: #2c3e50; font-weight: 500;
}
QTabBar::tab:selected {
    background: #4a90d9; color: white;
    border-color: #4a90d9;
}
QTabBar::tab:!selected {
    margin-top: 2px;
}
QStackedWidget { background: transparent; border: none; }
*:focus { outline: none; }
"""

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


# ==================== 后台 TCP 发送线程 ====================
class SendWorker(QThread):
    progress = Signal(int, int)
    result = Signal(bool, str)
    finished = Signal()

    def __init__(self, ip, port, xml_list):
        super().__init__()
        self.ip = ip
        self.port = port
        self.xml_list = xml_list
        self._abort = False
        self.error_msg = None

    def run(self):
        total = len(self.xml_list)
        for i, xml in enumerate(self.xml_list):
            if self._abort:
                break
            self.progress.emit(i + 1, total)
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                    sock.settimeout(5)
                    sock.connect((self.ip, self.port))
                    sock.sendall(xml.encode('utf-8'))
                self.result.emit(True, f"✅ [{i+1}/{total}] 发送成功")
            except Exception as e:
                self.error_msg = str(e)
                self.result.emit(False, f"❌ [{i+1}/{total}] 失败: {e}")
                self._abort = True
                break
        self.finished.emit()


# ==================== 主窗口 ====================
class DiagTool(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("富豪胜协议工具")
        self.setMinimumSize(800, 600)
        self.resize(1180, 800)
        self.setStyleSheet(STYLE)

        self.base_size = QSize(1180, 800)
        self.base_font_size = 13

        self.model = None
        self.kv_items = []
        self.batch_items = []
        self.single_widgets = {}
        self.extra_widgets = {}
        self.send_history = []
        self._updating_kv = False
        self._updating_batch = False
        self._rebuilding = False

        self._resize_timer = QTimer()
        self._resize_timer.setSingleShot(True)
        self._resize_timer.timeout.connect(self.apply_scale_on_resize)

        self.settings = QSettings("DIAG_Tool", "Meldung_App")
        self.worker = None

        self.init_ui()
        self.load_settings()
        self.update_xml_preview()

        QTimer.singleShot(0, self._set_initial_splitter_ratio)

    def _set_initial_splitter_ratio(self):
        w = self.width()
        self.splitter.setSizes([int(w * 0.62), int(w * 0.38)])

    # ---------- UI 初始化 ----------
    def init_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        main_layout = QVBoxLayout(central)
        main_layout.setContentsMargins(8, 8, 8, 8)
        main_layout.setSpacing(6)

        top_bar = QHBoxLayout()
        self.mode_tabs = QTabBar()
        self.mode_tabs.addTab("📄 单报文")
        self.mode_tabs.addTab("📚 批量模式")
        self.mode_tabs.currentChanged.connect(self.on_mode_changed)
        top_bar.addWidget(self.mode_tabs)
        top_bar.addStretch()
        main_layout.addLayout(top_bar)

        self.splitter = QSplitter(Qt.Horizontal)
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(6)

        # ---- 模板编辑区 ----
        tpl_group = QGroupBox("🧩 报文模板（可直接粘贴/编辑 XML 样例，点击应用）")
        tpl_layout = QVBoxLayout()
        tpl_layout.setContentsMargins(6, 6, 6, 6)
        tpl_layout.setSpacing(4)
        self.template_edit = QTextEdit()
        self.template_edit.setPlainText(DEFAULT_TEMPLATE)
        self.template_edit.setMinimumHeight(120)
        self.template_edit.setMaximumHeight(170)
        tpl_layout.addWidget(self.template_edit)

        tpl_btns = QHBoxLayout()
        btn_apply = QPushButton("✅ 应用模板")
        btn_apply.clicked.connect(lambda: self.apply_template())
        btn_load = QPushButton("📂 载入模板")
        btn_load.clicked.connect(self.load_template_file)
        btn_reset = QPushButton("↩ 恢复示例")
        btn_reset.clicked.connect(self.reset_template)
        tpl_btns.addWidget(btn_apply)
        tpl_btns.addWidget(btn_load)
        tpl_btns.addStretch()
        tpl_btns.addWidget(btn_reset)
        tpl_layout.addLayout(tpl_btns)
        tpl_group.setLayout(tpl_layout)
        left_layout.addWidget(tpl_group)

        # ---- 可滚动主体区 ----
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        inner = QWidget()
        inner_layout = QVBoxLayout(inner)
        inner_layout.setContentsMargins(0, 0, 0, 0)
        inner_layout.setSpacing(6)

        self.stacked_panels = QStackedWidget()
        self.single_panel = self.build_single_panel()
        self.batch_panel = self.build_batch_panel()
        self.stacked_panels.addWidget(self.single_panel)
        self.stacked_panels.addWidget(self.batch_panel)
        inner_layout.addWidget(self.stacked_panels)

        # ---- 模板自定义域（单报文/批量共用） ----
        self.extra_group = QGroupBox("🔧 模板自定义域（单报文 / 批量共用）")
        self.extra_form = QFormLayout()
        self.extra_form.setContentsMargins(6, 6, 6, 6)
        self.extra_form.setSpacing(4)
        self.extra_group.setLayout(self.extra_form)
        inner_layout.addWidget(self.extra_group)

        # ---- Key-Value（单报文/批量共用） ----
        self.kv_group = QGroupBox("🔑 Key-Value（单报文 / 批量共用）")
        kv_layout = QVBoxLayout()
        kv_layout.setContentsMargins(6, 6, 6, 6)
        kv_layout.setSpacing(4)
        self.kv_table = QTableWidget(0, 3)
        self.kv_table.setHorizontalHeaderLabels(["Key", "Value", ""])
        self.kv_table.cellChanged.connect(self.on_kv_changed)
        self.kv_table.setMinimumHeight(120)
        kv_layout.addWidget(self.kv_table)
        btn_add_kv = QPushButton("➕ 添加 Key-Value")
        btn_add_kv.clicked.connect(self.add_kv)
        kv_layout.addWidget(btn_add_kv)
        self.kv_group.setLayout(kv_layout)
        inner_layout.addWidget(self.kv_group)
        inner_layout.addStretch()

        scroll.setWidget(inner)
        left_layout.addWidget(scroll, 1)

        # ---- 右侧预览 + 发送 + 历史 ----
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(4, 0, 0, 0)
        right_layout.setSpacing(6)

        xml_group = QGroupBox("📄 XML 预览")
        xml_layout = QVBoxLayout()
        xml_layout.setContentsMargins(4, 4, 4, 4)
        self.xml_preview = QTextEdit()
        self.xml_preview.setReadOnly(True)
        self.xml_preview.setSizePolicy(self.xml_preview.sizePolicy().horizontalPolicy(),
                                       self.xml_preview.sizePolicy().verticalPolicy())
        self.xml_preview.sizePolicy().setVerticalStretch(1)
        xml_layout.addWidget(self.xml_preview)
        btn_copy = QPushButton("📋 复制 XML")
        btn_copy.clicked.connect(self.copy_xml)
        xml_layout.addWidget(btn_copy)
        xml_group.setLayout(xml_layout)
        right_layout.addWidget(xml_group)

        send_group = QGroupBox("🚀 TCP 发送")
        send_layout = QVBoxLayout()
        send_layout.setContentsMargins(4, 4, 4, 4)
        addr = QHBoxLayout()
        addr.addWidget(QLabel("IP:"))
        self.ip_edit = QLineEdit("127.0.0.1")
        addr.addWidget(self.ip_edit)
        addr.addWidget(QLabel("端口:"))
        self.port_edit = QLineEdit("1070")
        addr.addWidget(self.port_edit)
        send_layout.addLayout(addr)

        self.btn_send_single = QPushButton("📤 发送当前报文")
        self.btn_send_single.setObjectName("sendBtn")
        self.btn_send_single.clicked.connect(self.send_tcp)
        self.btn_batch_send = QPushButton("📤 批量发送全部")
        self.btn_batch_send.clicked.connect(self.batch_send_tcp)
        send_layout.addWidget(self.btn_send_single)
        send_layout.addWidget(self.btn_batch_send)
        send_group.setLayout(send_layout)
        right_layout.addWidget(send_group)

        hist_group = QGroupBox("📜 发送历史")
        hist_layout = QVBoxLayout()
        hist_layout.setContentsMargins(4, 4, 4, 4)
        self.history_text = QTextEdit()
        self.history_text.setReadOnly(True)
        self.history_text.setMaximumHeight(120)
        self.history_text.setSizePolicy(self.history_text.sizePolicy().horizontalPolicy(),
                                        self.history_text.sizePolicy().verticalPolicy())
        self.history_text.sizePolicy().setVerticalStretch(0)
        hist_layout.addWidget(self.history_text)
        btn_clear = QPushButton("清空")
        btn_clear.clicked.connect(self.clear_history)
        hist_layout.addWidget(btn_clear)
        hist_group.setLayout(hist_layout)
        right_layout.addWidget(hist_group)

        self.splitter.addWidget(left_widget)
        self.splitter.addWidget(right_widget)
        self.splitter.setStretchFactor(0, 6)
        self.splitter.setStretchFactor(1, 4)
        main_layout.addWidget(self.splitter)

        self.status_label = QLabel("就绪")
        self.statusBar().addWidget(self.status_label)

        self.btn_batch_send.setVisible(False)

    # ================== 设置记忆 ==================
    def load_settings(self):
        ip = self.settings.value("tcp/ip", "127.0.0.1")
        port = self.settings.value("tcp/port", "1070")
        self.ip_edit.setText(str(ip))
        self.port_edit.setText(str(port))

        saved_tpl = self.settings.value("template/text", "")
        if not saved_tpl or not str(saved_tpl).strip():
            saved_tpl = DEFAULT_TEMPLATE
        self.template_edit.setPlainText(str(saved_tpl))

        restore_kv = None
        saved_kv = self.settings.value("template/kvs", "")
        if saved_kv:
            try:
                data = json.loads(str(saved_kv))
                if isinstance(data, list):
                    restore_kv = [[str(x[0]), str(x[1])] for x in data
                                  if isinstance(x, (list, tuple)) and len(x) >= 2]
            except Exception:
                restore_kv = None
        self.apply_template(restore_kv=restore_kv)

    def closeEvent(self, event):
        self.settings.setValue("tcp/ip", self.ip_edit.text().strip())
        self.settings.setValue("tcp/port", self.port_edit.text().strip())
        self.settings.setValue("template/text", self.template_edit.toPlainText())
        self.settings.setValue("template/kvs", json.dumps(self.kv_items, ensure_ascii=False))
        event.accept()

    # ================== 等比例缩放 ==================
    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._resize_timer.start(50)

    def apply_scale_on_resize(self):
        scale_x = self.width() / self.base_size.width()
        scale_y = self.height() / self.base_size.height()
        scale = min(scale_x, scale_y)
        scale = max(scale, 0.8)
        font = self.font()
        font.setPointSizeF(self.base_font_size * scale)
        self.setFont(font)
        self.update()

    # ================== 单报文面板（核心域） ==================
    def build_single_panel(self):
        panel = QGroupBox("📝 单报文（核心域）")
        layout = QVBoxLayout()
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)
        self.single_form_host = QWidget()
        self.single_form = QFormLayout(self.single_form_host)
        self.single_form.setContentsMargins(0, 0, 0, 0)
        self.single_form.setSpacing(4)
        layout.addWidget(self.single_form_host)
        panel.setLayout(layout)
        return panel

    # ================== 批量面板 ==================
    def build_batch_panel(self):
        panel = QGroupBox("📚 批量编辑（核心域）")
        layout = QVBoxLayout()
        layout.setContentsMargins(6, 6, 6, 6)
        layout.setSpacing(4)

        bar1 = QHBoxLayout()
        bar1.setSpacing(4)
        bar1.addWidget(QLabel("时间偏移(s):"))
        self.offset_edit = QLineEdit("10")
        btn_offset = QPushButton("应用")
        btn_offset.clicked.connect(self.apply_time_offset)
        bar1.addWidget(self.offset_edit)
        bar1.addWidget(btn_offset)
        lbl_hint = QLabel("偏移不为0时使用")
        lbl_hint.setStyleSheet("color: #8b95a5; font-size: 12px;")
        bar1.addWidget(lbl_hint)
        bar1.addStretch()
        btn_add = QPushButton("➕添加")
        btn_add.clicked.connect(self.add_batch_row)
        bar1.addWidget(btn_add)
        btn_import = QPushButton("📥导入")
        btn_import.clicked.connect(self.open_import_dialog)
        bar1.addWidget(btn_import)
        btn_del = QPushButton("🗑删除选中")
        btn_del.clicked.connect(self.delete_selected_batch)
        bar1.addWidget(btn_del)
        layout.addLayout(bar1)

        bar2 = QHBoxLayout()
        bar2.setSpacing(4)
        bar2.addWidget(QLabel("批量状态:"))
        self.batch_status_combo = QComboBox()
        self.batch_status_combo.addItems(["ok", "error", "warning", "unknown"])
        self.batch_status_combo.setCurrentText("error")
        self.batch_status_combo.currentTextChanged.connect(self.on_batch_status_changed)
        bar2.addWidget(self.batch_status_combo)
        bar2.addStretch()
        layout.addLayout(bar2)

        self.batch_table = QTableWidget(0, 8)
        self.batch_table.setHorizontalHeaderLabels(
            ["", "sequenceNumber", "elementName", "elementType", "elementDomain",
             "elementStatus", "raiseTime", "sendTime"]
        )
        self.batch_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Fixed)
        self.batch_table.setColumnWidth(0, 24)
        for col in range(1, self.batch_table.columnCount()):
            self.batch_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.batch_table.setMinimumHeight(180)
        self.batch_table.itemChanged.connect(self.on_batch_item_changed)
        layout.addWidget(self.batch_table)

        panel.setLayout(layout)
        self.batch_table.horizontalHeader().sectionClicked.connect(self.on_header_clicked)
        return panel

    # ================== 模板应用与字段构建 ==================
    def apply_template(self, restore_kv=None):
        text = self.template_edit.toPlainText().strip()
        if not text:
            QMessageBox.warning(self, "提示", "模板内容为空")
            return
        try:
            model = parse_template(text)
        except Exception as e:
            QMessageBox.warning(self, "模板解析失败", str(e))
            return
        if not model.fields and not model.kv_nodes:
            QMessageBox.warning(self, "模板解析失败", "未识别到任何 XML 域，请检查模板内容")
            return

        old_vals = {}
        for fid, w in list(self.single_widgets.items()) + list(self.extra_widgets.items()):
            old_vals[fid] = self.widget_value(w)

        self.model = model
        if restore_kv is not None:
            self.kv_items = [list(x) for x in restore_kv]
        else:
            self.kv_items = [list(x) for x in model.kv_values]

        self.rebuild_field_widgets(old_vals)
        self.populate_kv_table()
        self.update_batch_table()
        self.update_xml_preview()
        self.status_label.setText("模板已应用")

    def rebuild_field_widgets(self, old_vals=None):
        old_vals = old_vals or {}
        self._rebuilding = True
        try:
            self.single_widgets = {}
            self.extra_widgets = {}
            while self.single_form.rowCount() > 0:
                self.single_form.removeRow(0)
            while self.extra_form.rowCount() > 0:
                self.extra_form.removeRow(0)

            core = [f for f in self.model.fields if f.core_key]
            extra = [f for f in self.model.fields if not f.core_key]

            for f in core:
                w = self.make_field_widget(f, old_vals.get(f.fid, f.default))
                self.single_form.addRow(f"{f.tag}:", w)
                self.single_widgets[f.fid] = w

            for f in extra:
                w = self.make_field_widget(f, old_vals.get(f.fid, f.default))
                self.extra_form.addRow(f"{f.tag}:", w)
                self.extra_widgets[f.fid] = w

            self.extra_group.setVisible(bool(extra))
        finally:
            self._rebuilding = False

    def make_field_widget(self, field, value):
        preset = PRESETS.get(field.tag)
        if preset:
            w = QComboBox()
            w.setEditable(True)
            w.addItems(preset)
            w.setEditText(str(value))
            if w.lineEdit():
                w.lineEdit().textChanged.connect(lambda _t: self.update_xml_preview())
            return w
        w = QLineEdit(str(value))
        w.textChanged.connect(self.update_xml_preview)
        return w

    @staticmethod
    def widget_value(w):
        if isinstance(w, QComboBox):
            return w.lineEdit().text() if w.lineEdit() else w.currentText()
        if isinstance(w, QLineEdit):
            return w.text()
        return ""

    def load_template_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择模板文件", "", "XML / 文本 (*.xml *.txt);;所有文件 (*)"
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
                QMessageBox.warning(self, "读取失败", "无法识别文件编码")
                return
            self.template_edit.setPlainText(content)
            self.apply_template()
        except Exception as e:
            QMessageBox.warning(self, "读取失败", f"无法读取模板文件：{e}")

    def reset_template(self):
        self.template_edit.setPlainText(DEFAULT_TEMPLATE)
        self.apply_template()

    # ================== Key-Value 表格 ==================
    def populate_kv_table(self):
        self._updating_kv = True
        try:
            self.kv_table.setRowCount(len(self.kv_items))
            for i, (k, v) in enumerate(self.kv_items):
                self.kv_table.setItem(i, 0, QTableWidgetItem(str(k)))
                self.kv_table.setItem(i, 1, QTableWidgetItem(str(v)))
                btn = QPushButton("✕")
                btn.clicked.connect(lambda checked, r=i: self.remove_kv(r))
                self.kv_table.setCellWidget(i, 2, btn)
            self.kv_table.resizeColumnsToContents()
            min_width = 140
            for col in [0, 1]:
                if self.kv_table.columnWidth(col) < min_width:
                    self.kv_table.setColumnWidth(col, min_width)
                self.kv_table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Fixed)
            self.kv_table.setColumnWidth(2, 34)
            self.kv_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Fixed)
        finally:
            self._updating_kv = False

    def on_kv_changed(self, row, col):
        if self._updating_kv:
            return
        if col in (0, 1) and row < len(self.kv_items):
            item = self.kv_table.item(row, col)
            if item:
                self.kv_items[row][col] = item.text()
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

    # ================== 批量表格 ==================
    def now_str(self):
        return datetime.now().strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"

    def template_default(self, core_key, fallback):
        if self.model:
            for f in self.model.fields:
                if f.core_key == core_key:
                    return f.default
        return fallback

    def on_header_clicked(self, index):
        if index == 0:
            if self.batch_table.rowCount() == 0:
                return
            first_chk = self.batch_table.cellWidget(0, 0)
            if isinstance(first_chk, QCheckBox):
                new_state = not first_chk.isChecked()
                for i in range(self.batch_table.rowCount()):
                    chk = self.batch_table.cellWidget(i, 0)
                    if isinstance(chk, QCheckBox):
                        chk.setChecked(new_state)
        self.update_xml_preview()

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
            self.batch_table.setRowCount(len(self.batch_items))
            for i, item in enumerate(self.batch_items):
                chk = QCheckBox()
                self.batch_table.setCellWidget(i, 0, chk)
                for col, key in ((1, "seq"), (2, "name"), (4, "domain"), (6, "raise"), (7, "send")):
                    self.batch_table.setItem(i, col, QTableWidgetItem(str(item.get(key, ""))))

                type_combo = QComboBox()
                type_combo.setEditable(True)
                type_combo.addItems(PRESETS["elementType"])
                type_combo.setEditText(str(item.get("type", "")))
                type_combo.lineEdit().textChanged.connect(
                    lambda text, r=i: self.update_batch_field(r, "type", text)
                )
                self.batch_table.setCellWidget(i, 3, type_combo)

                status_combo = QComboBox()
                status_combo.setEditable(True)
                status_combo.addItems(PRESETS["elementStatus"])
                status_combo.setEditText(str(item.get("status", "")))
                status_combo.lineEdit().textChanged.connect(
                    lambda text, r=i: self.update_batch_field(r, "status", text)
                )
                self.batch_table.setCellWidget(i, 5, status_combo)
        finally:
            self._updating_batch = False

    def on_batch_item_changed(self, row, col):
        if self._updating_batch:
            return
        key_map = {1: "seq", 2: "name", 4: "domain", 6: "raise", 7: "send"}
        key = key_map.get(col)
        if key and row < len(self.batch_items):
            item = self.batch_table.item(row, col)
            if item:
                self.batch_items[row][key] = item.text()
                self.update_xml_preview()

    def update_batch_field(self, row, field, value):
        if self._updating_batch:
            return
        if row < len(self.batch_items):
            self.batch_items[row][field] = value
            self.update_xml_preview()

    def on_batch_status_changed(self, text):
        if self._updating_batch:
            return
        selected = []
        for i in range(self.batch_table.rowCount()):
            w = self.batch_table.cellWidget(i, 0)
            if isinstance(w, QCheckBox) and w.isChecked():
                selected.append(i)
        target = selected if selected else list(range(len(self.batch_items)))
        for i in target:
            if i < len(self.batch_items):
                self.batch_items[i]["status"] = text
        self._updating_batch = True
        try:
            for i in target:
                if i < self.batch_table.rowCount():
                    status_combo = self.batch_table.cellWidget(i, 5)
                    if isinstance(status_combo, QComboBox):
                        status_combo.setEditText(text)
        finally:
            self._updating_batch = False
        self.update_xml_preview()
        self.status_label.setText(f"状态已批量更新为 {text}")

    def delete_selected_batch(self):
        rows = []
        for i in range(self.batch_table.rowCount()):
            w = self.batch_table.cellWidget(i, 0)
            if isinstance(w, QCheckBox) and w.isChecked():
                rows.append(i)
        for i in reversed(rows):
            del self.batch_items[i]
        self.update_batch_table()
        self.update_xml_preview()

    def open_import_dialog(self):
        dlg = ImportDialog(self)
        if dlg.exec():
            items = dlg.get_import_items()
            group_mode = dlg.group_mode_combo.currentIndex()
            auto = dlg.auto_match_check.isChecked()
            replace = dlg.replace_check.isChecked()
            now = self.now_str()
            new_items = []
            for name, group, etype in items:
                domain = self.template_default("domain", "Bhf_Nord")
                if group_mode == 0 and group:
                    domain = group
                elif group_mode == 1 and group:
                    name = f"{group}_{name}"
                final_type = etype if auto else self.template_default("type", "TRACKSECTION")
                new_items.append({"seq": str(100000 + len(new_items)), "name": name,
                                  "type": final_type, "domain": domain,
                                  "status": self.template_default("status", "error"),
                                  "raise": now, "send": now})
            if replace:
                self.batch_items = new_items
            else:
                self.batch_items.extend(new_items)
            self.update_batch_table()
            self.batch_status_combo.setCurrentText("error")
            self.update_xml_preview()

    def apply_time_offset(self):
        try:
            off = float(self.offset_edit.text())
        except Exception:
            QMessageBox.warning(self, "错误", "请输入有效数字")
            return
        future = datetime.now() + timedelta(seconds=off)
        nt = future.strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        for item in self.batch_items:
            item["raise"] = nt
            item["send"] = nt
        self.update_batch_table()
        self.update_xml_preview()

    # ================== 报文生成 ==================
    def get_extra_values(self):
        return {fid: self.widget_value(w) for fid, w in self.extra_widgets.items()}

    def get_single_values(self):
        vals = {}
        for f in (self.model.fields if self.model else []):
            vals[f.fid] = f.default
        vals.update(self.get_extra_values())
        for fid, w in self.single_widgets.items():
            vals[fid] = self.widget_value(w)
        return vals

    def get_batch_values(self, item):
        vals = {}
        for f in (self.model.fields if self.model else []):
            vals[f.fid] = f.default
        vals.update(self.get_extra_values())
        for f in (self.model.fields if self.model else []):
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
        if self.mode_tabs.currentIndex() == 0:
            xml = self.get_single_xml()
        else:
            xmls = self.get_batch_xmls()
            xml = "\n------\n".join(xmls) if xmls else "批量列表为空"
        self.xml_preview.setPlainText(xml)

    # ================== 后台发送控制 ==================
    def send_tcp(self):
        if self.mode_tabs.currentIndex() == 0:
            xml = self.get_single_xml()
            if not xml:
                QMessageBox.warning(self, "提示", "无报文")
                return
            xml_list = [xml]
        else:
            xmls = self.get_batch_xmls()
            if not xmls:
                QMessageBox.warning(self, "提示", "无报文")
                return
            xml_list = [xmls[0]]
        self._start_send_thread(xml_list)

    def batch_send_tcp(self):
        if self.mode_tabs.currentIndex() == 0:
            return
        xml_list = self.get_batch_xmls()
        if not xml_list:
            return
        self._start_send_thread(xml_list)

    def _start_send_thread(self, xml_list):
        ip = self.ip_edit.text().strip()
        try:
            port = int(self.port_edit.text().strip())
        except Exception:
            QMessageBox.warning(self, "错误", "端口必须为数字")
            return

        self.btn_send_single.setEnabled(False)
        self.btn_batch_send.setEnabled(False)
        self.status_label.setText("正在发送...")

        self.worker = SendWorker(ip, port, xml_list)
        self.worker.progress.connect(self.on_send_progress)
        self.worker.result.connect(self.on_send_result)
        self.worker.finished.connect(self.on_send_finished)
        self.worker.start()

    def on_send_progress(self, current, total):
        self.status_label.setText(f"发送 {current}/{total}...")

    def on_send_result(self, success, msg):
        self.add_history("发送", msg)

    def on_send_finished(self):
        self.btn_send_single.setEnabled(True)
        self.btn_batch_send.setEnabled(True)
        self.status_label.setText("就绪")
        if self.worker and self.worker.error_msg:
            QMessageBox.warning(self, "连接失败",
                                f"无法连接到 {self.worker.ip}:{self.worker.port}\n{self.worker.error_msg}")

    # ================== 其他工具方法 ==================
    def add_history(self, target, msg):
        self.history_text.append(f"[{datetime.now().strftime('%H:%M:%S')}] {target} - {msg}")

    def clear_history(self):
        self.history_text.clear()

    def copy_xml(self):
        QApplication.clipboard().setText(self.xml_preview.toPlainText())

    def on_mode_changed(self, idx):
        self.stacked_panels.setCurrentIndex(idx)
        self.btn_send_single.setVisible(idx == 0)
        self.btn_batch_send.setVisible(idx == 1)
        self.update_xml_preview()


# ==================== 导入对话框（保留 INI 文件读取） ====================
class ImportDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("批量导入")
        self.resize(500, 450)
        layout = QVBoxLayout(self)

        layout.addWidget(QLabel("支持 INI 文件导入，或手动粘贴内容：\n[轨道区段\\1] → TRACKSECTION\n[计数磁头\\1] → COUNTINGHEAD"))

        btn_open = QPushButton("📂 打开 INI 文件")
        btn_open.clicked.connect(self.open_ini_file)
        layout.addWidget(btn_open)

        self.text_edit = QTextEdit()
        layout.addWidget(self.text_edit)

        h1 = QHBoxLayout()
        h1.addWidget(QLabel("组名:"))
        self.group_mode_combo = QComboBox()
        self.group_mode_combo.addItems(["作为域", "作为前缀", "忽略"])
        h1.addWidget(self.group_mode_combo)
        h1.addStretch()
        layout.addLayout(h1)

        self.auto_match_check = QCheckBox("自动识别类型")
        self.auto_match_check.setChecked(True)
        layout.addWidget(self.auto_match_check)

        self.replace_check = QCheckBox("替换现有列表")
        self.replace_check.setChecked(True)
        layout.addWidget(self.replace_check)

        btn_layout = QHBoxLayout()
        btn_ok = QPushButton("导入")
        btn_ok.clicked.connect(self.accept)
        btn_cancel = QPushButton("取消")
        btn_cancel.clicked.connect(self.reject)
        btn_layout.addWidget(btn_ok)
        btn_layout.addWidget(btn_cancel)
        layout.addLayout(btn_layout)

    def open_ini_file(self):
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择 INI 配置文件", "", "INI 文件 (*.ini);;所有文件 (*)"
        )
        if not file_path:
            return

        try:
            config = configparser.ConfigParser()
            config.optionxform = str
            encodings = ['utf-8', 'gbk', 'gb2312', 'latin-1']
            content = None
            for enc in encodings:
                try:
                    with open(file_path, 'r', encoding=enc) as f:
                        content = f.read()
                    break
                except UnicodeDecodeError:
                    continue
            if content is None:
                QMessageBox.warning(self, "读取失败", "无法识别文件编码")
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

            self.text_edit.setPlainText("\n".join(lines))

        except Exception as e:
            QMessageBox.warning(self, "读取失败", f"无法读取 INI 文件：{e}")

    def get_import_items(self):
        raw = self.text_edit.toPlainText()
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


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle(QStyleFactory.create("Fusion"))
    window = DiagTool()
    window.show()
    sys.exit(app.exec())
