from pydantic import BaseModel


class APIKeySave(BaseModel):
    """保存/更新 API Key 请求"""
    api_key: str
    service: str = "deepseek"  # v1.1.3: "deepseek" | "agnes"


class APIKeyVerifyRequest(BaseModel):
    """验证 API Key 有效性请求"""
    api_key: str
    service: str = "deepseek"  # v1.1.3: 指定验证哪个服务的 Key


class APIKeyVerifyResponse(BaseModel):
    """验证 API Key 有效性响应"""
    valid: bool
    message: str


class APIKeyStatus(BaseModel):
    """API Key 配置状态响应"""
    status: str  # "configured" 或 "unconfigured"
    masked_key: str | None = None  # 仅显示首尾字符，如 "sk-...xxx"
    service_mode: str | None = None  # v1.1.3: "deepseek" | "agnes" | None
    agnes_available: bool = False  # v1.1.3: 服务端是否已配置 Agnes Key


class APIKeyToggleRequest(BaseModel):
    """v1.1.3 新增：切换服务提供方"""
    service_mode: str  # "deepseek" | "agnes"


class APIKeyToggleResponse(BaseModel):
    """v1.1.3 新增：切换服务提供方响应"""
    service_mode: str
    masked_key: str | None = None
