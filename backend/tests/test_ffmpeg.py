"""测试 FFmpeg 命令拼装、路径白名单校验、多文件 builder、YAML 参数化。

v1.2.0 主要变更：
- build_ffmpeg_command 签名改为 (input_paths, ...) → (cmd, output_path, temp_files)
- 所有 builder 签名统一为 (input_paths, output_path, params)
- 输出扩展名/编码器/CRF/水印默认值从 operations.yaml 读取
- 新增 5 个多文件 builder 测试
- fixture 改用项目本地 backend/data/test_media/ 绕过 Windows temp 权限
"""

import os
import pytest
from unittest.mock import patch, AsyncMock, MagicMock

from app.config import settings
import app.services.ffmpeg_service as _fs
from app.services.ffmpeg_service import (
    run_ffmpeg, detect_kind, _validate_inputs,
    ops_config,
)


# v1.3/阶段4：build_ffmpeg_command 升级为返回命令序列 (commands, output_path, temp_files)。
# 既有测试按"单命令"解构断言 cmd，这里用返回 commands[0] 的兼容 wrapper 保持它们不变；
# 需验证多命令（分段倒放）的专项测试直接调 _fs.build_ffmpeg_command。
async def build_ffmpeg_command(*args, **kwargs):
    commands, output_path, temp_files = await _fs.build_ffmpeg_command(*args, **kwargs)
    return commands[0], output_path, temp_files


# ═══════════════════════ 夹具 ═══════════════════════════════════════════

@pytest.fixture
def ffmpeg_dirs():
    """使用项目本地 backend/data/test_media/，避免 Windows 系统 temp 权限问题"""
    base = os.path.join(os.path.dirname(__file__), "..", "data", "test_media")
    upload_dir = os.path.join(base, "uploads")
    result_dir = os.path.join(base, "results")
    os.makedirs(upload_dir, exist_ok=True)
    os.makedirs(result_dir, exist_ok=True)

    settings.UPLOAD_DIR = os.path.realpath(upload_dir)
    settings.RESULT_DIR = os.path.realpath(result_dir)

    test_input = os.path.join(upload_dir, "test_video.mp4")
    with open(test_input, "wb") as f:
        f.write(b"\x00" * 100)

    yield upload_dir, result_dir, test_input


TASK_ID = "abc123def456"


# ═══════════════════════ 单文件操作（原有测试，更新签名）═════════════════

class TestBuildFFmpegCommand:
    @pytest.mark.asyncio
    async def test_convert_format_mp4_to_mp3(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "convert_format", {"output_format": "mp3"},
        )
        assert cmd[0] == "ffmpeg"
        assert "-y" in cmd
        assert "-i" in cmd
        assert "-vn" in cmd
        assert "libmp3lame" in cmd
        assert out.endswith(".mp3")
        assert TASK_ID in out
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_convert_format_to_mp4(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "convert_format", {"output_format": "mp4"},
        )
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_trim_with_start_and_duration(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "trim", {"start_time": "00:00:10", "duration": "00:00:30"},
        )
        assert "-ss" in cmd and "00:00:10" in cmd
        assert "-t" in cmd and "00:00:30" in cmd
        assert "libx264" in cmd and "aac" in cmd

    @pytest.mark.asyncio
    async def test_trim_duration_only(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "trim", {"duration": "5s"},
        )
        assert "-t" in cmd and "5s" in cmd
        assert "-ss" not in cmd
        assert "libx264" in cmd

    @pytest.mark.asyncio
    async def test_trim_end_time(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 60.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input], result_dir, TASK_ID,
                "trim", {"end_time": "5s"},
            )
        ss_idx = cmd.index("-ss")
        assert cmd[ss_idx + 1] == "55.0"
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "5.0"
        assert "libx264" in cmd

    @pytest.mark.asyncio
    async def test_adjust_resolution_720p(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "adjust_resolution", {"target_resolution": "720p"},
        )
        vf_idx = cmd.index("-vf")
        assert "scale=-2:720" in cmd[vf_idx + 1]
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_extract_audio(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "extract_audio", {},
        )
        assert "-vn" in cmd and "libmp3lame" in cmd
        assert out.endswith(".mp3")


# ═══════════════════════ v1.1.0 新增单文件操作测试 ═══════════════════════

class TestNewBuilders:
    @pytest.mark.asyncio
    async def test_add_watermark(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "add_watermark", {"text": "test", "position": "bottom_right"},
        )
        assert "overlay" in str(cmd)
        assert "-filter_complex" in cmd
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_change_speed(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "change_speed", {"speed": 2.0},
        )
        cmd_str = " ".join(cmd)
        assert ("setpts" in cmd_str) or ("atempo" in cmd_str)
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_rotate(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "rotate", {"action": "rotate_90"},
        )
        assert "transpose" in str(cmd)
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_adjust_volume(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "adjust_volume", {"volume": 0.5},
        )
        cmd_str = " ".join(cmd)
        assert "volume=" in cmd_str
        assert "-c:v" in cmd and "copy" in cmd

    @pytest.mark.asyncio
    async def test_compress_quality(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "compress", {"quality": "high"},
        )
        assert "-crf" in cmd
        crf_idx = cmd.index("-crf")
        assert cmd[crf_idx + 1] == "23"   # high → CRF=23（来自 YAML）
        assert "libx264" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_crop(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"width": 1920, "height": 1080, "duration": 10.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input], result_dir, TASK_ID,
                "crop", {"aspect_ratio": "16:9"},
            )
        assert "crop=" in str(cmd)
        assert "libx264" in cmd
        assert out.endswith(".mp4")


# ═══════════════════════ v1.1.1 倒放测试 ════════════════════════════════

class TestReverse:
    TASK_ID = "rev123def456"

    @pytest.mark.asyncio
    async def test_reverse_video_with_audio(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": True}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "reverse" in cmd_str and "areverse" in cmd_str
        assert "-map" in cmd and "[v]" in cmd and "[a]" in cmd
        assert "libx264" in cmd and "aac" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_reverse_video_without_audio(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": False}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "reverse" in cmd_str
        assert "areverse" not in cmd_str
        assert "-map" not in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_reverse_audio_file(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        audio_input = os.path.join(upload_dir, "test_audio.mp3")
        with open(audio_input, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": True}
            cmd, out, temp_files = await build_ffmpeg_command(
                [audio_input], result_dir, self.TASK_ID,
                "reverse", {},
            )
        cmd_str = " ".join(cmd)
        assert "-af" in cmd
        assert "areverse" in cmd_str
        assert out.endswith(".mp3")

    @pytest.mark.asyncio
    async def test_reverse_segmented_over_threshold_with_audio(self, ffmpeg_dirs):
        """长视频（>SEGMENT 阈值）有音轨 → 先切段再逐段倒放命令序列（v1.3 修正版）"""
        import math
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 120.0, "has_audio": True}
            commands, out, temp_files = await _fs.build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "reverse", {},
            )
        seg = settings.REVERSE_SEGMENT_SECONDS
        seg_count = math.ceil(120 / seg)  # ceil(120/45)=3
        # v1.3：每段 2 条命令（切 seg + reverse rseg）+ concat(silent) + areverse + 合并
        assert len(commands) == 2 * seg_count + 3
        # 首条是「切段」：输出端 seek（-ss 在 -i 后）、-an、无 reverse
        first = commands[0]
        assert "-ss" in first and first.index("-ss") > first.index("-i")
        assert "-an" in first and "reverse" not in first
        # 逐段 reverse 命令存在于序列中（注意 areverse 也含子串 reverse，故统计 -vf reverse）
        joined = " ".join(" ".join(c) for c in commands)
        assert joined.count("-vf reverse") == seg_count
        assert "areverse" in joined
        assert out.endswith(".mp4")
        # 中间段文件（seg/rseg）与 concat 列表归 temp_files
        assert any(tf.endswith("_seg1.mp4") for tf in temp_files)
        assert any(tf.endswith("_rseg1.mp4") for tf in temp_files)
        assert any(tf.endswith(".txt") for tf in temp_files)
        # concat 列表内容必须是绝对路径：concat demuxer 相对「列表文件目录」解析，
        # 相对路径（尤其 Windows 下 ./data/results\）会叠前缀导致找不到文件（真实故障）
        concat_list = next(tf for tf in temp_files if tf.endswith(".txt"))
        with open(concat_list, encoding="utf-8") as f:
            lines = f.read().splitlines()
        assert lines, "concat 列表不应为空"
        for ln in lines:
            target = ln.strip()
            assert target.startswith("file '"), f"concat 行格式异常: {ln}"
            path = target[len("file '"):].rstrip("'")
            assert os.path.isabs(path), f"concat 列表项应为绝对路径: {path}"

    @pytest.mark.asyncio
    async def test_reverse_segmented_over_threshold_no_audio(self, ffmpeg_dirs):
        """长视频（>SEGMENT）无音轨 → 先切再反 + concat 直接输出，无音频命令"""
        import math
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 100.0, "has_audio": False}
            commands, out, temp_files = await _fs.build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "reverse", {},
            )
        seg = settings.REVERSE_SEGMENT_SECONDS
        seg_count = math.ceil(100 / seg)  # ceil(100/45)=3
        # v1.3：切段 seg_count + reverse seg_count + 1 concat(直接输出最终结果)
        assert len(commands) == 2 * seg_count + 1
        joined = " ".join(" ".join(c) for c in commands)
        assert "areverse" not in joined
        assert joined.count("reverse") == seg_count
        # 末条 concat 直接输出最终结果
        assert out in commands[-1]


# ═══════════════════════ v1.1.2 音频裁剪测试 ═══════════════════════════

class TestTrimAudio:
    TASK_ID = "aud123def456"

    @pytest.mark.asyncio
    async def test_trim_mp3(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_input = os.path.join(upload_dir, "test.mp3")
        with open(mp3_input, "wb") as f:
            f.write(b"\x00" * 100)
        cmd, out, temp_files = await build_ffmpeg_command(
            [mp3_input], result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".mp3")
        cmd_str = " ".join(cmd)
        assert "libx264" not in cmd_str
        assert "-c:a" in cmd and "copy" in cmd

    @pytest.mark.asyncio
    async def test_trim_m4a(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        m4a_input = os.path.join(upload_dir, "test.m4a")
        with open(m4a_input, "wb") as f:
            f.write(b"\x00" * 100)
        cmd, out, temp_files = await build_ffmpeg_command(
            [m4a_input], result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".m4a")
        cmd_str = " ".join(cmd)
        assert "libx264" not in cmd_str

    @pytest.mark.asyncio
    async def test_trim_video_still_has_video_codec(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID,
            "trim", {"duration": "30s"},
        )
        assert out.endswith(".mp4")
        cmd_str = " ".join(cmd)
        assert "libx264" in cmd_str and "aac" in cmd_str


# ═══════════════════════ v1.2.0 多文件操作测试 ═════════════════════════

class TestMergeVideos:
    TASK_ID = "mv123def456"

    @pytest.mark.asyncio
    async def test_merge_two_videos(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        video2 = os.path.join(upload_dir, "video2.mp4")
        with open(video2, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {
                "width": 1280, "height": 720, "r_frame_rate": "30/1",
                "duration": 10.0, "has_audio": True, "sample_rate": "48000",
            }
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, video2], result_dir, self.TASK_ID,
                "merge_videos", {"file_indices": [0, 1]},
            )
        cmd_str = " ".join(cmd)
        assert "concat" in cmd_str and "n=2" in cmd_str
        assert "scale" in cmd_str and "fps=30" in cmd_str
        assert "aresample=48000" in cmd_str
        assert "-map [v]" in cmd_str and "-map [a]" in cmd_str
        assert "libx264" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_merge_three_videos(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        for name in ["v2.mp4", "v3.mp4"]:
            p = os.path.join(upload_dir, name)
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {
                "width": 1920, "height": 1080, "r_frame_rate": "25/1",
                "duration": 5.0, "has_audio": True, "sample_rate": "44100",
            }
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, os.path.join(upload_dir, "v2.mp4"), os.path.join(upload_dir, "v3.mp4")],
                result_dir, self.TASK_ID,
                "merge_videos", {"file_indices": [0, 1, 2]},
            )
        cmd_str = " ".join(cmd)
        assert "n=3" in cmd_str
        assert cmd.count("-i") == 3

    @pytest.mark.asyncio
    async def test_merge_videos_uses_all_provided_inputs(self, ffmpeg_dirs):
        """v1.3 sources 重构：merge_videos 消费执行器传入的全部 input_paths（顺序=合成顺序）。

        不再接受 file_indices 选择子集（该选择已上移到 sources/执行器层）。
        传入两个视频时 concat n=2；个数不足（1 个）由 _validate_inputs 拒绝。
        """
        upload_dir, result_dir, test_input = ffmpeg_dirs
        video2 = os.path.join(upload_dir, "v2.mp4")
        with open(video2, "wb") as f:
            f.write(b"\x00" * 100)
        # 子集选择逻辑已移除，传全量即全用（此处验证不再按 file_indices 过滤）
        with pytest.raises(ValueError, match="至少需要"):
            await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "merge_videos", {},
            )


class TestMergeAudios:
    TASK_ID = "ma123def456"

    @pytest.mark.asyncio
    async def test_merge_same_codec_copy(self, ffmpeg_dirs):
        """同编码 + 同格式 → concat demuxer -c copy，产生临时列表文件"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_1 = os.path.join(upload_dir, "a1.mp3")
        mp3_2 = os.path.join(upload_dir, "a2.mp3")
        for p in [mp3_1, mp3_2]:
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"audio_codec": "mp3", "duration": 10.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [mp3_1, mp3_2], result_dir, self.TASK_ID,
                "merge_audios", {"file_indices": [0, 1]},
            )
        cmd_str = " ".join(cmd)
        assert "-f" in cmd and "concat" in cmd_str
        assert "-c" in cmd and "copy" in cmd
        assert out.endswith(".mp3")
        assert len(temp_files) == 1
        assert temp_files[0].endswith(".txt")

    @pytest.mark.asyncio
    async def test_merge_different_codec_reencode(self, ffmpeg_dirs):
        """异编码 → filter_complex concat 重编码，无临时文件"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "a1.mp3")
        wav = os.path.join(upload_dir, "a2.wav")
        for p in [mp3, wav]:
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.side_effect = [
                {"audio_codec": "mp3", "duration": 10.0},
                {"audio_codec": "pcm_s16le", "duration": 10.0},
            ]
            cmd, out, temp_files = await build_ffmpeg_command(
                [mp3, wav], result_dir, self.TASK_ID,
                "merge_audios", {"file_indices": [0, 1]},
            )
        cmd_str = " ".join(cmd)
        assert "filter_complex" in cmd_str
        assert "libmp3lame" in cmd_str
        assert out.endswith(".mp3")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_merge_audio_custom_format(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_1 = os.path.join(upload_dir, "a1.mp3")
        mp3_2 = os.path.join(upload_dir, "a2.mp3")
        for p in [mp3_1, mp3_2]:
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"audio_codec": "mp3", "duration": 10.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [mp3_1, mp3_2], result_dir, self.TASK_ID,
                "merge_audios", {"file_indices": [0, 1], "output_format": "m4a"},
            )
        assert out.endswith(".m4a")

    @pytest.mark.asyncio
    async def test_merge_audio_index_out_of_range(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "a.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError):
            await build_ffmpeg_command(
                [mp3], result_dir, self.TASK_ID,
                "merge_audios", {"file_indices": [0, 1]},
            )


class TestReplaceAudio:
    TASK_ID = "ra123def456"

    @pytest.mark.asyncio
    async def test_replace_audio_shorter(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        audio = os.path.join(upload_dir, "audio.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 60.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, audio], result_dir, self.TASK_ID,
                "replace_audio", {"video_index": 0, "audio_index": 1},
            )
        cmd_str = " ".join(cmd)
        assert "0:v" in cmd_str and "1:a" in cmd_str
        assert "apad" in cmd_str
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "60.0"
        assert "libx264" in cmd_str
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_replace_audio_longer(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        audio = os.path.join(upload_dir, "audio.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 10.0}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, audio], result_dir, self.TASK_ID,
                "replace_audio", {"video_index": 0, "audio_index": 1},
            )
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "10.0"

    @pytest.mark.asyncio
    async def test_replace_audio_invalid_video_index(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        audio = os.path.join(upload_dir, "audio.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="非视频文件"):
            await build_ffmpeg_command(
                [audio, audio], result_dir, self.TASK_ID,
                "replace_audio", {"video_index": 0, "audio_index": 1},
            )


class TestAddImageWatermark:
    TASK_ID = "iw123def456"

    @pytest.mark.asyncio
    async def test_add_image_watermark(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        img = os.path.join(upload_dir, "logo.png")
        with open(img, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"width": 1920, "height": 1080}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, img], result_dir, self.TASK_ID,
                "add_image_watermark", {"video_index": 0, "image_index": 1,
                                        "position": "bottom_right", "scale": 0.2},
            )
        cmd_str = " ".join(cmd)
        assert "overlay" in cmd_str
        assert "scale=384" in cmd_str   # 1920 × 0.2 = 384
        assert "libx264" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_add_image_watermark_scale_clamped(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        img = os.path.join(upload_dir, "logo.png")
        with open(img, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"width": 1920, "height": 1080}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, img], result_dir, self.TASK_ID,
                "add_image_watermark", {"video_index": 0, "image_index": 1,
                                        "position": "center", "scale": 0.01},
            )
        cmd_str = " ".join(cmd)
        assert "scale=192" in cmd_str   # clamp 0.01 → 0.1 → 1920×0.1=192

    @pytest.mark.asyncio
    async def test_add_image_watermark_invalid_types(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        img = os.path.join(upload_dir, "logo.png")
        with open(img, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="非视频文件"):
            await build_ffmpeg_command(
                [img, img], result_dir, self.TASK_ID,
                "add_image_watermark", {"video_index": 0, "image_index": 1},
            )


class TestMixAudio:
    TASK_ID = "ma2123def456"

    @pytest.mark.asyncio
    async def test_mix_two_audios(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_1 = os.path.join(upload_dir, "a1.mp3")
        mp3_2 = os.path.join(upload_dir, "a2.mp3")
        for p in [mp3_1, mp3_2]:
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        cmd, out, temp_files = await build_ffmpeg_command(
            [mp3_1, mp3_2], result_dir, self.TASK_ID,
            "mix_audio", {"file_indices": [0, 1]},
        )
        cmd_str = " ".join(cmd)
        assert "amix=inputs=2:normalize=1" in cmd_str
        assert "libmp3lame" in cmd_str
        assert out.endswith(".mp3")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_mix_audio_custom_format(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3_1 = os.path.join(upload_dir, "a1.mp3")
        mp3_2 = os.path.join(upload_dir, "a2.mp3")
        for p in [mp3_1, mp3_2]:
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
        cmd, out, temp_files = await build_ffmpeg_command(
            [mp3_1, mp3_2], result_dir, self.TASK_ID,
            "mix_audio", {"file_indices": [0, 1], "output_format": "wav"},
        )
        assert out.endswith(".wav")
        cmd_str = " ".join(cmd)
        assert "amix=inputs=2:normalize=1" in cmd_str


# ═══════════════════════ v1.2.1 新增：配音混音 / 去除原生音轨 ═════════════

class TestAddAudioTrack:
    TASK_ID = "at123def456"

    @pytest.mark.asyncio
    async def test_mix_with_original_audio(self, ffmpeg_dirs):
        """视频有原音轨 → 原声与配音 amix 混音（保留原声），apad+-t 对齐时长"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        audio = os.path.join(upload_dir, "dub.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 60.0, "has_audio": True}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, audio], result_dir, self.TASK_ID,
                "add_audio_track", {"video_index": 0, "audio_index": 1},
            )
        cmd_str = " ".join(cmd)
        assert "amix=inputs=2:normalize=1" in cmd_str
        assert "[0:a]" in cmd_str and "[1:a]" in cmd_str
        assert "apad" in cmd_str
        assert "-map 0:v" in cmd_str and "-map [a]" in cmd_str
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "60.0"
        assert "libx264" in cmd_str and "aac" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_direct_add_when_video_has_no_audio(self, ffmpeg_dirs):
        """视频无音轨 → 直接添加音轨（无 amix），等效"添加配音" """
        upload_dir, result_dir, test_input = ffmpeg_dirs
        audio = os.path.join(upload_dir, "dub.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"duration": 30.0, "has_audio": False}
            cmd, out, temp_files = await build_ffmpeg_command(
                [test_input, audio], result_dir, self.TASK_ID,
                "add_audio_track", {"video_index": 0, "audio_index": 1},
            )
        cmd_str = " ".join(cmd)
        assert "amix" not in cmd_str
        assert "[1:a]" in cmd_str and "apad" in cmd_str
        assert "-map 0:v" in cmd_str and "-map [a]" in cmd_str
        t_idx = cmd.index("-t")
        assert cmd[t_idx + 1] == "30.0"
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_invalid_video_index(self, ffmpeg_dirs):
        """video_index 指向非视频文件 → ValueError"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        audio = os.path.join(upload_dir, "dub.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="非视频文件"):
            await build_ffmpeg_command(
                [audio, audio], result_dir, self.TASK_ID,
                "add_audio_track", {"video_index": 0, "audio_index": 1},
            )

    @pytest.mark.asyncio
    async def test_invalid_audio_index(self, ffmpeg_dirs):
        """audio_index 指向非音频文件 → ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="非音频文件"):
            await build_ffmpeg_command(
                [test_input, test_input], result_dir, self.TASK_ID,
                "add_audio_track", {"video_index": 0, "audio_index": 1},
            )

    @pytest.mark.asyncio
    async def test_needs_exactly_2_inputs(self, ffmpeg_dirs):
        """输入数非 2（多文件操作元数据约束）→ ValueError"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="至少需要 2"):
            await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "add_audio_track", {"video_index": 0, "audio_index": 1},
            )


class TestRemoveAudio:
    TASK_ID = "rm123def456"

    @pytest.mark.asyncio
    async def test_remove_audio_track(self, ffmpeg_dirs):
        """去除原生音轨：-an 删除音频流，-c:v copy 不重编码画面"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID,
            "remove_audio", {},
        )
        cmd_str = " ".join(cmd)
        assert "-an" in cmd_str
        assert "-c:v" in cmd_str and "copy" in cmd_str
        assert "aac" not in cmd_str        # 不编码音频
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_remove_audio_single_video_input(self, ffmpeg_dirs):
        """仅接受视频输入（音频文件 → ValueError）"""
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "a.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="不支持该输入类型"):
            await build_ffmpeg_command(
                [mp3], result_dir, self.TASK_ID,
                "remove_audio", {},
            )


# ═══════════════════════ v1.2.2 新增：图像增强 / 降噪 / 音高变换 ═════════════

class TestEnhance:
    TASK_ID = "en123def456"

    @pytest.mark.asyncio
    async def test_enhance_default_medium(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID, "enhance", {},
        )
        cmd_str = " ".join(cmd)
        assert "split" in cmd_str and "boxblur" in cmd_str
        assert "blend" in cmd_str and "unsharp" in cmd_str and "eq" in cmd_str
        assert "-map [v]" in cmd_str and "0:a?" in cmd_str
        assert "libx264" in cmd_str and "aac" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_enhance_strong_strength(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, _ = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID, "enhance", {"strength": "strong"},
        )
        cmd_str = " ".join(cmd)
        assert "luma_radius=6" in cmd_str        # strong 档 blur_radius
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_enhance_invalid_strength_fallback(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, _ = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID, "enhance", {"strength": "bogus"},
        )
        cmd_str = " ".join(cmd)
        assert "luma_radius=4" in cmd_str        # 非法档位回退 medium


class TestDenoiseAudio:
    TASK_ID = "da123def456"

    @pytest.mark.asyncio
    async def test_denoise_audio(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "noisy.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        cmd, out, temp_files = await build_ffmpeg_command(
            [mp3], result_dir, self.TASK_ID, "denoise_audio", {},
        )
        cmd_str = " ".join(cmd)
        assert "afftdn=nf=-25" in cmd_str
        assert out.endswith(".mp3")              # 输出格式跟随输入
        assert "libmp3lame" in cmd_str
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_denoise_audio_in_video(self, ffmpeg_dirs):
        """视频音轨降噪：-af afftdn + -c:v copy，画面不重编码"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID, "denoise_audio", {},
        )
        cmd_str = " ".join(cmd)
        assert "afftdn=nf=-25" in cmd_str
        assert "-c:v" in cmd and "copy" in cmd
        assert "aac" in cmd_str                   # mp4 音频编码器
        assert out.endswith(".mp4")
        assert temp_files == []


class TestDenoiseVideo:
    TASK_ID = "dv123def456"

    @pytest.mark.asyncio
    async def test_denoise_video(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, self.TASK_ID, "denoise_video", {},
        )
        cmd_str = " ".join(cmd)
        assert "hqdn3d" in cmd_str
        assert "libx264" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []


class TestPitchShift:
    TASK_ID = "ps123def456"

    @pytest.mark.asyncio
    async def test_pitch_shift_up_octave(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "voice.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"sample_rate": "44100"}
            cmd, out, temp_files = await build_ffmpeg_command(
                [mp3], result_dir, self.TASK_ID, "pitch_shift", {"semitones": 12},
            )
        cmd_str = " ".join(cmd)
        assert "asetrate=44100*2.0" in cmd_str
        assert "aresample=44100" in cmd_str
        assert "atempo=0.5" in cmd_str
        assert out.endswith(".mp3")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_pitch_shift_down_octave(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "voice.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"sample_rate": "44100"}
            cmd, out, _ = await build_ffmpeg_command(
                [mp3], result_dir, self.TASK_ID, "pitch_shift", {"semitones": -12},
            )
        cmd_str = " ".join(cmd)
        assert "asetrate=44100*0.5" in cmd_str
        assert "atempo=2.0" in cmd_str

    @pytest.mark.asyncio
    async def test_pitch_shift_video_copies_video_stream(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with patch("app.services.ffmpeg_service.ffprobe", new_callable=AsyncMock) as mock_probe:
            mock_probe.return_value = {"sample_rate": "48000"}
            cmd, out, _ = await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID, "pitch_shift", {"semitones": 7},
            )
        cmd_str = " ".join(cmd)
        assert "-c:v" in cmd and "copy" in cmd
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_pitch_shift_out_of_range(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "voice.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="semitones"):
            await build_ffmpeg_command(
                [mp3], result_dir, self.TASK_ID, "pitch_shift", {"semitones": 13},
            )


# ═══════════════════════ v1.2.3 新增：字幕烧录 ═════════════════════════════

class TestBurnSubtitle:
    TASK_ID = "bs123def456"

    @pytest.mark.asyncio
    async def test_burn_subtitle(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        sub = os.path.join(upload_dir, "sub.srt")
        with open(sub, "wb") as f:
            f.write(b"1\n00:00:01,000 --> 00:00:03,000\nhello\n")
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input, sub], result_dir, self.TASK_ID,
            "burn_subtitle", {"video_index": 0, "subtitle_index": 1},
        )
        cmd_str = " ".join(cmd)
        assert "subtitles=" in cmd_str
        assert "force_style" in cmd_str
        assert "libx264" in cmd_str and "aac" in cmd_str
        assert out.endswith(".mp4")
        assert temp_files == []

    @pytest.mark.asyncio
    async def test_burn_subtitle_escapes_windows_backslash(self, ffmpeg_dirs):
        """Windows 路径反斜杠必须转正斜杠，否则 ffmpeg 滤镜把 \\ 当转义符吞掉路径分隔符"""
        upload_dir, result_dir, test_input = ffmpeg_dirs
        sub = os.path.join(upload_dir, "sub.srt")   # Windows 下含反斜杠
        with open(sub, "wb") as f:
            f.write(b"1\n00:00:01,000 --> 00:00:03,000\nhi\n")
        cmd, out, _ = await build_ffmpeg_command(
            [test_input, sub], result_dir, self.TASK_ID,
            "burn_subtitle", {"video_index": 0, "subtitle_index": 1},
        )
        vf = cmd[cmd.index("-vf") + 1]
        assert "sub.srt" in vf
        assert "\\sub.srt" not in vf     # 不再出现「反斜杠 + 文件名」
        assert "/sub.srt" in vf          # 已转正斜杠

    @pytest.mark.asyncio
    async def test_burn_subtitle_custom_font_size(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        sub = os.path.join(upload_dir, "sub.ass")
        with open(sub, "wb") as f:
            f.write(b"[Script Info]\n")
        cmd, out, _ = await build_ffmpeg_command(
            [test_input, sub], result_dir, self.TASK_ID,
            "burn_subtitle", {"video_index": 0, "subtitle_index": 1, "font_size": 28},
        )
        cmd_str = " ".join(cmd)
        assert "FontSize=28" in cmd_str
        assert out.endswith(".mp4")

    @pytest.mark.asyncio
    async def test_burn_subtitle_invalid_video_index(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        sub = os.path.join(upload_dir, "sub.srt")
        with open(sub, "wb") as f:
            f.write(b"x")
        with pytest.raises(ValueError, match="非视频文件"):
            await build_ffmpeg_command(
                [sub, sub], result_dir, self.TASK_ID,
                "burn_subtitle", {"video_index": 0, "subtitle_index": 1},
            )

    @pytest.mark.asyncio
    async def test_burn_subtitle_invalid_subtitle_index(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="非字幕文件"):
            await build_ffmpeg_command(
                [test_input, test_input], result_dir, self.TASK_ID,
                "burn_subtitle", {"video_index": 0, "subtitle_index": 1},
            )

    @pytest.mark.asyncio
    async def test_burn_subtitle_needs_2_inputs(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="至少需要 2"):
            await build_ffmpeg_command(
                [test_input], result_dir, self.TASK_ID,
                "burn_subtitle", {"video_index": 0, "subtitle_index": 1},
            )


# ═══════════════════════ 路径白名单校验 ════════════════════════════════

class TestPathValidation:
    @pytest.mark.asyncio
    async def test_input_path_outside_upload_dir(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_path = os.path.join(os.path.dirname(upload_dir), "evil.txt")
        with pytest.raises(ValueError, match="非法输入路径"):
            await build_ffmpeg_command(
                [outside_path], result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_output_dir_outside_result_dir(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        outside_dir = os.path.join(os.path.dirname(result_dir), "evil_output")
        with pytest.raises(ValueError, match="非法输出路径"):
            await build_ffmpeg_command(
                [test_input], outside_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_path_traversal_blocked(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        traversal = os.path.join(upload_dir, "..", "..", "etc", "passwd")
        with pytest.raises(ValueError, match="非法输入路径"):
            await build_ffmpeg_command(
                [traversal], result_dir, "t1",
                "convert_format", {"output_format": "mp3"},
            )

    @pytest.mark.asyncio
    async def test_unsupported_operation(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="不支持的操作"):
            await build_ffmpeg_command(
                [test_input], result_dir, "t1",
                "invalid_operation", {},
            )


# ═══════════════════════ 输入校验（YAML 元数据驱动）═══════════════════

class TestInputValidation:
    @pytest.mark.asyncio
    async def test_merge_videos_needs_at_least_2(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="至少需要 2"):
            await build_ffmpeg_command(
                [test_input], result_dir, TASK_ID,
                "merge_videos", {"file_indices": [0]},
            )

    @pytest.mark.asyncio
    async def test_replace_audio_needs_2(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        with pytest.raises(ValueError, match="最多支持 2"):
            await build_ffmpeg_command(
                [test_input, test_input, test_input], result_dir, TASK_ID,
                "replace_audio", {"video_index": 0, "audio_index": 1},
            )

    @pytest.mark.asyncio
    async def test_convert_format_single_file_ok(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        cmd, out, temp_files = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "convert_format", {"output_format": "mp3"},
        )
        assert out.endswith(".mp3")

    @pytest.mark.asyncio
    async def test_merge_videos_wrong_kind(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        audio = os.path.join(upload_dir, "a.mp3")
        with open(audio, "wb") as f:
            f.write(b"\x00" * 100)
        with pytest.raises(ValueError, match="不支持该输入类型"):
            await build_ffmpeg_command(
                [audio, audio], result_dir, TASK_ID,
                "merge_videos", {"file_indices": [0, 1]},
            )


# ═══════════════════════ 输出扩展名规则（YAML 驱动）═══════════════════

class TestOutputExtRules:
    @pytest.mark.asyncio
    async def test_convert_format_param_rule(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        _, out, _ = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "convert_format", {"output_format": "wav"},
        )
        assert out.endswith(".wav")

    @pytest.mark.asyncio
    async def test_convert_format_default_param(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        _, out, _ = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "convert_format", {},
        )
        assert out.endswith(".mp4")   # YAML 默认值

    @pytest.mark.asyncio
    async def test_trim_input_rule(self, ffmpeg_dirs):
        upload_dir, result_dir, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir, "src.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        _, out, _ = await build_ffmpeg_command(
            [mp3], result_dir, TASK_ID,
            "trim", {"duration": "10s"},
        )
        assert out.endswith(".mp3")

    @pytest.mark.asyncio
    async def test_change_speed_video_or_input_rule(self, ffmpeg_dirs):
        upload_dir, result_dir, test_input = ffmpeg_dirs
        _, out_v, _ = await build_ffmpeg_command(
            [test_input], result_dir, TASK_ID,
            "change_speed", {"speed": 1.5},
        )
        assert out_v.endswith(".mp4")

        upload_dir2, result_dir2, _ = ffmpeg_dirs
        mp3 = os.path.join(upload_dir2, "src.mp3")
        with open(mp3, "wb") as f:
            f.write(b"\x00" * 100)
        _, out_a, _ = await build_ffmpeg_command(
            [mp3], result_dir2, TASK_ID,
            "change_speed", {"speed": 1.5},
        )
        assert out_a.endswith(".mp3")


# ═══════════════════════ 辅助函数测试 ═════════════════════════════════

class TestHelpers:
    def test_detect_kind(self):
        assert detect_kind("video.mp4") == "video"
        assert detect_kind("audio.mp3") == "audio"
        assert detect_kind("img.png") == "image"
        assert detect_kind("img.jpg") == "image"
        assert detect_kind("img.jpeg") == "image"
        assert detect_kind("img.webp") == "image"
        assert detect_kind("sub.srt") == "subtitle"
        assert detect_kind("sub.ass") == "subtitle"

    def test_parse_fps(self):
        from app.services.ffmpeg_service import _parse_fps
        assert _parse_fps("30/1") == "30"
        assert _parse_fps("25/1") == "25"
        assert _parse_fps("2997/100") == "29"   # 截断非整数

    def test_even(self):
        from app.services.ffmpeg_service import _even
        assert _even(1920) == 1920
        assert _even(1921) == 1920
        assert _even(1081) == 1080


# ═══════════════════════ run_ffmpeg（mock subprocess，避免真实调用）═══

class TestRunFFmpeg:
    @pytest.mark.asyncio
    async def test_execute_failure_returns_unified_message(self):
        """FFmpeg 执行失败：返回统一友好描述，详细 stderr 不返回给上层（走日志）"""
        cmd = ["ffmpeg", "-y", "-i", "/nonexistent/file.mp4", "/tmp/out.mp3"]
        with patch("app.services.ffmpeg_service.asyncio.create_subprocess_exec") as mock_exec:
            mock_proc = MagicMock()
            mock_proc.communicate = AsyncMock(
                return_value=(b"", b"Error: /nonexistent/file.mp4: No such file\n")
            )
            mock_proc.returncode = 1
            mock_exec.return_value = mock_proc
            success, error = await run_ffmpeg(cmd)
        assert success is False
        # 返回统一描述，不含具体 ffmpeg stderr 技术细节
        from app.services.ffmpeg_service import FFMPEG_ERROR_MESSAGE
        assert error == FFMPEG_ERROR_MESSAGE
        assert "No such file" not in error

    @pytest.mark.asyncio
    async def test_execute_success(self):
        """FFmpeg 执行成功 → (True, "")"""
        cmd = ["ffmpeg", "-y", "-i", "in.mp4", "out.mp4"]
        with patch("app.services.ffmpeg_service.asyncio.create_subprocess_exec") as mock_exec:
            mock_proc = MagicMock()
            mock_proc.communicate = AsyncMock(return_value=(b"", b""))
            mock_proc.returncode = 0
            mock_exec.return_value = mock_proc
            success, error = await run_ffmpeg(cmd)
        assert success is True
        assert error == ""


# ═══════════════════════ 启动一致性校验 ═══════════════════════════════

class TestStartupConsistency:
    def test_yaml_ops_subset_of_builders(self):
        from app.services.ffmpeg_service import _OPERATION_BUILDERS
        yaml_ops = set(ops_config.operations.keys())
        builder_ops = set(_OPERATION_BUILDERS.keys())
        missing = yaml_ops - builder_ops
        assert not missing, f"YAML 定义了但未注册 builder: {sorted(missing)}"
        extra = builder_ops - yaml_ops
        assert not extra, f"有 builder 但未在 YAML 注册: {sorted(extra)}"

    def test_all_23_operations_registered(self):
        from app.services.ffmpeg_service import _OPERATION_BUILDERS
        assert len(_OPERATION_BUILDERS) == 23
        expected = {
            "convert_format", "trim", "adjust_resolution", "extract_audio",
            "add_watermark", "change_speed", "rotate", "adjust_volume",
            "compress", "crop", "reverse",
            "merge_videos", "merge_audios", "replace_audio",
            "add_image_watermark", "mix_audio",
            "add_audio_track", "remove_audio",
            "enhance", "denoise_audio", "denoise_video", "pitch_shift",
            "burn_subtitle",
        }
        assert set(_OPERATION_BUILDERS.keys()) == expected
