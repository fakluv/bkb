# data_reader.py
import os
import openpyxl
import xlrd


def filter_test_track(devices, keyword="试车线"):
    return [dev for dev in devices if keyword not in dev.get('name', '')]


def _int_or_none(val):
    try:
        return int(float(val))
    except (ValueError, TypeError):
        return None


def _normalize(s):
    """归一化字符串：去空格，全角符号转半角，用于模糊匹配"""
    if not s:
        return ""
    s = str(s)
    s = s.replace('（', '(').replace('）', ')').replace('：', ':').replace('，', ',')
    s = s.replace(' ', '').replace('\u3000', '')
    return s


def _find_sheet_by_keyword(wb, keywords):
    """
    在工作簿中查找第一个名称包含任意关键字的 sheet（不区分大小写）
    返回 sheet 名称，若找不到则返回 None
    """
    if hasattr(wb, 'sheetnames'):  # openpyxl
        for name in wb.sheetnames:
            norm_name = _normalize(name).lower()
            for kw in keywords:
                if _normalize(kw).lower() in norm_name:
                    return name
        return None
    elif hasattr(wb, 'sheet_names'):  # xlrd
        for name in wb.sheet_names():
            norm_name = _normalize(name).lower()
            for kw in keywords:
                if _normalize(kw).lower() in norm_name:
                    return name
        return None


def _find_header_and_columns(sheet, required_columns, header_row_max_scan=20):
    """
    单行表头动态查找（模糊匹配）。
    required_columns: 字典 {输出键: [备选关键字列表]}，例如 {"id": ["编号", "索引编号"]}
    返回 (header_row_idx, col_indices) ，col_indices 为 {输出键: 列索引}
    """
    if hasattr(sheet, 'iter_rows'):  # openpyxl
        max_row = min(sheet.max_row, header_row_max_scan + 1)
        for row_idx in range(1, max_row + 1):
            row = [cell.value for cell in sheet[row_idx]]
            found_all = True
            col_indices = {}
            for key, keywords in required_columns.items():
                col_idx = None
                for kw in keywords:
                    norm_kw = _normalize(kw)
                    for idx, h in enumerate(row):
                        if h and norm_kw in _normalize(h):
                            col_idx = idx
                            break
                    if col_idx is not None:
                        break
                if col_idx is None:
                    found_all = False
                    break
                col_indices[key] = col_idx
            if found_all:
                return row_idx - 1, col_indices
        raise Exception(f"未找到包含全部所需列的表头行")
    else:  # xlrd
        nrows = min(sheet.nrows, header_row_max_scan)
        for row_idx in range(nrows):
            row = [sheet.cell_value(row_idx, col) for col in range(sheet.ncols)]
            found_all = True
            col_indices = {}
            for key, keywords in required_columns.items():
                col_idx = None
                for kw in keywords:
                    norm_kw = _normalize(kw)
                    for idx, h in enumerate(row):
                        if h and norm_kw in _normalize(h):
                            col_idx = idx
                            break
                    if col_idx is not None:
                        break
                if col_idx is None:
                    found_all = False
                    break
                col_indices[key] = col_idx
            if found_all:
                return row_idx, col_indices
        raise Exception(f"未找到包含全部所需列的表头行")


def _read_excel_table_dynamic(file_path, sheet_name, column_map, header_row_max_scan=20, filter_func=None):
    """
    通用表格读取器（单行表头，模糊匹配）
    sheet_name: 实际工作表名
    column_map: {输出键: [备选关键字列表]}  例如 {"inner_id": ["编号", "索引编号"], "name": ["名称"]}
    """
    ext = os.path.splitext(file_path)[1].lower()
    rows = []
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
            if sheet_name not in wb.sheetnames:
                raise Exception(f"文件中没有名为 '{sheet_name}' 的子表")
            sheet = wb[sheet_name]
            header_row_idx, col_indices = _find_header_and_columns(sheet, column_map, header_row_max_scan)
            for row in sheet.iter_rows(min_row=header_row_idx + 2, values_only=True):
                record = {}
                for key in column_map:
                    idx = col_indices[key]
                    val = row[idx] if idx < len(row) else None
                    record[key] = val
                if all(v is None or v == '' for v in record.values()):
                    continue
                if filter_func and not filter_func(record):
                    continue
                rows.append(record)
        elif ext == '.xls':
            wb = xlrd.open_workbook(file_path)
            if sheet_name not in wb.sheet_names():
                raise Exception(f"文件中没有名为 '{sheet_name}' 的子表")
            sheet = wb.sheet_by_name(sheet_name)
            header_row_idx, col_indices = _find_header_and_columns(sheet, column_map, header_row_max_scan)
            for row_idx in range(header_row_idx + 1, sheet.nrows):
                record = {}
                for key in column_map:
                    idx = col_indices[key]
                    val = sheet.cell_value(row_idx, idx) if idx < sheet.ncols else None
                    record[key] = val
                if all(v is None or v == '' for v in record.values()):
                    continue
                if filter_func and not filter_func(record):
                    continue
                rows.append(record)
        else:
            raise Exception("不支持的文件格式")
    except Exception as e:
        raise Exception(f"读取工作表 '{sheet_name}' 失败: {str(e)}")
    return rows


def _find_header_columns_multirow(sheet, required_columns, max_header_rows=3, max_scan_rows=20):
    """
    多行表头查找（设备表专用，精确包含匹配）。
    required_columns: 字符串列表，例如 ["InnerId", "Equipment", "BelongsTo"]
    """
    if hasattr(sheet, 'iter_rows'):
        max_row = min(sheet.max_row, max_scan_rows + 1)
        for end_row in range(max_header_rows - 1, max_row):
            start_row = max(0, end_row - max_header_rows + 1)
            cells = []
            for r in range(start_row + 1, end_row + 2):
                for c, cell in enumerate(sheet[r]):
                    if cell.value is not None:
                        cells.append((str(cell.value), r - 1, c))
            found_all = True
            col_map = {}
            for req in required_columns:
                found = False
                for val, abs_row, col in cells:
                    if req in val:
                        col_map[req] = (abs_row - end_row, col)
                        found = True
                        break
                if not found:
                    found_all = False
                    break
            if found_all:
                return end_row, col_map
        raise Exception(f"未能在前{max_scan_rows}行内找到包含所有列 {required_columns} 的表头区域")
    else:  # xlrd
        nrows = min(sheet.nrows, max_scan_rows)
        for end_row in range(max_header_rows - 1, nrows):
            start_row = max(0, end_row - max_header_rows + 1)
            cells = []
            for r in range(start_row, end_row + 1):
                for c in range(sheet.ncols):
                    val = sheet.cell_value(r, c)
                    if val:
                        cells.append((str(val), r, c))
            found_all = True
            col_map = {}
            for req in required_columns:
                found = False
                for val, abs_row, col in cells:
                    if req in val:
                        col_map[req] = (abs_row - end_row, col)
                        found = True
                        break
                if not found:
                    found_all = False
                    break
            if found_all:
                return end_row, col_map
        raise Exception(f"未能在前{max_scan_rows}行内找到包含所有列 {required_columns} 的表头区域")


# --------------------- 具体表读取函数 ---------------------
def read_ats_device_table(file_path):
    """设备表读取（多行表头，精确匹配，保持不变）"""
    ext = os.path.splitext(file_path)[1].lower()
    devices = []
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
            if "AtsDevice" not in wb.sheetnames:
                raise Exception("文件中没有名为 'AtsDevice' 的子表")
            sheet = wb["AtsDevice"]
            required = ["InnerId", "Equipment", "BelongsTo"]
            header_end_row, col_map = _find_header_columns_multirow(sheet, required, max_header_rows=3)
            for row in sheet.iter_rows(min_row=header_end_row + 2, values_only=True):
                record = {}
                for key, (row_off, col_idx) in col_map.items():
                    val = row[col_idx] if col_idx < len(row) else None
                    record[key] = val
                if all(v is None or v == '' for v in record.values()):
                    continue
                devices.append(record)
        elif ext == '.xls':
            wb = xlrd.open_workbook(file_path)
            if "AtsDevice" not in wb.sheet_names():
                raise Exception("文件中没有名为 'AtsDevice' 的子表")
            sheet = wb.sheet_by_name("AtsDevice")
            required = ["InnerId", "Equipment", "BelongsTo"]
            header_end_row, col_map = _find_header_columns_multirow(sheet, required, max_header_rows=3)
            for row_idx in range(header_end_row + 1, sheet.nrows):
                record = {}
                for key, (row_off, col_idx) in col_map.items():
                    val = sheet.cell_value(row_idx, col_idx) if col_idx < sheet.ncols else None
                    record[key] = val
                if all(v is None or v == '' for v in record.values()):
                    continue
                devices.append(record)
        else:
            raise Exception("不支持的文件格式")
        result = []
        for r in devices:
            dev_id = _int_or_none(r.get('InnerId'))
            if dev_id is None:
                continue
            result.append({
                'inner_id': dev_id,
                'name': str(r.get('Equipment', '')),
                'site': str(r.get('BelongsTo', ''))
            })
        return result
    except Exception as e:
        raise Exception(f"读取 AtsDevice 表失败: {str(e)}")


def read_platform_table(file_path):
    """站台表，模糊匹配表名和列名"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        # 查找实际工作表名
        actual_name = _find_sheet_by_keyword(wb, ["站台", "平台"])  # 支持“站台表”“站台数据”等
        if actual_name is None:
            raise Exception("未找到站台相关表")
        # 定义列映射：编号、名称
        column_map = {
            "inner_id": ["编号", "索引编号"],
            "name": ["站台名称", "名称","站台"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_name, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('inner_id'))
            if dev_id is None: continue
            devices.append({
                'inner_id': dev_id,
                'name': str(r.get('name', '')),
                'site': "站台"
            })
        return devices
    except Exception as e:
        raise Exception(f"读取站台表失败: {str(e)}")


def read_generic_device_table(file_path, sheet_name, index_col_name, name_col_name, site_col_name):
    """
    通用设备表读取（CI/ZC/DSU等），支持模糊工作表名和列名。
    注意：sheet_name 参数作为工作表关键字，可能不是精确的表名。
    """
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        # 用传入的 sheet_name 作为关键字查找实际工作表
        actual_sheet = _find_sheet_by_keyword(wb, [sheet_name])
        if actual_sheet is None:
            raise Exception(f"未找到包含 '{sheet_name}' 的工作表")
        # 列映射：使用传入的列名作为关键字（它们可能是完整名称，如“CI设备编号”，我们将其作为关键字列表中的一个元素）
        column_map = {
            "inner_id": [index_col_name, "编号", "索引编号"],
            "name": [name_col_name, "名称","站台"],
            "site": [site_col_name, "集中区名称", "站名称", "设备位置","站台"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_sheet, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('inner_id'))
            if dev_id is None: continue
            devices.append({
                'inner_id': dev_id,
                'name': str(r.get('name', '')),
                'site': str(r.get('site', '')) if r.get('site') else "未知站点"
            })
        return devices
    except Exception as e:
        raise Exception(f"读取工作表失败: {str(e)}")


def read_excel_data_perf(file_path, sheet_name='AtsDevice', header_row=2):
    """性能设备数据，备用（主流程已不再调用，但保留兼容）"""
    # 此处与 read_ats_device_table 逻辑一致，直接调用它并转换格式
    try:
        devs = read_ats_device_table(file_path)
        return [{'id': d['inner_id'], 'name': d['name'], 'station': d['site']} for d in devs]
    except Exception as e:
        raise Exception(f"读取性能设备数据失败: {e}")


def read_signal_table(file_path):
    """信号机表"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        actual_name = _find_sheet_by_keyword(wb, ["信号机", "信号","信号机表"])
        if actual_name is None:
            raise Exception("未找到信号机相关表")
        column_map = {
            "signal_id": ["编号", "索引编号"],
            "name": ["信号机名称", "名称","信号机"],
            "station": ["所属集中站", "集中站", "车站","所属集中区"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_name, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('signal_id'))
            if dev_id is None: continue
            devices.append({
                'signal_id': dev_id,
                'name': str(r.get('name', '')),
                'station': str(r.get('station', ''))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取信号机表失败: {str(e)}")


def read_logic_section_table(file_path):
    """逻辑区段表"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        actual_name = _find_sheet_by_keyword(wb, ["逻辑区段"])
        if actual_name is None:
            raise Exception("未找到逻辑区段相关表")
        column_map = {
            "section_id": ["编号", "索引编号"],
            "name": ["逻辑区段名称", "名称"],
            "station": ["所属集中站", "集中站", "车站","所属集中区"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_name, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('section_id'))
            if dev_id is None: continue
            devices.append({
                'section_id': dev_id,
                'name': str(r.get('name', '')),
                'station': str(r.get('station', ''))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取逻辑区段表失败: {str(e)}")


def read_switch_table(file_path):
    """道岔表"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        actual_name = _find_sheet_by_keyword(wb, ["道岔"])
        if actual_name is None:
            raise Exception("未找到道岔相关表")
        column_map = {
            "switch_id": ["编号", "索引编号"],
            "name": ["道岔名称", "名称"],
            "station": ["所属集中站", "集中站", "车站","所属集中区"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_name, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('switch_id'))
            if dev_id is None: continue
            devices.append({
                'switch_id': dev_id,
                'name': str(r.get('name', '')),
                'station': str(r.get('station', ''))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取道岔表失败: {str(e)}")


def read_psd_table(file_path):
    """屏蔽门表，兼容多种表头和表名"""
    ext = os.path.splitext(file_path)[1].lower()
    devices = []
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        actual_name = _find_sheet_by_keyword(wb, ["屏蔽门", "PSD"])
        if actual_name is None:
            raise Exception("未找到屏蔽门相关表")
        # 读取实际表
        if ext == '.xlsx':
            sheet = wb[actual_name]
            header_row_idx = None
            col_id = col_station = col_name = None
            for row_idx in range(1, min(sheet.max_row, 20) + 1):
                row = [cell.value for cell in sheet[row_idx]]
                for i, h in enumerate(row):
                    if h is None: continue
                    norm_h = _normalize(h)
                    # 优先匹配“索引编号”，再匹配“编号”
                    if '索引编号' in norm_h:
                        col_id = i
                    elif '编号' in norm_h and col_id is None:
                        col_id = i
                    elif '站台' in norm_h or '车站' in norm_h:
                        col_station = i
                    elif '名称' in norm_h:
                        col_name = i
                if col_id is not None:
                    header_row_idx = row_idx - 1
                    break
            if header_row_idx is None:
                raise Exception("未找到包含编号的表头行")
            for row in sheet.iter_rows(min_row=header_row_idx + 2, values_only=True):
                idx_val = row[col_id] if col_id < len(row) else None
                if idx_val is None: continue
                dev_id = _int_or_none(idx_val)
                if dev_id is None: continue
                station = row[col_station] if col_station is not None and len(row) > col_station else ""
                name = row[col_name] if col_name is not None and len(row) > col_name else None
                devices.append({
                    'psd_id': dev_id,
                    'station': str(station) if station else "",
                    'name': str(name) if name else None
                })
        else:  # xlrd
            sheet = wb.sheet_by_name(actual_name)
            header_row_idx = None
            col_id = col_station = col_name = None
            for row_idx in range(min(sheet.nrows, 20)):
                row = [sheet.cell_value(row_idx, col) for col in range(sheet.ncols)]
                for i, h in enumerate(row):
                    if not h: continue
                    norm_h = _normalize(h)
                    if '索引编号' in norm_h:
                        col_id = i
                    elif '编号' in norm_h and col_id is None:
                        col_id = i
                    elif '站台' in norm_h or '车站' in norm_h:
                        col_station = i
                    elif '名称' in norm_h:
                        col_name = i
                if col_id is not None:
                    header_row_idx = row_idx
                    break
            if header_row_idx is None:
                raise Exception("未找到包含编号的表头行")
            for row_idx in range(header_row_idx + 1, sheet.nrows):
                row = [sheet.cell_value(row_idx, col) for col in range(sheet.ncols)]
                idx_val = row[col_id] if col_id < len(row) else None
                if not idx_val: continue
                dev_id = _int_or_none(idx_val)
                if dev_id is None: continue
                station = row[col_station] if col_station is not None and len(row) > col_station else ""
                name = row[col_name] if col_name is not None and len(row) > col_name else None
                devices.append({
                    'psd_id': dev_id,
                    'station': str(station) if station else "",
                    'name': str(name) if name else None
                })
    except Exception as e:
        raise Exception(f"读取屏蔽门表失败: {str(e)}")
    return devices


def read_emergency_brake_table(file_path):
    """紧急停车按钮表，模糊表名和列名"""
    ext = os.path.splitext(file_path)[1].lower()
    try:
        if ext == '.xlsx':
            wb = openpyxl.load_workbook(file_path, data_only=True)
        else:
            wb = xlrd.open_workbook(file_path)
        actual_name = _find_sheet_by_keyword(wb, ["紧急停车", "急停", "EB"])
        if actual_name is None:
            raise Exception("未找到紧急停车按钮相关表")
        column_map = {
            "eb_id": ["编号", "索引编号"],
            "station": ["所属站台", "站台", "车站"]
        }
        raw = _read_excel_table_dynamic(file_path, actual_name, column_map)
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('eb_id'))
            if dev_id is None: continue
            devices.append({
                'eb_id': dev_id,
                'station': str(r.get('station', ''))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取紧急停车按钮表失败: {str(e)}")