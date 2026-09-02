"""平台 AI 模型 YAML 加载器：启动时加载 providers.yaml，pydantic 校验，fail-fast。

加载流程：
1. 读取 settings.PROVIDERS_YAML 指向的 YAML 文件
2. 解析值中的 ${VAR} 环境变量占位符
3. 用 pydantic 模型逐层校验，非法直接抛 RuntimeError（拒绝启动）
4. 加载成功后写入模块级常量 providers_config，供 llm_service 等后续调用

设计原则（仿 operation_config.py）：
- 模型全进 YAML，逻辑留 Python
- 不支持热更新（改 YAML 后需重启服务）
- 启动时校验：provider_id 唯一、is_default 恰好一个、enabled 至少一个；
  enabled 条目的 api_key/base_url 占位符必须能解析出非空值，否则拒启
"""

import os
import re
from pathlib import Path

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator, ValidationError

from app.config import settings

# 环境变量占位符：${VAR}
_PLACEHOLDER_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


def _resolve_placeholder(value: str) -> tuple[str, bool]:
    """解析 ${VAR} 占位符。

    Returns:
        (resolved_value, is_placeholder)
        is_placeholder=True 表示 value 是 ${VAR} 占位符形式
    """
    m = _PLACEHOLDER_RE.match(value.strip())
    if not m:
        return value, False
    env_val = os.getenv(m.group(1), "").strip()
    return env_val, True


# ═══════════════════════ pydantic 模型 ══════════════════════════════


class ProviderSpec(BaseModel):
    """单个模型配置"""

    name: str
    provider_id: str
    base_url: str
    api_key: str
    model_name: str
    credit_multiplier: float = 0.0
    is_free: bool = False
    is_default: bool = False
    enabled: bool = True

    @field_validator("credit_multiplier")
    @classmethod
    def _credit_non_negative(cls, v: float) -> float:
        if v < 0:
            raise ValueError(f"credit_multiplier 必须 >= 0，当前: {v}")
        return v

    @field_validator("provider_id")
    @classmethod
    def _provider_id_not_empty(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("provider_id 不能为空")
        return v


class ProvidersConfig(BaseModel):
    """顶层配置对象"""

    providers: list[ProviderSpec] = Field(min_length=1)

    @model_validator(mode="after")
    def _validate_providers(self) -> "ProvidersConfig":
        ids = [p.provider_id for p in self.providers]
        if len(set(ids)) != len(ids):
            raise ValueError(f"provider_id 必须唯一，存在重复: {ids}")

        defaults = [p for p in self.providers if p.is_default]
        if len(defaults) != 1:
            raise ValueError(
                f"is_default 必须有且仅有一个为 true，当前 {len(defaults)} 个"
            )

        enabled_list = [p for p in self.providers if p.enabled]
        if not enabled_list:
            raise ValueError("必须至少有一个 enabled=true 的 provider")

        if not defaults[0].enabled:
            raise ValueError("is_default provider 必须 enabled=true")
        return self

    # ── 查询辅助 ──
    def get_provider(self, provider_id: str) -> ProviderSpec | None:
        for p in self.providers:
            if p.provider_id == provider_id:
                return p
        return None

    def get_default(self) -> ProviderSpec | None:
        for p in self.providers:
            if p.is_default:
                return p
        return None


# ═══════════════════════ 加载器 ══════════════════════════════════


def load_providers_config(path: str | None = None) -> ProvidersConfig:
    """加载并校验 providers.yaml。任何错误直接抛 RuntimeError，拒绝启动。

    Args:
        path: YAML 文件路径，默认读取 settings.PROVIDERS_YAML

    Returns:
        校验通过后的 ProvidersConfig 实例（enabled 条目的占位符已解析）

    Raises:
        FileNotFoundError: YAML 文件不存在
        RuntimeError: YAML 结构/类型/占位符校验失败
    """
    file_path = Path(path or settings.PROVIDERS_YAML)
    if not file_path.is_file():
        raise FileNotFoundError(
            f"AI 模型配置文件不存在: {file_path}\n"
            f"提示：可通过环境变量 PROVIDERS_YAML 指定路径，"
            f"或将文件放在默认位置（默认：{settings.PROVIDERS_YAML}）"
        )

    raw = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict) or "providers" not in raw:
        raise RuntimeError(
            f"providers.yaml 配置非法：缺少顶层 providers 列表。\n{file_path}"
        )

    # 解析占位符前，先基于原始 ${VAR} 校验 enabled 条目的占位符都能解析出非空值
    _validate_enabled_placeholders(raw)

    # 对 enabled 条目的占位符做解析（写入解析后的值），以便调用方直接用
    resolved = _resolve_all(raw)
    try:
        return ProvidersConfig.model_validate(resolved)
    except ValidationError as e:
        # 展示第一条错误即可
        first_err = e.errors()[0] if e.errors() else str(e)
        raise RuntimeError(
            f"providers.yaml 配置非法，启动中止。\n{first_err}"
        ) from e


def _validate_enabled_placeholders(raw: dict) -> None:
    """基于原始 YAML（尚未解析占位符），校验 enabled 条目的 base_url/api_key。

    占位符 ${VAR} 必须在环境中存在且非空，否则 fail-fast（拒启）。
    非占位符字面量直接可用，不做校验。

    Raises:
        RuntimeError: enabled 条目的 ${VAR} 环境变量缺失或为空
    """
    providers_list = raw.get("providers")
    if not isinstance(providers_list, list):
        return

    for entry in providers_list:
        if not isinstance(entry, dict):
            continue
        # enabled 缺省视为 true（pydantic 默认），仅校验明确 enabled 的条目
        if entry.get("enabled") is False:
            continue
        pid = entry.get("provider_id", "<unknown>")
        for field_name in ("base_url", "api_key"):
            value = entry.get(field_name)
            if not isinstance(value, str):
                continue
            m = _PLACEHOLDER_RE.match(value.strip())
            if m and not os.getenv(m.group(1), "").strip():
                raise RuntimeError(
                    f"providers.yaml 非法：provider[{pid}].{field_name} 引用的环境变量 "
                    f"{m.group(1)} 未设置或为空，启动中止。"
                )


def _resolve_all(raw: dict) -> dict:
    """递归解析 dict/list/str 中的 ${VAR} 占位符（仅对 str 生效）。"""
    if isinstance(raw, str):
        return _resolve_placeholder(raw)[0]
    if isinstance(raw, dict):
        return {k: _resolve_all(v) for k, v in raw.items()}
    if isinstance(raw, list):
        return [_resolve_all(item) for item in raw]
    return raw


# ═══════════════════════ 模块级缓存 ══════════════════════════════

# 进程启动时加载一次，后续调用直接读此变量，不支持热更新
providers_config = load_providers_config()
