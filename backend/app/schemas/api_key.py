from pydantic import BaseModel


class APIKeySave(BaseModel):
    """保存/更新 API Key 请求"""
    api_key: str


class APIKeyVerifyRequest(BaseModel):
    """验证 API Key 有效性请求"""
    api_key: str


class APIKeyVerifyResponse(BaseModel):
    """验证 API Key 有效性响应"""
    valid: bool
    message: str


class APIKeyStatus(BaseModel):
    """API Key 配置状态响应"""
    status: str  # "configured" 或 "unconfigured"
    masked_key: str | None = None  # 仅显示首尾字符，如 "sk-...xxx"
