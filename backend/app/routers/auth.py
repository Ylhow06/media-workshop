from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session
from datetime import datetime, UTC

from app.database import get_db
from app.models.user import User
from app.models.agreement import Agreement
from app.schemas.auth import LoginRequest, LoginResponse, UserInfo
from app.services.auth_service import create_token
from app.services.wechat_service import code2session

router = APIRouter(prefix="/api/auth", tags=["认证"])


@router.post("/login", response_model=LoginResponse)
async def login(req: LoginRequest, db: Session = Depends(get_db)):
    """微信登录接口 — code 换 openid → 查/建用户 → 签发 JWT"""
    import logging
    logger = logging.getLogger(__name__)
    logger.info(f"登录请求收到, code 前6位: {req.code[:6]}...")
    # 1. 调用微信 code2session 获取 openid
    try:
        logger.info("开始调用微信 code2session...")
        wx_data = await code2session(req.code)
        logger.info(f"code2session 成功, openid: {wx_data.get('openid', '?')[:8]}...")
    except ValueError:
        logger.error("微信 code2session 返回错误")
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
        user.last_login_at = datetime.now(UTC)
        db.commit()
        db.refresh(user)

    # 3. 签发 JWT
    token = create_token(openid, user.id)

    # 4. 检查协议同意状态
    need_agree_user, need_agree_privacy = _check_agreement_status(db, user)

    return LoginResponse(
        token=token,
        user=UserInfo(
            id=user.id,
            nickname=user.nickname,
            avatar_url=user.avatar_url,
            need_agree_user=need_agree_user,
            need_agree_privacy=need_agree_privacy,
        ),
    )


def _check_agreement_status(db: Session, user: User) -> tuple[bool, bool]:
    """返回 (need_agree_user, need_agree_privacy)"""
    latest_user: Agreement | None = (
        db.query(Agreement)
        .filter_by(type="user")
        .order_by(Agreement.version.desc())
        .first()
    )
    latest_privacy: Agreement | None = (
        db.query(Agreement)
        .filter_by(type="privacy")
        .order_by(Agreement.version.desc())
        .first()
    )
    need_user = (
        latest_user is not None
        and (user.agreed_user_version is None or user.agreed_user_version < latest_user.version)
    )
    need_privacy = (
        latest_privacy is not None
        and (user.agreed_privacy_version is None or user.agreed_privacy_version < latest_privacy.version)
    )
    return need_user, need_privacy
