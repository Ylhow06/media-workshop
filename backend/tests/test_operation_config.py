"""FFmpeg 参数 YAML 加载器测试（operation_config.py）。

关注点：
- 合法 YAML 启动时能正确加载
- pydantic schema 校验拦截非法配置
- 文件缺失时明确报错
- 模块级 ops_config 可被调用方直接使用
"""

import os
import tempfile
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def yaml_path():
    """默认 operations.yaml 路径（相对项目 backend/ 根目录）"""
    return Path(__file__).resolve().parent.parent / "app" / "config" / "operations.yaml"


@pytest.fixture
def valid_yaml_content():
    """从磁盘读取一份合法 YAML，作为后续修改的基准"""
    path = Path(__file__).resolve().parent.parent / "app" / "config" / "operations.yaml"
    return path.read_text(encoding="utf-8")


# ── 基础功能 ───────────────────────────────────────────────────────


class TestLoadSuccess:
    """合法 YAML 加载成功"""

    def test_module_level_ops_config_is_loaded(self):
        """模块导入即触发加载，ops_config 是 OperationsConfig 实例"""
        from app.services.operation_config import ops_config
        assert ops_config is not None
        assert hasattr(ops_config, "globals")
        assert hasattr(ops_config, "operations")

    def test_operations_count_matches_spec(self):
        from app.services.operation_config import ops_config
        assert len(ops_config.operations) == 23   # 单文件 11 + 多文件 5 + 音轨 2 + 效果 4 + 字幕 1

    def test_globals_fields(self):
        from app.services.operation_config import ops_config
        g = ops_config.globals
        assert g.encode_preset == "medium"
        assert g.crf_map == {"low": 35, "medium": 28, "high": 23}
        assert g.watermark.margin == 20
        assert g.watermark.opacity_alpha == 128
        assert g.image_watermark.default_scale == 0.2
        assert g.image_watermark.scale_range == [0.1, 0.5]
        assert "bottom_right" in g.filters.overlay_positions
        assert "{n}" in g.filters.concat_video
        assert "{n}" in g.filters.amix
        assert "{w}" in g.filters.scale_fit

    def test_v122_globals_fields(self):
        from app.services.operation_config import ops_config
        g = ops_config.globals
        assert "medium" in g.enhance_strength
        assert g.enhance_strength["medium"].blur_radius == 4
        assert g.denoise_audio.nf == -25
        assert g.denoise_video.filter.startswith("hqdn3d")
        assert "{blur_radius}" in g.filters.enhance
        assert "{sr}" in g.filters.pitch_shift

    def test_resolution_whitelist_loaded(self):
        from app.services.operation_config import ops_config
        res = ops_config.globals.resolution
        assert res.allowed["4k"] == 2160
        assert res.allowed["720p"] == 720
        assert res.max_height == 2160
        assert res.allow_upscale is False

    def test_param_bounds_loaded(self):
        from app.services.operation_config import ops_config
        ops = ops_config.operations
        assert ops["adjust_resolution"].needs_ffprobe is True     # 只降不升需要源高度
        speed = ops["change_speed"].params.fields["speed"]
        assert (speed.min_value, speed.max_value) == (0.25, 4.0)
        assert ops["adjust_volume"].params.fields["volume"].max_value == 5.0
        assert ops["pitch_shift"].params.fields["semitones"].min_value == -12
        assert ops["add_watermark"].params.fields["text"].max_length == 200
        assert ops["add_watermark"].params.fields["font_size"].max_value == 200
        assert ops["compress"].params.fields["target_size_mb"].max_value == 200
        assert ops["crop"].params.fields["aspect_ratio"].ratio_range == [0.1, 10]

    def test_format_codecs_populated(self):
        from app.services.operation_config import ops_config
        codecs = ops_config.globals.format_codecs
        assert "mp3" in codecs
        assert codecs["mp3"]["video"] is None
        assert codecs["mp3"]["audio"] == "libmp3lame"
        assert codecs["mp4"]["video"] == "libx264"

    def test_operations_metadata(self):
        from app.services.operation_config import ops_config
        ops = ops_config.operations

        # 单文件：convert_format 支持视频/音频
        assert ops["convert_format"].inputs.kinds == ["video", "audio"]
        assert ops["convert_format"].output_ext.rule == "param"
        assert ops["convert_format"].output_ext.param == "output_format"

        # 单文件：trim 跟随输入扩展名
        assert ops["trim"].output_ext.rule == "input"
        assert ops["trim"].needs_ffprobe is False

        # 单文件：compress 固定 mp4
        assert ops["compress"].output_ext.rule == "fixed"
        assert ops["compress"].output_ext.value == "mp4"

        # 多文件：merge_videos
        mv = ops["merge_videos"]
        assert mv.inputs.min == 2
        assert mv.inputs.max is None
        assert mv.inputs.kinds == ["video"]
        assert mv.output_ext.value == "mp4"
        assert mv.needs_ffprobe is True

        # 多文件：replace_audio
        ra = ops["replace_audio"]
        assert ra.inputs.min == 2
        assert ra.inputs.max == 2
        assert sorted(ra.inputs.kinds) == ["audio", "video"]

        # 多文件：add_image_watermark
        iw = ops["add_image_watermark"]
        assert sorted(iw.inputs.kinds) == ["image", "video"]
        assert iw.needs_pil is False    # 图片水印用 ffmpeg overlay，不用 PIL

        # 多文件：mix_audio
        ma = ops["mix_audio"]
        assert ma.inputs.min == 2
        assert ma.output_ext.param == "output_format"


# ── 错误场景 ───────────────────────────────────────────────────────


class TestValidationError:
    """非法 YAML → 启动时抛 RuntimeError（pydantic 校验拦截）"""

    @pytest.mark.parametrize("field_path,invalid_value", [
        # 全局字段
        ("globals.encode_preset", 123),                    # 应为 str
        ("globals.crf_map.low", "not-int"),               # 应为 int
        ("globals.image_watermark.default_scale", "abc"), # 应为 float
        ("globals.filters.overlay_positions.center", 42), # 应为 str
        # 操作字段
        ("operations.convert_format.inputs.min", -1),     # min 应为 >= 1 的 int
        ("operations.convert_format.inputs.max", "big"),   # max 类型错误
        ("operations.convert_format.inputs.kinds", "video"),# kinds 应为 list
        ("operations.convert_format.output_ext.rule", "bogus"),  # Literal 非法
        ("operations.merge_videos.output_ext", {"rule": "fixed"}),  # 缺 value
        ("operations.merge_audios.output_ext", {"rule": "param"}),  # 缺 param
        # 参数边界声明
        ("globals.resolution.allowed", {"8k": 4320}),      # 超出 max_height
        ("globals.resolution.max_height", 0),              # 必须 >= 1
        ("globals.resolution.allowed", {}),                # 白名单不能为空
        ("operations.change_speed.params.schema.speed",     # min > max
         {"type": "number", "min": 4.0, "max": 0.25}),
        ("operations.change_speed.params.schema.speed",     # min/max 只适用于数值型
         {"type": "string", "min": 1, "max": 2}),
        ("operations.add_watermark.params.schema.text",     # 长度上限须 >= 1
         {"type": "string", "max_length": 0}),
        ("operations.crop.params.schema.aspect_ratio",      # 比例区间须 0 < min <= max
         {"type": "string", "ratio_range": [1, 0]}),
    ])
    def test_invalid_field_raises(self, field_path, invalid_value, valid_yaml_content):
        """给合法 YAML 注入一个非法值 → load 抛 RuntimeError"""
        data = yaml.safe_load(valid_yaml_content)

        # 按点号路径设置坏值
        parts = field_path.split(".")
        obj = data
        for part in parts[:-1]:
            obj = obj[part]
        obj[parts[-1]] = invalid_value

        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w",
                                         encoding="utf-8") as f:
            f.write(yaml.dump(data, allow_unicode=True))
            tmp_path = f.name

        try:
            from app.services.operation_config import load_operations_config
            with pytest.raises(RuntimeError, match="配置非法|启动中止"):
                load_operations_config(tmp_path)
        finally:
            os.unlink(tmp_path)

    def test_missing_file_raises(self):
        from app.services.operation_config import load_operations_config
        with pytest.raises(FileNotFoundError):
            load_operations_config("/nonexistent/path/operations.yaml")

    def test_missing_required_global_section(self, valid_yaml_content):
        """去掉 globals 顶层字段 → 校验失败"""
        data = yaml.safe_load(valid_yaml_content)
        del data["globals"]
        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w",
                                         encoding="utf-8") as f:
            f.write(yaml.dump(data, allow_unicode=True))
            tmp_path = f.name
        try:
            from app.services.operation_config import load_operations_config
            with pytest.raises(RuntimeError):
                load_operations_config(tmp_path)
        finally:
            os.unlink(tmp_path)

    def test_missing_required_operations_section(self, valid_yaml_content):
        """去掉 operations 顶层字段 → 校验失败"""
        data = yaml.safe_load(valid_yaml_content)
        del data["operations"]
        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w",
                                         encoding="utf-8") as f:
            f.write(yaml.dump(data, allow_unicode=True))
            tmp_path = f.name
        try:
            from app.services.operation_config import load_operations_config
            with pytest.raises(RuntimeError):
                load_operations_config(tmp_path)
        finally:
            os.unlink(tmp_path)

    def test_invalid_yaml_syntax_raises(self):
        """语法错误的 YAML → FileNotFoundError 或 RuntimeError"""
        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w",
                                         encoding="utf-8") as f:
            f.write("globals:\n  crf_map: {low: 35\n    broken_indentation")
            tmp_path = f.name
        try:
            from app.services.operation_config import load_operations_config
            # yaml.safe_load 可能抛 yaml.scanner.ScannerError 或 yaml.parser.ParserError
            with pytest.raises((RuntimeError, Exception)):
                load_operations_config(tmp_path)
        finally:
            os.unlink(tmp_path)


# ── 调用方集成 ─────────────────────────────────────────────────────

class TestIntegration:
    """模块级 ops_config 对外暴露正常"""

    def test_can_import_and_use(self):
        """验证典型调用路径不会在运行时失败"""
        from app.services.operation_config import ops_config
        # 读取操作列表
        names = list(ops_config.operations.keys())
        assert "merge_videos" in names
        assert "convert_format" in names
        assert len(names) == 23

        # 读取单个操作的元数据
        spec = ops_config.operations["merge_videos"]
        assert spec.inputs.min == 2
        assert spec.output_ext.value == "mp4"
        assert spec.needs_ffprobe is True

        # 读取模板
        assert "{n}" in ops_config.globals.filters.concat_video


# ── 必填参数元数据 ───────────────────────────────────────────────────


class TestRequiredParamsMetadata:
    """operations.yaml params（required/any_of）加载与校验"""

    def test_metadata_loaded(self):
        from app.services.operation_config import ops_config
        assert ops_config.operations["add_watermark"].params.required == ["text"]
        assert ops_config.operations["compress"].params.any_of == [["quality", "target_size_mb"]]
        assert ops_config.operations["merge_videos"].params.required == []
        assert ops_config.operations["change_speed"].params.required == ["speed"]

    def test_missing_required_params_listed(self):
        from app.services.operation_config import missing_required_params
        assert missing_required_params("add_watermark", {}) == ["text"]
        assert missing_required_params("add_watermark", {"text": "   "}) == ["text"]  # 空串视为缺
        assert missing_required_params("add_watermark", {"text": "LOGO"}) == []
        assert missing_required_params("compress", {"quality": "low"}) == []
        assert missing_required_params("compress", {}) == ["quality/target_size_mb"]

    def test_check_required_params_raises(self):
        from app.services.operation_config import check_required_params
        with pytest.raises(ValueError, match="缺少必要参数"):
            check_required_params("add_watermark", {})
        check_required_params("merge_videos", {})   # 无必填声明则通过

    def test_unknown_operation_raises(self):
        from app.services.operation_config import missing_required_params
        with pytest.raises(ValueError, match="未知操作"):
            missing_required_params("nope_operation", {})

    def test_empty_any_of_group_invalid(self, valid_yaml_content):
        """any_of 含空组 → YAML 校验失败（拒绝启动）"""
        data = yaml.safe_load(valid_yaml_content)
        data["operations"]["compress"]["params"] = {"any_of": [[]]}
        with tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w",
                                         encoding="utf-8") as f:
            f.write(yaml.dump(data, allow_unicode=True))
            tmp_path = f.name
        try:
            from app.services.operation_config import load_operations_config
            with pytest.raises(RuntimeError, match="配置非法|启动中止"):
                load_operations_config(tmp_path)
        finally:
            os.unlink(tmp_path)
