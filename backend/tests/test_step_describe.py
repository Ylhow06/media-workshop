"""plan 操作类型 → 中文名测试（v1.3.0 C，简化版：仅翻译操作类型）"""

from app.services.step_describe import describe_plan, describe_step, operation_name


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
