"""测试 FFmpeg 命令拼装、路径白名单校验"""

import os
import tempfile
import pytest

from app.config import settings
from app.services.ffmpeg_service import build_ffmpeg_command, run_ffmpeg


@pytest.fixture
def ffmpeg_dirs():
    """创建测试用的 upload/results 目录并设置环境变量"""
    base = tempfile.mkdtemp(prefix="media_test_")
    upload_dir = os.path.join(base, "uploads")
    result_dir = os.path.join(base, "results")
    os.makedirs(upload_dir, exist_ok=True)
    os.makedirs(result_dir, exist_ok=True)

    # 覆盖设置为绝对路径
    settings.UPLOAD_DIR = upload_dir
    settings.RESULT_DIR = result_dir

    # 创建一个测试用的输入文件
    test_input = os.path.join(upload_dir, "test_video.mp4")
    with open(test_input, "wb") as f:
        f.write(b"\x00" * 100)  # 占位文件

    yield upload_dir, result_dir, test_input

    # 清理
    import shutil
    shutil.rmtree(base, ignore_errors=True)


class TestBuildFFmpegCommand:
    """命令拼装测试"""

    TASK_ID = "abc123def456"

    def test_convert_format_mp4_to_mp3(self, ffmpeg_dirs):
        """convert_format mp4→mp3"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "convert_format", {"output_format": "mp3"},
        )
        assert cmd[0] == "ffmpeg"
        assert "-y" in cmd
        assert "-i" in cmd
        assert "-vn" in cmd
        assert "libmp3lame" in cmd
        assert out.endswith(".mp3")
        assert self.TASK_ID in out

    def test_convert_format_to_mp4(self, ffmpeg_dirs):
        """convert_format → mp4"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "convert_format", {"output_format": "mp4"},
        )
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    def test_trim_with_start_and_duration(self, ffmpeg_dirs):
        """trim start=10s duration=30s"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "trim", {"start_time": "00:00:10", "duration": "00:00:30"},
        )
        assert "-ss" in cmd
        assert "00:00:10" in cmd
        assert "-t" in cmd
        assert "00:00:30" in cmd
        assert "-c" in cmd and "copy" in cmd

    def test_adjust_resolution_720p(self, ffmpeg_dirs):
        """adjust_resolution → 720p"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "adjust_resolution", {"target_resolution": "720p"},
        )
        assert "-vf" in cmd
        vf_idx = cmd.index("-vf")
        assert "scale=-2:720" in cmd[vf_idx + 1]
        assert out.endswith(".mp4")

    def test_adjust_resolution_1080p(self, ffmpeg_dirs):
        """adjust_resolution → 1080p"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "adjust_resolution", {"target_resolution": "1080p"},
        )
        vf_idx = cmd.index("-vf")
        assert "scale=-2:1080" in cmd[vf_idx + 1]

    def test_extract_audio(self, ffmpeg_dirs):
        """extract_audio"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "extract_audio", {},
        )
        assert "-vn" in cmd
        assert "libmp3lame" in cmd
        assert out.endswith(".mp3")


class TestPathValidation:
    """路径白名单校验测试"""

    def test_input_path_outside_upload_dir(self, ffmpeg_dirs):
        """输入路径不在 uploads 目录 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_path = os.path.join(os.path.dirname(upload_dir), "evil.txt")
        with pytest.raises(ValueError, match="非法输入路径"):
            build_ffmpeg_command(
                outside_path, result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    def test_output_dir_outside_result_dir(self, ffmpeg_dirs):
        """输出目录不在 results 目录 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_dir = os.path.join(os.path.dirname(result_dir), "evil_output")
        with pytest.raises(ValueError, match="非法输出路径"):
            build_ffmpeg_command(
                test_input, outside_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    def test_path_traversal_blocked(self, ffmpeg_dirs):
        """路径穿越 ../ 应被阻止"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        traversal = os.path.join(upload_dir, "..", "..", "etc", "passwd")
        with pytest.raises(ValueError, match="非法输入路径"):
            build_ffmpeg_command(
                traversal, result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    def test_unsupported_operation(self, ffmpeg_dirs):
        """不支持的操作类型 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="不支持的操作类型"):
            build_ffmpeg_command(
                test_input, result_dir, "t1",
                "invalid_operation", {},
            )


class TestRunFFmpeg:
    """FFmpeg 执行测试"""

    @pytest.mark.asyncio
    async def test_execute_nonexistent_file(self):
        """执行不存在的输入文件 → (False, error)"""
        cmd = ["ffmpeg", "-y", "-i", "/nonexistent/file.mp4", "/tmp/out.mp3"]
        success, error = await run_ffmpeg(cmd)
        assert success is False
        assert len(error) > 0
