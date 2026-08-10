from fastapi import Depends, HTTPException, Header
from sqlalchemy.orm import Session
import jwt
from app.database import get_db
from app.models.user import User
from app.models.agreement import Agreement
from app.services.auth_service import decode_token


async def get_current_user(
    authorization: str = Header(...),
    db: Session = Depends(get_db),
) -> User:
    token = authorization.replace("Bearer ", "")
    try:
        payload = decode_token(token)
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="登录已过期")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="无效的登录凭证")

    user: User | None = db.query(User).filter_by(id=int(payload["sub"])).first()
    if not user:
        raise HTTPException(status_code=401, detail="用户不存在")
    return user


async def require_agreement(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> User:
    """校验用户已同意协议，未同意返回 403 引导前端弹窗"""
    # 查询最新协议版本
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

    need_user = latest_user is not None and (
        user.agreed_user_version is None or user.agreed_user_version < latest_user.version
    )
    need_privacy = latest_privacy is not None and (
        user.agreed_privacy_version is None or user.agreed_privacy_version < latest_privacy.version
    )

    if need_user or need_privacy:
        raise HTTPException(
            status_code=403,
            detail="AGREEMENT_REQUIRED",
        )
    return user
