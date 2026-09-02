"""通用 tool → 底层 operation 映射测试（v1.3 / 阶段5）。

关注点：
- 模块加载即校验 23 个 operation 全覆盖（validate_coverage fail-fast）
- 典型 action 映射正确、参数按白名单过滤（多余键被丢弃）
- transform 的 direction/axis 翻译为 rotate operation 的 action 值
- 未知 tool/action 抛 ValueError
"""

import pytest

from app.services import tool_mapping as tm
from app.services.tool_mapping import MAPPING, resolve


class TestCoverage:
    def test_all_23_operations_covered(self):
        """每个底层 operation 都能被某个 tool+action 映射到（无漏）"""
        mapped = tm._collect_mapped_operations()
        assert mapped == tm._ALL_OPERATIONS
        assert len(tm._ALL_OPERATIONS) == 23

    def test_8_tools(self):
        """恰好 8 个通用 tool"""
        assert set(MAPPING.keys()) == {
            "codec", "timeline", "transform", "overlay",
            "audio_effect", "video_enhance", "combine", "audio_track",
        }


class TestResolve:
    def test_codec_format(self):
        operation, params = resolve("codec", "format",
                                    {"output_format": "mp3", "noise": "x"})
        assert operation == "convert_format"
        assert params == {"output_format": "mp3"}  # 多余键 noise 被过滤

    def test_timeline_trim(self):
        operation, params = resolve(
            "timeline", "trim", {"start_time": "00:00:05", "duration": "30s", "speed": 2}
        )
        assert operation == "trim"
        # speed 不属于 trim 白名单，被过滤
        assert params == {"start_time": "00:00:05", "duration": "30s"}

    def test_transform_rotate(self):
        operation, params = resolve("transform", "rotate", {"direction": 90, "x": 1})
        assert operation == "rotate"
        assert params == {"action": "rotate_90"}

    def test_transform_flip_h(self):
        operation, params = resolve("transform", "flip", {"axis": "h"})
        assert operation == "rotate"
        assert params == {"action": "flip_h"}

    def test_transform_flip_v(self):
        operation, params = resolve("transform", "flip", {"axis": "v"})
        assert operation == "rotate"
        assert params == {"action": "flip_v"}

    def test_transform_crop(self):
        operation, params = resolve("transform", "crop", {"aspect_ratio": "16:9"})
        assert operation == "crop"
        assert params == {"aspect_ratio": "16:9"}

    def test_overlay_watermark(self):
        operation, params = resolve(
            "overlay", "watermark",
            {"text": "LOGO", "position": "bottom_right", "video_index": 0},
        )
        assert operation == "add_watermark"
        assert params == {"text": "LOGO", "position": "bottom_right"}
        # video_index 不属于 watermark 白名单，被过滤

    def test_audio_effect_pitch(self):
        operation, params = resolve("audio_effect", "pitch", {"semitones": -2})
        assert operation == "pitch_shift"
        assert params == {"semitones": -2}

    def test_combine_merge_videos(self):
        operation, params = resolve(
            "combine", "merge_videos", {"file_indices": [0, 2, 1], "output_format": "mp4"}
        )
        assert operation == "merge_videos"
        assert params == {"file_indices": [0, 2, 1]}  # output_format 非 merge_videos 白名单

    def test_no_param_action(self):
        """无参 action（reverse/extract_audio 等）返回空 params"""
        op, params = resolve("timeline", "reverse", {"duration": "x", "action": "reverse"})
        assert op == "reverse"
        assert params == {}

    def test_audio_track_replace(self):
        op, params = resolve("audio_track", "replace", {"video_index": 0, "audio_index": 1})
        assert op == "replace_audio"
        assert params == {"video_index": 0, "audio_index": 1}


class TestErrors:
    def test_unknown_tool(self):
        with pytest.raises(ValueError, match="未知"):
            resolve("no_such_tool", "x", {})

    def test_unknown_action(self):
        with pytest.raises(ValueError, match="action"):
            resolve("codec", "no_such_action", {})

    def test_transform_bad_axis(self):
        with pytest.raises(ValueError):
            resolve("transform", "flip", {"axis": "x"})
