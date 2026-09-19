"""param_spec 参数契约单测。

- normalize：enum 别名归一（bottom-left → bottom_left）、数值边界、长度上限、比例校验、
  可选缺省填充、自造键丢弃
- normalize / get_value：值无法识别或越界抛 InvalidParamError（不静默兜底、不夹取）
- resolve_target_height / resolve_aspect_ratio：白名单取值与「宽:高」解析
- 集成：tool_mapping.resolve（overlay.image_watermark position=bottom-left）→ 落库为 bottom_left
- 启动期交叉校验：白名单键、prompts 枚举、澄清候选项三处漂移均拒绝启动
- 只对已声明 schema 的操作生效（无 schema 的操作原样透传）
"""

import pytest

from app.services import param_spec, prompts, tool_mapping
from app.services.param_spec import (
    InvalidParamError,
    get_value,
    normalize,
    resolve_aspect_ratio,
    resolve_target_height,
)
from app.services.tool_mapping import resolve


class TestNormalize:
    def test_no_schema_operation_passthrough(self):
        """无参数操作（无 schema）原样透传，不影响既有操作"""
        params = {}
        assert normalize("reverse", params) is params

    def test_schema_operation_keeps_declared_and_drops_unknown(self):
        """已声明 schema 的操作：保留已声明键（数值归一为 float）、丢弃自造键"""
        params = {"speed": "2", "ratio": 3}
        out = normalize("change_speed", params)
        assert out == {"speed": 2.0}
        assert "ratio" not in out

    def test_numeric_value_unparsable_raises(self):
        """数值参数无法解析（如「2倍」）→ 判非法，不透传给 builder"""
        with pytest.raises(InvalidParamError):
            normalize("change_speed", {"speed": "2倍"})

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


class TestNumericBounds:
    """数值边界：区间内通过（含端点），越界与不可解析一律判非法。"""

    def test_boundary_values_accepted(self):
        assert normalize("change_speed", {"speed": 0.25})["speed"] == 0.25
        assert normalize("change_speed", {"speed": 4})["speed"] == 4.0
        assert normalize("adjust_volume", {"volume": 0})["volume"] == 0.0
        assert normalize("adjust_volume", {"volume": 5})["volume"] == 5.0
        assert normalize("pitch_shift", {"semitones": -12})["semitones"] == -12
        assert normalize("pitch_shift", {"semitones": "12"})["semitones"] == 12
        assert normalize("add_watermark", {"text": "x", "font_size": 8})["font_size"] == 8
        assert normalize("compress", {"target_size_mb": 200})["target_size_mb"] == 200.0

    @pytest.mark.parametrize("operation,params", [
        ("change_speed", {"speed": 0}),          # 除零
        ("change_speed", {"speed": 0.1}),
        ("change_speed", {"speed": 100}),
        ("adjust_volume", {"volume": -1}),
        ("adjust_volume", {"volume": 99}),
        ("pitch_shift", {"semitones": 13}),
        ("pitch_shift", {"semitones": 2.5}),     # 整数型参数给小数
        ("add_watermark", {"text": "x", "font_size": 4}),
        ("add_watermark", {"text": "x", "font_size": 99999}),
        ("burn_subtitle", {"font_size": 999}),
        ("compress", {"target_size_mb": 0}),
        ("compress", {"target_size_mb": 999999}),  # 码率随目标膨胀
    ])
    def test_out_of_range_raises(self, operation, params):
        with pytest.raises(InvalidParamError):
            normalize(operation, params)


class TestTextLength:
    """水印文字长度上限：位图宽高随字数增长，超限会让内存占用失控。"""

    def test_at_limit_accepted(self):
        assert normalize("add_watermark", {"text": "x" * 200})["text"] == "x" * 200

    def test_over_limit_raises(self):
        with pytest.raises(InvalidParamError, match="长度超出上限"):
            normalize("add_watermark", {"text": "x" * 201})


class TestAspectRatio:
    @pytest.mark.parametrize("raw,expected", [
        ("16:9", (16, 9)),
        ("1:1", (1, 1)),
        ("9:16", (9, 16)),
        (" 4 : 3 ", (4, 3)),
    ])
    def test_valid_ratio(self, raw, expected):
        assert resolve_aspect_ratio(raw) == expected

    @pytest.mark.parametrize("raw", [
        "1:0",          # 除零
        "0:1",          # 0 尺寸
        "1:100",        # 比例 0.01 低于下界
        "100:1",        # 比例 100 高于上界
        "16",           # 缺分隔符
        "16:9:1",       # 多段
        "abc",
        None,
        169,
    ])
    def test_invalid_ratio_raises(self, raw):
        with pytest.raises(InvalidParamError):
            resolve_aspect_ratio(raw)


class TestTargetHeight:
    """分辨率白名单：表达式/拼接串必须被拒，避免 ffmpeg 把它当表达式求值。"""

    @pytest.mark.parametrize("raw,expected", [
        ("720p", 720),
        ("1080P", 1080),
        (" 4k ", 2160),
        ("2160p", 2160),
        ("2k", 1440),
        ("480", 480),
        (1080, 1080),
    ])
    def test_whitelist_hit(self, raw, expected):
        assert resolve_target_height(raw) == expected

    @pytest.mark.parametrize("raw", [
        "64*64",                  # ffmpeg 会求值成 4096
        "pow(2,20)",
        "720,eq=brightness=-1",   # 逗号可注入滤镜链
        "4096",                   # 超出白名单/硬顶
        "99999p",
        "-1",
        "",
        None,
        True,
        720.5,
    ])
    def test_whitelist_miss_raises(self, raw):
        with pytest.raises(InvalidParamError):
            resolve_target_height(raw)


class TestParamEcho:
    """错误文案回显：超长非法值必须截断（文案会落库并回灌 replan 提示词）。"""

    def test_long_invalid_value_truncated(self):
        with pytest.raises(InvalidParamError) as err:
            get_value("change_speed", {"speed": "x" * 1000}, "speed")
        message = str(err.value)
        assert "已截断" in message
        assert len(message) < 300

    def test_target_resolution_length_limit(self):
        """白名单校验之外再加长度上限：超长串在 preview 期即判非法"""
        with pytest.raises(InvalidParamError, match="长度超出上限"):
            normalize("adjust_resolution", {"target_resolution": "720p" + "x" * 20})
        assert normalize("adjust_resolution", {"target_resolution": "1080p"}) == {
            "target_resolution": "1080p"
        }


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

    def test_clarify_option_drift_raises(self, monkeypatch):
        """#3：澄清候选项不是后端可解析值（如白名单外的 8k）→ 启动中止"""
        from app.services import operation_labels

        monkeypatch.setitem(
            operation_labels._PARAM_INPUT, "target_resolution",
            {"input": "select", "options": ["8k"]},
        )
        with pytest.raises(RuntimeError, match="不是后端可解析值"):
            param_spec.validate_param_contract()
