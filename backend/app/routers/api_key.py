from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.models.api_key import APIKey
from app.schemas.api_key import APIKeySave, APIKeyStatus
from app.services.encryption_service import encrypt
from app.middleware.jwt_auth import get_current_user

router = APIRouter(prefix="/api/apikey", tags=["API Key 管理"])


def _mask_key(api_key: str) -> str:
    """遮蔽 API Key，仅显示前 5 和后 3 个字符"""
    if len(api_key) <= 8:
        return api_key[:3] + "***"
    return api_key[:5] + "..." + api_key[-3:]


@router.get("", response_model=APIKeyStatus)
async def get_api_key_status(
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """查询 API Key 配置状态"""
    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if not record:
        return APIKeyStatus(status="unconfigured")
    return APIKeyStatus(status="configured", masked_key=None)


@router.put("", response_model=APIKeyStatus)
async def save_api_key(
    req: APIKeySave,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """保存/更新 API Key（AES 加密入库）"""
    encrypted = encrypt(req.api_key)

    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if record:
        # 覆盖更新已有 Key
        record.encrypted_key = encrypted
    else:
        record = APIKey(user_id=user.id, encrypted_key=encrypted)
        db.add(record)

    db.commit()
    db.refresh(record)

    return APIKeyStatus(
        status="configured",
        masked_key=_mask_key(req.api_key),
    )
