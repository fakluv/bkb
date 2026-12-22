# data_reader.py
import os
import re
import openpyxl
import xlrd


def filter_test_track(devices, keyword="试车线"):
    return [dev for dev in devices if keyword not in dev.get('name', '')]


# ============================================================
# 基础工具：工作簿缓存 / 单元格 / 表头匹配
# ============================================================
_SHEET_CACHE = {}
_CACHE_ORDER = []
_CACHE_MAX = 6


def list_sheet_names(file_path):
    """返回工作簿的所有 sheet 名称（带缓存）。"""
    return list(_load_sheets(file_path).keys())


def _load_sheets(file_path):
    """读取整个工作簿为 {sheet名: [[cell,...], ...]}，按 路径+mtime+size 缓存。"""
    ap = os.path.abspath(file_path)
    try:
        st = os.stat(ap)
        key = (ap, st.st_mtime_ns, st.st_size)
    except OSError:
        key = (ap, 0, 0)
    if key in _SHEET_CACHE:
        return _SHEET_CACHE[key]

    ext = os.path.splitext(ap)[1].lower()
    sheets = {}
    if ext == '.xlsx':
        wb = openpyxl.load_workbook(ap, read_only=True, data_only=True)
        try:
            for name in wb.sheetnames:
                ws = wb[name]
                rows = []
                for row in ws.iter_rows(values_only=True):
                    rows.append(list(row))
                sheets[name] = rows
        finally:
            wb.close()
    elif ext == '.xls':
        wb = xlrd.open_workbook(ap)
        for name in wb.sheet_names():
            sh = wb.sheet_by_name(name)
            rows = []
            for r in range(sh.nrows):
                rows.append([sh.cell_value(r, c) for c in range(sh.ncols)])
            sheets[name] = rows
    else:
        raise Exception("不支持的文件格式")

    _SHEET_CACHE[key] = sheets
    _CACHE_ORDER.append(key)
    while len(_CACHE_ORDER) > _CACHE_MAX:
        old = _CACHE_ORDER.pop(0)
        _SHEET_CACHE.pop(old, None)
    return sheets


def _normalize(s):
    """归一化字符串：去空格，全角符号转半角，用于模糊匹配"""
    if s is None:
        return ""
    s = str(s)
    s = s.replace('（', '(').replace('）', ')').replace('：', ':').replace('，', ',')
    s = s.replace(' ', '').replace('\u3000', '')
    return s


def _cell_str(v):
    """单元格 -> 去空格字符串；整数值浮点去掉 .0"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return str(v)
    if isinstance(v, float):
        if v.is_integer():
            return str(int(v))
        return str(v)
    return str(v).strip()


def _int_or_none(val):
    """尽量把单元格转成整数，支持 1.0 / '1' / '0x3c01'。"""
    if val is None or val == '' or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        return int(val) if val.is_integer() else None
    s = str(val).strip()
    if not s:
        return None
    if re.match(r'^0[xX][0-9A-Fa-f]+$', s):
        try:
            return int(s, 16)
        except ValueError:
            return None
    try:
        f = float(s)
        if f.is_integer():
            return int(f)
    except (ValueError, TypeError):
        pass
    return None


def _parse_interlock_id(val):
    """联锁ID解析：0x3c01 -> 1（去掉 0x3c 前缀只取低字节），普通数字保持不变。"""
    i = _int_or_none(val)
    if i is None:
        return None
    if i > 0xFF and (i & 0xFF00) == 0x3C00:
        i &= 0xFF
    elif i > 0xFFFF:
        i &= 0xFFFF
    return i


def _norm_key(v):
    """停车区域/站台编号等键归一化：1.0 -> '1'"""
    s = _cell_str(v).strip()
    if re.match(r'^-?\d+\.0+$', s):
        s = s.split('.')[0]
    return s


def _find_col(headers, candidates):
    """在表头中查找列。
    candidates: [关键字 或 (关键字, [排除子串...]), ...]
    先按候选顺序做全等匹配，再做包含匹配（带排除子串）。
    """
    norm = [_normalize(h).lower() for h in headers]

    def _split(c):
        if isinstance(c, (tuple, list)):
            kw = c[0]
            exs = c[1] if len(c) > 1 and c[1] else ()
        else:
            kw, exs = c, ()
        return _normalize(kw).lower(), [_normalize(x).lower() for x in exs]

    # 1) 全等匹配
    for cand in candidates:
        nk, _ = _split(cand)
        if not nk:
            continue
        for i, h in enumerate(norm):
            if h == nk:
                return i

    # 2) 包含匹配
    for cand in candidates:
        nk, exs = _split(cand)
        if not nk:
            continue
        for i, h in enumerate(norm):
            if nk in h and not any(ex in h for ex in exs):
                return i
    return None


def _find_header_row(rows, specs, max_scan=20):
    """在前 max_scan 行内找表头行。
    specs: {key: {'cols': [...], 'required': bool}}
    返回 (row_idx, {key: col_idx}, headers) 或 None
    """
    for r in range(min(len(rows), max_scan)):
        headers = rows[r] if rows[r] is not None else []
        if not any(_cell_str(h) for h in headers):
            continue
        cols = {}
        matched = 0
        for key, spec in specs.items():
            c = _find_col(headers, spec['cols'])
            if c is not None:
                cols[key] = c
                matched += 1
        has_id = 'id' in cols
        if not has_id and matched < 2:
            continue
        if any(spec.get('required') and key not in cols
               for key, spec in specs.items() if key != 'id'):
            continue
        if not has_id:
            cols['id'] = 0
        return r, cols, headers
    return None


def _ordered_sheet_names(sheets, exact_names=(), keywords=(), exclude_keywords=()):
    names = list(sheets.keys())
    ordered = []
    for ex in exact_names:
        ne = _normalize(ex).lower()
        for n in names:
            if _normalize(n).lower() == ne and n not in ordered:
                ordered.append(n)
    for kw in keywords:
        nk = _normalize(kw).lower()
        for n in names:
            if nk and nk in _normalize(n).lower() and n not in ordered:
                ordered.append(n)
    for n in list(ordered):
        nl = _normalize(n).lower()
        if any(_normalize(x).lower() in nl for x in exclude_keywords):
            ordered.remove(n)
    return ordered


def _parse_sheet_records(rows, specs, max_scan=20):
    """解析 sheet 数据行为 [{key: value}]，返回 (records, headers) 或 None"""
    found = _find_header_row(rows, specs, max_scan)
    if found is None:
        return None
    hdr_idx, cols, headers = found
    records = []
    for row in rows[hdr_idx + 1:]:
        if row is None or not any(_cell_str(v) for v in row):
            continue
        rec = {}
        for key, c in cols.items():
            rec[key] = row[c] if c < len(row) else None
        records.append(rec)
    return records, headers


def _parse_sheet_raw(rows, specs, max_scan=20):
    """解析 sheet 为 (cols, headers, data_rows原始列表) 或 None"""
    found = _find_header_row(rows, specs, max_scan)
    if found is None:
        return None
    hdr_idx, cols, headers = found
    data_rows = []
    for row in rows[hdr_idx + 1:]:
        if row is None or not any(_cell_str(v) for v in row):
            continue
        data_rows.append(row)
    return cols, headers, data_rows


def _read_first_valid_records(file_path, exact_names, keywords, exclude_keywords, specs):
    """按候选顺序找第一个能解析出表头的 sheet，返回 (sheet_name, records, headers) 或 None"""
    sheets = _load_sheets(file_path)
    for name in _ordered_sheet_names(sheets, exact_names, keywords, exclude_keywords):
        parsed = _parse_sheet_records(sheets[name], specs)
        if parsed is not None:
            return name, parsed[0], parsed[1]
    return None


def _read_first_valid_raw(file_path, exact_names, keywords, exclude_keywords, specs):
    """按候选顺序找第一个能解析出表头的 sheet，返回 (sheet_name, cols, headers, data_rows) 或 None"""
    sheets = _load_sheets(file_path)
    for name in _ordered_sheet_names(sheets, exact_names, keywords, exclude_keywords):
        parsed = _parse_sheet_raw(sheets[name], specs)
        if parsed is not None:
            return name, parsed[0], parsed[1], parsed[2]
    return None


# ============================================================
# 设备表 / CI_ZC_DSU
# ============================================================
def _find_header_columns_multirow(rows, column_specs, max_header_rows=3, max_scan_rows=20):
    """多行表头查找（设备表专用）。
    column_specs: {key: {'aliases': [..], 'required': bool}}
    返回 (header_end_row_idx, {key: (row_off, col_idx)})
    """
    nrows = min(len(rows), max_scan_rows)
    for end_row in range(max_header_rows - 1, nrows):
        start_row = max(0, end_row - max_header_rows + 1)
        cells = []
        for r in range(start_row, end_row + 1):
            row = rows[r] if rows[r] is not None else []
            for c, val in enumerate(row):
                if val is not None and _cell_str(val) != '':
                    cells.append((_cell_str(val), r, c))
        found_all = True
        col_map = {}
        for key, spec in column_specs.items():
            aliases = [a.lower() for a in spec.get('aliases', [])]
            found = False
            for val, abs_row, col in cells:
                vl = val.lower()
                if any(a in vl for a in aliases):
                    col_map[key] = (abs_row - end_row, col)
                    found = True
                    break
            if not found:
                if spec.get('required'):
                    found_all = False
                    break
        if found_all:
            return end_row, col_map
    raise Exception(f"未能在前{max_scan_rows}行内找到设备表表头区域")


def _find_ats_sheet(sheets):
    for n in sheets:
        if _normalize(n).lower() == 'atsdevice':
            return n
    for n in sheets:
        if 'atsdevice' in _normalize(n).lower():
            return n
    return None


def read_ats_device_table(file_path):
    """设备表读取（多行表头，要求 InnerId / Equipment，BelongsTo 可选）"""
    try:
        sheets = _load_sheets(file_path)
        sheet_name = _find_ats_sheet(sheets)
        if sheet_name is None:
            raise Exception("文件中没有名为 'AtsDevice' 的子表")
        rows = sheets[sheet_name]

        has_belongs = False
        for r in range(min(len(rows), 6)):
            row = rows[r] or []
            if any('belongsto' in _cell_str(v).lower() for v in row):
                has_belongs = True
                break
        column_specs = {
            'InnerId': {'aliases': ['InnerId'], 'required': True},
            'Equipment': {'aliases': ['Equipment', 'QCLuipment', '设备名称'], 'required': True},
        }
        if has_belongs:
            column_specs['BelongsTo'] = {'aliases': ['BelongsTo'], 'required': False}
        header_end_row, col_map = _find_header_columns_multirow(rows, column_specs, max_header_rows=3)

        def _get(row, key):
            if key not in col_map:
                return None
            _, col_idx = col_map[key]
            return row[col_idx] if col_idx < len(row) else None

        result = []
        for row in rows[header_end_row + 1:]:
            if row is None:
                continue
            record = {k: _get(row, k) for k in col_map}
            if all(v is None or v == '' for v in record.values()):
                continue
            dev_id = _int_or_none(record.get('InnerId'))
            if dev_id is None:
                continue
            result.append({
                'inner_id': dev_id,
                'name': _cell_str(record.get('Equipment')),
                'site': _cell_str(record.get('BelongsTo'))
            })
        return result
    except Exception as e:
        raise Exception(f"读取 AtsDevice 表失败: {str(e)}")


def read_generic_device_table(file_path, sheet_name, index_col_name, name_col_name, site_col_name):
    """通用设备表读取（CI/ZC/DSU等）；缺表返回空列表。"""
    specs = {
        'id': {'cols': [f"{sheet_name}索引编号", index_col_name, "索引编号", "编号"], 'required': True},
        'name': {'cols': [name_col_name, "设备名称", "名称"]},
        'site': {'cols': [site_col_name, "集中区名称", "站名称", "车站名称", "设备位置", "集中区", "车站"]},
    }
    try:
        res = _read_first_valid_records(
            file_path,
            exact_names=[f"{sheet_name}设备编号", f"{sheet_name}设备ID", f"{sheet_name}设备"],
            keywords=[sheet_name],
            exclude_keywords=[],
            specs=specs
        )
        if res is None:
            return []
        _, raw, _ = res
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('id'))
            if dev_id is None:
                continue
            site = _cell_str(r.get('site'))
            devices.append({
                'inner_id': dev_id,
                'name': _cell_str(r.get('name')),
                'site': site if site else "未知站点"
            })
        return devices
    except Exception as e:
        raise Exception(f"读取工作表失败: {str(e)}")


def read_excel_data_perf(file_path, sheet_name='AtsDevice', header_row=2):
    """性能设备数据（兼容保留）"""
    try:
        devs = read_ats_device_table(file_path)
        return [{'id': d['inner_id'], 'name': d['name'], 'station': d['site']} for d in devs]
    except Exception as e:
        raise Exception(f"读取性能设备数据失败: {e}")


# ============================================================
# 站台表 / 站场设备表 / 屏蔽门 / 急停
# ============================================================
_STATION_SPECS_COLS = [
    ("所属车站名称", None),
    ("所属车站", None),
    ("所属集中区", None),
    ("车站名称", None),
    ("集中区名称", None),
    ("车站", ("编号",)),
    ("集中区", None),
    ("所属站台", ("编号",)),
    ("站台", ("编号", "中心", "公里", "link", "区段")),
]


_STATION_TAIL_AFFIXES = (
    '上行站台', '下行站台', '上行屏蔽门', '下行屏蔽门', '屏蔽门', '站台门', '站台', '上行', '下行',
)


def _clean_station_value(v):
    """去掉站名末尾的站台/屏蔽门/行别等修饰，如“红山站上行站台” / “坪山广场站上行屏蔽门” -> 站名。"""
    s = _cell_str(v)
    changed = True
    while s and changed:
        changed = False
        for suf in _STATION_TAIL_AFFIXES:
            if s.endswith(suf) and len(s) > len(suf):
                s = s[:-len(suf)].strip()
                changed = True
                break
    return s


def _looks_like_station(v):
    s = _clean_station_value(v)
    if not s:
        return False
    return (s.endswith('站') or s.endswith('集中区') or s.endswith('车辆段') or s.endswith('试车线')
            or s.endswith('控制中心') or s.endswith('停车场') or s.endswith('折返线') or s.endswith('存车线'))


def _looks_like_platform(v):
    s = _cell_str(v)
    return bool(s) and ('站台' in s or s.endswith('门'))


def _find_col_by_values(data_rows, ncols, predicate, exclude_cols):
    best, best_ratio = None, 0.0
    for c in range(ncols):
        if c in exclude_cols:
            continue
        vals = [_cell_str(r[c]) for r in data_rows if c < len(r)]
        nonempty = [v for v in vals if v]
        if not nonempty:
            continue
        ratio = sum(1 for v in nonempty if predicate(v)) / len(nonempty)
        if ratio > best_ratio:
            best_ratio, best = ratio, c
    return best if best_ratio >= 0.5 else None


def _resolve_station_col(station_col, name_col, data_rows, cols):
    """处理站名列表头/数据错位：
    - 表头标“所属车站”但数据实际是站台名（含“站台”），若旁边存在真正的站名列则切换；
    - 站名列缺失时按数据特征（以“站”结尾）或站台名兜底。
    返回 (station_col, platform_col)
    """
    ncols = 0
    for r in data_rows:
        if len(r) > ncols:
            ncols = len(r)
    for c in cols.values():
        if c is not None and c + 1 > ncols:
            ncols = c + 1
    exclude = {c for c in (cols.get('id'), cols.get('parking'), cols.get('platform_id'), name_col)
               if c is not None}

    if station_col is not None:
        vals = [_cell_str(r[station_col]) for r in data_rows if station_col < len(r)]
        nonempty = [v for v in vals if v]
        platform_like = bool(nonempty) and (sum(1 for v in nonempty if '站台' in v) / len(nonempty) > 0.5)
        if not nonempty or platform_like:
            clean = _find_col_by_values(data_rows, ncols, _looks_like_station, exclude)
            if clean is not None and clean != station_col:
                if name_col is None:
                    name_col = station_col
                station_col = clean
            elif not nonempty:
                # 站名列全空：置空，由调用方用停车区域/站台编号补站名
                station_col = None
    else:
        clean = _find_col_by_values(data_rows, ncols, _looks_like_station, exclude)
        station_col = clean
    return station_col, name_col


def _cell(row, col):
    if col is None or row is None or col >= len(row):
        return None
    return row[col]


def _build_platform_lookups(file_path):
    """基于站台表建立 站台编号/停车区域编号 -> 站台信息 的映射。"""
    by_id, by_parking = {}, {}
    try:
        plats = read_platform_table(file_path)
    except Exception:
        plats = []
    for p in plats:
        if p.get('inner_id') is not None:
            by_id.setdefault(_norm_key(p['inner_id']), p)
        pk = _norm_key(p.get('parking'))
        if pk:
            by_parking.setdefault(pk, p)
    return by_id, by_parking


def read_platform_table(file_path):
    """站台表，模糊匹配表名和列名；缺表返回空列表"""
    specs = {
        'id': {'cols': ["索引编号", "站台ID", "编号"], 'required': True},
        'name': {'cols': ["站台名称", ("站台", ("公里", "编号", "中心", "link", "区段")), "名称"]},
        'station': {'cols': _STATION_SPECS_COLS},
        'parking': {'cols': ["对应停车区域编号", "对应停车区域", "停车区域编号", "停车区域"]},
    }
    try:
        res = _read_first_valid_raw(
            file_path,
            exact_names=["站台表", "站台编号", "站台数据", "站台"],
            keywords=["站台"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, cols, headers, data_rows = res
        station_col, name_col = _resolve_station_col(cols.get('station'), cols.get('name'), data_rows, cols)
        devices = []
        seen = set()
        for row in data_rows:
            dev_id = _int_or_none(_cell(row, cols.get('id')))
            if dev_id is None or dev_id in seen:
                continue
            seen.add(dev_id)
            devices.append({
                'inner_id': dev_id,
                'name': _cell_str(_cell(row, name_col)),
                'site': "站台",
                'station': _clean_station_value(_cell(row, station_col)),
                'parking': _norm_key(_cell(row, cols.get('parking'))),
            })
        return devices
    except Exception as e:
        raise Exception(f"读取站台表失败: {str(e)}")


def read_signal_table(file_path):
    """信号机表"""
    specs = {
        'id': {'cols': ["索引编号", "信号机编号", "编号"], 'required': True},
        'name': {'cols': ["信号机名称", "信号机", "名称"]},
        'station': {'cols': ["所属集中站", "所处集中站", "信号机所属集中站", "所属集中区", "集中站",
                             ("所属车站", ("编号",)), ("车站", ("编号",))]},
    }
    try:
        res = _read_first_valid_records(
            file_path,
            exact_names=["信号机表", "信号机数据", "信号机"],
            keywords=["信号机"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, raw, _ = res
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('id'))
            if dev_id is None:
                continue
            devices.append({
                'signal_id': dev_id,
                'name': _cell_str(r.get('name')),
                'station': _clean_station_value(r.get('station'))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取信号机表失败: {str(e)}")


def read_logic_section_table(file_path):
    """逻辑区段表"""
    specs = {
        'id': {'cols': ["索引编号", "索引序号", "逻辑区段序号", "编号"], 'required': True},
        'name': {'cols': ["逻辑区段名称", "逻辑区段", "名称"]},
        'station': {'cols': ["所属集中站", "所属集中区", "集中站", ("所属车站", ("编号",)), ("车站", ("编号",))]},
    }
    try:
        res = _read_first_valid_records(
            file_path,
            exact_names=["逻辑区段表", "逻辑区段表1", "逻辑区段", "轨道名称"],
            keywords=["逻辑区段", "轨道名称"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, raw, _ = res
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('id'))
            if dev_id is None:
                continue
            devices.append({
                'section_id': dev_id,
                'name': _cell_str(r.get('name')),
                'station': _clean_station_value(r.get('station'))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取逻辑区段表失败: {str(e)}")


def read_switch_table(file_path):
    """道岔表"""
    specs = {
        'id': {'cols': ["索引编号", "序号", "转换标志", "编号"], 'required': True},
        'name': {'cols': ["道岔名称", "名称", "集中区道岔编号", "物理区段名称", "线路编号"]},
        'station': {'cols': ["所属集中站", "所属集中区", "集中站", ("所属车站", ("编号",)), ("车站", ("编号",))]},
    }
    try:
        res = _read_first_valid_records(
            file_path,
            exact_names=["道岔表", "道岔数据", "道岔"],
            keywords=["道岔"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, raw, _ = res
        devices = []
        for r in raw:
            dev_id = _int_or_none(r.get('id'))
            if dev_id is None:
                continue
            devices.append({
                'switch_id': dev_id,
                'name': _cell_str(r.get('name')),
                'station': _clean_station_value(r.get('station'))
            })
        return devices
    except Exception as e:
        raise Exception(f"读取道岔表失败: {str(e)}")


def read_psd_table(file_path):
    """屏蔽门表，兼容多种表头和表名、无表头数据列、通过停车区域关联站台表补站名。"""
    specs = {
        'id': {'cols': ["索引编号", "序号", "编号"], 'required': True},
        'station': {'cols': _STATION_SPECS_COLS},
        'name': {'cols': ["屏蔽门名称", "设备名称", ("所属站台", ("编号",)), "站台名称", "名称"]},
        'parking': {'cols': ["对应停车区域编号", "对应停车区域", "停车区域编号", "停车区域"]},
    }
    try:
        res = _read_first_valid_raw(
            file_path,
            exact_names=["屏蔽门表", "安全屏蔽门表", "屏蔽门"],
            keywords=["屏蔽门", "PSD"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, cols, headers, data_rows = res
        station_col, name_col = _resolve_station_col(cols.get('station'), cols.get('name'), data_rows, cols)
        by_id, by_parking = _build_platform_lookups(file_path)

        devices = []
        seen = set()
        for row in data_rows:
            dev_id = _int_or_none(_cell(row, cols.get('id')))
            if dev_id is None or dev_id in seen:
                continue
            seen.add(dev_id)
            station = _clean_station_value(_cell(row, station_col))
            name = _cell_str(_cell(row, name_col))
            if not station:
                pk = _norm_key(_cell(row, cols.get('parking')))
                info = by_parking.get(pk)
                if info:
                    station = info.get('station') or info.get('name') or ''
            if not station and name:
                # 仍无法确定时用屏蔽门名称兜底（站台名前缀后续仍可匹配联锁）
                station = name
            station = _clean_station_value(station)
            devices.append({
                'psd_id': dev_id,
                'station': station,
                'name': name if name else None
            })
        return devices
    except Exception as e:
        raise Exception(f"读取屏蔽门表失败: {str(e)}")


def read_emergency_brake_table(file_path):
    """紧急停车按钮表，兼容多种表头/无表头站名列/通过站台编号补站名。"""
    specs = {
        'id': {'cols': ["索引编号", "序号", "编号"], 'required': True},
        'station': {'cols': _STATION_SPECS_COLS},
        'name': {'cols': [("所属站台", ("编号",)), "站台名称", "紧急停车按钮名称", "名称"]},
        'platform_id': {'cols': ["所属站台编号", "站台编号"]},
        'parking': {'cols': ["对应停车区域编号", "对应停车区域", "停车区域编号"]},
    }
    try:
        res = _read_first_valid_raw(
            file_path,
            exact_names=["紧急停车按钮表", "紧急停车按钮", "急停按钮"],
            keywords=["紧急停车", "急停"],
            exclude_keywords=["车次窗"],
            specs=specs
        )
        if res is None:
            return []
        _, cols, headers, data_rows = res
        station_col, name_col = _resolve_station_col(cols.get('station'), cols.get('name'), data_rows, cols)
        by_id, by_parking = _build_platform_lookups(file_path)

        devices = []
        seen = set()
        for row in data_rows:
            dev_id = _int_or_none(_cell(row, cols.get('id')))
            if dev_id is None or dev_id in seen:
                continue
            seen.add(dev_id)
            station = _clean_station_value(_cell(row, station_col))
            platform_name = _cell_str(_cell(row, name_col))
            if not station:
                pid = _norm_key(_cell(row, cols.get('platform_id')))
                info = by_id.get(pid) or by_parking.get(pid)
                if info:
                    station = info.get('station') or info.get('name') or ''
            if not station:
                pk = _norm_key(_cell(row, cols.get('parking')))
                info = by_parking.get(pk)
                if info:
                    station = info.get('station') or info.get('name') or ''
            if not station:
                station = platform_name
            station = _clean_station_value(station)
            devices.append({
                'eb_id': dev_id,
                'station': station
            })
        return devices
    except Exception as e:
        raise Exception(f"读取紧急停车按钮表失败: {str(e)}")


# ============================================================
# 联锁ID表 / 站点表
# ============================================================
def _clean_interlock_name(name):
    s = _cell_str(name)
    if not s:
        return ""
    # 去掉 CI_ 前缀
    if s[:3].lower() == 'ci_':
        s = s[3:].strip()
    # 过滤接口机等非集中站条目
    if '接口机' in s:
        return ""
    return s


def read_interlock_table(file_path):
    """读取联锁ID表。
    - sheet 候选：联锁ID表 / 联锁ID / 集中站 / RC（空表自动跳过）
    - ID 列：索引编号 / 序号 / 设备ID / CI的ID ...；0x3c01 取低字节 01
    - 名称列：集中站名称 / 所属车站 / 集中区名称 ...
    返回 [{'interlock_id': int, 'name': str}, ...]，按联锁ID升序。
    """
    specs = {
        'id': {'cols': ["索引编号", "序号", "设备ID", "CI的ID", "CI设备ID", "CI编号", "联锁ID", "编号"],
               'required': True},
        'name': {'cols': ["集中站名称", "集中区名称", "所属车站", "设备名称", "名称", "集中站"]},
    }
    try:
        res = _read_first_valid_records(
            file_path,
            exact_names=["联锁ID表", "联锁ID", "集中站", "RC"],
            keywords=["联锁"],
            exclude_keywords=[],
            specs=specs
        )
        if res is None:
            return []
        _, raw, _ = res
        result = []
        seen_ids = set()
        seen_names = set()
        for r in raw:
            iid = _parse_interlock_id(r.get('id'))
            name = _clean_interlock_name(r.get('name'))
            if iid is None or not name or iid in seen_ids:
                continue
            norm_name = _normalize(name).lower()
            if norm_name in seen_names:
                continue
            seen_ids.add(iid)
            seen_names.add(norm_name)
            result.append({'interlock_id': iid, 'name': name})
        result.sort(key=lambda x: x['interlock_id'])
        return result
    except Exception as e:
        raise Exception(f"读取联锁ID表失败: {str(e)}")


def read_site_table(file_path):
    """读取站点表，建立 自然站(含非集中站) -> 集中站 的归属映射。
    返回 {'station_to_central': {自然站名称: 集中站名称}, 'central_stations': {编号: 集中站名称}}
    """
    try:
        sheets = _load_sheets(file_path)
        central_specs = {
            'id': {'cols': ["集中站编号", "集中集中区编号", "编号"], 'required': True},
            'name': {'cols': ["集中站名称", "集中集中区名称", "名称"], 'required': True},
        }
        natural_specs = {
            'group_id': {'cols': ["归属集中站编号", "归属集中区编号", "集中站编号"], 'required': True},
            'name': {'cols': ["自然站名称", "自然站"], 'required': True},
        }

        central_rows = None
        for n in _ordered_sheet_names(sheets, exact_names=["集中站"], keywords=["集中站"]):
            parsed = _parse_sheet_records(sheets[n], central_specs)
            if parsed is not None:
                central_rows = parsed[0]
                break
        natural_rows = None
        for n in _ordered_sheet_names(sheets, exact_names=["自然站"], keywords=["自然站"]):
            parsed = _parse_sheet_records(sheets[n], natural_specs)
            if parsed is not None:
                natural_rows = parsed[0]
                break

        # sheet 名不规范（如 Sheet1/Sheet2/Sheet3）时按表头内容识别
        def _has_headers(rows, terms):
            for r in rows[:10]:
                joined = '|'.join(_normalize(h).lower() for h in (r or []))
                if any(_normalize(t).lower() in joined for t in terms):
                    return True
            return False

        if central_rows is None:
            for n, rows in sheets.items():
                if _has_headers(rows, ["集中站名称", "集中集中区名称"]) and not _has_headers(rows, ["自然站名称"]):
                    parsed = _parse_sheet_records(rows, central_specs)
                    if parsed is not None:
                        central_rows = parsed[0]
                        break
        if natural_rows is None:
            for n, rows in sheets.items():
                if _has_headers(rows, ["自然站名称"]):
                    parsed = _parse_sheet_records(rows, natural_specs)
                    if parsed is not None:
                        natural_rows = parsed[0]
                        break
        if central_rows is None or natural_rows is None:
            raise Exception("未找到“集中站”或“自然站”工作表")

        central_map = {}
        for r in central_rows:
            cid = _int_or_none(r.get('id'))
            name = _cell_str(r.get('name'))
            if cid is not None and name:
                central_map[cid] = name

        station_to_central = {}
        for r in natural_rows:
            name = _cell_str(r.get('name'))
            gid = _int_or_none(r.get('group_id'))
            if not name or gid is None:
                continue
            central = central_map.get(gid)
            if central:
                station_to_central[name] = central

        return {
            'station_to_central': station_to_central,
            'central_stations': central_map
        }
    except Exception as e:
        raise Exception(f"读取站点表失败: {str(e)}")
