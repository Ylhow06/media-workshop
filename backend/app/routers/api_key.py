from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.models.user import User
from app.models.api_key import APIKey
from app.schemas.api_key import (
    APIKeySave,
    APIKeyStatus,
    APIKeyVerifyRequest,
    APIKeyVerifyResponse,
    APIKeyToggleRequest,
    APIKeyToggleResponse,
)
from app.services.encryption_service import encrypt, decrypt
from app.services.deepseek_service import verify_api_key as verify_deepseek
from app.services.agnes_service import verify_api_key as verify_agnes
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
    """查询 API Key 配置状态（含服务提供方）"""
    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if not record:
        return APIKeyStatus(
            status="unconfigured",
            service_mode=None,
            agnes_available=settings.has_agnes_key,
        )
    try:
        plain = decrypt(record.encrypted_key)
        masked = _mask_key(plain)
    except Exception:
        masked = None
    return APIKeyStatus(
        status="configured",
        masked_key=masked,
        service_mode=record.service_mode,
        agnes_available=settings.has_agnes_key,
    )


@router.post("/verify", response_model=APIKeyVerifyResponse)
async def verify_key(
    req: APIKeyVerifyRequest,
    _user: User = Depends(get_current_user),
):
    """验证 API Key 是否有效（支持 DeepSeek 和 Agnes 两种服务）"""
    verify_fn = verify_deepseek if req.service == "deepseek" else verify_agnes
    valid, message = await verify_fn(req.api_key)
    return APIKeyVerifyResponse(valid=valid, message=message)


@router.put("", response_model=APIKeyStatus)
async def save_api_key(
    req: APIKeySave,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """保存/更新 API Key，保存前先验证有效性"""
    verify_fn = verify_deepseek if req.service == "deepseek" else verify_agnes
    valid, message = await verify_fn(req.api_key)
    if not valid:
        raise HTTPException(status_code=400, detail=message)

    encrypted = encrypt(req.api_key)

    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if record:
        record.encrypted_key = encrypted
        record.service_mode = req.service
    else:
        record = APIKey(
            user_id=user.id,
            encrypted_key=encrypted,
            service_mode=req.service,
        )
        db.add(record)

    db.commit()
    db.refresh(record)

    return APIKeyStatus(
        status="configured",
        masked_key=_mask_key(req.api_key),
        service_mode=record.service_mode,
    )


@router.delete("", response_model=APIKeyStatus)
async def delete_api_key(
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """删除用户已配置的 API Key，删除后自动降级使用 Agnes 免费模型"""
    record = db.query(APIKey).filter_by(user_id=user.id).first()
    if not record:
        return APIKeyStatus(
            status="unconfigured",
            service_mode=None,
            agnes_available=settings.has_agnes_key,
        )
    db.delete(record)
    db.commit()
    return APIKeyStatus(
        status="unconfigured",
        service_mode=None,
        agnes_available=settings.has_agnes_key,
    )


@router.post("/toggle", response_model=APIKeyToggleResponse)
async def toggle_service(
    req: APIKeyToggleRequest,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """切换服务提供方：deepseek ↔ agnes"""
    if req.service_mode not in ("deepseek", "agnes"):
        raise HTTPException(status_code=400, detail="无效的服务类型")

    record = db.query(APIKey).filter_by(user_id=user.id).first()

    if req.service_mode == "deepseek":
        # 切到 DeepSeek：必须有已配置的 Key
        if not record or not record.encrypted_key:
            raise HTTPException(
                status_code=400,
                detail="未配置 DeepSeek API Key，请先在 API Key 管理页配置",
            )
        masked = _mask_key(decrypt(record.encrypted_key))
    else:
        # 切到 Agnes：检查服务端是否配置了 Agnes Key
        if not settings.has_agnes_key:
            raise HTTPException(
                status_code=503,
                detail="Agnes 免费模型服务暂未开放，请联系管理员",
            )
        masked = None  # Agnes Key 由平台管理，不对用户展示

    if record:
        record.service_mode = req.service_mode
    else:
        record = APIKey(
            user_id=user.id,
            encrypted_key="",
            service_mode=req.service_mode,
        )
        db.add(record)

    db.commit()
    db.refresh(record)

    return APIKeyToggleResponse(
        service_mode=record.service_mode,
        masked_key=masked,
    )
