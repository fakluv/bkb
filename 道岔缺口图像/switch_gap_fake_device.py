# AI gen code start by ai
"""道岔缺口 / 锁舌 设备模拟器（协议报文级自测工具）。

作用
----
采集端（bdms-mss-bd400 的 SWITCHGAP 子系统）是 TCP 客户端，会主动连接
127.0.0.1:9999（SWITCHGAP，宁象线 NX，master=1）。本脚本扮演"道岔缺口
监测设备"，在该端口监听，收到采集端下发的请求帧后按
《NB-SY12-9115 BDMS 与道岔缺口监测系统接口说明书 V1.1》回复回执帧，
让真实链路跑通：

    报文 -> 采集解析 -> 落库(ftp_db) -> 后端查询 -> 页面显示

**不直接写数据库**，所有数据都来自真实报文链路。

支持的请求
----------
    0x26  采集设备状态请求         读到即忽略
    0x0F  心跳                     读到即忽略
    0x32  历史图像列表   -> 回执 0x32
    0x2A  历史图像       -> 回执 0x2A
    0x2E  视频列表       -> 回执 0x2E
    0x2F  视频信息       -> 回执 0x2F

缺口（位置 0）与锁舌（位置 1）都会回：缺口数据落在 t_switch_* 四张表，
锁舌数据落在 t_switch_lock_* 四张独立表。

帧格式
------
    71 6B 6E 65 74 | 02 | dataVer | 8F | LEN(4B LE) | 内容 | FF FF FF FF

采集端 Netty 的分隔符是 FF FF FF FF 71 6B 6E 65 74（9 字节），也就是
"上一帧帧尾 + 下一帧帧头"。因此每回一帧后本脚本会补发一帧心跳，
把刚发出的帧从采集端的分隔符解码器里顶出来。

用法
----
    python tools/switch_gap_fake_device.py

可选参数：
    --port 9999           主监听端口（媒体回执）
    --extra-port 9997     master=2 端口，仅应答心跳，传 0 关闭
    --machines 1,2,3,4    回执的转辙机编号（取自 dic_switchgap_sn）
    --per-list 3          每次列表回执的记录条数
"""

import argparse
import io
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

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

FFMPEG = os.environ.get('FFMPEG_BIN') or (
    r'C:\Users\25291\AppData\Local\Microsoft\WinGet\Packages'
    r'\Gyan.FFmpeg_Microsoft.Winget.Source_8wekyb3d8bbwe'
    r'\ffmpeg-9.0-full_build\bin\ffmpeg.exe'
)
FONT_PATH = r'C:\Windows\Fonts\msyh.ttc'

PRINT_LOCK = threading.Lock()


def log(msg):
    """线程安全地打印带时间戳的日志（仅用 ASCII，避免控制台编码问题）。"""
    with PRINT_LOCK:
        sys.stdout.write('%s %s\n' % (time.strftime('%H:%M:%S'), msg))
        sys.stdout.flush()


# ----------------------------------------------------------------------------
# 素材生成：JPEG 图片、MP4 视频
# ----------------------------------------------------------------------------
def _load_font(size):
    try:
        return ImageFont.truetype(FONT_PATH, size)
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

    # 画一个"缺口"示意：两段轨 + 中间间隙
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


def build_mp4(machine_id, position, work_dir, video_type=1):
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
        # 移动的游标，确认确实是一段视频
        cursor = 16 + int((VIDEO_SIZE[0] - 96) * index / max(1, total - 1))
        draw.rectangle([cursor, 130, cursor + 40, 170], fill=accent)
        draw.text((16, 200), 'frame %02d/%02d' % (index + 1, total),
                  font=font_small, fill=(190, 190, 190))
        image.save(os.path.join(frame_dir, 'f%03d.png' % index), format='PNG')

    cmd = [
        FFMPEG, '-y', '-loglevel', 'error',
        '-framerate', str(VIDEO_FPS),
        '-i', os.path.join(frame_dir, 'f%03d.png'),
        '-c:v', 'libx264', '-profile:v', 'baseline', '-level', '3.0',
        '-pix_fmt', 'yuv420p', '-g', str(VIDEO_FPS), '-crf', '28',
        '-movflags', '+faststart',
        out_path,
    ]
    subprocess.run(cmd, check=True)
    for name in os.listdir(frame_dir):
        try:
            os.remove(os.path.join(frame_dir, name))
        except OSError:
            pass
    os.rmdir(frame_dir)

    with open(out_path, 'rb') as handle:
        return handle.read()


class AssetCache(object):
    """按 (machineId, position, 类型) 缓存图片与视频字节，避免重复生成。"""

    def __init__(self, work_dir):
        self.work_dir = work_dir
        self.jpeg = {}
        self.mp4 = {}
        self.lock = threading.Lock()

    def get_jpeg(self, machine_id, position, stamp, picture_type=2):
        key = (machine_id, position, picture_type)
        with self.lock:
            if key not in self.jpeg:
                self.jpeg[key] = build_jpeg(machine_id, position, stamp, picture_type)
            return self.jpeg[key]

    def get_mp4(self, machine_id, position, video_type=1):
        key = (machine_id, position, video_type)
        with self.lock:
            if key not in self.mp4:
                self.mp4[key] = build_mp4(machine_id, position, self.work_dir, video_type)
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


def picture_list_stamps(stamp_end, count):
    """列表时间戳：按分钟对齐，避免采集端高频重复请求时刷出海量时间戳。

    采集端请求里的结束时间就是"当前时间"，若直接用它减 30 秒，
    每秒的重复请求都会得到一组新 STAMP。这里把锚点截断到整分钟，
    同一分钟内的重复请求就落到同一批 STAMP 上（表里是 replace into）。
    """
    base = stamp_end if stamp_end > 0 else int(time.time())
    anchor = base - (base % 60)
    return [anchor - 60 * (index + 1) for index in range(count)]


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
    """0x2A 回执：转辙机(2)+时间(4)+图像类型(1)+图像位置(1)+预留(2)
    +定反位(1)+左右偏(1)+预留(1)+偏移值(2)+缺口值(2)+标准值(2)+预留(4)
    +图像长度(4)+图像内容。"""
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
    """0x2E 回执：视频类型(1)+转辙机(2)+视频位置(1)+预留(3)+记录数(2)+N×(14 字节)。

    单条记录：录制开始时间(4)+录制前定反位(1)+录制结束时定反位(1)+视频文件长度(4)+预留(4)。
    """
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
    """0x2F 回执：视频类型(1)+转辙机(2)+时间(4)+录制前定反位(1)+结束时定反位(1)
    +时长(2)+视频位置(1)+预留(3)+文件长度(4)+总包数(2)+本包序号(2)+本包长度(4)+内容。"""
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


# ----------------------------------------------------------------------------
# 模拟设备
# ----------------------------------------------------------------------------
# AI gen code start by ai
def build_video_info_packs_reply(machine_id, stamp, video_type, position, mp4, data_version,
                                 pack_count, pack_no_base):
    """0x2F 回执（多包）：把视频按 pack_count 拆包，每包一帧，按序拼接返回。

    采集端按 machineId_stationNo_videoType_videoPosition_stamp 累积各包，
    收满 packCount 后拼接落库。多包时各帧必须紧挤着发送：
    采集端 Netty 的分隔符是"上一帧帧尾 FF FF FF FF + 下一帧帧头 qknet"，
    逐帧拼接正好形成分隔符，每一帧都会被独立解出来。
    """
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
# AI gen code end by ai


class FakeDevice(object):

    def __init__(self, args):
        self.args = args
        self.machines = [int(x) for x in args.machines.split(',') if x.strip()]
        self.per_list = args.per_list
        # AI gen code start by ai
        # 本包序号起始值：逗号分隔时按转滞机顺序一一对应（如 "0,1,0,1"），
        # 用于验证采集端对"序号从 0 开始"和"序号从 1 开始"两种设备的兼容
        self.pack_no_bases = [int(x) for x in str(args.pack_no_base).split(',') if x.strip() != '']
        # AI gen code end by ai

        work_dir = os.path.join(tempfile.gettempdir(), 'switch_gap_fake_device')
        os.makedirs(work_dir, exist_ok=True)
        self.assets = AssetCache(work_dir)

    # ---- 请求分发 -----------------------------------------------------------
    def handle_frame(self, frame, port):
        if len(frame) < 13:
            return b''
        # 心跳按"帧类型"识别：0x0F 心跳帧的 byte[12] 是时间戳最低字节，
        # 若不先按帧类型过滤，会被误判成 0x32/0x2A 等命令码
        if (frame[7] & 0xFF) == CMD_HEARTBEAT:
            return b''
        cmd = frame[12]
        data_version = frame[6] & 0xFF
        if data_version == 0:
            data_version = 0x02

        if cmd == CMD_REQ_STATUS:
            log('<- 0x26 status request (ignored)')
            return b''
        if port != self.args.port:
            # master=2 端口不做媒体回执
            return b''

        if cmd == CMD_PIC_LIST:
            return self._pic_list(frame, data_version)
        if cmd == CMD_PIC_INFO:
            return self._pic_info(frame, data_version)
        if cmd == CMD_VIDEO_LIST:
            return self._video_list(frame, data_version)
        if cmd == CMD_VIDEO_INFO:
            return self._video_info(frame, data_version)

        log('<- cmd 0x%02X len=%d (no reply)' % (cmd, len(frame)))
        return b''

    def _position_of(self, raw):
        # 协议 V1.1：0-缺口，1-锁舌；0xFF 表示未填位置字节，按缺口处理
        return POSITION_LOCK if (raw & 0xFF) == 1 else POSITION_GAP

    def _pic_list(self, frame, data_version):
        machine_id = struct.unpack('<H', frame[13:15])[0]
        stamp_end = struct.unpack('<I', frame[19:23])[0]
        picture_type = frame[23]
        position = self._position_of(frame[24])
        stamps = picture_list_stamps(stamp_end, self.per_list)
        log('<- 0x32 pictureList machine=%s type=%s position=%s stamps=%s'
            % (machine_id, picture_type, position, stamps))
        return build_pic_list_reply(machine_id, picture_type, position, stamps,
                                    data_version)

    def _pic_info(self, frame, data_version):
        machine_id = struct.unpack('<H', frame[13:15])[0]
        stamp = struct.unpack('<I', frame[15:19])[0]
        picture_type = frame[19]
        position = self._position_of(frame[20])
        jpeg = self.assets.get_jpeg(machine_id, position, stamp, picture_type)
        log('<- 0x2A pictureInfo machine=%s type=%s position=%s stamp=%s bytes=%d'
            % (machine_id, picture_type, position, stamp, len(jpeg)))
        return build_pic_info_reply(machine_id, stamp, picture_type, position,
                                    jpeg, data_version)

    def _video_list(self, frame, data_version):
        video_type = frame[13]
        machine_id = struct.unpack('<H', frame[14:16])[0]
        stamp_end = struct.unpack('<I', frame[20:24])[0]
        position = self._position_of(frame[24])
        mp4 = self.assets.get_mp4(machine_id, position, video_type)
        stamps = picture_list_stamps(stamp_end, self.per_list)
        records = [(stamp, len(mp4), index) for index, stamp in enumerate(stamps)]
        log('<- 0x2E videoList machine=%s type=%s position=%s fileSize=%d stamps=%s'
            % (machine_id, video_type, position, len(mp4), stamps))
        return build_video_list_reply(machine_id, video_type, position, records,
                                      data_version)

    def _video_info(self, frame, data_version):
        video_type = frame[13]
        machine_id = struct.unpack('<H', frame[14:16])[0]
        stamp = struct.unpack('<I', frame[16:20])[0]
        position = self._position_of(frame[20])
        mp4 = self.assets.get_mp4(machine_id, position, video_type)
        pack_count = self.args.multi_pack
        pack_no_base = self._pack_no_base_of(machine_id)
        log('<- 0x2F videoInfo machine=%s type=%s position=%s stamp=%s bytes=%d pack=%s/%s'
            % (machine_id, video_type, position, stamp, len(mp4), pack_count, pack_no_base))
        if pack_count > 1:
            return build_video_info_packs_reply(machine_id, stamp, video_type, position,
                                                mp4, data_version, pack_count, pack_no_base)
        return build_video_info_reply(machine_id, stamp, video_type, position,
                                      mp4, data_version)

    # AI gen code start by ai
    def _pack_no_base_of(self, machine_id):
        """取该转滞机使用的本包序号起始值（0 或 1）。"""
        if len(self.pack_no_bases) <= 1:
            return self.pack_no_bases[0] if self.pack_no_bases else 1
        index = self.machines.index(machine_id) if machine_id in self.machines else 0
        return self.pack_no_bases[index % len(self.pack_no_bases)]
    # AI gen code end by ai

    # ---- TCP 服务 -----------------------------------------------------------
    def serve(self, port, reply_media):
        server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        server.bind(('127.0.0.1', port))
        server.listen(8)
        log('listening on 127.0.0.1:%d (media=%s)' % (port, reply_media))
        while True:
            client, address = server.accept()
            log('accepted connection from %s:%s' % address)
            handler = threading.Thread(target=self._serve_client,
                                       args=(client, port, reply_media))
            handler.daemon = True
            handler.start()

    def _serve_client(self, client, port, reply_media):
        buffer = bytearray()
        peer = str(client.getpeername())
        try:
            while True:
                chunk = client.recv(65536)
                if not chunk:
                    log('connection closed by %s' % peer)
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
                        log('bad length %d, drop 1 byte' % length)
                        del buffer[0:1]
                        continue
                    if len(buffer) < total:
                        break
                    frame = bytes(buffer[0:total])
                    del buffer[0:total]
                    if not reply_media:
                        continue
                    reply = self.handle_frame(frame, port)
                    if reply:
                        client.sendall(reply)
                        # 补一帧心跳：帧尾 FF×4 + 帧头 'qknet' 构成采集端的分隔符
                        client.sendall(build_heartbeat_frame(int(time.time())))
        except Exception as error:
            log('client error(%s): %s' % (peer, error))
        finally:
            try:
                client.close()
            except Exception:
                pass


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=9999)
    parser.add_argument('--extra-port', type=int, default=9997)
    parser.add_argument('--machines', default='1,2,3,4')
    parser.add_argument('--per-list', type=int, default=3)
    # AI gen code start by ai
    parser.add_argument('--multi-pack', type=int, default=1,
                        help='0x2F 视频拆包数，1 表示单包')
    parser.add_argument('--pack-no-base', default='1',
                        help='本包序号起始值 0 或 1；逗号分隔时按转滞机顺序一一对应')
    # AI gen code end by ai
    args = parser.parse_args()

    device = FakeDevice(args)
    # 先预热素材，避免首帧回执超时
    for machine_id in device.machines:
        for position in (POSITION_GAP, POSITION_LOCK):
            device.assets.get_jpeg(machine_id, position, int(time.time()), 2)
            device.assets.get_jpeg(machine_id, position, int(time.time()), 3)
            device.assets.get_mp4(machine_id, position, 1)
            device.assets.get_mp4(machine_id, position, 2)
    log('assets ready')

    threads = [threading.Thread(target=device.serve, args=(args.port, True))]
    if args.extra_port:
        threads.append(threading.Thread(target=device.serve,
                                        args=(args.extra_port, False)))
    for thread in threads:
        thread.daemon = True
        thread.start()
    while True:
        time.sleep(3600)


if __name__ == '__main__':
    main()
# AI gen code end by ai