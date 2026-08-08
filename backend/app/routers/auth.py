from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from datetime import datetime

from app.database import get_db
from app.models.user import User
from app.models.api_key import APIKey
from app.schemas.auth import LoginRequest, LoginResponse, UserInfo
from app.services.auth_service import create_token
from app.services.wechat_service import code2session

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest, db: Session = Depends(get_db)):
    """微信登录接口 — code 换 openid → 查/建用户 → 签发 JWT"""
    # 1. 调用微信 code2session 获取 openid
    try:
        wx_data = await code2session(req.code)
    except ValueError:
        raise HTTPException(status_code=401, detail="微信登录失败，请重试")

    openid = wx_data["openid"]

    # 2. 查找或创建用户
    user = db.query(User).filter_by(openid=openid).first()
    if not user:
        user = User(openid=openid)
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        # 同一 openid 重复登录，更新 last_login_at
        user.last_login_at = datetime.utcnow()
        db.commit()
        db.refresh(user)

    # 3. 签发 JWT
    token = create_token(openid, user.id)

    # 4. 检查是否已配置 API Key
    has_api_key = db.query(APIKey).filter_by(user_id=user.id).first() is not None

    return LoginResponse(
        token=token,
        user=UserInfo(
            id=user.id,
            nickname=user.nickname,
            avatar_url=user.avatar_url,
            has_api_key=has_api_key,
        ),
    )
