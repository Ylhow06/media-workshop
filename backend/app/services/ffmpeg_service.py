import os
import asyncio
import json
from app.config import settings

# 合法的输出扩展名
_VALID_EXTENSIONS = {"mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv", "ogg", "m4a", "wma"}


async def ffprobe(file_path: str) -> dict:
    """获取音视频元信息。

    Returns: {"width": 1920, "height": 1080, "duration": 120.5,
              "bit_rate": 2000000, "codec_name": "h264",
              "has_audio": true, ...}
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

    result = {}
    fmt = data.get("format", {})
    result["duration"] = float(fmt.get("duration", 0))
    result["bit_rate"] = int(fmt.get("bit_rate", 0))

    for stream in data.get("streams", []):
        result["codec_name"] = stream.get("codec_name", "")
        if stream.get("codec_type") == "video":
            result["width"] = stream.get("width", 0)
            result["height"] = stream.get("height", 0)
            break
    # v1.1.1 新增：是否含音频流（reverse 等操作据此决定音轨处理）
    result["has_audio"] = any(
        s.get("codec_type") == "audio" for s in data.get("streams", [])
    )
    return result


_VIDEO_EXTENSIONS = {"mp4", "avi", "mov", "mkv", "flv", "webm"}


def _is_video_file(filepath: str) -> bool:
    ext = os.path.splitext(filepath)[1].lstrip(".").lower()
    return ext in _VIDEO_EXTENSIONS


def _get_extension(filepath: str) -> str:
    """从文件路径中提取扩展名（不含点号）。"""
    _, ext = os.path.splitext(filepath)
    return ext.lstrip(".").lower() if ext else "mp4"


def _resolve_output_path(
    input_path: str, output_dir: str, task_id: str, operation: str, params: dict
) -> str:
    ext_map: dict[str, str] = {
        "convert_format":    params.get("output_format", "mp4"),
        "trim":              _get_extension(input_path),
        "adjust_resolution": "mp4",
        "extract_audio":     "mp3",
        "add_watermark":     "mp4",
        "change_speed":      "mp4" if _is_video_file(input_path) else _get_extension(input_path),
        "rotate":            "mp4",
        "adjust_volume":     _get_extension(input_path),
        "compress":          "mp4",
        "crop":              "mp4",
        "reverse":           "mp4" if _is_video_file(input_path) else _get_extension(input_path),
    }
    ext = ext_map.get(operation)
    if ext is None or ext not in _VALID_EXTENSIONS:
        raise ValueError(f"不支持的操作/格式: {operation}/{ext}")
    return os.path.join(output_dir, f"{task_id}.{ext}")


# ═══════════════════════════════════════════════════════════════════════════
# Builder 函数：每种操作一个独立的 FFmpeg 命令拼装函数
# ═══════════════════════════════════════════════════════════════════════════

# ── v1.0.0 保留（从 if-elif 中提取为独立函数） ──

def _build_convert_format(input_path: str, output_path: str, params: dict) -> list[str]:
    fmt = params.get("output_format", "mp4")
    cmd = ["ffmpeg", "-y", "-i", input_path]
    if fmt == "mp3":
        cmd += ["-vn", "-acodec", "libmp3lame"]
    elif fmt == "mp4":
        cmd += ["-c:v", "libx264", "-c:a", "aac"]
    elif fmt == "ogg":
        cmd += ["-vn", "-acodec", "libvorbis"]
    else:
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


async def _build_trim(input_path: str, output_path: str, params: dict) -> list[str]:
    """裁剪视频/音频片段。

    - duration 仅：从开头截取前 N 秒
    - start_time+duration：截取中间段
    - end_time：从末尾截取最后 N 秒（需 ffprobe 获取总时长）

    音频文件（无视频流）不添加视频编码器参数，避免 MP3/m4a 等格式报错。
    """
    is_video = _is_video_file(input_path)
    cmd = ["ffmpeg", "-y", "-i", input_path]

    if params.get("end_time"):
        # 从末尾截取：ffprobe 获取总时长 → ss = total - end_time
        info = await ffprobe(input_path)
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
        # 纯音频：直接复制原音频流，避免 AAC 编码流写入 MP3 容器时报错
        cmd += ["-c:a", "copy"]
    cmd.append(output_path)
    return cmd


def _build_adjust_resolution(input_path: str, output_path: str, params: dict) -> list[str]:
    height = params.get("target_resolution", "720p").replace("p", "")
    return ["ffmpeg", "-y", "-i", input_path, "-vf", f"scale=-2:{height}",
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_extract_audio(input_path: str, output_path: str, _params: dict) -> list[str]:
    return ["ffmpeg", "-y", "-i", input_path, "-vn", "-acodec", "libmp3lame", output_path]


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

    # 测量文字尺寸
    temp_img = Image.new("RGBA", (1, 1), (0, 0, 0, 0))
    temp_draw = ImageDraw.Draw(temp_img)
    bbox = temp_draw.textbbox((0, 0), text, font=font)
    text_w = int(bbox[2] - bbox[0])
    text_h = int(bbox[3] - bbox[1])

    # 创建透明 PNG（白色 50% 透明度）
    padding = 4
    img = Image.new("RGBA", (text_w + padding * 2, text_h + padding * 2), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.text((padding, padding), text, font=font, fill=(255, 255, 255, 128))
    img.save(output_path, "PNG")
    return int(text_w + padding * 2), int(text_h + padding * 2)


def _build_add_watermark(input_path: str, output_path: str, params: dict) -> list[str]:
    """使用 PIL 渲染水印图片 + ffmpeg overlay 叠加（避免 Windows drawtext 崩溃）。

    overlay 滤镜使用 main_w/main_h/overlay_w/overlay_h 内部变量，
    无需 ffprobe 获取视频尺寸。
    """
    text = params["text"]
    position = params.get("position", "bottom_right")
    font_size = params.get("font_size", 24)

    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in text)
    font_path = settings.WATERMARK_FONT_PATH_CJK if has_cjk else settings.WATERMARK_FONT_PATH

    wm_path = output_path.replace(".mp4", "_wm.png")
    _render_watermark_image(text, font_path, font_size, wm_path)

    margin = 20
    pos_map = {
        "top_left":     f"overlay={margin}:{margin}",
        "top_right":    f"overlay=main_w-overlay_w-{margin}:{margin}",
        "bottom_left":  f"overlay={margin}:main_h-overlay_h-{margin}",
        "bottom_right": f"overlay=main_w-overlay_w-{margin}:main_h-overlay_h-{margin}",
        "center":       "overlay=(main_w-overlay_w)/2:(main_h-overlay_h)/2",
    }

    overlay_expr = pos_map.get(position, pos_map["bottom_right"])
    return ["ffmpeg", "-y", "-i", input_path, "-i", wm_path,
            "-filter_complex", overlay_expr,
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_change_speed(input_path: str, output_path: str, params: dict) -> list[str]:
    speed = float(params["speed"])
    video_pts = 1.0 / speed
    cmd = ["ffmpeg", "-y", "-i", input_path]
    if _is_video_file(input_path):
        cmd += ["-filter_complex",
                f"[0:v]setpts={video_pts}*PTS[v];[0:a]atempo={speed}[a]",
                "-map", "[v]", "-map", "[a]"]
    else:
        cmd += ["-filter:a", f"atempo={speed}"]
    cmd.append(output_path)
    return cmd


def _build_rotate(input_path: str, output_path: str, params: dict) -> list[str]:
    action_map = {
        "rotate_90":  "transpose=1",
        "rotate_180": "transpose=2,transpose=2",
        "rotate_270": "transpose=2",
        "flip_h":     "hflip",
        "flip_v":     "vflip",
    }
    vf = action_map.get(params["action"], "hflip")
    return ["ffmpeg", "-y", "-i", input_path, "-vf", vf,
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_adjust_volume(input_path: str, output_path: str, params: dict) -> list[str]:
    volume = float(params["volume"])
    return ["ffmpeg", "-y", "-i", input_path, "-af", f"volume={volume}",
            "-c:v", "copy", output_path]


async def _build_compress(input_path: str, output_path: str, params: dict) -> list[str]:
    """异步 builder：需要 ffprobe 获取时长计算码率。"""
    quality = params.get("quality")
    target_mb = params.get("target_size_mb")
    cmd = ["ffmpeg", "-y", "-i", input_path]

    if target_mb:
        info = await ffprobe(input_path)
        duration = info.get("duration", 60)
        if duration > 0:
            target_bitrate = int((target_mb * 8 * 1024 * 1024) / duration * 0.9)
            cmd += ["-b:v", str(target_bitrate)]
        else:
            cmd += ["-crf", "28"]
    else:
        crf = settings.COMPRESS_QUALITY_CRF.get(quality or "medium", 28)
        cmd += ["-crf", str(crf)]

    cmd += ["-c:v", "libx264", "-c:a", "aac", "-preset", "medium", output_path]
    return cmd


async def _build_crop(input_path: str, output_path: str, params: dict) -> list[str]:
    """异步 builder：需要 ffprobe 获取原视频尺寸。"""
    w_ratio, h_ratio = params["aspect_ratio"].split(":")
    target_ratio = float(w_ratio) / float(h_ratio)

    info = await ffprobe(input_path)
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

    return ["ffmpeg", "-y", "-i", input_path, "-vf", f"crop={new_w}:{new_h}:{x}:{y}",
            "-c:v", "libx264", "-c:a", "aac", output_path]


# ── v1.1.1 新增 ──

async def _build_reverse(input_path: str, output_path: str, _params: dict) -> list[str]:
    """倒放：视频画面与声音同时倒放；无音轨视频仅倒画面；纯音频仅倒声音。

    reverse 滤镜需将整段视频解码缓存到内存，内存占用与时长正相关，
    视频文件先经 ffprobe 校验时长，超限直接拒绝。
    音频使用 areverse 滤镜，内存占用极小，不限制时长。
    """
    is_audio = not _is_video_file(input_path)
    info = await ffprobe(input_path)
    duration = info.get("duration", 0)
    if not is_audio and duration > settings.REVERSE_MAX_DURATION_SECONDS:
        limit_min = settings.REVERSE_MAX_DURATION_SECONDS / 60
        raise ValueError(
            f"倒放暂不支持超过 {limit_min:g} 分钟的文件，请先用裁剪功能截取更短的片段"
        )

    cmd = ["ffmpeg", "-y", "-i", input_path]
    if _is_video_file(input_path):
        if info.get("has_audio"):
            cmd += ["-filter_complex", "[0:v]reverse[v];[0:a]areverse[a]",
                    "-map", "[v]", "-map", "[a]",
                    "-c:v", "libx264", "-c:a", "aac"]
        else:
            cmd += ["-vf", "reverse", "-c:v", "libx264"]
    else:
        cmd += ["-af", "areverse"]
    cmd.append(output_path)
    return cmd


# ═══════════════════════════════════════════════════════════════════════════
# 策略字典 + 派发入口
# ═══════════════════════════════════════════════════════════════════════════

_OPERATION_BUILDERS: dict[str, callable] = {
    "convert_format":     _build_convert_format,
    "trim":               _build_trim,
    "adjust_resolution":  _build_adjust_resolution,
    "extract_audio":      _build_extract_audio,
    "add_watermark":      _build_add_watermark,
    "change_speed":       _build_change_speed,
    "rotate":             _build_rotate,
    "adjust_volume":      _build_adjust_volume,
    "compress":           _build_compress,
    "crop":               _build_crop,
    "reverse":            _build_reverse,
}


async def build_ffmpeg_command(
    input_path: str, output_dir: str, task_id: str,
    operation: str, params: dict,
) -> tuple[list[str], str]:
    """策略字典派发 FFmpeg 命令拼装。compress/crop 的 builder 是 async 的。

    Args:
        input_path: 输入文件路径，必须在 UPLOAD_DIR 下
        output_dir: 输出目录，必须在 RESULT_DIR 下
        task_id: 任务 UUID，用作输出文件名前缀
        operation: 操作类型（tool name）
        params: AI 返回的结构化参数字典

    Returns:
        (cmd, output_path) 元组，cmd 为 FFmpeg 命令行参数列表

    Raises:
        ValueError: 路径不在白名单内、操作类型不支持、扩展名非法
    """
    # 路径白名单校验
    upload_dir = os.path.realpath(settings.UPLOAD_DIR)
    result_dir = os.path.realpath(settings.RESULT_DIR)
    real_input = os.path.realpath(input_path)
    real_output_dir = os.path.realpath(output_dir)

    if not real_input.startswith(upload_dir + os.sep) and real_input != upload_dir:
        raise ValueError("非法输入路径")
    if not real_output_dir.startswith(result_dir + os.sep) and real_output_dir != result_dir:
        raise ValueError("非法输出路径")

    builder = _OPERATION_BUILDERS.get(operation)
    if builder is None:
        raise ValueError(f"不支持的操作类型: {operation}")

    output_path = _resolve_output_path(input_path, output_dir, task_id, operation, params)

    # 兼容 sync/async builder
    if asyncio.iscoroutinefunction(builder):
        cmd = await builder(input_path, output_path, params)
    else:
        cmd = builder(input_path, output_path, params)

    return cmd, output_path


# ═══════════════════════════════════════════════════════════════════════════
# run_ffmpeg — 与 v1.0.0 完全一致，不修改
# ═══════════════════════════════════════════════════════════════════════════

async def run_ffmpeg(cmd: list[str]) -> tuple[bool, str]:
    """异步执行 FFmpeg 命令，返回 (成功标志, 错误信息)。

    Args:
        cmd: FFmpeg 命令行参数列表

    Returns:
        (True, "") 成功时； (False, error_message) 失败时
    """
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
            return False, f"处理超时（>{timeout_minutes}分钟）"

        if process.returncode == 0:
            return True, ""
        else:
            # 提取 stderr 中的关键错误信息
            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            stderr_lines = stderr_text.split("\n")
            # 搜索含 error/fail/Unable/Invalid/No such 的行作为关键错误
            error_keywords = ["error", "fail", "unable", "invalid", "no such", "cannot", "denied"]
            key_lines = [
                line for line in stderr_lines
                if any(kw in line.lower() for kw in error_keywords)
            ]
            if not key_lines:
                # 回退：取最后 5 行非空行
                non_empty = [l for l in stderr_lines if l.strip()]
                key_lines = non_empty[-5:] if non_empty else ["未知错误"]
            error = "\n".join(key_lines)
            return False, error

    except FileNotFoundError:
        return False, "服务器未安装 FFmpeg"
