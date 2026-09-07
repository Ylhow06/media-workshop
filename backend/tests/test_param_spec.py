"""param_spec 参数契约单测（v1.3.1 F1 / C1）。

- normalize：enum 别名归一（bottom-left → bottom_left）、可选缺省填充、自造键丢弃
- normalize：值无法识别抛 InvalidParamError（不再静默兜底）
- get_value：缺省合法返回默认 / 非法值抛错
- 集成：tool_mapping.resolve（overlay.image_watermark position=bottom-left）→ 落库为 bottom_left
- 只对已声明 schema 的操作生效（无 schema 的操作原样透传）
"""

import pytest

from app.services import param_spec, prompts, tool_mapping
from app.services.param_spec import InvalidParamError, get_value, normalize
from app.services.tool_mapping import resolve


class TestNormalize:
    def test_no_schema_operation_passthrough(self):
        """无参数操作（无 schema）原样透传，不影响既有操作"""
        params = {}
        assert normalize("reverse", params) is params

    def test_schema_operation_keeps_declared_and_drops_unknown(self):
        """已声明 schema 的操作：保留已声明键、丢弃自造键（speed 属数值型，不做枚举归一）"""
        params = {"speed": "2x", "ratio": 3}
        out = normalize("change_speed", params)
        assert out == {"speed": "2x"}
        assert "ratio" not in out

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


class TestValidateParamContract:
    def test_contract_passes_on_current_config(self):
        """启动校验在现网契约下通过（未声明 schema 的操作被 guard 跳过）"""
        param_spec.validate_param_contract()

    def test_whitelist_not_declared_raises(self, monkeypatch):
        """#1：白名单键未在 schema 声明 → 启动中止"""
        actions = tool_mapping.MAPPING["overlay"]
        monkeypatch.setitem(
            actions, "image_watermark",
            tool_mapping.ActionSpec(
                "add_image_watermark", ["position", "scale", "ghost"],
                src=["video", "image"],
            ),
        )
        with pytest.raises(RuntimeError, match="ghost"):
            param_spec.validate_param_contract()

    def test_prompts_enum_drift_raises(self, monkeypatch):
        """#2：prompts.TOOLS 枚举与 operations.yaml values 漂移 → 启动中止"""
        target = None
        for td in prompts.TOOLS:
            fn = td.get("function", {}) or {}
            if fn.get("name") == "overlay":
                props = (fn.get("parameters") or {}).get("properties", {})
                target = props["position"]
                break
        assert target is not None, "prompts.TOOLS 缺少 overlay.position"
        monkeypatch.setitem(target, "enum", ["top_left"])  # 缺 center → 与 schema 不一致
        with pytest.raises(RuntimeError, match="不一致"):
            param_spec.validate_param_contract()
