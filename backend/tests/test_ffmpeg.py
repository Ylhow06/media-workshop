"""测试 FFmpeg 命令拼装、路径白名单校验"""

import os
import tempfile
import pytest
from unittest.mock import patch, AsyncMock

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

    @pytest.mark.asyncio
    async def test_convert_format_mp4_to_mp3(self, ffmpeg_dirs):
        """convert_format mp4→mp3"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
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

    @pytest.mark.asyncio
    async def test_convert_format_to_mp4(self, ffmpeg_dirs):
        """convert_format → mp4"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "convert_format", {"output_format": "mp4"},
        )
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_trim_with_start_and_duration(self, ffmpeg_dirs):
        """trim start=10s duration=30s → 截取中间段"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "trim", {"start_time": "00:00:10", "duration": "00:00:30"},
        )
        assert "-ss" in cmd
        assert "00:00:10" in cmd
        assert "-t" in cmd
        assert "00:00:30" in cmd
        # 使用重新编码而非 -c copy，以保证帧级精确切割
        assert "libx264" in cmd
        assert "aac" in cmd

    @pytest.mark.asyncio
    async def test_trim_duration_only(self, ffmpeg_dirs):
        """trim duration=5s → 从开头截取前5秒"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "trim", {"duration": "5s"},
        )
        assert "-t" in cmd
        assert "5s" in cmd
        assert "-ss" not in cmd  # 无 start_time，不应有 -ss
        assert "libx264" in cmd

    @pytest.mark.asyncio
    async def test_trim_end_time(self, ffmpeg_dirs):
        """trim end_time=5s → 从末尾截取最后5秒，需 ffprobe 获取总时长"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 60.0}
            cmd, out = await build_ffmpeg_command(
                test_input, result_dir, self.TASK_ID,
                "trim", {"end_time": "5s"},
            )
        assert "-ss" in cmd
        # start_sec = 60 - 5 = 55
        ss_idx = cmd.index("-ss")
        assert cmd[ss_idx + 1] == "55.0"
        # -t 必须存在，限制输出时长为 5 秒
        assert "-t" in cmd
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "5.0"
        assert "libx264" in cmd

    @pytest.mark.asyncio
    async def test_adjust_resolution_720p(self, ffmpeg_dirs):
        """adjust_resolution → 720p"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "adjust_resolution", {"target_resolution": "720p"},
        )
        assert "-vf" in cmd
        vf_idx = cmd.index("-vf")
        assert "scale=-2:720" in cmd[vf_idx + 1]
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_adjust_resolution_1080p(self, ffmpeg_dirs):
        """adjust_resolution → 1080p"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "adjust_resolution", {"target_resolution": "1080p"},
        )
        vf_idx = cmd.index("-vf")
        assert "scale=-2:1080" in cmd[vf_idx + 1]

    @pytest.mark.asyncio
    async def test_extract_audio(self, ffmpeg_dirs):
        """extract_audio"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "extract_audio", {},
        )
        assert "-vn" in cmd
        assert "libmp3lame" in cmd
        assert out.endswith(".mp3")


class TestPathValidation:
    """路径白名单校验测试"""

    @pytest.mark.asyncio
    async def test_input_path_outside_upload_dir(self, ffmpeg_dirs):
        """输入路径不在 uploads 目录 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_path = os.path.join(os.path.dirname(upload_dir), "evil.txt")
        with pytest.raises(ValueError, match="非法输入路径"):
            await build_ffmpeg_command(
                outside_path, result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_output_dir_outside_result_dir(self, ffmpeg_dirs):
        """输出目录不在 results 目录 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_dir = os.path.join(os.path.dirname(result_dir), "evil_output")
        with pytest.raises(ValueError, match="非法输出路径"):
            await build_ffmpeg_command(
                test_input, outside_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_path_traversal_blocked(self, ffmpeg_dirs):
        """路径穿越 ../ 应被阻止"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        traversal = os.path.join(upload_dir, "..", "..", "etc", "passwd")
        with pytest.raises(ValueError, match="非法输入路径"):
            await build_ffmpeg_command(
                traversal, result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_unsupported_operation(self, ffmpeg_dirs):
        """不支持的操作类型 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="不支持的操作"):
            await build_ffmpeg_command(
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


class TestNewBuilders:
    """v1.1.0 新增 6 种操作测试"""

    TASK_ID = "new123def456"

    @pytest.mark.asyncio
    async def test_add_watermark(self, ffmpeg_dirs):
        """add_watermark → cmd 含 overlay、-filter_complex、libx264"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "add_watermark", {"text": "test", "position": "bottom_right"},
        )
        assert "overlay" in str(cmd)
        assert "-filter_complex" in cmd
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_change_speed(self, ffmpeg_dirs):
        """change_speed speed=2.0 → cmd 含 setpts 或 atempo"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "change_speed", {"speed": 2.0},
        )
        cmd_str = " ".join(cmd)
        assert ("setpts" in cmd_str) or ("atempo" in cmd_str)
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_rotate(self, ffmpeg_dirs):
        """rotate action=rotate_90 → cmd 含 transpose"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "rotate", {"action": "rotate_90"},
        )
        assert "transpose" in str(cmd)
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_adjust_volume(self, ffmpeg_dirs):
        """adjust_volume volume=0.5 → cmd 含 volume=、-c:v copy"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "adjust_volume", {"volume": 0.5},
        )
        cmd_str = " ".join(cmd)
        assert "volume=" in cmd_str
        assert "-c:v" in cmd and "copy" in cmd

    @pytest.mark.asyncio
    async def test_compress_quality(self, ffmpeg_dirs):
        """compress quality=high → cmd 含 -crf、libx264"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "compress", {"quality": "high"},
        )
        assert "-crf" in cmd
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_crop(self, ffmpeg_dirs):
        """crop aspect_ratio=16:9 → cmd 含 crop=、libx264"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        # crop 内部调用 ffprobe，需要 mock
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"width": 1920, "height": 1080, "duration": 10.0}
            cmd, out = await build_ffmpeg_command(
                test_input, result_dir, self.TASK_ID,
                "crop", {"aspect_ratio": "16:9"},
            )
        assert "crop=" in str(cmd)
        assert "libx264" in cmd
        assert out.endswith(".mp4")


class TestReverse:
    """v1.1.1 新增：倒放（视频画面+声音 / 无音轨视频仅画面 / 纯音频仅声音 / 时长上限）"""

    TASK_ID = "rev123def456"

    @pytest.mark.asyncio
    async def test_reverse_video_with_audio(self, ffmpeg_dirs):
        """reverse 视频（有音轨）→ filter_complex 同时倒放画面和声音"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": True}
            cmd, out = await build_ffmpeg_command(
                test_input, result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "reverse" in cmd_str
        assert "areverse" in cmd_str
        assert "-map" in cmd and "[v]" in cmd and "[a]" in cmd
        assert "libx264" in cmd and "aac" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_reverse_video_without_audio(self, ffmpeg_dirs):
        """reverse 视频（无音轨）→ 仅倒画面，无 areverse/-map"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": False}
            cmd, out = await build_ffmpeg_command(
                test_input, result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "reverse" in cmd_str
        assert "areverse" not in cmd_str
        assert "-map" not in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_reverse_audio_file(self, ffmpeg_dirs):
        """reverse 纯音频 → -af areverse，输出保持原扩展名"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        audio_input = os.path.join(upload_dir, "test_audio.mp3")
        with open(audio_input, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": True}
            cmd, out = await build_ffmpeg_command(
                audio_input, result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "-af" in cmd
        assert "areverse" in cmd_str
        assert out.endswith(".mp3")

    @pytest.mark.asyncio
    async def test_reverse_over_duration_limit(self, ffmpeg_dirs):
        """reverse 视频超过时长上限 → ValueError 提示先裁剪"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 120.0, "has_audio": True}
            with pytest.raises(ValueError, match="倒放暂不支持"):
                await build_ffmpeg_command(
                    test_input, result_dir, self.TASK_ID,
                    "reverse", {},
                )


class TestTrimAudio:
    """trim 对音频文件（MP3/m4a）的正确处理：不含视频编码器参数"""

    TASK_ID = "aud123def456"

    @pytest.mark.asyncio
    async def test_trim_mp3(self, ffmpeg_dirs):
        """trim MP3 音频 → 无 -c:v libx264，仅 -c:a aac"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_input = os.path.join(upload_dir, "test.mp3")
        with open(mp3_input, "wb") as f:
            f.write(b"\x00" * 100)
        cmd, out = await build_ffmpeg_command(
            mp3_input, result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".mp3")
        cmd_str = " ".join(cmd)
        # 纯音频裁剪不应包含视频编码器
        assert "libx264" not in cmd_str
        # 纯音频裁剪直接复制原音频流（避免 AAC 编码流写入 MP3 容器报错）
        assert "-c:a" in cmd
        assert "copy" in cmd

    @pytest.mark.asyncio
    async def test_trim_m4a(self, ffmpeg_dirs):
        """trim m4a 音频 → 扩展名合法，输出 .m4a"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        m4a_input = os.path.join(upload_dir, "test.m4a")
        with open(m4a_input, "wb") as f:
            f.write(b"\x00" * 100)
        cmd, out = await build_ffmpeg_command(
            m4a_input, result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".m4a")
        cmd_str = " ".join(cmd)
        assert "libx264" not in cmd_str

    @pytest.mark.asyncio
    async def test_trim_video_still_has_video_codec(self, ffmpeg_dirs):
        """trim 视频文件 → 仍含 -c:v libx264 -c:a aac"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out = await build_ffmpeg_command(
            test_input, result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".mp4")
        cmd_str = " ".join(cmd)
        assert "libx264" in cmd_str
        assert "aac" in cmd_str
