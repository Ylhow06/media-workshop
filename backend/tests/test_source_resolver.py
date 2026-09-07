"""source_resolver 单测（v1.3.1 S3 新增）。

覆盖收口后的类型化异常（取代 v1.3.0 的 `"前向" in str(e)` 字符串匹配）：
- parse_ref：upN 越界（OutOfRangeRefError）、stepK 前向（ForwardRefError）、
  1 起编号归一边界（k == allow+1 → 最近产物）
- normalize_sources：委托自 tool_mapping（行为在 test_tool_mapping 全量覆盖，此处补类型）
- resolve_paths：链式默认 / 类型不符（KindMismatchError）/ 引用越界 / 前向引用
"""

import pytest

from app.services.source_resolver import (
    BadRefError,
    ForwardRefError,
    KindMismatchError,
    OutOfRangeRefError,
    SourceError,
    normalize_sources,
    parse_ref,
    resolve_paths,
)


class TestParseRef:
    def test_up_ok(self):
        assert parse_ref("up0", upload_count=2, allow_step_index=-1) == ("up", 0)

    def test_step_ok_within_allow(self):
        assert parse_ref("step1", upload_count=None, allow_step_index=2) == ("step", 1)

    def test_up_out_of_range(self):
        with pytest.raises(OutOfRangeRefError):
            parse_ref("up5", upload_count=2, allow_step_index=-1)

    def test_up_skip_bounds_when_unknown(self):
        # upload_count=None 仅语法校验
        assert parse_ref("up9", upload_count=None, allow_step_index=-1) == ("up", 9)

    def test_step_forward_raises_typed(self):
        with pytest.raises(ForwardRefError):
            parse_ref("step2", upload_count=None, allow_step_index=0)

    def test_step_off_by_one_normalized(self):
        """k == allow+1（1 起编号的紧邻前序）归一为最近产物——冻结 v1.3.0 行为"""
        assert parse_ref("step1", upload_count=None, allow_step_index=0) == ("step", 0)

    def test_bad_refs(self):
        with pytest.raises(BadRefError):
            parse_ref("file0", upload_count=None, allow_step_index=-1)
        with pytest.raises(BadRefError):
            parse_ref("upx", upload_count=2, allow_step_index=-1)
        with pytest.raises(BadRefError):
            parse_ref(None, upload_count=None, allow_step_index=-1)

    def test_all_are_source_error(self):
        for ref in ("up5", "step5", "file0"):
            with pytest.raises(SourceError):
                parse_ref(ref, upload_count=2, allow_step_index=0)


class TestNormalizeSources:
    def test_single_file_omitted_returns_empty(self):
        # 单文件操作可省略 sources（执行器链式补默认）
        assert normalize_sources(None, None, 2, -1) == []

    def test_single_file_explicit_ref(self):
        out = normalize_sources([{"role": "main", "ref": "up1"}], None, 2, -1)
        assert out == [{"role": "main", "ref": "up1"}]

    def test_fixed_roles_keep_order(self):
        raw = [{"role": "video", "ref": "up2"}, {"role": "image", "ref": "up0"}]
        out = normalize_sources(raw, ["video", "image"], 3, -1)
        assert out == raw

    def test_same_kind_merge(self):
        raw = [{"role": "video", "ref": "up0"}, {"role": "video", "ref": "up1"}]
        out = normalize_sources(raw, {"min": 2, "kind": "video"}, 2, -1)
        assert out == raw


class TestResolvePaths:
    UPLOADS = ["/u/a.mp4", "/u/b.mp4"]
    KINDS = ["video", "audio"]

    def test_empty_sources_step0_uses_upload0(self):
        assert resolve_paths([], self.UPLOADS, self.KINDS, {}, 0) == ["/u/a.mp4"]

    def test_empty_sources_step_n_uses_prev_output(self):
        outputs = {0: "/out/step1.mp4"}
        assert resolve_paths([], self.UPLOADS, self.KINDS, outputs, 1) == ["/out/step1.mp4"]

    def test_up_ref_ordered(self):
        sources = [{"role": "audio", "ref": "up1"}, {"role": "video", "ref": "up0"}]
        assert resolve_paths(sources, self.UPLOADS, self.KINDS, {}, 1) == [
            "/u/b.mp4", "/u/a.mp4",
        ]

    def test_up_out_of_range_typed(self):
        with pytest.raises(OutOfRangeRefError):
            resolve_paths(
                [{"role": "main", "ref": "up9"}], self.UPLOADS, self.KINDS, {}, 0
            )

    def test_step_forward_typed(self):
        with pytest.raises(ForwardRefError):
            resolve_paths(
                [{"role": "main", "ref": "step1"}], self.UPLOADS, self.KINDS, {}, 0
            )

    def test_step_ref_to_produced_output(self):
        outputs = {0: "/out/step1.mp4"}
        sources = [{"role": "main", "ref": "step0"}]
        assert resolve_paths(sources, self.UPLOADS, self.KINDS, outputs, 1) == [
            "/out/step1.mp4",
        ]

    def test_role_kind_mismatch_typed(self):
        sources = [{"role": "image", "ref": "up0"}]  # up0 实为 video
        with pytest.raises(KindMismatchError):
            resolve_paths(sources, self.UPLOADS, self.KINDS, {}, 1)
