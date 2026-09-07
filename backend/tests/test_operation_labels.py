"""operation/参数中文名测试（v1.3.1 S6：由 test_step_describe 迁入 operation_labels）。

- operation_name / describe_step / describe_plan：沿用原用例
- param_label / param_input_meta：缺参澄清文案用（收口自 planner 三份字典）
- 覆盖度：import 即触发「operation_labels 覆盖 ops_config.operations 全集」fail-fast
"""

from app.services.operation_labels import (
    describe_plan,
    describe_step,
    operation_name,
    param_input_meta,
    param_label,
)


class TestOperationName:
    @staticmethod
    def _expected() -> dict:
        return {
            "merge_videos": "合并视频",
            "change_speed": "变速",
            "reverse": "倒放",
            "add_watermark": "添加文字水印",
            "add_image_watermark": "叠加图片水印",
            "compress": "压缩体积",
        }

    def test_known_operation_names(self):
        for op, cn in self._expected().items():
            assert operation_name(op) == cn

    def test_unknown_fallback(self):
        assert operation_name("future_op") == "future_op"


class TestDescribeStep:
    def test_ignore_params_and_sources(self):
        """只取操作类型中文名，不渲染参数/输入来源（用户要求简化）"""
        step = {"operation": "change_speed", "params": {"speed": 2.0},
                "sources": [{"role": "main", "ref": "step0"}]}
        assert describe_step(step) == "变速"

    def test_unknown_operation_fallback(self):
        assert describe_step({"operation": "future_op"}) == "future_op"

    def test_empty_step(self):
        assert describe_step({}) == ""

    def test_describe_plan_order(self):
        plan = {"steps": [
            {"operation": "merge_videos", "params": {}},
            {"operation": "change_speed", "params": {"speed": 2.0}},
        ]}
        assert describe_plan(plan) == ["合并视频", "变速"]


class TestParamLabel:
    def test_known_labels(self):
        assert param_label("text") == "水印文字内容"
        assert param_label("speed") == "倍速"
        assert param_label("output_format") == "目标格式"

    def test_unknown_fallback(self):
        assert param_label("future_key") == "future_key"


class TestParamInputMeta:
    def test_select_params_have_options(self):
        assert param_input_meta("output_format")["input"] == "select"
        assert param_input_meta("quality")["options"] == ["low", "medium", "high"]

    def test_default_text(self):
        meta = param_input_meta("future_key")
        assert meta == {"input": "text", "options": None}
