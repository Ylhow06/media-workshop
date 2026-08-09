from pydantic import BaseModel


class AgreementContent(BaseModel):
    """协议内容响应"""
    type: str
    version: int
    title: str
    content: str


class AgreementAgreeRequest(BaseModel):
    """用户同意协议请求"""
    type: str   # "user" | "privacy"
    version: int

    class Config:
        from_attributes = True
