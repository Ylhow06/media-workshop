"""param_spec 参数契约单测（v1.3.1 F1 / C1）。

- normalize：enum 别名归一（bottom-left → bottom_left）、可选缺省填充、自造键丢弃
- normalize：值无法识别抛 InvalidParamError（不再静默兜底）
- get_value：缺省合法返回默认 / 非法值抛错
- 集成：tool_mapping.resolve（overlay.image_watermark position=bottom-left）→ 落库为 bottom_left
- 只对已声明 schema 的操作生效（无 schema 的操作原样透传）
"""

import pytest

from app.services.param_spec import InvalidParamError, get_value, normalize
from app.services.tool_mapping import resolve


class TestNormalize:
    def test_unknown_operation_passthrough(self):
        """未声明 schema 的操作原样透传（不影响既有操作）"""
        params = {"speed": "2x"}
        assert normalize("change_speed", params) is params

    def test_hyphen_alias_normalized(self):
        """C1 样本：bottom-left → bottom_left"""
        out = normalize("add_image_watermark", {"position": "bottom-left", "scale": 0.15})
        assert out["position"] == "bottom_left"
        assert out["scale"] == 0.15

    def test_chinese_alias_normalized(self):
        out = normalize("add_watermark", {"position": "左下角", "text": "LOGO"})
        assert out["position"] == "bottom_left"

    def test_space_alias_normalized(self):
        out = normalize("add_watermark", {"position": "top right", "text": "LOGO"})
        assert out["position"] == "top_right"

    def test_missing_optional_filled_with_default(self):
        out = normalize("add_image_watermark", {"scale": 0.15})
        assert out["position"] == "bottom_right"

    def test_unknown_enum_value_raises(self):
        with pytest.raises(InvalidParamError):
            normalize("add_image_watermark", {"position": "somewhere-else", "scale": 1})

    def test_undeclared_key_dropped(self):
        out = normalize("add_watermark", {"text": "LOGO", "ratio": 2})
        assert "ratio" not in out
        assert out["text"] == "LOGO"


class TestGetValue:
    def test_missing_uses_schema_default(self):
        assert get_value("add_image_watermark", {}, "position") == "bottom_right"

    def test_missing_no_default_uses_given_default(self):
        assert get_value("add_watermark", {"text": "x"}, "font_size", default=24) == 24

    def test_present_invalid_raises(self):
        with pytest.raises(InvalidParamError):
            get_value("add_watermark", {"text": "x", "position": "left"}, "position")


class TestResolveIntegration:
    def test_image_watermark_position_normalized_through_resolve(self):
        """预检/AI 拆解两条路径都经 tool_mapping.resolve → 落库即规范值（C1）"""
        op, params, sources = resolve(
            "overlay", "image_watermark",
            {"position": "bottom-left", "scale": "0.15",
             "sources": [{"role": "video", "ref": "up0"},
                         {"role": "image", "ref": "up1"}]},
            source_ctx={"upload_count": 2},
        )
        assert op == "add_image_watermark"
        assert params["position"] == "bottom_left"
        assert len(sources) == 2

    def test_watermark_invalid_position_raises_early(self):
        with pytest.raises(InvalidParamError):
            resolve(
                "overlay", "watermark",
                {"text": "LOGO", "position": "somewhere"},
            )
