"""通用 tool → 底层 operation 映射测试（v1.3 / 阶段5；v1.3 sources 重构）。

关注点：
- 模块加载即校验 23 个 operation 全覆盖（validate_coverage fail-fast）
- 典型 action 映射正确、参数按白名单过滤（多余键被丢弃，索引键不再透传）
- transform 的 direction/axis 翻译为 rotate operation 的 action 值
- resolve 返回三元组 (operation, params, sources)；单文件默认引用 up0
- 多文件操作 sources 规范化/越界/前向引用/角色错误校验
- 未知 tool/action 抛 ValueError
"""

import pytest

from app.services import tool_mapping as tm
from app.services.tool_mapping import MAPPING, resolve


class TestCoverage:
    def test_all_23_operations_covered(self):
        """每个底层 operation 都能被某个 tool+action 映射到（无漏）"""
        assert tm._collect_mapped_operations() == tm._ALL_OPERATIONS
        assert len(tm._ALL_OPERATIONS) == 23

    def test_8_tools(self):
        """恰好 8 个通用 tool"""
        assert set(MAPPING.keys()) == {
            "codec", "timeline", "transform", "overlay",
            "audio_effect", "video_enhance", "combine", "audio_track",
        }


class TestResolveSingleFile:
    def test_codec_format(self):
        operation, params, sources = resolve("codec", "format",
                                             {"output_format": "mp3", "noise": "x"},
                                             source_ctx={"upload_count": 1})
        assert operation == "convert_format"
        assert params == {"output_format": "mp3"}  # 多余键 noise 被过滤
        # 单文件未显式给 sources → 空，由执行器按链式默认补输入（首步 up0 / 续步上一步输出）
        assert sources == []

    def test_timeline_trim(self):
        operation, params, sources = resolve(
            "timeline", "trim",
            {"start_time": "00:00:05", "duration": "30s", "speed": 2},
            source_ctx={"upload_count": 2},
        )
        assert operation == "trim"
        # speed 不属于 trim 白名单，被过滤
        assert params == {"start_time": "00:00:05", "duration": "30s"}
        assert sources == []

    def test_transform_rotate(self):
        operation, params, _ = resolve("transform", "rotate", {"direction": 90, "x": 1})
        assert operation == "rotate"
        assert params == {"action": "rotate_90"}

    def test_transform_rotate_string_direction(self):
        """澄清选项/用户作答为字符串时 direction("270") 也应被接受（回归）"""
        operation, params, _ = resolve("transform", "rotate", {"direction": "270"})
        assert operation == "rotate"
        assert params == {"action": "rotate_270"}

    def test_transform_rotate_illegal_direction(self):
        """非 90/180/270 的方向仍应报错"""
        with pytest.raises(ValueError, match="direction 非法"):
            resolve("transform", "rotate", {"direction": "45"})

    def test_transform_flip_h(self):
        operation, params, _ = resolve("transform", "flip", {"axis": "h"})
        assert operation == "rotate"
        assert params == {"action": "flip_h"}

    def test_no_param_action(self):
        """无参 action（reverse/extract_audio 等）返回空 params + 默认 up0"""
        op, params, sources = resolve("timeline", "reverse", {"duration": "x"})
        assert op == "reverse"
        assert params == {}
        assert sources == []

    def test_single_file_explicit_sources_reference_step(self):
        """单文件操作可显式引用前序输出 stepK（供多步链）"""
        op, params, sources = resolve(
            "timeline", "reverse", {"sources": [{"ref": "step0"}]},
            allow_step_index=1,
        )
        assert op == "reverse"
        assert sources == [{"role": "main", "ref": "step0"}]


class TestResolveMultiFile:
    def test_merge_videos_requires_2_sources(self):
        """merge_videos：需 >=2 个 video 引用，顺序=合成顺序"""
        operation, params, sources = resolve(
            "combine", "merge_videos",
            {"sources": [{"ref": "up0"}, {"ref": "up2"}, {"ref": "step1"}]},
            source_ctx={"upload_count": 3}, allow_step_index=2,
        )
        assert operation == "merge_videos"
        assert params == {}                     # 不再透传 file_indices
        assert [s["ref"] for s in sources] == ["up0", "up2", "step1"]
        assert all(s["role"] == "video" for s in sources)

    def test_merge_videos_rejects_less_than_2(self):
        with pytest.raises(ValueError, match="至少需"):
            resolve("combine", "merge_videos",
                    {"sources": [{"ref": "up0"}]}, source_ctx={"upload_count": 3})

    def test_replace_audio_fixed_roles(self):
        """replace_audio：固定 [video, audio]，sources 角色需匹配"""
        operation, params, sources = resolve(
            "audio_track", "replace",
            {"sources": [{"role": "video", "ref": "up0"}, {"role": "audio", "ref": "up1"}]},
            source_ctx={"upload_count": 2},
        )
        assert operation == "replace_audio"
        assert params == {}
        assert sources == [{"role": "video", "ref": "up0"},
                           {"role": "audio", "ref": "up1"}]

    def test_replace_audio_role_mismatch(self):
        """固定角色 source 给了错误 role → 报错"""
        with pytest.raises(ValueError, match="角色不符"):
            resolve("audio_track", "replace",
                    {"sources": [{"role": "video", "ref": "up0"},
                                 {"role": "subtitle", "ref": "up1"}]},
                    source_ctx={"upload_count": 2})

    def test_add_image_watermark_two_roles(self):
        operation, params, sources = resolve(
            "overlay", "image_watermark",
            {"position": "center",
             "sources": [{"role": "video", "ref": "up0"},
                         {"role": "image", "ref": "up2"}]},
            source_ctx={"upload_count": 3},
        )
        assert operation == "add_image_watermark"
        assert "video_index" not in params and "image_index" not in params
        assert params == {"position": "center"}
        assert [s["role"] for s in sources] == ["video", "image"]


class TestSourcesErrors:
    def test_up_oob(self):
        with pytest.raises(ValueError, match="越界"):
            resolve("codec", "compress",
                    {"sources": [{"ref": "up5"}]},
                    source_ctx={"upload_count": 2})

    def test_single_file_forward_ref_deferred(self):
        """单文件操作的前向 stepK 不在 resolve 层拒绝（模型对线性链前序编号常有 0/1 偏移），
        语法放行，可解析性交由执行器判定并回退链式默认。"""
        _, _, sources = resolve("codec", "compress",
                                {"sources": [{"ref": "step1"}]},
                                allow_step_index=-1)
        assert sources == [{"role": "main", "ref": "step1"}]

    def test_multi_file_forward_ref_rejected(self):
        """多文件操作的前向/自引用 stepK 仍拒绝（无链式默认可回退，属真错误）"""
        with pytest.raises(ValueError, match="越界/前向"):
            resolve("combine", "merge_videos",
                    {"sources": [{"ref": "up0"}, {"ref": "step0"}]},
                    source_ctx={"upload_count": 2}, allow_step_index=-1)

    def test_multi_file_off_by_one_previous_step_normalized(self):
        """模型对'紧邻上一步产物'按 1 起写 step1，执行层 0 起 → 归一为 step0
        （真实样本：change_speed(up0) → merge(step1, up1)，其中 step1 实指 step0）。"""
        _, _, sources = resolve(
            "combine", "merge_videos",
            {"sources": [{"ref": "step1"}, {"ref": "up1"}]},
            source_ctx={"upload_count": 2}, allow_step_index=0,
        )
        assert [s["ref"] for s in sources] == ["step0", "up1"]

    def test_multi_file_real_forward_ref_still_rejected(self):
        """off-by-one 只放宽"最近产物"一个号：step2（已产出 0/1 时）仍是真前向引用。"""
        with pytest.raises(ValueError, match="越界/前向"):
            resolve("combine", "merge_videos",
                    {"sources": [{"ref": "up0"}, {"ref": "step2"}]},
                    source_ctx={"upload_count": 2}, allow_step_index=0)

    def test_unknown_ref(self):
        with pytest.raises(ValueError, match="未知的 source"):
            resolve("codec", "compress",
                    {"sources": [{"ref": "foo1"}]},
                    source_ctx={"upload_count": 1})

    def test_unknown_tool(self):
        with pytest.raises(ValueError, match="未知"):
            resolve("no_such_tool", "x", {})

    def test_unknown_action(self):
        with pytest.raises(ValueError, match="action"):
            resolve("codec", "no_such_action", {})

    def test_transform_bad_axis(self):
        with pytest.raises(ValueError):
            resolve("transform", "flip", {"axis": "x"})


class TestOldIndexKeysDropped:
    """决策 6：file_indices/video_index 等旧索引键不再透传进 params。"""

    def test_video_index_dropped_for_replace(self):
        """即便 AI 传 video_index/audio_index，也被剥离（不落 params）"""
        operation, params, _ = resolve(
            "audio_track", "replace",
            {"video_index": 0, "audio_index": 1,
             "sources": [{"role": "video", "ref": "up0"},
                         {"role": "audio", "ref": "up1"}]},
            source_ctx={"upload_count": 2},
        )
        assert operation == "replace_audio"
        assert params == {}
