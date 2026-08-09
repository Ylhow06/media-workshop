from pydantic import BaseModel


class LoginRequest(BaseModel):
    """微信登录请求 — 前端传入 wx.login() 返回的临时 code"""
    code: str


class UserInfo(BaseModel):
    """返回给前端的用户简要信息"""
    id: int
    nickname: str | None = None
    avatar_url: str | None = None
    need_agree_user: bool = False
    need_agree_privacy: bool = False

    class Config:
        from_attributes = True


class LoginResponse(BaseModel):
    """登录成功响应 — token + 用户信息 + 协议状态"""
    token: str
    user: UserInfo
