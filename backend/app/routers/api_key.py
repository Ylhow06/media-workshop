from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.user import User
from app.models.api_key import APIKey
from app.schemas.api_key import APIKeySave, APIKeyStatus, APIKeyVerifyRequest, APIKeyVerifyResponse
from app.services.encryption_service import encrypt, decrypt
from app.services.deepseek_service import verify_api_key
from app.middleware.jwt_auth import get_current_user, require_agreement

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
    try:
        plain = decrypt(record.encrypted_key)
        masked = _mask_key(plain)
    except Exception:
        masked = None
    return APIKeyStatus(status="configured", masked_key=masked)


@router.post("/verify", response_model=APIKeyVerifyResponse)
async def verify_key(
    req: APIKeyVerifyRequest,
    _user: User = Depends(get_current_user),
):
    """验证 API Key 是否有效（调用 DeepSeek 接口测试）"""
    valid, message = await verify_api_key(req.api_key)
    return APIKeyVerifyResponse(valid=valid, message=message)


@router.put("", response_model=APIKeyStatus)
async def save_api_key(
    req: APIKeySave,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """保存/更新 API Key，保存前先验证有效性"""
    # 1. 先验证 API Key 是否有效
    valid, message = await verify_api_key(req.api_key)
    if not valid:
        raise HTTPException(status_code=400, detail=message)

    # 2. 加密入库
    encrypted = encrypt(req.api_key)

    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if record:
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
