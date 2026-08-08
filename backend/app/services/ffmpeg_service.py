import os
import asyncio
from app.config import settings

# 合法的输出扩展名
_VALID_EXTENSIONS = {"mp3", "mp4", "avi", "mov", "wav", "aac", "flac", "mkv"}


def build_ffmpeg_command(
    input_path: str,
    output_dir: str,
    task_id: str,
    operation: str,
    params: dict,
) -> tuple[list[str], str]:
    """根据结构化参数拼装 FFmpeg 命令（list 形式，禁止 shell=True）。

    Args:
        input_path: 输入文件路径，必须在 UPLOAD_DIR 下
        output_dir: 输出目录，必须在 RESULT_DIR 下
        task_id: 任务 UUID，用作输出文件名前缀
        operation: 操作类型 (convert_format/trim/adjust_resolution/extract_audio)
        params: AI 返回的结构化参数字典

    Returns:
        (cmd, output_path) 元组，cmd 为 FFmpeg 命令行参数列表

    Raises:
        ValueError: 路径不在白名单内、操作类型不支持、扩展名非法
    """
    # 1. 路径白名单校验
    upload_dir = os.path.realpath(settings.UPLOAD_DIR)
    result_dir = os.path.realpath(settings.RESULT_DIR)
    real_input = os.path.realpath(input_path)
    real_output_dir = os.path.realpath(output_dir)

    if not real_input.startswith(upload_dir + os.sep) and real_input != upload_dir:
        raise ValueError("非法输入路径")
    if not real_output_dir.startswith(result_dir + os.sep) and real_output_dir != result_dir:
        raise ValueError("非法输出路径")

    # 2. 确定输出文件扩展名
    ext_map = {
        "convert_format": params.get("output_format", "mp4"),
        "trim": _get_extension(input_path),
        "adjust_resolution": "mp4",
        "extract_audio": "mp3",
    }

    ext = ext_map.get(operation)
    if ext is None:
        raise ValueError(f"不支持的操作类型: {operation}")
    if ext not in _VALID_EXTENSIONS:
        raise ValueError(f"不支持的目标格式: {ext}")

    output_path = os.path.join(output_dir, f"{task_id}.{ext}")

    # 3. 拼装命令（所有操作共享 -y 覆盖 -i 输入）
    cmd = ["ffmpeg", "-y", "-i", input_path]

    if operation == "convert_format":
        fmt = params.get("output_format", "mp4")
        if fmt == "mp3":
            cmd += ["-vn", "-acodec", "libmp3lame"]
        elif fmt == "mp4":
            cmd += ["-c:v", "libx264", "-c:a", "aac"]
        else:
            # 其他格式直接拷贝流
            cmd += ["-c", "copy"]

    elif operation == "trim":
        if "start_time" in params and params["start_time"]:
            cmd += ["-ss", params["start_time"]]
        if "duration" in params and params["duration"]:
            cmd += ["-t", params["duration"]]
        # 裁剪时使用 copy 编解码器以保持原始质量
        cmd += ["-c", "copy"]

    elif operation == "adjust_resolution":
        res = params.get("target_resolution", "720p")
        height = res.replace("p", "")
        cmd += ["-vf", f"scale=-2:{height}", "-c:v", "libx264", "-c:a", "aac"]

    elif operation == "extract_audio":
        cmd += ["-vn", "-acodec", "libmp3lame"]

    else:
        raise ValueError(f"不支持的操作类型: {operation}")

    cmd.append(output_path)
    return cmd, output_path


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


def _get_extension(filepath: str) -> str:
    """从文件路径中提取扩展名（不含点号）。"""
    _, ext = os.path.splitext(filepath)
    return ext.lstrip(".").lower() if ext else "mp4"
