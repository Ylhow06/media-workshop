import os
import asyncio
import json
from app.config import settings

# 合法的输出扩展名
_VALID_EXTENSIONS = {"mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv", "ogg"}


async def ffprobe(file_path: str) -> dict:
    """获取音视频元信息。

    Returns: {"width": 1920, "height": 1080, "duration": 120.5,
              "bit_rate": 2000000, "codec_name": "h264", ...}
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


def _build_trim(input_path: str, output_path: str, params: dict) -> list[str]:
    cmd = ["ffmpeg", "-y", "-i", input_path]
    if params.get("start_time"):
        cmd += ["-ss", params["start_time"]]
    if params.get("duration"):
        cmd += ["-t", params["duration"]]
    cmd += ["-c", "copy", output_path]
    return cmd


def _build_adjust_resolution(input_path: str, output_path: str, params: dict) -> list[str]:
    height = params.get("target_resolution", "720p").replace("p", "")
    return ["ffmpeg", "-y", "-i", input_path, "-vf", f"scale=-2:{height}",
            "-c:v", "libx264", "-c:a", "aac", output_path]


def _build_extract_audio(input_path: str, output_path: str, _params: dict) -> list[str]:
    return ["ffmpeg", "-y", "-i", input_path, "-vn", "-acodec", "libmp3lame", output_path]


# ── v1.1.0 新增 ──

def _build_add_watermark(input_path: str, output_path: str, params: dict) -> list[str]:
    text = params["text"]
    position = params.get("position", "bottom_right")
    font_size = params.get("font_size", 24)

    # 中文字体自动选择
    has_cjk = any('\u4e00' <= c <= '\u9fff' for c in text)
    font_path = settings.WATERMARK_FONT_PATH_CJK if has_cjk else settings.WATERMARK_FONT_PATH

    margin = 20
    pos_map = {
        "top_left":     f"x={margin}:y={margin}",
        "top_right":    f"x=w-tw-{margin}:y={margin}",
        "bottom_left":  f"x={margin}:y=h-th-{margin}",
        "bottom_right": f"x=w-tw-{margin}:y=h-th-{margin}",
        "center":       "x=(w-tw)/2:y=(h-th)/2",
    }

    drawtext = (
        f"drawtext=fontfile='{font_path}':"
        f"text='{text}':"
        f"fontsize={font_size}:"
        f"fontcolor=white@0.5:"
        f"{pos_map[position]}"
    )
    return ["ffmpeg", "-y", "-i", input_path, "-vf", drawtext,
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
            # 提取 stderr 最后几行作为错误信息
            stderr_text = stderr.decode("utf-8", errors="replace").strip()
            stderr_lines = stderr_text.split("\n")
            # 取最后 3 行非空行作为关键错误
            key_lines = [l for l in stderr_lines if l.strip()]
            error = "\n".join(key_lines[-3:]) if key_lines else "未知错误"
            return False, error

    except FileNotFoundError:
        return False, "服务器未安装 FFmpeg"
