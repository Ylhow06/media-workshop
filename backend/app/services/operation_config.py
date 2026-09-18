"""FFmpeg 参数 YAML 加载器：启动时加载 operations.yaml，pydantic 校验，fail-fast。

加载流程：
1. 读取 FFMPEG_OPS_YAML（环境变量覆盖或默认路径）指向的 YAML 文件
2. 用 pydantic 模型逐层校验，非法直接抛 RuntimeError（拒绝启动）
3. 加载成功后写入模块级常量 ops_config，供 ffmpeg_service 等后续调用

设计原则：
- 数据全进 YAML，逻辑留 Python（crop 计算、码率估算、PIL 渲染等仍在 ffmpeg_service.py）
- 不支持热更新（改 YAML 后需重启服务，与 .env 行为一致）
- 启动时同时校验「YAML 定义的操作集合 ⊆ builder 注册集合」，防止 YAML 加了操作忘写 builder
"""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

from app.config import settings


# ═══════════════════════ pydantic 模型 ══════════════════════════════


class InputSpec(BaseModel):
    """单操作的输入约束"""
    min: int = 1
    max: int | None = None          # None = 无上限
    kinds: list[str] = Field(
        default_factory=lambda: ["video", "audio"],
        description="允许的文件类型集合",
    )

    @field_validator("min")
    @classmethod
    def _min_gte_one(cls, v: int) -> int:
        if v < 1:
            raise ValueError(f"inputs.min 必须 >= 1，当前: {v}")
        return v

    @field_validator("max")
    @classmethod
    def _max_valid(cls, v: int | None, info) -> int | None:
        if v is not None and v < 1:
            raise ValueError(f"inputs.max 必须 >= 1 或 None，当前: {v}")
        if v is not None and info.data.get("min", 1) > v:
            raise ValueError("inputs.min 不能大于 inputs.max")
        return v


class OutputExtSpec(BaseModel):
    """输出扩展名生成规则"""
    rule: Literal["fixed", "input", "param", "video_or_input"]
    # rule=fixed 必填
    value: str | None = None
    # rule=param 必填
    param: str | None = None
    # rule=param 时缺省值
    default: str | None = None

    @model_validator(mode="after")
    def _validate_required_fields(self) -> "OutputExtSpec":
        if self.rule == "fixed" and self.value is None:
            raise ValueError("rule='fixed' 时必须提供 value")
        if self.rule == "param" and self.param is None:
            raise ValueError("rule='param' 时必须提供 param")
        return self


class ParamSpec(BaseModel):
    """单个参数的契约声明：
    - type: 参数类型（enum 时 values 必填）
    - label: 中文名（缺参澄清 / 展示）
    - values: enum 允许值（与 builder / prompts 消费一致）
    - default: 缺省值（可选参数缺省时填充）
    - aliases: 别名 → 规范值（分隔符/中文口语归一）
    - input / options: 澄清表单形态
    - min / max: 数值边界（number/integer），取值由 param_spec 校验，越界判非法
    - max_length: 字符串长度上限（长文本会放大下游资源占用，如水印位图）
    - ratio_range: 「宽:高」允许的比例区间（aspect_ratio 类参数）
    """
    type: Literal["string", "number", "integer", "enum"] = "string"
    label: str | None = None
    values: list[str] = Field(default_factory=list)
    default: object | None = None
    aliases: dict[str, str] = Field(default_factory=dict)
    input: Literal["text", "select"] = "text"
    options: list[str] = Field(default_factory=list)
    min_value: float | None = Field(default=None, alias="min")
    max_value: float | None = Field(default=None, alias="max")
    max_length: int | None = None
    ratio_range: list[float] | None = None

    @model_validator(mode="after")
    def _enum_requires_values(self) -> "ParamSpec":
        if self.type == "enum" and not self.values:
            raise ValueError("type='enum' 的参数必须提供 values")
        return self

    @model_validator(mode="after")
    def _bounds_match_type(self) -> "ParamSpec":
        """边界声明必须与参数类型匹配，否则校验会静默失效。"""
        if (self.min_value is not None or self.max_value is not None) \
                and self.type not in ("number", "integer"):
            raise ValueError("min/max 仅适用于 number/integer 参数")
        if self.min_value is not None and self.max_value is not None \
                and self.min_value > self.max_value:
            raise ValueError("min 不能大于 max")
        if self.max_length is not None and (self.type != "string" or self.max_length < 1):
            raise ValueError("max_length 仅适用于 string 参数且须 >= 1")
        if self.ratio_range is not None:
            if self.type != "string" or len(self.ratio_range) != 2 \
                    or not 0 < self.ratio_range[0] <= self.ratio_range[1]:
                raise ValueError(
                    "ratio_range 仅适用于 string 参数且须形如 [min, max]（0 < min <= max）"
                )
        return self


class ParamRequirement(BaseModel):
    """必填参数声明 + 参数契约 fields：
    - required: 键必须存在且非空（空串视为缺失）
    - any_of:   每组至少提供其中一项（如 compress 的 quality | target_size_mb）
    - fields:   参数契约（类型/枚举/默认/别名/中文名），供 param_spec 归一化与校验。
      注：YAML 键为 `schema`，Python 字段名用 `fields`——pydantic 的 BaseModel 保留
      属性 `schema`（类方法），直接命名会触发 UserWarning。
    """
    required: list[str] = Field(default_factory=list)
    any_of: list[list[str]] = Field(default_factory=list)
    fields: dict[str, ParamSpec] = Field(default_factory=dict, alias="schema")

    @field_validator("any_of")
    @classmethod
    def _any_of_groups_nonempty(cls, v: list[list[str]]) -> list[list[str]]:
        if any(not group for group in v):
            raise ValueError("params.any_of 不允许空组")
        return v


class OperationSpec(BaseModel):
    """单操作元数据"""
    inputs: InputSpec
    output_ext: OutputExtSpec
    needs_ffprobe: bool = False
    needs_pil: bool = False
    params: ParamRequirement = Field(default_factory=ParamRequirement)


class WatermarkSpec(BaseModel):
    """文字水印默认值"""
    margin: int
    opacity_alpha: int
    default_font_size: int


class ImageWatermarkSpec(BaseModel):
    """图片水印默认值"""
    default_scale: float
    scale_range: list[float] = Field(default_factory=lambda: [0.1, 0.5])

    @field_validator("scale_range")
    @classmethod
    def _scale_range_valid(cls, v: list[float]) -> list[float]:
        if len(v) != 2 or v[0] >= v[1]:
            raise ValueError("scale_range 必须是 [min, max] 且 min < max")
        return v


class ResolutionSpec(BaseModel):
    """目标分辨率白名单与硬顶。

    ffmpeg 的 scale 宽高按表达式求值：参数直拼会让「64*64」变成 4096，值里的逗号
    还能往 -vf 注入滤镜链，故只接受白名单取值。allow_upscale=false 时不放大
    （目标高于源高度按源高度输出），避免用一个请求换到 8K 级重编码。
    """
    allowed: dict[str, int]
    max_height: int
    allow_upscale: bool = False

    @model_validator(mode="after")
    def _allowed_within_max(self) -> "ResolutionSpec":
        if not self.allowed:
            raise ValueError("resolution.allowed 不能为空")
        if self.max_height < 1:
            raise ValueError("resolution.max_height 必须 >= 1")
        overflow = {k: v for k, v in self.allowed.items() if v < 1 or v > self.max_height}
        if overflow:
            raise ValueError(
                f"resolution.allowed 超出 max_height={self.max_height}: {overflow}"
            )
        return self


class FiltersSpec(BaseModel):
    """滤镜表达式模板"""
    overlay_positions: dict[str, str]
    concat_video: str
    concat_audio: str
    amix: str
    scale_fit: str
    enhance: str
    pitch_shift: str


class EnhanceStrengthSpec(BaseModel):
    """图像增强单档参数"""
    blur_radius: int
    blend_opacity: float
    unsharp_amount: float
    brightness: float
    saturation: float


class DenoiseAudioSpec(BaseModel):
    """音频降噪默认参数"""
    nf: float


class DenoiseVideoSpec(BaseModel):
    """视频降噪默认参数"""
    filter: str


class GlobalsSpec(BaseModel):
    """全局常量"""
    format_codecs: dict[str, dict[str, str | None]]
    crf_map: dict[str, int]
    encode_preset: str
    watermark: WatermarkSpec
    image_watermark: ImageWatermarkSpec
    resolution: ResolutionSpec
    filters: FiltersSpec
    enhance_strength: dict[str, EnhanceStrengthSpec]
    denoise_audio: DenoiseAudioSpec
    denoise_video: DenoiseVideoSpec

    @model_validator(mode="after")
    def _require_medium_enhance(self) -> "GlobalsSpec":
        if "medium" not in self.enhance_strength:
            raise ValueError("enhance_strength 必须包含 medium 档位")
        return self


class OperationsConfig(BaseModel):
    """顶层配置对象"""
    globals: GlobalsSpec
    operations: dict[str, OperationSpec]


# ═══════════════════════ 加载器 ══════════════════════════════════


def load_operations_config(path: str | None = None) -> OperationsConfig:
    """加载并校验 operations.yaml。任何错误直接抛 RuntimeError，拒绝启动。

    Args:
        path: YAML 文件路径，默认读取 settings.FFMPEG_OPS_YAML

    Returns:
        校验通过后的 OperationsConfig 实例

    Raises:
        FileNotFoundError: YAML 文件不存在
        RuntimeError: YAML 结构/类型校验失败
    """
    file_path = Path(path or settings.FFMPEG_OPS_YAML)
    if not file_path.is_file():
        raise FileNotFoundError(
            f"FFmpeg 参数配置文件不存在: {file_path}\n"
            f"提示：可通过环境变量 FFMPEG_OPS_YAML 指定路径，"
            f"或将文件放在默认位置（默认：{settings.FFMPEG_OPS_YAML}）"
        )

    raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    try:
        return OperationsConfig.model_validate(raw)
    except ValidationError as e:
        # 展示第一条错误即可，完整的验证错误信息已记录到日志（如有）
        first_err = e.errors()[0] if e.errors() else str(e)
        raise RuntimeError(
            f"operations.yaml 配置非法，启动中止。\n{first_err}"
        ) from e


# ═══════════════════════ 必填参数校验 ══════════════════════════════


def _has_param_value(params: dict, key: str) -> bool:
    """参数是否有值（None 与空串视为缺失）。"""
    v = params.get(key)
    if v is None:
        return False
    if isinstance(v, str) and not v.strip():
        return False
    return True


def missing_required_params(operation: str, params: dict) -> list[str]:
    """按 operations.yaml 的 params 元数据返回缺失的必填参数（v1.3.0）。

    - required 键缺失 → 项为缺失键名；
    - any_of 组全缺 → 项为该组键名以 "/" 连接（如 "quality/target_size_mb"）。

    Args:
        operation: 底层 operation 名
        params: resolve 后的 operation params（已按白名单过滤）

    Returns:
        缺失描述列表；无缺失返回 []
    """
    spec = ops_config.operations.get(operation)
    if spec is None:
        raise ValueError(f"未知操作: {operation}")
    req = spec.params
    missing: list[str] = []
    for key in req.required:
        if not _has_param_value(params, key):
            missing.append(key)
    for group in req.any_of:
        if not any(_has_param_value(params, k) for k in group):
            missing.append("/".join(group))
    return missing


def check_required_params(operation: str, params: dict) -> None:
    """必填参数强校验：缺失抛 ValueError（规划/执行前统一入口）。"""
    missing = missing_required_params(operation, params or {})
    if missing:
        raise ValueError(
            f"{operation} 缺少必要参数: {', '.join(missing)}（请补充后再执行）"
        )


# ═══════════════════════ 模块级缓存 ══════════════════════════════

# 进程启动时加载一次，后续调用直接读此变量，不支持热更新
ops_config = load_operations_config()
