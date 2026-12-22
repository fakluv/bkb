# -*- coding: utf-8 -*-
"""道岔缺口 / 锁舌 设备模拟器（图形界面版）。

采集端（bdms-mss-bd400 的 SWITCHGAP 子系统）作为 TCP 客户端主动连接本程序监听的
地址与端口，本程序按《NB-SY12-9115 BDMS 与道岔缺口监测系统接口说明书 V1.1》
回复回执帧，让"报文 -> 采集解析 -> 落库 -> 后端查询 -> 页面显示"整条链路跑通。

所有 TCP 配置与业务参数均在窗口内由用户填写，配置会记忆在程序同目录的
switch_gap_gui.ini 中，下次打开自动回填。
"""

import argparse
import io
import os
import queue
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

from PIL import Image, ImageDraw, ImageFont

# ----------------------------------------------------------------------------
# 协议常量
# ----------------------------------------------------------------------------
HEADER = b'qknet'
PROTO_CODE = 0x02
FRAME_TYPE_DATA = 0x8F
TAIL = b'\xff\xff\xff\xff'

CMD_REQ_STATUS = 0x26
CMD_HEARTBEAT = 0x0F

CMD_PIC_LIST = 0x32
CMD_PIC_INFO = 0x2A
CMD_VIDEO_LIST = 0x2E
CMD_VIDEO_INFO = 0x2F

POSITION_GAP = 0
POSITION_LOCK = 1

JPEG_SIZE = (640, 480)
VIDEO_SIZE = (320, 240)
VIDEO_SECONDS = 2
VIDEO_FPS = 8

FONT_CANDIDATES = [
    r'C:\Windows\Fonts\msyh.ttc',
    r'C:\Windows\Fonts\msyhbd.ttc',
    r'C:\Windows\Fonts\simhei.ttf',
    r'C:\Windows\Fonts\simsun.ttc',
]


def app_dir():
    """exe 所在目录（源码运行时为脚本目录）。"""
    if getattr(sys, 'frozen', False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def config_path():
    return os.path.join(app_dir(), 'switch_gap_gui.ini')


def _fallback_config_path():
    base = os.environ.get('APPDATA') or tempfile.gettempdir()
    folder = os.path.join(base, 'SwitchGapFakeDevice')
    try:
        os.makedirs(folder, exist_ok=True)
    except OSError:
        pass
    return os.path.join(folder, 'switch_gap_gui.ini')


def load_config():
    """读取上次保存的配置，读不到则返回空字典。"""
    import configparser
    parser = configparser.ConfigParser()
    for path in (config_path(), _fallback_config_path()):
        if os.path.isfile(path):
            try:
                parser.read(path, encoding='utf-8')
                if parser.has_section('config'):
                    return dict(parser.items('config'))
            except Exception:
                continue
    return {}


def save_config(values):
    """保存配置到 exe 同目录；目录不可写时退回 %APPDATA%。"""
    import configparser
    parser = configparser.ConfigParser()
    parser['config'] = {k: str(v) for k, v in values.items()}
    for path in (config_path(), _fallback_config_path()):
        try:
            with open(path, 'w', encoding='utf-8') as handle:
                parser.write(handle)
            return path
        except OSError:
            continue
    return ''


def locate_ffmpeg(explicit='', extra_dirs=()):
    """按优先级查找 ffmpeg.exe：显式路径 -> 程序目录 -> 环境变量 -> PATH -> 常见目录。"""
    candidates = []
    text = (explicit or '').strip().strip('"')
    if text:
        candidates.append(text)
    candidates.append(os.path.join(app_dir(), 'ffmpeg.exe'))
    candidates.append(os.path.join(app_dir(), 'ffmpeg', 'bin', 'ffmpeg.exe'))
    for folder in extra_dirs:
        candidates.append(os.path.join(folder, 'ffmpeg.exe'))
    env_bin = os.environ.get('FFMPEG_BIN')
    if env_bin:
        candidates.append(env_bin.strip().strip('"'))
    which = shutil.which('ffmpeg')
    if which:
        candidates.append(which)
    candidates.extend([
        r'C:\ffmpeg\bin\ffmpeg.exe',
        r'C:\Program Files\ffmpeg\bin\ffmpeg.exe',
        r'C:\Program Files (x86)\ffmpeg\bin\ffmpeg.exe',
        r'D:\Software\Videdown\resources\ffmpeg.exe',
    ])
    for candidate in candidates:
        if candidate and os.path.isfile(candidate):
            return os.path.abspath(candidate)
    return ''


# ----------------------------------------------------------------------------
# 素材生成：JPEG 图片、MP4 视频
# ----------------------------------------------------------------------------
def _load_font(size):
    for path in FONT_CANDIDATES:
        try:
            if os.path.isfile(path):
                return ImageFont.truetype(path, size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size)
    except Exception:
        return ImageFont.load_default()


def build_jpeg(machine_id, position, stamp, picture_type=2):
    """生成一张能一眼区分"缺口 / 锁舌 + 转辙机号 + 动作/过车"的 JPEG。"""
    label = 'LOCK TONGUE' if position == POSITION_LOCK else 'GAP'
    title_cn = '锁舌' if position == POSITION_LOCK else '缺口'
    type_cn = '动作图像' if picture_type == 2 else '过车图像'
    bg = (28, 42, 78) if position == POSITION_LOCK else (18, 56, 38)
    accent = (255, 196, 0) if position == POSITION_LOCK else (120, 230, 160)

    image = Image.new('RGB', JPEG_SIZE, bg)
    draw = ImageDraw.Draw(image)
    draw.rectangle([8, 8, JPEG_SIZE[0] - 9, JPEG_SIZE[1] - 9], outline=accent, width=4)

    font_big = _load_font(64)
    font_mid = _load_font(34)
    font_small = _load_font(26)

    draw.text((36, 40), title_cn, font=font_big, fill=accent)
    draw.text((36, 124), '%s  machine=%s' % (label, machine_id), font=font_mid,
              fill=(255, 255, 255))
    draw.text((36, 176), 'pictureType %s  %s  V1.1 position=%s' % (picture_type, type_cn, position),
              font=font_small, fill=(200, 200, 200))
    draw.text((36, 212), 'stamp=%s' % stamp, font=font_small, fill=(200, 200, 200))

    top = 290
    gap_left = 300
    gap_right = 300 + (60 if position == POSITION_LOCK else 110)
    draw.rectangle([60, top, gap_left, top + 26], fill=(190, 190, 190))
    draw.rectangle([gap_right, top, 580, top + 26], fill=(190, 190, 190))
    draw.line([gap_left, top - 30, gap_left, top + 56], fill=accent, width=3)
    draw.line([gap_right, top - 30, gap_right, top + 56], fill=accent, width=3)
    draw.text(((gap_left + gap_right) // 2 - 20, top + 66), 'GAP',
              font=font_small, fill=accent)

    draw.text((36, 410), 'FAKE DEVICE %s' % time.strftime('%Y-%m-%d %H:%M:%S'),
              font=font_small, fill=(160, 160, 160))

    buffer = io.BytesIO()
    image.save(buffer, format='JPEG', quality=80)
    return buffer.getvalue()


def build_mp4(machine_id, position, work_dir, ffmpeg, video_type=1):
    """用 PIL 逐帧绘制 + ffmpeg(libx264) 编码，生成能被 javacv 解码的 MP4。"""
    out_path = os.path.join(work_dir, 'v_%s_%s_%s.mp4' % (machine_id, position, video_type))
    if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
        with open(out_path, 'rb') as handle:
            return handle.read()

    label = 'LOCK TONGUE' if position == POSITION_LOCK else 'GAP'
    title_cn = '锁舌视频' if position == POSITION_LOCK else '缺口视频'
    type_cn = '动作视频' if video_type == 1 else '过车视频'
    bg = (40, 20, 60) if position == POSITION_LOCK else (10, 40, 60)
    accent = (255, 210, 60) if position == POSITION_LOCK else (90, 220, 255)

    frame_dir = tempfile.mkdtemp(prefix='vframe_', dir=work_dir)
    try:
        font_big = _load_font(30)
        font_small = _load_font(18)
        total = VIDEO_SECONDS * VIDEO_FPS
        for index in range(total):
            image = Image.new('RGB', VIDEO_SIZE, bg)
            draw = ImageDraw.Draw(image)
            draw.rectangle([4, 4, VIDEO_SIZE[0] - 5, VIDEO_SIZE[1] - 5],
                           outline=accent, width=2)
            draw.text((16, 16), title_cn, font=font_big, fill=accent)
            draw.text((16, 58), '%s M%s position=%s' % (label, machine_id, position),
                      font=font_small, fill=(255, 255, 255))
            draw.text((16, 84), 'videoType %s  %s' % (video_type, type_cn),
                      font=font_small, fill=accent)
            cursor = 16 + int((VIDEO_SIZE[0] - 96) * index / max(1, total - 1))
            draw.rectangle([cursor, 130, cursor + 40, 170], fill=accent)
            draw.text((16, 200), 'frame %02d/%02d' % (index + 1, total),
                      font=font_small, fill=(190, 190, 190))
            image.save(os.path.join(frame_dir, 'f%03d.png' % index), format='PNG')

        cmd = [
            ffmpeg, '-y', '-loglevel', 'error',
            '-framerate', str(VIDEO_FPS),
            '-i', os.path.join(frame_dir, 'f%03d.png'),
            '-c:v', 'libx264', '-profile:v', 'baseline', '-level', '3.0',
            '-pix_fmt', 'yuv420p', '-g', str(VIDEO_FPS), '-crf', '28',
            '-movflags', '+faststart',
            out_path,
        ]
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              creationflags=flags)
        if proc.returncode != 0 or not os.path.exists(out_path) or os.path.getsize(out_path) == 0:
            detail = proc.stderr.decode('utf-8', 'replace').strip()[:300]
            raise RuntimeError('ffmpeg 生成视频失败(code=%s): %s' % (proc.returncode, detail))
    finally:
        try:
            for name in os.listdir(frame_dir):
                try:
                    os.remove(os.path.join(frame_dir, name))
                except OSError:
                    pass
            os.rmdir(frame_dir)
        except OSError:
            pass

    with open(out_path, 'rb') as handle:
        return handle.read()


class AssetCache(object):
    """按 (machineId, position, 类型) 缓存图片与视频字节，避免重复生成。"""

    def __init__(self, work_dir, ffmpeg=''):
        self.work_dir = work_dir
        self.ffmpeg = ffmpeg
        self.jpeg = {}
        self.mp4 = {}
        self.lock = threading.Lock()

    def get_jpeg(self, machine_id, position, stamp, picture_type=2):
        """按 (转辙机, 位置, 类型) 缓存最近一次图像；stamp 变化时重绘，保证图内文字与回执时间一致。"""
        key = (machine_id, position, picture_type)
        with self.lock:
            cached = self.jpeg.get(key)
            if cached is not None and cached[0] == stamp:
                return cached[1]
            data = build_jpeg(machine_id, position, stamp, picture_type)
            self.jpeg[key] = (stamp, data)
            return data

    def get_mp4(self, machine_id, position, video_type=1):
        key = (machine_id, position, video_type)
        with self.lock:
            if key not in self.mp4:
                if not self.ffmpeg:
                    raise RuntimeError('未配置 ffmpeg，无法生成视频素材')
                self.mp4[key] = build_mp4(machine_id, position, self.work_dir,
                                          self.ffmpeg, video_type)
            return self.mp4[key]


# ----------------------------------------------------------------------------
# 报文组装
# ----------------------------------------------------------------------------
def build_frame(content, data_version):
    """拼一帧：头 + 协议码/版本/帧类型 + 长度 + 内容 + 帧尾。LEN = 内容长度。"""
    return HEADER + bytes([PROTO_CODE, data_version & 0xFF, FRAME_TYPE_DATA]) \
        + struct.pack('<I', len(content)) + content + TAIL


def build_heartbeat_frame(timestamp):
    """0x0F 心跳回执（23 字节，与真实设备一致），用于顶出上一帧。"""
    content = bytes([CMD_HEARTBEAT]) + struct.pack('<I', timestamp) + b'\xff\xff\xff'
    return HEADER + bytes([PROTO_CODE, 0x01, CMD_HEARTBEAT]) \
        + struct.pack('<I', 7) + content + TAIL


def picture_list_stamps(count):
    """列表时间戳：以当前实际时间为准，精确到秒，逐条向前递减 1 秒（now, now-1, ...）。"""
    now = int(time.time())
    return [now - index for index in range(count)]


def build_pic_list_reply(machine_id, picture_type, position, stamps, data_version):
    """0x32 回执：转辙机(2) + 记录数(2) + 图像位置(1) + 预留(3) + N×(25 字节)。"""
    body = bytearray()
    body.append(CMD_PIC_LIST)
    body += struct.pack('<H', machine_id)
    body += struct.pack('<H', len(stamps))
    body.append(position)
    body += b'\xff\xff\xff'
    for index, stamp in enumerate(stamps):
        body += struct.pack('<I', stamp)                     # 采集时间
        body += b'\xff\xff\xff\xff'                          # 预留 4B
        body.append(index % 2)                               # 定反位 0-定位 1-反位
        body.append(1 if position == POSITION_LOCK else 2)   # 左右偏标志
        body.append(picture_type)                            # 图像类型 2/3
        body += struct.pack('<H', 120 + index * 10)          # 偏移值 ×100
        body += struct.pack('<H', 250 + index * 5)           # 缺口值 ×100
        body += struct.pack('<H', 250)                       # 标准值 ×100
        body += b'\xff\xff\xff\xff'                          # 预留 4B
        body += struct.pack('<I', JPEG_SIZE[0] * JPEG_SIZE[1] // 60 + index)  # 图像长度
    return build_frame(bytes(body), data_version)


def build_pic_info_reply(machine_id, stamp, picture_type, position, jpeg, data_version):
    """0x2A 回执：含图像元数据与 JPEG 字节。"""
    body = bytearray()
    body.append(CMD_PIC_INFO)
    body += struct.pack('<H', machine_id)
    body += struct.pack('<I', stamp)
    body.append(picture_type)
    body.append(position)
    body += b'\xff\xff'
    body.append(0)                                       # 定反位
    body.append(2 if position == POSITION_LOCK else 1)   # 左右偏标志
    body.append(0xFF)                                    # 预留
    body += struct.pack('<H', 120)                       # 偏移值 ×100
    body += struct.pack('<H', 250)                       # 缺口值 ×100
    body += struct.pack('<H', 250)                       # 标准值 ×100
    body += b'\xff\xff\xff\xff'                          # 预留 4B
    body += struct.pack('<I', len(jpeg))
    body += jpeg
    return build_frame(bytes(body), data_version)


def build_video_list_reply(machine_id, video_type, position, records, data_version):
    """0x2E 回执：视频类型(1)+转辙机(2)+视频位置(1)+预留(3)+记录数(2)+N×(14 字节)。"""
    body = bytearray()
    body.append(CMD_VIDEO_LIST)
    body.append(video_type)
    body += struct.pack('<H', machine_id)
    body.append(position)
    body += b'\xff\xff\xff'
    body += struct.pack('<H', len(records))
    for stamp, file_size, index in records:
        body += struct.pack('<I', stamp)      # 录制开始时间
        body.append(index % 2)                # 录制前定反位
        body.append((index + 1) % 2)          # 录制结束时定反位
        body += struct.pack('<I', file_size)  # 视频文件长度（字节）
        body += b'\xff\xff\xff\xff'           # 预留 4B
    return build_frame(bytes(body), data_version)


def build_video_info_reply(machine_id, stamp, video_type, position, mp4, data_version):
    """0x2F 单包回执。"""
    body = bytearray()
    body.append(CMD_VIDEO_INFO)
    body.append(video_type)
    body += struct.pack('<H', machine_id)
    body += struct.pack('<I', stamp)
    body.append(0)                                     # 录制前定反位
    body.append(1)                                     # 录制结束时定反位
    body += struct.pack('<H', VIDEO_SECONDS * 1000)    # 视频时长（ms）
    body.append(position)
    body += b'\xff\xff\xff'
    body += struct.pack('<I', len(mp4))   # 视频文件长度
    body += struct.pack('<H', 1)          # 总包数 = 1
    body += struct.pack('<H', 1)          # 本包序号
    body += struct.pack('<I', len(mp4))   # 本包内容长度
    body += mp4
    return build_frame(bytes(body), data_version)


def build_video_info_packs_reply(machine_id, stamp, video_type, position, mp4, data_version,
                                 pack_count, pack_no_base):
    """0x2F 多包回执：把视频按 pack_count 拆包，每包一帧，按序拼接返回。"""
    frames = []
    chunk_size = (len(mp4) + pack_count - 1) // pack_count
    for index in range(pack_count):
        start = index * chunk_size
        end = len(mp4) if index == pack_count - 1 else min(len(mp4), start + chunk_size)
        chunk = mp4[start:end]
        pack_no = pack_no_base + index
        body = bytearray()
        body.append(CMD_VIDEO_INFO)
        body.append(video_type)
        body += struct.pack('<H', machine_id)
        body += struct.pack('<I', stamp)
        body.append(0)                                   # 录制前定反位
        body.append(1)                                   # 录制结束时定反位
        body += struct.pack('<H', VIDEO_SECONDS * 1000)  # 视频时长（ms）
        body.append(position)
        body += bytes([0xFF, 0xFF, 0xFF])
        body += struct.pack('<I', len(mp4))               # 视频文件长度（整段）
        body += struct.pack('<H', pack_count)             # 总包数
        body += struct.pack('<H', pack_no)                # 本包序号
        body += struct.pack('<I', len(chunk))             # 本包内容长度
        body += chunk
        frames.append(build_frame(bytes(body), data_version))
    return b''.join(frames)


# ----------------------------------------------------------------------------
# 模拟设备
# ----------------------------------------------------------------------------
class FakeDevice(object):

    def __init__(self, cfg, log_fn, stop_event):
        self.cfg = cfg
        self.log = log_fn
        self.stop_event = stop_event
        self.machines = cfg['machines']
        self.per_list = cfg['per_list']
        self.multi_pack = cfg['multi_pack']
        self.pack_no_bases = cfg['pack_no_bases']
        self.video_enabled = cfg['video_enabled']
        self.assets = cfg['assets']
        self._servers = []
        self._clients = []
        self._clients_lock = threading.Lock()
        self._servers_lock = threading.Lock()

    # ---- 请求分发 -----------------------------------------------------------
    def handle_frame(self, frame):
        if len(frame) < 13:
            return b''
        # 心跳按"帧类型"识别：0x0F 心跳帧的 byte[12] 是时间戳最低字节
        if (frame[7] & 0xFF) == CMD_HEARTBEAT:
            return b''
        cmd = frame[12]
        data_version = frame[6] & 0xFF
        if data_version == 0:
            data_version = 0x02

        if cmd == CMD_REQ_STATUS:
            self.log('<- 0x26 采集设备状态请求（忽略）')
            return b''
        if cmd == CMD_PIC_LIST:
            return self._pic_list(frame, data_version)
        if cmd == CMD_PIC_INFO:
            return self._pic_info(frame, data_version)
        if cmd == CMD_VIDEO_LIST:
            return self._video_list(frame, data_version)
        if cmd == CMD_VIDEO_INFO:
            return self._video_info(frame, data_version)

        self.log('<- 未知命令 0x%02X len=%d（不回执）' % (cmd, len(frame)))
        return b''

    @staticmethod
    def _position_of(raw):
        # 协议 V1.1：0-缺口，1-锁舌；0xFF 表示未填位置字节，按缺口处理
        return POSITION_LOCK if (raw & 0xFF) == 1 else POSITION_GAP

    def _pic_list(self, frame, data_version):
        machine_id = struct.unpack('<H', frame[13:15])[0]
        picture_type = frame[23]
        position = self._position_of(frame[24])
        stamps = picture_list_stamps(self.per_list)
        self.log('<- 0x32 图像列表 转辙机=%s 图像类型=%s 位置=%s 条数=%d'
                 % (machine_id, picture_type, position, len(stamps)))
        return build_pic_list_reply(machine_id, picture_type, position, stamps, data_version)

    def _pic_info(self, frame, data_version):
        machine_id = struct.unpack('<H', frame[13:15])[0]
        # 回显请求里带的 stamp：采集端用列表 stamp 请求详情并按 stamp 关联落库/查图，不能改成当前时间；
        # 图内 stamp 文字与元数据用同一个 stamp，保证图文一致
        stamp = struct.unpack('<I', frame[15:19])[0]
        picture_type = frame[19]
        position = self._position_of(frame[20])
        jpeg = self.assets.get_jpeg(machine_id, position, stamp, picture_type)
        self.log('<- 0x2A 图像信息 转辙机=%s 图像类型=%s 位置=%s stamp=%s 回执 %d 字节'
                 % (machine_id, picture_type, position, stamp, len(jpeg)))
        return build_pic_info_reply(machine_id, stamp, picture_type, position,
                                    jpeg, data_version)

    def _video_list(self, frame, data_version):
        video_type = frame[13]
        machine_id = struct.unpack('<H', frame[14:16])[0]
        position = self._position_of(frame[24])
        if not self.video_enabled:
            self.log('<- 0x2E 视频列表 转辙机=%s（未找到 ffmpeg，视频回执已禁用，不回执）' % machine_id)
            return b''
        mp4 = self.assets.get_mp4(machine_id, position, video_type)
        stamps = picture_list_stamps(self.per_list)
        records = [(stamp, len(mp4), index) for index, stamp in enumerate(stamps)]
        self.log('<- 0x2E 视频列表 转辙机=%s 视频类型=%s 位置=%s 文件=%d 字节 条数=%d'
                 % (machine_id, video_type, position, len(mp4), len(records)))
        return build_video_list_reply(machine_id, video_type, position, records,
                                      data_version)

    def _video_info(self, frame, data_version):
        video_type = frame[13]
        machine_id = struct.unpack('<H', frame[14:16])[0]
        # 回显请求里带的 stamp：采集端按该 stamp 累积多包并关联列表记录落库，不能改成当前时间
        stamp = struct.unpack('<I', frame[16:20])[0]
        position = self._position_of(frame[20])
        if not self.video_enabled:
            self.log('<- 0x2F 视频信息 转辙机=%s（未找到 ffmpeg，视频回执已禁用，不回执）' % machine_id)
            return b''
        mp4 = self.assets.get_mp4(machine_id, position, video_type)
        pack_count = self.multi_pack
        pack_no_base = self._pack_no_base_of(machine_id)
        self.log('<- 0x2F 视频信息 转辙机=%s 视频类型=%s 位置=%s stamp=%s 文件=%d 字节 拆包=%s 起始序号=%s'
                 % (machine_id, video_type, position, stamp, len(mp4), pack_count, pack_no_base))
        if pack_count > 1:
            return build_video_info_packs_reply(machine_id, stamp, video_type, position,
                                                mp4, data_version, pack_count, pack_no_base)
        return build_video_info_reply(machine_id, stamp, video_type, position,
                                      mp4, data_version)

    def _pack_no_base_of(self, machine_id):
        if len(self.pack_no_bases) <= 1:
            return self.pack_no_bases[0] if self.pack_no_bases else 1
        index = self.machines.index(machine_id) if machine_id in self.machines else 0
        return self.pack_no_bases[index % len(self.pack_no_bases)]

    # ---- TCP 服务 -----------------------------------------------------------
    def prewarm(self):
        """预热素材，避免首帧回执超时。"""
        for machine_id in self.machines:
            for position in (POSITION_GAP, POSITION_LOCK):
                now = int(time.time())
                self.assets.get_jpeg(machine_id, position, now, 2)
                self.assets.get_jpeg(machine_id, position, now, 3)
                if self.video_enabled:
                    for video_type in (1, 2):
                        if self.stop_event.is_set():
                            return
                        self.assets.get_mp4(machine_id, position, video_type)

    def bind_servers(self):
        """绑定主端口与可选附加端口；失败时关闭已创建的套接字并抛出异常。"""
        targets = [(self.cfg['port'], True)]
        if self.cfg['extra_port']:
            targets.append((self.cfg['extra_port'], False))
        host = self.cfg['host']
        try:
            for port, media in targets:
                server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                server.bind((host, port))
                server.listen(8)
                server.settimeout(0.5)
                with self._servers_lock:
                    self._servers.append((server, port, media))
                self.log('监听 %s:%d (%s)' % (host, port, '媒体回执' if media else '仅接收，不回媒体'))
        except OSError:
            self.close_servers()
            raise

    def start_threads(self):
        with self._servers_lock:
            servers = list(self._servers)
        for server, port, media in servers:
            thread = threading.Thread(target=self._accept_loop, args=(server, port, media))
            thread.daemon = True
            thread.start()

    def close_servers(self):
        with self._servers_lock:
            servers = self._servers
            self._servers = []
        for server, _, _ in servers:
            try:
                server.close()
            except OSError:
                pass
        with self._clients_lock:
            clients = list(self._clients)
        for client in clients:
            try:
                client.close()
            except OSError:
                pass

    def _accept_loop(self, server, port, reply_media):
        while not self.stop_event.is_set():
            try:
                client, address = server.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            self.log('客户端接入 %s:%s' % address)
            with self._clients_lock:
                self._clients.append(client)
            handler = threading.Thread(target=self._serve_client,
                                       args=(client, port, reply_media))
            handler.daemon = True
            handler.start()

    def _serve_client(self, client, port, reply_media):
        buffer = bytearray()
        peer = '%s:%s' % client.getpeername()[:2]
        client.settimeout(0.5)
        try:
            while not self.stop_event.is_set():
                try:
                    chunk = client.recv(65536)
                except socket.timeout:
                    continue
                if not chunk:
                    self.log('连接关闭 %s' % peer)
                    return
                buffer += chunk
                while True:
                    index = buffer.find(HEADER)
                    if index < 0:
                        # 采集端会周期写裸字节 0x33 0x44，丢弃；保留末尾 4 字节防截断帧头
                        if len(buffer) > 8:
                            del buffer[0:len(buffer) - 4]
                        break
                    if index > 0:
                        del buffer[0:index]
                    if len(buffer) < 12:
                        break
                    length = struct.unpack('<I', bytes(buffer[8:12]))[0]
                    total = 12 + length + 4
                    if length > 4 * 1024 * 1024:
                        self.log('异常长度 %d，丢弃 1 字节' % length)
                        del buffer[0:1]
                        continue
                    if len(buffer) < total:
                        break
                    frame = bytes(buffer[0:total])
                    del buffer[0:total]
                    if not reply_media:
                        continue
                    try:
                        reply = self.handle_frame(frame)
                    except Exception as error:
                        self.log('处理请求异常: %s' % error)
                        continue
                    if reply:
                        client.sendall(reply)
                        # 补一帧心跳：帧尾 FF×4 + 帧头 'qknet' 构成采集端的分隔符
                        client.sendall(build_heartbeat_frame(int(time.time())))
        except Exception as error:
            if not self.stop_event.is_set():
                self.log('客户端异常(%s): %s' % (peer, error))
        finally:
            with self._clients_lock:
                if client in self._clients:
                    self._clients.remove(client)
            try:
                client.close()
            except OSError:
                pass

    def stop(self):
        self.close_servers()


# ----------------------------------------------------------------------------
# 图形界面
# ----------------------------------------------------------------------------
class App(object):

    def __init__(self, root, autostart=False):
        self.root = root
        self.autostart = autostart
        self.ui_queue = queue.Queue()
        self.device = None
        self.stop_event = None
        self.running = False
        self.starting = False

        root.title('道岔缺口 / 锁舌模拟设备（TCP 报文级）')
        root.geometry('860x660')
        root.minsize(780, 560)

        style = ttk.Style()
        try:
            style.theme_use('clam')
        except tk.TclError:
            pass
        style.configure('TLabel', font=('Microsoft YaHei UI', 9))
        style.configure('TButton', font=('Microsoft YaHei UI', 9))
        style.configure('TLabelframe.Label', font=('Microsoft YaHei UI', 9, 'bold'))
        style.configure('Status.TLabel', font=('Microsoft YaHei UI', 10, 'bold'))
        style.configure('Accent.TButton', font=('Microsoft YaHei UI', 10, 'bold'))

        saved = load_config()
        self.var_host = tk.StringVar(value=saved.get('host', '127.0.0.1'))
        self.var_port = tk.StringVar(value=saved.get('port', '9999'))
        self.var_extra = tk.StringVar(value=saved.get('extra_port', '9997'))
        self.var_machines = tk.StringVar(value=saved.get('machines', '1,2,3,4'))
        self.var_per_list = tk.StringVar(value=saved.get('per_list', '3'))
        self.var_multipack = tk.StringVar(value=saved.get('multi_pack', '1'))
        self.var_packbase = tk.StringVar(value=saved.get('pack_no_base', '1'))
        self.var_ffmpeg = tk.StringVar(value=saved.get('ffmpeg', ''))
        self.var_status = tk.StringVar(value='未启动')

        self._build_ui()

        # 启动时自动补齐空白的 ffmpeg 路径
        if not self.var_ffmpeg.get().strip() or not os.path.isfile(self.var_ffmpeg.get().strip().strip('"')):
            found = locate_ffmpeg('')
            if found:
                self.var_ffmpeg.set(found)

        self.root.protocol('WM_DELETE_WINDOW', self.on_close)
        self.root.after(100, self._drain_queue)
        if autostart:
            self.root.after(400, self.on_start)

    # ---- 界面搭建 -----------------------------------------------------------
    def _build_ui(self):
        outer = ttk.Frame(self.root, padding=12)
        outer.pack(fill='both', expand=True)

        cfg = ttk.LabelFrame(outer, text=' TCP 服务配置 ', padding=10)
        cfg.pack(fill='x')
        for col in (1, 3, 5):
            cfg.columnconfigure(col, weight=1)

        # 第一行：监听地址 + 主端口
        ttk.Label(cfg, text='监听地址').grid(row=0, column=0, sticky='w', padx=(0, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_host, width=18).grid(row=0, column=1, sticky='ew', pady=5)
        ttk.Label(cfg, text='主端口').grid(row=0, column=2, sticky='w', padx=(16, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_port, width=10).grid(row=0, column=3, sticky='w', pady=5)
        ttk.Label(cfg, text='（采集端 master=1 连接）', foreground='#666666').grid(
            row=0, column=4, columnspan=2, sticky='w', padx=(8, 0), pady=5)

        # 第二行：附加端口 + 转辙机编号
        ttk.Label(cfg, text='附加端口').grid(row=1, column=0, sticky='w', padx=(0, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_extra, width=18).grid(row=1, column=1, sticky='ew', pady=5)
        ttk.Label(cfg, text='转辙机编号').grid(row=1, column=2, sticky='w', padx=(16, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_machines, width=10).grid(row=1, column=3, sticky='w', pady=5)
        ttk.Label(cfg, text='（附加端口仅接收、不回媒体；填 0 关闭）', foreground='#666666').grid(
            row=1, column=4, columnspan=2, sticky='w', padx=(8, 0), pady=5)

        # 第三行：每次列表条数 + 视频拆包数
        ttk.Label(cfg, text='列表回执条数').grid(row=2, column=0, sticky='w', padx=(0, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_per_list, width=18).grid(row=2, column=1, sticky='ew', pady=5)
        ttk.Label(cfg, text='视频拆包数').grid(row=2, column=2, sticky='w', padx=(16, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_multipack, width=10).grid(row=2, column=3, sticky='w', pady=5)
        ttk.Label(cfg, text='（0x2F 回执分几包发送，1 为单包）', foreground='#666666').grid(
            row=2, column=4, columnspan=2, sticky='w', padx=(8, 0), pady=5)

        # 第四行：包序号起始值
        ttk.Label(cfg, text='包序号起始值').grid(row=3, column=0, sticky='w', padx=(0, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_packbase, width=18).grid(row=3, column=1, sticky='ew', pady=5)
        ttk.Label(cfg, text='0 或 1；多个值用逗号分隔并按转辙机顺序一一对应（如 0,1,0,1）',
                  foreground='#666666').grid(row=3, column=2, columnspan=4, sticky='w',
                                             padx=(16, 0), pady=5)

        # 第五行：ffmpeg 路径
        ttk.Label(cfg, text='ffmpeg 路径').grid(row=4, column=0, sticky='w', padx=(0, 6), pady=5)
        ttk.Entry(cfg, textvariable=self.var_ffmpeg).grid(row=4, column=1, columnspan=3,
                                                          sticky='ew', pady=5)
        btns = ttk.Frame(cfg)
        btns.grid(row=4, column=4, columnspan=2, sticky='w', padx=(8, 0), pady=5)
        ttk.Button(btns, text='浏览…', width=8, command=self.on_browse_ffmpeg).pack(side='left')
        ttk.Button(btns, text='自动探测', width=10, command=self.on_detect_ffmpeg).pack(
            side='left', padx=(6, 0))
        ttk.Label(cfg, text='用于生成 MP4 素材；留空时自动探测程序目录、环境变量 FFMPEG_BIN、PATH 与常见目录',
                  foreground='#666666').grid(row=5, column=1, columnspan=5, sticky='w', pady=(0, 2))

        # 控制条
        bar = ttk.Frame(outer)
        bar.pack(fill='x', pady=(12, 6))
        self.btn_start = ttk.Button(bar, text='启动监听', style='Accent.TButton',
                                    width=14, command=self.on_start)
        self.btn_start.pack(side='left')
        self.btn_stop = ttk.Button(bar, text='停止', width=10, command=self.on_stop,
                                   state='disabled')
        self.btn_stop.pack(side='left', padx=(8, 0))
        self.lbl_status = ttk.Label(bar, textvariable=self.var_status, style='Status.TLabel',
                                    foreground='#1a7f37')
        self.lbl_status.pack(side='left', padx=(16, 0))

        # 日志区
        log_frame = ttk.LabelFrame(outer, text=' 运行日志 ', padding=6)
        log_frame.pack(fill='both', expand=True, pady=(6, 0))
        self.txt_log = scrolledtext.ScrolledText(log_frame, wrap='word', height=16,
                                                 font=('Microsoft YaHei UI', 9),
                                                 state='disabled', background='#1e1e1e',
                                                 foreground='#d4d4d4', insertbackground='#ffffff',
                                                 relief='flat', padx=8, pady=6)
        self.txt_log.pack(fill='both', expand=True)
        self.txt_log.tag_configure('time', foreground='#7f9fbf')
        self.txt_log.tag_configure('warn', foreground='#f0c060')
        self.txt_log.tag_configure('error', foreground='#ff6b6b')
        self.txt_log.tag_configure('ok', foreground='#7fd88f')
        self._append_log('界面已就绪，填写配置后点击"启动监听"。', 'info')

    # ---- 日志 ---------------------------------------------------------------
    def _append_log(self, msg, level='info'):
        now = time.strftime('%H:%M:%S')
        self.txt_log.configure(state='normal')
        self.txt_log.insert('end', now + '  ', 'time')
        self.txt_log.insert('end', msg + '\n', level)
        self.txt_log.see('end')
        self.txt_log.configure(state='disabled')

    def log(self, msg):
        """线程安全：任意线程调用，经队列交由主线程刷新界面。"""
        self.ui_queue.put(('log', msg, 'info'))

    def _drain_queue(self):
        try:
            while True:
                item = self.ui_queue.get_nowait()
                kind = item[0]
                if kind == 'log':
                    self._append_log(item[1], item[2])
                elif kind == 'started':
                    self._on_started()
                elif kind == 'start_failed':
                    self._on_start_failed(item[1])
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)

    # ---- 配置校验 -----------------------------------------------------------
    def _parse_int(self, text, name, low, high):
        try:
            value = int(str(text).strip())
        except ValueError:
            raise ValueError('%s 必须是整数' % name)
        if value < low or value > high:
            raise ValueError('%s 必须在 %d ~ %d 之间' % (name, low, high))
        return value

    def _collect_config(self):
        host = self.var_host.get().strip()
        if not host:
            raise ValueError('监听地址不能为空（本机使用填 127.0.0.1，供其他机器连接填 0.0.0.0）')
        port = self._parse_int(self.var_port.get(), '主端口', 1, 65535)
        extra_port = self._parse_int(self.var_extra.get(), '附加端口', 0, 65535)
        if extra_port and extra_port == port:
            raise ValueError('附加端口不能与主端口相同')

        raw_machines = self.var_machines.get().replace('，', ',').strip()
        if not raw_machines:
            raise ValueError('转辙机编号不能为空（如 1,2,3,4）')
        machines = []
        for part in raw_machines.split(','):
            part = part.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError:
                raise ValueError('转辙机编号必须是逗号分隔的整数，如 1,2,3,4')
            if value < 1 or value > 65535:
                raise ValueError('转辙机编号必须在 1 ~ 65535 之间')
            if value not in machines:
                machines.append(value)
        if not machines:
            raise ValueError('转辙机编号不能为空（如 1,2,3,4）')

        per_list = self._parse_int(self.var_per_list.get(), '列表回执条数', 1, 100)
        multi_pack = self._parse_int(self.var_multipack.get(), '视频拆包数', 1, 50)

        raw_bases = self.var_packbase.get().replace('，', ',').strip()
        if not raw_bases:
            raise ValueError('包序号起始值不能为空（0 或 1）')
        pack_no_bases = []
        for part in raw_bases.split(','):
            part = part.strip()
            if not part:
                continue
            try:
                value = int(part)
            except ValueError:
                raise ValueError('包序号起始值必须是 0 或 1（多个值用逗号分隔）')
            if value not in (0, 1):
                raise ValueError('包序号起始值只能是 0 或 1')
            pack_no_bases.append(value)
        if not pack_no_bases:
            raise ValueError('包序号起始值不能为空（0 或 1）')

        return {
            'host': host,
            'port': port,
            'extra_port': extra_port,
            'machines': machines,
            'per_list': per_list,
            'multi_pack': multi_pack,
            'pack_no_bases': pack_no_bases,
            'ffmpeg_text': self.var_ffmpeg.get().strip().strip('"'),
        }

    # ---- 按钮事件 -----------------------------------------------------------
    def on_browse_ffmpeg(self):
        current = self.var_ffmpeg.get().strip()
        initial = os.path.dirname(current) if current and os.path.isdir(os.path.dirname(current)) else app_dir()
        path = filedialog.askopenfilename(
            title='选择 ffmpeg.exe',
            initialdir=initial,
            filetypes=[('可执行文件', '*.exe'), ('所有文件', '*.*')])
        if path:
            self.var_ffmpeg.set(path)

    def on_detect_ffmpeg(self):
        found = locate_ffmpeg('')
        if found:
            self.var_ffmpeg.set(found)
            self._append_log('已探测到 ffmpeg：%s' % found, 'ok')
        else:
            messagebox.showwarning('未找到 ffmpeg',
                                   '未在程序目录、环境变量 FFMPEG_BIN、PATH 及常见目录中找到 ffmpeg.exe，\n'
                                   '请手动选择 ffmpeg.exe 的路径。')

    def on_start(self):
        if self.running or self.starting:
            return
        try:
            cfg = self._collect_config()
        except ValueError as error:
            messagebox.showwarning('配置有误', str(error))
            return

        # 保存配置（不保存 video_enabled 等运行时字段）
        save_config({
            'host': cfg['host'],
            'port': cfg['port'],
            'extra_port': cfg['extra_port'],
            'machines': ','.join(str(x) for x in cfg['machines']),
            'per_list': cfg['per_list'],
            'multi_pack': cfg['multi_pack'],
            'pack_no_base': ','.join(str(x) for x in cfg['pack_no_bases']),
            'ffmpeg': cfg['ffmpeg_text'],
        })

        ffmpeg = locate_ffmpeg(cfg['ffmpeg_text'])
        video_enabled = bool(ffmpeg)
        if ffmpeg:
            self._append_log('使用 ffmpeg：%s' % ffmpeg, 'info')
        else:
            if not messagebox.askyesno(
                    '未找到 ffmpeg',
                    '未找到 ffmpeg.exe，视频相关回执（0x2E 视频列表 / 0x2F 视频信息）将不可用，\n'
                    '图像相关回执（0x32 / 0x2A）不受影响。\n\n是否仍启动监听？'):
                return
            self._append_log('未找到 ffmpeg，视频回执已禁用。', 'warn')

        cfg['ffmpeg'] = ffmpeg
        cfg['video_enabled'] = video_enabled

        self.starting = True
        self.btn_start.configure(state='disabled')
        self.var_status.set('正在预热素材…')
        self.lbl_status.configure(foreground='#b36b00')
        self.stop_event = threading.Event()
        worker = threading.Thread(target=self._start_worker, args=(cfg,))
        worker.daemon = True
        worker.start()

    def _start_worker(self, cfg):
        try:
            work_dir = os.path.join(tempfile.gettempdir(), 'switch_gap_fake_device')
            os.makedirs(work_dir, exist_ok=True)
            cfg['assets'] = AssetCache(work_dir, cfg.get('ffmpeg', ''))
            device = FakeDevice(cfg, self.log, self.stop_event)
            self.log('开始预热素材（转辙机：%s）…' % ','.join(str(x) for x in cfg['machines']))
            device.prewarm()
            if self.stop_event.is_set():
                self.ui_queue.put(('start_failed', '已取消'))
                return
            device.bind_servers()
            device.start_threads()
            self.device = device
            self.ui_queue.put(('started',))
        except Exception as error:
            self.ui_queue.put(('start_failed', str(error)))

    def _on_started(self):
        self.starting = False
        self.running = True
        self.btn_stop.configure(state='normal')
        self.lbl_status.configure(foreground='#1a7f37')
        cfg = self.device.cfg
        extra = ('，附加端口 %d' % cfg['extra_port']) if cfg['extra_port'] else ''
        self.var_status.set('监听中 %s:%d%s' % (cfg['host'], cfg['port'], extra))
        self._append_log('服务已启动，等待采集端连接。', 'ok')

    def _on_start_failed(self, reason):
        self.starting = False
        self.running = False
        self.device = None
        self.btn_start.configure(state='normal')
        self.btn_stop.configure(state='disabled')
        self.lbl_status.configure(foreground='#c0392b')
        if reason == '已取消':
            self.var_status.set('未启动')
            return
        self.var_status.set('启动失败')
        self._append_log('启动失败：%s' % reason, 'error')
        messagebox.showerror('启动失败', reason)

    def on_stop(self):
        if not self.running and not self.starting:
            return
        if self.stop_event is not None:
            self.stop_event.set()
        if self.device is not None:
            self.device.stop()
            self.device = None
        self.running = False
        self.starting = False
        self.btn_start.configure(state='normal')
        self.btn_stop.configure(state='disabled')
        self.lbl_status.configure(foreground='#555555')
        self.var_status.set('已停止')
        self._append_log('服务已停止。', 'warn')

    def on_close(self):
        if self.stop_event is not None:
            self.stop_event.set()
        try:
            self._collect_config()
            save_config({
                'host': self.var_host.get().strip(),
                'port': self.var_port.get().strip(),
                'extra_port': self.var_extra.get().strip(),
                'machines': self.var_machines.get().strip(),
                'per_list': self.var_per_list.get().strip(),
                'multi_pack': self.var_multipack.get().strip(),
                'pack_no_base': self.var_packbase.get().strip(),
                'ffmpeg': self.var_ffmpeg.get().strip(),
            })
        except Exception:
            pass
        if self.device is not None:
            try:
                self.device.stop()
            except Exception:
                pass
        self.root.destroy()


def _write_crash(text):
    """无控制台窗口运行时，把未捕获异常写入程序目录日志，便于排查启动失败。"""
    try:
        path = os.path.join(app_dir(), 'switch_gap_gui_error.log')
        with open(path, 'a', encoding='utf-8') as handle:
            handle.write('%s %s\n' % (time.strftime('%Y-%m-%d %H:%M:%S'), text))
    except OSError:
        pass


def main():
    import traceback
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument('--autostart', action='store_true')
    args, _ = parser.parse_known_args()

    try:
        root = tk.Tk()
        try:
            # 高 DPI 下更清晰
            root.tk.call('tk', 'scaling', 1.25)
        except tk.TclError:
            pass

        def _tk_exception(exc, val, tb):
            detail = ''.join(traceback.format_exception(exc, val, tb))
            _write_crash(detail)
            try:
                messagebox.showerror('程序异常', str(val))
            except Exception:
                pass

        root.report_callback_exception = _tk_exception
        App(root, autostart=args.autostart)
        root.mainloop()
    except Exception:
        _write_crash(traceback.format_exc())
        raise


if __name__ == '__main__':
    main()
