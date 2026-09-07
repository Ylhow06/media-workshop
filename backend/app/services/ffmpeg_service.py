"""FFmpeg 命令拼装与执行服务。

v1.2.0 架构变更：
- ffprobe 扩展返回 video_codec / audio_codec / r_frame_rate / sample_rate
- 输出扩展名规则从 operations.yaml 读取（不再硬编码 ext_map）
- 参数数据（编码器映射/CRF/水印默认值/滤镜模板/操作元数据）从 operations.yaml 读取
- build_ffmpeg_command 签名改为 (input_paths, ...) → (cmd, output_path, temp_files)
- 启动时校验「YAML 操作集合 ⊆ builder 注册集合」，防止配置与代码脱节
- run_ffmpeg 逻辑不变
"""

import asyncio
import json
import logging
import math
import os
import uuid
from fractions import Fraction
from typing import Any

from app.config import settings
from app.services import param_spec
from app.services.operation_config import ops_config

# ═══════════════════════════════════════════════════════════════════════════
# 文件类型判定
# ═══════════════════════════════════════════════════════════════════════════

_VIDEO_EXTENSIONS = {"mp4", "avi", "mov", "mkv", "flv", "webm"}
_AUDIO_EXTENSIONS = {"mp3", "wav", "aac", "flac", "ogg", "m4a", "wma"}
_IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "webp"}
_SUBTITLE_EXTENSIONS = {"srt", "ass"}          # v1.2.3 新增
_VALID_EXTENSIONS = _VIDEO_EXTENSIONS | _AUDIO_EXTENSIONS | _IMAGE_EXTENSIONS


def _is_video_file(filepath: str) -> bool:
    ext = os.path.splitext(filepath)[1].lstrip(".").lower()
    return ext in _VIDEO_EXTENSIONS


def _get_extension(filepath: str) -> str:
    """从文件路径中提取扩展名（不含点号）。"""
    _, ext = os.path.splitext(filepath)
    return ext.lstrip(".").lower() if ext else "mp4"


def _inside_dir(path: str, base_dir: str) -> bool:
    """判断 path 是否位于 base_dir 目录内（含 == 本身）。路径均须为 realpath 归一化。

    兼容 base_dir 以分隔符结尾的情形：先 strip 尾部分隔符再拼接 os.sep。
    """
    base = base_dir.rstrip(os.sep)
    return path == base or path.startswith(base + os.sep)


def detect_kind(filepath: str) -> str:
    """按扩展名判定文件类型。"""
    ext = _get_extension(filepath)
    if ext in _IMAGE_EXTENSIONS:
        return "image"
    if ext in _SUBTITLE_EXTENSIONS:             # v1.2.3 新增
        return "subtitle"
    if ext in _AUDIO_EXTENSIONS:
        return "audio"
    return "video" if ext in _VIDEO_EXTENSIONS else "unknown"


def _even(n: int) -> int:
    """对齐到偶数（ffmpeg 要求宽高为偶数）。"""
    return n - (n % 2)


def _parse_fps(fps_str: str) -> str:
    """将 ffprobe 帧率字符串（如 '30/1'）规范化为数字字符串（'30'）。"""
    try:
        return str(int(Fraction(fps_str)))
    except (ValueError, ZeroDivisionError):
        return "30"


# ═══════════════════════════════════════════════════════════════════════════
# ffprobe 扩展（v1.2.0：增加 codec 细分 + fps + sample_rate）
# ═══════════════════════════════════════════════════════════════════════════

async def ffprobe(file_path: str) -> dict:
    """获取音视频元信息。

    Returns 包含:
        duration, bit_rate, width, height, has_audio,
        video_codec, audio_codec, r_frame_rate, sample_rate
    """
    process = await asyncio.create_subprocess_exec(
        "ffprobe", "-v", "quiet",
        "-print_format", "json",
        "-show_format", "-show_streams",
        file_path,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    stdout, _ = await process.communicate()
    data = json.loads(stdout)

    result: dict[str, Any] = {}
    fmt = data.get("format", {})
    result["duration"] = float(fmt.get("duration", 0))
    result["bit_rate"] = int(fmt.get("bit_rate", 0))

    video_codec = audio_codec = None
    _r_frame_rate = ""
    sample_rate = ""

    for stream in data.get("streams", []):
        codec_name = stream.get("codec_name", "")
        stream_type = stream.get("codec_type", "")
        if stream_type == "video" and video_codec is None:
            video_codec = codec_name
            result["width"] = stream.get("width", 0)
            result["height"] = stream.get("height", 0)
            result["r_frame_rate"] = stream.get("r_frame_rate", "")
        elif stream_type == "audio" and audio_codec is None:
            audio_codec = codec_name
            sample_rate = stream.get("sample_rate", "")

    result["video_codec"] = video_codec
    result["audio_codec"] = audio_codec
    result["codec_name"] = video_codec or audio_codec   # 兼容旧字段
    result["has_audio"] = audio_codec is not None
    result["sample_rate"] = sample_rate
    return result


# ═══════════════════════════════════════════════════════════════════════════
# 输入校验（数量 + 类型，来自 YAML 元数据）
# ═══════════════════════════════════════════════════════════════════════════

def _validate_inputs(input_paths: list[str], operation: str) -> None:
    spec = ops_config.operations[operation]
    if len(input_paths) < spec.inputs.min:
        raise ValueError(
            f"{operation} 至少需要 {spec.inputs.min} 个输入文件，当前 {len(input_paths)} 个"
        )
    if spec.inputs.max is not None and len(input_paths) > spec.inputs.max:
        raise ValueError(
            f"{operation} 最多支持 {spec.inputs.max} 个输入文件，当前 {len(input_paths)} 个"
        )
    for p in input_paths:
        kind = detect_kind(p)
        if kind not in spec.inputs.kinds:
            raise ValueError(
                f"{operation} 不支持该输入类型（期望 {spec.inputs.kinds}）: {os.path.basename(p)}"
            )


# ═══════════════════════════════════════════════════════════════════════════
# 输出扩展名规则（从 YAML 读取，替代硬编码 ext_map）
# ═══════════════════════════════════════════════════════════════════════════

def _resolve_output_path(
    input_paths: list[str], output_dir: str, task_id: str,
    operation: str, params: dict,
) -> str:
    rule = ops_config.operations[operation].output_ext
    if rule.rule == "fixed":
        ext = rule.value
    elif rule.rule == "input":
        ext = _get_extension(input_paths[0])
    elif rule.rule == "param":
        ext = params.get(rule.param) or rule.default
    elif rule.rule == "video_or_input":
        ext = "mp4" if detect_kind(input_paths[0]) == "video" else _get_extension(input_paths[0])
    else:
        raise ValueError(f"未知输出扩展名规则: {rule.rule}")
    if ext not in _VALID_EXTENSIONS:
        raise ValueError(f"不支持的操作/格式: {operation}/{ext}")
    return os.path.join(output_dir, f"{task_id}.{ext}")


# ═══════════════════════════════════════════════════════════════════════════
# Builder 函数：每种操作一个独立的 FFmpeg 命令拼装函数
# 签名统一为 (input_paths: list[str], output_path: str, params: dict)
# 单文件操作取 input_paths[0]；多文件操作按需索引
# ═══════════════════════════════════════════════════════════════════════════

# ── v1.0.0 保留 ──

def _build_convert_format(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    fmt = params.get("output_format", "mp3")
    entry = ops_config.globals.format_codecs.get(fmt, {})
    has_video = entry.get("video") is not None
    has_audio = entry.get("audio") is not None
    cmd = ["ffmpeg", "-y", "-i", input_paths[0]]
    if not has_video:
        cmd += ["-vn"]
    if has_video:
        cmd += ["-c:v", entry["video"]]
    if has_audio:
        cmd += ["-c:a", entry["audio"]]
    if not has_video and not has_audio:
        cmd += ["-c", "copy"]
    cmd.append(output_path)
    return cmd


def _parse_time_to_seconds(time_str: str) -> float:
    """将时间字符串（如 '5s'、'00:00:05'、'5.5'）解析为秒数。"""
    time_str = time_str.strip()
    if time_str.endswith("s"):
        return float(time_str[:-1])
    if ":" in time_str:
        parts = time_str.split(":")
        if len(parts) == 3:
            h, m, s = parts
            return int(h) * 3600 + int(m) * 60 + float(s)
        elif len(parts) == 2:
            m, s = parts
            return int(m) * 60 + float(s)
    return float(time_str)


async def _build_trim(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """裁剪视频/音频片段。

    - duration 仅：从开头截取前 N 秒
    - start_time+duration：截取中间段
    - end_time：从末尾截取最后 N 秒（需 ffprobe 获取总时长）

    纯音频文件不添加视频编码器参数（-c:a copy）。
    """
    is_video = _is_video_file(input_paths[0])
    cmd = ["ffmpeg", "-y", "-i", input_paths[0]]

    if params.get("end_time"):
        info = await ffprobe(input_paths[0])
        total = info.get("duration", 0)
        end_sec = _parse_time_to_seconds(params["end_time"])
        start_sec = max(0.0, total - end_sec)
        cmd += ["-ss", str(start_sec), "-t", str(end_sec)]
    else:
        if params.get("start_time"):
            cmd += ["-ss", params["start_time"]]
        if params.get("duration"):
            cmd += ["-t", params["duration"]]

    if is_video:
        cmd += ["-c:v", "libx264", "-c:a", "aac"]
    else:
        cmd += ["-c:a", "copy"]
    cmd.append(output_path)
    return cmd


def _build_adjust_resolution(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    height = params.get("target_resolution", "720p").replace("p", "")
    return ["ffmpeg", "-y", "-i", input_paths[0],
            "-vf", f"scale=-2:{height}",
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_extract_audio(input_paths: list[str], output_path: str, _params: dict) -> list[str]:
    return ["ffmpeg", "-y", "-i", input_paths[0],
            "-vn", "-acodec", "libmp3lame", output_path]


# ── v1.1.0 新增 ──

def _render_watermark_image(
    text: str, font_path: str, font_size: int, output_path: str
) -> tuple[int, int]:
    """使用 PIL 渲染水印文字为透明 PNG，返回 (宽度, 高度)。"""
    from PIL import Image, ImageDraw, ImageFont

    try:
        font = ImageFont.truetype(font_path, font_size)
    except OSError:
        font = ImageFont.load_default()

    temp_img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    temp_draw = ImageDraw.Draw(temp_img)
    bbox = temp_draw.textbbox((0, 0), text, font=font)
    text_w = int(bbox[2] - bbox[0])
    text_h = int(bbox[3] - bbox[1])

    padding = 4
    img = Image.new("RGBA", (text_w + padding * 2, text_h + padding * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.text((padding, padding), text, font=font, fill=(255, 255, 255, 128))
    img.save(output_path, "PNG")
    return int(text_w + padding * 2), int(text_h + padding * 2)


def _build_add_watermark(input_paths: list[str], output_path: str, params: dict) -> tuple[list[str], list[str]]:
    """文字水印：PIL 渲染 PNG + ffmpeg overlay 叠加。返回 (cmd, [wm_png_path])。"""
    text = params.get("text")
    if not isinstance(text, str) or not text.strip():
        # 缺 text 属规划类错误（此前直接 params["text"] 抛 KeyError → 被当系统异常）
        raise ValueError("文字水印缺少文字内容（text），请补充要添加的文字")
    text = text.strip()
    # v1.3.1 F1：位置经 param_spec 读取（schema 默认/别名归一；非法值抛错，不静默回退）
    position = param_spec.get_value(
        "add_watermark", params, "position", default="bottom_right"
    )
    font_size = params.get("font_size", ops_config.globals.watermark.default_font_size)

    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in text)
    font_path = settings.WATERMARK_FONT_PATH_CJK if has_cjk else settings.WATERMARK_FONT_PATH

    wm_path = output_path.replace(".mp4", "_wm.png")
    _render_watermark_image(text, font_path, font_size, wm_path)

    margin = ops_config.globals.watermark.margin
    pos_expr = ops_config.globals.filters.overlay_positions[position]
    overlay = pos_expr.format(margin=margin)

    return (
        ["ffmpeg", "-y", "-i", input_paths[0], "-i", wm_path,
         "-filter_complex", overlay,
         "-c:v", "libx264", "-c:a", "aac", output_path],
        [wm_path],
    )


def _build_change_speed(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    speed = float(params["speed"])
    video_pts = 1.0 / speed
    inp = input_paths[0]
    if _is_video_file(inp):
        return [
            "ffmpeg", "-y", "-i", inp,
            "-filter_complex",
            f"[0:v]setpts={video_pts}*PTS[v];[0:a]atempo={speed}[a]",
            "-map", "[v]", "-map", "[a]",
            output_path
        ]
    else:
        return ["ffmpeg", "-y", "-i", inp,
                "-filter:a", f"atempo={speed}", output_path]


def _build_rotate(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    action_map = {
        "rotate_90":  "transpose=1",
        "rotate_180": "transpose=2,transpose=2",
        "rotate_270": "transpose=2",
        "flip_h":     "hflip",
        "flip_v":     "vflip",
    }
    vf = action_map.get(params["action"], "hflip")
    return ["ffmpeg", "-y", "-i", input_paths[0], "-vf", vf,
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_adjust_volume(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    volume = float(params["volume"])
    return ["ffmpeg", "-y", "-i", input_paths[0],
            "-af", f"volume={volume}", "-c:v", "copy", output_path]


async def _build_compress(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """异步 builder：需要 ffprobe 获取时长计算码率。"""
    quality = params.get("quality")
    target_mb = params.get("target_size_mb")
    cmd = ["ffmpeg", "-y", "-i", input_paths[0]]

    if target_mb:
        info = await ffprobe(input_paths[0])
        duration = info.get("duration", 60)
        if duration > 0:
            target_bitrate = int((target_mb * 8 * 1024 * 1024) / duration * 0.9)
            cmd += ["-b:v", str(target_bitrate)]
        else:
            cmd += ["-crf", str(ops_config.globals.crf_map.get("medium", 28))]
    else:
        crf = ops_config.globals.crf_map.get(quality or "medium", 28)
        cmd += ["-crf", str(crf)]

    preset = ops_config.globals.encode_preset
    cmd += ["-c:v", "libx264", "-c:a", "aac", "-preset", preset, output_path]
    return cmd


async def _build_crop(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """异步 builder：需要 ffprobe 获取原视频尺寸。"""
    w_ratio, h_ratio = params["aspect_ratio"].split(":")
    target_ratio = float(w_ratio) / float(h_ratio)

    info = await ffprobe(input_paths[0])
    orig_w = info.get("width", 1920)
    orig_h = info.get("height", 1080)
    orig_ratio = orig_w / orig_h if orig_h > 0 else 16 / 9

    if orig_ratio > target_ratio:
        new_w, new_h = int(orig_h * target_ratio), orig_h
        x, y = (orig_w - new_w) // 2, 0
    else:
        new_w, new_h = orig_w, int(orig_w / target_ratio)
        x, y = 0, (orig_h - new_h) // 2

    new_w -= new_w % 2
    new_h -= new_h % 2

    return ["ffmpeg", "-y", "-i", input_paths[0],
            "-vf", f"crop={new_w}:{new_h}:{x}:{y}",
            "-c:v", "libx264", "-c:a", "aac", output_path]


# ── v1.1.1 新增 ──

async def _build_reverse(input_paths: list[str], output_path: str, _params: dict):
    """倒放：音频整段 areverse；视频按时长自动选「整段」或「自动分段倒放」。

    reverse 滤镜需将整段视频解码缓存到内存，内存占用与时长正相关。
    视频时长 <= REVERSE_SEGMENT_SECONDS 时整段 reverse（单命令）；
    > 阈值时自动分段倒放（切分→逐段 reverse→concat 命令序列，见
    _build_reverse_segmented）。音频使用 areverse 滤镜，内存极小，不限制时长。

    Returns:
        单命令时返回 list[str]；分段倒放返回 (commands, temp_files)。
    """
    is_audio = detect_kind(input_paths[0]) == "audio"
    inp = input_paths[0]
    if is_audio:
        return ["ffmpeg", "-y", "-i", inp, "-af", "areverse", output_path]

    info = await ffprobe(inp)
    duration = info.get("duration", 0)
    # 分段倒放：整体时长超单段阈值（整体无上限）
    if duration > settings.REVERSE_SEGMENT_SECONDS:
        return await _build_reverse_segmented(
            inp, output_path, duration, has_audio=bool(info.get("has_audio"))
        )

    # 整段 reverse（单命令）：画面与声音同时倒放 / 无音轨仅倒画面
    cmd = ["ffmpeg", "-y", "-i", inp]
    if info.get("has_audio"):
        cmd += ["-filter_complex", "[0:v]reverse[v];[0:a]areverse[a]",
                "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-c:a", "aac"]
    else:
        cmd += ["-vf", "reverse", "-c:v", "libx264"]
    cmd.append(output_path)
    return cmd


async def _build_reverse_segmented(
    inp: str, output_path: str, duration: float, has_audio: bool,
):
    """长视频自动分段倒放（内存友好），返回命令序列 + 中间文件。

    策略（v1.3 修正版：先切段、再逐段倒放，避免 seek 与 reverse 同命令内容错乱）：
      1. 把源切成 N 段正序干净片段 seg_i（输出端 seek：-ss/-t 放 -i 后，精确裁剪、不 reverse）
      2. 对每段 seg_i 单独 reverse → 倒放段 rseg_i（作用在时长确定、干净的片段上）
      3. 倒序 concat：将 rseg_N..rseg_1 统一重编码拼成倒放的无声视频 silent
      4. 音频整段 areverse（内存极小）输出 audio_rev
      5. 合并倒放无声视频 + 倒放音频 → 最终 output_path

    无音轨视频仅走 1+2+3，concat 直接输出到 output_path。

    旧实现将「-ss 前置 input-seek + reverse」放同一命令，实测在部分 ffmpeg/源上会
    读串到文件末尾，导致各段内容错乱、时长不一（画面只剩末段）。故拆成两步。

    Returns:
        (commands: list[list[str]], temp_files: list[str])
    """
    seg = settings.REVERSE_SEGMENT_SECONDS
    num = max(1, math.ceil(duration / seg))
    prefix_root = os.path.splitext(output_path)[0]  # /.../{task_id}
    directory = os.path.dirname(output_path) or "."

    commands: list[list[str]] = []
    temp_files: list[str] = []

    # 1. 切 N 段正序片段 seg_i（输出端 seek 精确裁剪，纯剪切重编码，不含 reverse）
    segs: list[str] = []
    for i in range(1, num + 1):
        start = (i - 1) * seg
        seg_dur = min(seg, max(duration - start, 0.0))  # 末段可能不足 seg
        seg_path = f"{prefix_root}_seg{i}.mp4"
        segs.append(seg_path)
        temp_files.append(seg_path)
        commands.append([
            "ffmpeg", "-y",
            "-i", inp,
            "-ss", f"{start}", "-t", f"{seg_dur}",
            "-an",
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            seg_path,
        ])

    # 2. 对每段单独 reverse → 倒放段 rseg_i（作用在时长确定、内容干净的片段上）
    rsegs: list[str] = []
    for i, seg_path in enumerate(segs, 1):
        rseg_path = f"{prefix_root}_rseg{i}.mp4"
        rsegs.append(rseg_path)
        temp_files.append(rseg_path)
        commands.append([
            "ffmpeg", "-y",
            "-i", seg_path,
            "-vf", "reverse",
            "-an",
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            rseg_path,
        ])

    # 3. 倒序 concat 拼成倒放无声视频（无音轨时即最终结果）
    #    concat demuxer 会把列表内 file 路径相对「列表文件所在目录」解析；
    #    而 output_path/RESULT_DIR 在 Windows 下可能是相对路径（./data/results\），
    #    若列表内容也写相对路径会再叠一层前缀（如 ./data/results\./data/results\...）
    #    → 找不到文件。故列表内统一写绝对路径。
    concat_list = os.path.join(directory, f"{prefix_root.rsplit(os.sep, 1)[-1]}_concat.txt")
    with open(concat_list, "w", encoding="utf-8") as f:
        for rp in reversed(rsegs):
            f.write(f"file '{os.path.abspath(rp)}'\n")
    temp_files.append(concat_list)

    if has_audio:
        silent_path = f"{prefix_root}_silent.mp4"
        temp_files.append(silent_path)
        commands.append([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
            "-an", "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            silent_path,
        ])
        # 3. 音频整段 areverse
        audio_rev = f"{prefix_root}_audio_rev.m4a"
        temp_files.append(audio_rev)
        commands.append([
            "ffmpeg", "-y", "-i", inp,
            "-af", "areverse", "-vn", "-c:a", "aac",
            audio_rev,
        ])
        # 4. 合并倒放无声视频 + 倒放音频 → 最终 output_path
        commands.append([
            "ffmpeg", "-y",
            "-i", silent_path, "-i", audio_rev,
            "-map", "0:v", "-map", "1:a",
            "-c:v", "copy", "-c:a", "aac",
            output_path,
        ])
    else:
        # 无音轨：concat 直接输出到最终结果
        commands.append([
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", concat_list,
            "-c:v", "libx264", "-crf", "18", "-preset", "fast",
            output_path,
        ])

    return commands, temp_files


# ── v1.2.0 新增：多文件操作 ──

async def _build_merge_videos(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """合并视频：filter_complex concat，统一 scale/fps/采样率到第一个文件，重编码 mp4。

    所有输入统一缩放到第一个文件的分辨率（letterbox 不变形），
    帧率统一为第一个文件的帧率，音频统一 48000Hz。
    v1.3 sources 重构：input_paths 已由执行器按 sources 有序选好（顺序即合并顺序）。
    """
    chosen = list(input_paths)
    n = len(chosen)

    ref = await ffprobe(chosen[0])
    w = _even(ref.get("width", 1920))
    h = _even(ref.get("height", 1080))
    fps = _parse_fps(ref.get("r_frame_rate", "30/1"))

    cmd = ["ffmpeg", "-y"]
    for p in chosen:
        cmd += ["-i", p]

    scale_filter = ops_config.globals.filters.scale_fit.format(w=w, h=h)
    parts = []
    for i in range(n):
        parts.append(f"[{i}:v]{scale_filter},fps={fps}[v{i}]")
        parts.append(f"[{i}:a]aresample=48000[a{i}]")
    concat = ops_config.globals.filters.concat_video.format(n=n)
    labels = "".join(f"[v{i}][a{i}]" for i in range(n))
    parts.append(f"{labels}{concat}[v][a]")

    preset = ops_config.globals.encode_preset
    cmd += ["-filter_complex", ";".join(parts),
            "-map", "[v]", "-map", "[a]",
            "-c:v", "libx264", "-c:a", "aac",
            "-preset", preset, output_path]
    return cmd


async def _build_merge_audios(
    input_paths: list[str], output_path: str, params: dict,
) -> tuple[list[str], list[str]]:
    """音频拼接：同编码且输出格式=输入格式 → concat demuxer copy；否则 filter_complex 重编码。

    Returns:
        (cmd, temp_files) —— temp_files 含 concat 列表文件（demuxer 模式时需要清理）
    v1.3 sources 重构：input_paths 已由执行器按 sources 有序选好（顺序即拼接顺序）。
    """
    chosen = list(input_paths)
    out_fmt = params.get("output_format", "mp3")
    n = len(chosen)

    infos = [await ffprobe(p) for p in chosen]
    codecs = {info.get("audio_codec") for info in infos}
    src_fmt = _get_extension(chosen[0])
    temp_files: list[str] = []

    if len(codecs) == 1 and src_fmt == out_fmt:
        # 同编码 + 同格式 → concat demuxer stream copy（最快）
        list_path = os.path.join(settings.UPLOAD_DIR, f"concat_{uuid.uuid4().hex}.txt")
        with open(list_path, "w", encoding="utf-8") as f:
            for p in chosen:
                f.write(f"file '{p}'\n")
        temp_files.append(list_path)
        return (
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", list_path,
             "-c", "copy", output_path],
            temp_files,
        )

    # 异编码 / 异格式 → filter_complex concat 重编码
    cmd = ["ffmpeg", "-y"]
    for p in chosen:
        cmd += ["-i", p]
    parts = [f"[{i}:a]aresample=48000[a{i}]" for i in range(n)]
    concat = ops_config.globals.filters.concat_audio.format(n=n)
    labels = "".join(f"[a{i}]" for i in range(n))
    parts.append(f"{labels}{concat}[a]")
    acodec = ops_config.globals.format_codecs.get(out_fmt, {}).get("audio")
    if not acodec:
        raise ValueError(f"不支持的输出格式: {out_fmt}")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[a]", "-c:a", acodec, output_path]
    return cmd, temp_files


async def _build_replace_audio(
    input_paths: list[str], output_path: str, params: dict,
) -> list[str]:
    """替换音轨：apad 静音补齐 + -t 截断，双保险对齐视频时长。

    v1.3 sources 重构：input_paths[0]=视频、input_paths[1]=音频（执行器按 sources 已排好）。
    """
    video_path = input_paths[0]
    audio_path = input_paths[1]
    if detect_kind(video_path) != "video":
        raise ValueError(f"replace_audio 主输入非视频文件: {video_path}")
    if detect_kind(audio_path) != "audio":
        raise ValueError(f"replace_audio 第二输入非音频文件: {audio_path}")

    info = await ffprobe(video_path)
    vid_dur = info.get("duration", 0)
    if vid_dur <= 0:
        raise ValueError("无法获取视频时长，无法对齐音轨")

    return [
        "ffmpeg", "-y",
        "-i", video_path, "-i", audio_path,
        "-map", "0:v", "-map", "1:a",
        "-af", "apad", "-t", str(vid_dur),
        "-c:v", "libx264", "-c:a", "aac",
        "-preset", ops_config.globals.encode_preset,
        output_path,
    ]


async def _build_add_image_watermark(
    input_paths: list[str], output_path: str, params: dict,
) -> list[str]:
    """图片水印：按视频宽度比例缩放图片，overlay 叠加。

    v1.3 sources 重构：input_paths[0]=视频、input_paths[1]=图片（执行器按 sources 已排好）。
    """
    video_path = input_paths[0]
    image_path = input_paths[1]
    if detect_kind(video_path) != "video":
        raise ValueError(f"add_image_watermark 主输入非视频文件: {video_path}")
    if detect_kind(image_path) != "image":
        raise ValueError(f"add_image_watermark 第二输入非图片文件: {image_path}")

    # v1.3.1 F1：位置经 param_spec 读取（schema 默认/别名归一；非法值抛错，不静默回退）
    position = param_spec.get_value(
        "add_image_watermark", params, "position", default="bottom_right"
    )
    scale = float(params.get("scale", ops_config.globals.image_watermark.default_scale))
    lo, hi = ops_config.globals.image_watermark.scale_range
    scale = max(lo, min(hi, scale))

    info = await ffprobe(video_path)
    vw = info.get("width", 1920)
    target_w = _even(int(vw * scale))

    margin = ops_config.globals.watermark.margin
    pos_expr = ops_config.globals.filters.overlay_positions[position]
    overlay = pos_expr.format(margin=margin)

    return [
        "ffmpeg", "-y",
        "-i", video_path, "-i", image_path,
        "-filter_complex",
        f"[1:v]scale={target_w}:-1[img];[0:v][img]{overlay}",
        "-c:v", "libx264", "-c:a", "aac",
        "-preset", ops_config.globals.encode_preset,
        output_path,
    ]


async def _build_mix_audio(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """混音：amix normalize=1 自动均衡各轨音量。

    v1.3 sources 重构：input_paths 已由执行器按 sources 有序选好（顺序即混音轨道顺序）。
    """
    chosen = list(input_paths)
    n = len(chosen)
    out_fmt = params.get("output_format", "mp3")

    cmd = ["ffmpeg", "-y"]
    for p in chosen:
        cmd += ["-i", p]
    parts = [f"[{i}:a]aresample=48000[a{i}]" for i in range(n)]
    amix = ops_config.globals.filters.amix.format(n=n)
    labels = "".join(f"[a{i}]" for i in range(n))
    parts.append(f"{labels}{amix}[a]")
    acodec = ops_config.globals.format_codecs.get(out_fmt, {}).get("audio")
    if not acodec:
        raise ValueError(f"不支持的输出格式: {out_fmt}")
    cmd += ["-filter_complex", ";".join(parts), "-map", "[a]", "-c:a", acodec, output_path]
    return cmd


# ── v1.2.1 新增：配音混音 / 去除原生音轨 ──

async def _build_add_audio_track(
    input_paths: list[str], output_path: str, params: dict,
) -> list[str]:
    """添加音轨（配音）：视频有原音轨时与原声混音（保留原声），无音轨时直接添加。

    v1.3 sources 重构：input_paths[0]=视频、input_paths[1]=音频（执行器按 sources 已排好）。
    对齐策略与 replace_audio 一致：apad 静音补齐 + -t 截断，双保险对齐视频时长。
    """
    video_path = input_paths[0]
    audio_path = input_paths[1]
    if detect_kind(video_path) != "video":
        raise ValueError(f"add_audio_track 主输入非视频文件: {video_path}")
    if detect_kind(audio_path) != "audio":
        raise ValueError(f"add_audio_track 第二输入非音频文件: {audio_path}")

    info = await ffprobe(video_path)
    vid_dur = info.get("duration", 0)
    if vid_dur <= 0:
        raise ValueError("无法获取视频时长，无法对齐音轨")

    cmd = ["ffmpeg", "-y", "-i", video_path, "-i", audio_path]
    if info.get("has_audio"):
        # 视频有原音轨 → 与原声混音（amix normalize=1 自动均衡，保留原声）
        amix = ops_config.globals.filters.amix.format(n=2)
        cmd += [
            "-filter_complex",
            f"[0:a]aresample=48000[a0];[1:a]aresample=48000[a1];[a0][a1]{amix},apad[a]",
            "-map", "0:v", "-map", "[a]",
        ]
    else:
        # 视频无音轨 → 直接添加音轨（等效"添加配音"）
        cmd += [
            "-filter_complex",
            "[1:a]aresample=48000,apad[a]",
            "-map", "0:v", "-map", "[a]",
        ]
    cmd += [
        "-t", str(vid_dur),
        "-c:v", "libx264", "-c:a", "aac",
        "-preset", ops_config.globals.encode_preset,
        output_path,
    ]
    return cmd


def _build_remove_audio(input_paths: list[str], output_path: str, _params: dict) -> list[str]:
    """去除视频原生音轨：-an 删除音频流，视频流 -c:v copy 不重编码（与 adjust_volume 一致）。"""
    return [
        "ffmpeg", "-y",
        "-i", input_paths[0],
        "-an", "-c:v", "copy",
        output_path,
    ]


# ── v1.2.2 新增：图像增强 / 降噪 / 音高变换 ──

def _build_enhance(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """视频图像增强：boxblur 柔化 + unsharp 锐化 + eq 提亮（轻美颜近似，不含人脸形变）。"""
    strength = params.get("strength", "medium")
    spec = ops_config.globals.enhance_strength.get(
        strength, ops_config.globals.enhance_strength["medium"]
    )
    fc = ops_config.globals.filters.enhance.format(
        blur_radius=spec.blur_radius,
        blend_opacity=spec.blend_opacity,
        unsharp_amount=spec.unsharp_amount,
        brightness=spec.brightness,
        saturation=spec.saturation,
    )
    return [
        "ffmpeg", "-y", "-i", input_paths[0],
        "-filter_complex", fc,
        "-map", "[v]", "-map", "0:a?",
        "-c:v", "libx264", "-c:a", "aac",
        "-preset", ops_config.globals.encode_preset,
        output_path,
    ]


def _build_denoise_audio(input_paths: list[str], output_path: str, _params: dict) -> list[str]:
    """音频降噪：afftdn FFT 频谱降噪。支持音频文件与视频（仅处理音轨，画面 -c:v copy）。"""
    nf = ops_config.globals.denoise_audio.nf
    is_video = detect_kind(input_paths[0]) == "video"
    ext = _get_extension(output_path)
    acodec = ops_config.globals.format_codecs.get(ext, {}).get("audio")
    cmd = ["ffmpeg", "-y", "-i", input_paths[0], "-af", f"afftdn=nf={nf}"]
    if is_video:
        cmd += ["-c:v", "copy"]   # 视频：仅音频重编码，画面无损
    if acodec:
        cmd += ["-c:a", acodec]
    cmd.append(output_path)
    return cmd


def _build_denoise_video(input_paths: list[str], output_path: str, _params: dict) -> list[str]:
    """视频画面降噪：hqdn3d 时域+空域降噪，输出 mp4 重编码。"""
    vf = ops_config.globals.denoise_video.filter
    return ["ffmpeg", "-y", "-i", input_paths[0], "-vf", vf,
            "-c:v", "libx264", "-c:a", "aac",
            "-preset", ops_config.globals.encode_preset, output_path]


async def _build_pitch_shift(input_paths: list[str], output_path: str, params: dict) -> list[str]:
    """音高变换：变调不变速（asetrate + aresample + atempo），需 ffprobe 取采样率。

    ratio = 2^(s/12)（升为正）；atempo 补偿 tempo = 2^(-s/12)，保证时长不变。
    ±12 半音（ratio∈[0.5,2]）对应单段 atempo 的 0.5~2.0 上限。
    """
    semitones = int(params["semitones"])
    if not -12 <= semitones <= 12:
        raise ValueError("semitones 必须在 -12 ~ +12 之间")

    info = await ffprobe(input_paths[0])
    sr = info.get("sample_rate") or 44100
    ratio = 2 ** (semitones / 12)
    tempo = 2 ** (-semitones / 12)
    af = ops_config.globals.filters.pitch_shift.format(
        sr=sr, ratio=round(ratio, 6), tempo=round(tempo, 6)
    )

    is_video = detect_kind(input_paths[0]) == "video"
    cmd = ["ffmpeg", "-y", "-i", input_paths[0], "-af", af]
    if is_video:
        cmd += ["-c:v", "copy"]   # 视频：仅音频重编码，画面无损
    cmd.append(output_path)
    return cmd


# ── v1.2.3 新增：字幕烧录 ──

async def _build_burn_subtitle(
    input_paths: list[str], output_path: str, params: dict,
) -> list[str]:
    """字幕烧录：subtitles 滤镜（libass），视频+音频重编码输出 mp4。

    v1.3 sources 重构：input_paths[0]=视频、input_paths[1]=字幕（执行器按 sources 已排好）。
    """
    video_path = input_paths[0]
    subtitle_path = input_paths[1]
    if detect_kind(video_path) != "video":
        raise ValueError(f"burn_subtitle 主输入非视频文件: {video_path}")
    if detect_kind(subtitle_path) != "subtitle":
        raise ValueError(f"burn_subtitle 第二输入非字幕文件: {subtitle_path}")

    font_size = int(params.get("font_size", 24))
    # 路径安全处理：
    # - Windows 反斜杠 → 正斜杠：ffmpeg 滤镜中 `\` 是转义符，会吞掉路径分隔符（Linux 本就用 /）
    # - 转义单引号后放入 '...' 引用（盘符冒号 C: 由引号保护，无需转义）
    escaped = subtitle_path.replace("\\", "/").replace("'", "\\'")
    vf = f"subtitles=filename='{escaped}':force_style='FontSize={font_size},Alignment=2'"

    return ["ffmpeg", "-y",
            "-i", video_path,
            "-vf", vf,
            "-c:v", "libx264", "-c:a", "aac",
            "-preset", ops_config.globals.encode_preset,
            output_path]


# ═══════════════════════════════════════════════════════════════════════════
# 策略字典 + 派发入口
# ═══════════════════════════════════════════════════════════════════════════

_OPERATION_BUILDERS: dict[str, callable] = {
    # v1.0.0 单文件
    "convert_format":     _build_convert_format,
    "trim":               _build_trim,
    "adjust_resolution":  _build_adjust_resolution,
    "extract_audio":      _build_extract_audio,
    # v1.1.0 单文件
    "add_watermark":      _build_add_watermark,
    "change_speed":       _build_change_speed,
    "rotate":             _build_rotate,
    "adjust_volume":      _build_adjust_volume,
    "compress":           _build_compress,
    "crop":               _build_crop,
    # v1.1.1 单文件
    "reverse":            _build_reverse,
    # v1.2.0 多文件
    "merge_videos":       _build_merge_videos,
    "merge_audios":       _build_merge_audios,
    "replace_audio":      _build_replace_audio,
    "add_image_watermark": _build_add_image_watermark,
    "mix_audio":          _build_mix_audio,
    # v1.2.1 新增
    "add_audio_track":    _build_add_audio_track,
    "remove_audio":       _build_remove_audio,
    # v1.2.2 新增
    "enhance":            _build_enhance,
    "denoise_audio":      _build_denoise_audio,
    "denoise_video":      _build_denoise_video,
    "pitch_shift":        _build_pitch_shift,
    # v1.2.3 新增
    "burn_subtitle":      _build_burn_subtitle,
}

# 启动时一致性校验：YAML 定义了操作必须有对应 builder
_missing_builders = set(ops_config.operations) - set(_OPERATION_BUILDERS)
if _missing_builders:
    raise RuntimeError(
        f"operations.yaml 定义了但未注册 builder 的操作: {sorted(_missing_builders)}"
    )


async def build_ffmpeg_command(
    input_paths: list[str], output_dir: str, task_id: str,
    operation: str, params: dict,
) -> tuple[list[list[str]], str, list[str]]:
    """拼装 FFmpeg 命令序列（v1.3/阶段4：支持单操作展开多命令，如分段倒放）。

    Args:
        input_paths: 输入文件路径列表（执行器已按该步 sources 有序选好；顺序即多文件操作
            的消费顺序。单文件操作即作用于其 [0]）
        output_dir: 输出目录，必须在 RESULT_DIR 下
        task_id: 任务 UUID，用作输出文件名前缀
        operation: 操作类型（tool name）
        params: AI 返回的结构化参数字典

    Returns:
        (commands, output_path, temp_files)
        commands: 需依次执行的命令列表，每条是 list[str]（单操作通常 1 条；
                  分段倒放会展开为切分/逐段reverse/concat 等多条）
        output_path: 最后一条命令的最终输出文件（= 本操作结果）
        temp_files: 本次拼装产生的临时文件（concat 列表、水印 PNG、分段中间段等），
                    由调用方在任务结束后统一清理；无临时文件时为空列表

    Raises:
        ValueError: 路径不在白名单内、操作类型不支持、输入校验失败、扩展名非法
    """
    # 1. 路径白名单（所有输入）：允许 UPLOAD_DIR 与 RESULT_DIR 两个目录下文件。
    #    v1.3 sources 重构：多步执行时第 N 步输入 = 上一步写到 RESULT_DIR/{task_id}/
    #    的中间产物（白名单必须放行 RESULT_DIR，否则第 2 步起必失败 = 原 B1）。
    #    执行器层已保证只把本任务上传文件与本任务中间产物传入，此处仅做目录级
    #    路径穿越/外部目录防护。
    upload_dir = os.path.realpath(settings.UPLOAD_DIR)
    result_dir = os.path.realpath(settings.RESULT_DIR)
    for p in input_paths:
        real = os.path.realpath(p)
        if not _inside_dir(real, upload_dir) and not _inside_dir(real, result_dir):
            raise ValueError(f"非法输入路径: {p}")
    real_output = os.path.realpath(output_dir)
    if not _inside_dir(real_output, result_dir):
        raise ValueError("非法输出路径")

    # 2. 操作与输入校验（数量 + 类型，来自 YAML 元数据）
    if operation not in ops_config.operations:
        raise ValueError(f"不支持的操作类型: {operation}")
    _validate_inputs(input_paths, operation)

    # 3. 输出路径（YAML output_ext 规则）
    output_path = _resolve_output_path(input_paths, output_dir, task_id, operation, params)

    # 4. 派发 builder
    builder = _OPERATION_BUILDERS[operation]
    result = await builder(input_paths, output_path, params) if asyncio.iscoroutinefunction(builder) \
        else builder(input_paths, output_path, params)

    # 兼容多种 builder 返回：
    #   cmd (list[str]) 单命令
    #   (cmd, temp_files)                    单命令 + 临时文件
    #   (commands: list[list[str]], temp_files)  多命令 + 临时文件（分段倒放）
    if isinstance(result, tuple):
        first, temp_files = result[0], list(result[1]) if len(result) > 1 else []
    else:
        first, temp_files = result, []
    # 区分「单条命令」(元素为 str) 与「多命令序列」(元素为 list)
    if first and isinstance(first[0], list):
        commands: list[list[str]] = first
    else:
        commands = [first]
    return commands, output_path, temp_files


# ═══════════════════════════════════════════════════════════════════════════
# run_ffmpeg — 详细错误只写日志，对用户返回统一友好描述
# ═══════════════════════════════════════════════════════════════════════════

logger = logging.getLogger(__name__)

# FFmpeg 执行失败时对用户的统一描述（技术细节通过日志排查）
FFMPEG_ERROR_MESSAGE = "文件处理失败，请稍后重试或检查文件是否有效"


async def run_ffmpeg(cmd: list[str]) -> tuple[bool, str]:
    """异步执行 FFmpeg 命令。

    Args:
        cmd: FFmpeg 命令行参数列表

    Returns:
        (True, "") 成功时；(False, 统一友好描述) 失败时。
        失败的具体错误信息（stderr/退出码/超时等）仅记录到服务日志，不返回给上层。
    """
    cmd_str = " ".join(cmd)
    try:
        process = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout, stderr = await asyncio.wait_for(
                process.communicate(),
                timeout=settings.FFMPEG_TIMEOUT_SECONDS,
            )
        except asyncio.TimeoutError:
            process.kill()
            await process.wait()
            timeout_minutes = settings.FFMPEG_TIMEOUT_SECONDS // 60
            logger.error(
                "FFmpeg 处理超时（>%s 分钟）: %s", timeout_minutes, cmd_str
            )
            return False, FFMPEG_ERROR_MESSAGE

        if process.returncode == 0:
            return True, ""

        stderr_text = stderr.decode("utf-8", errors="replace").strip()
        stdout_text = stdout.decode("utf-8", errors="replace").strip()
        logger.error(
            "FFmpeg 执行失败（退出码 %s）\n命令: %s\nstderr:\n%s\nstdout:\n%s",
            process.returncode, cmd_str, stderr_text, stdout_text,
        )
        return False, FFMPEG_ERROR_MESSAGE

    except FileNotFoundError:
        logger.error("FFmpeg 未安装，无法执行命令: %s", cmd_str)
        return False, "服务器处理服务异常，请稍后重试"
