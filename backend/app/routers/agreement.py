from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.models.agreement import Agreement
from app.schemas.agreement import AgreementContent, AgreementAgreeRequest
from app.middleware.jwt_auth import get_current_user

router = APIRouter(prefix="/api/agreements", tags=["协议"])


def _get_latest_agreement(db: Session, a_type: str) -> Agreement | None:
    return (
        db.query(Agreement)
        .filter_by(type=a_type)
        .order_by(Agreement.version.desc())
        .first()
    )


@router.get("/user", response_model=AgreementContent)
async def get_user_agreement(db: Session = Depends(get_db)):
    """获取最新用户协议内容"""
    a = _get_latest_agreement(db, "user")
    if not a:
        raise HTTPException(status_code=404, detail="用户协议不存在")
    return AgreementContent(type=a.type, version=a.version, title=a.title, content=a.content)


@router.get("/privacy", response_model=AgreementContent)
async def get_privacy_agreement(db: Session = Depends(get_db)):
    """获取最新隐私协议内容"""
    a = _get_latest_agreement(db, "privacy")
    if not a:
        raise HTTPException(status_code=404, detail="隐私协议不存在")
    return AgreementContent(type=a.type, version=a.version, title=a.title, content=a.content)


@router.post("/agree")
async def agree_agreement(
    req: AgreementAgreeRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """记录用户同意协议版本"""
    if req.type not in ("user", "privacy"):
        raise HTTPException(status_code=400, detail="协议类型错误")

    # 校验版本存在
    latest = _get_latest_agreement(db, req.type)
    if not latest:
        raise HTTPException(status_code=400, detail="协议不存在")
    if req.version > latest.version:
        raise HTTPException(status_code=400, detail="协议版本无效")

    if req.type == "user":
        user.agreed_user_version = req.version
    else:
        user.agreed_privacy_version = req.version
    db.commit()

    return {"status": "ok"}
