import os
import uuid

import aiofiles
from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.middleware.jwt_auth import get_current_user, require_agreement
from app.models.user import User
from app.routers.auth import _check_agreement_status
from app.schemas.auth import UserInfo
from app.schemas.credit import ProviderSwitchRequest, ProviderSwitchResponse
from app.services.provider_config import providers_config
from app.services.provider_resolver import select_denial

router = APIRouter(prefix="/api/user", tags=["用户"])

AVATAR_DIR = os.path.join(settings.UPLOAD_DIR, "avatars")
ALLOWED_AVATAR_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}


class UpdateNicknameRequest(BaseModel):
    nickname: str


@router.get("/profile", response_model=UserInfo)
async def get_profile(user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    """获取当前用户的昵称、头像和协议状态"""
    need_user, need_privacy = _check_agreement_status(db, user)
    return UserInfo(
        id=user.id,
        nickname=user.nickname,
        avatar_url=user.avatar_url,
        need_agree_user=need_user,
        need_agree_privacy=need_privacy,
    )


@router.put("/profile", response_model=UserInfo)
async def update_nickname(
    req: UpdateNicknameRequest,
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """更新用户昵称"""
    nickname = req.nickname.strip()
    if not nickname:
        raise HTTPException(status_code=400, detail="昵称不能为空")
    if len(nickname) > 64:
        raise HTTPException(status_code=400, detail="昵称不能超过64个字符")

    user.nickname = nickname
    db.commit()
    db.refresh(user)

    return UserInfo(
        id=user.id,
        nickname=user.nickname,
        avatar_url=user.avatar_url,
    )


@router.post("/avatar", response_model=UserInfo)
async def upload_avatar(
    avatar: UploadFile = File(...),
    user: User = Depends(require_agreement),
    db: Session = Depends(get_db),
):
    """上传用户头像"""
    # 1. 校验扩展名
    _, ext = os.path.splitext(avatar.filename or "")
    ext = ext.lower()
    if ext not in ALLOWED_AVATAR_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"不支持的图片格式: {ext}，支持: {', '.join(sorted(ALLOWED_AVATAR_EXTS))}",
        )

    # 2. 校验大小（最大 2MB）
    content = await avatar.read()
    if len(content) > 2 * 1024 * 1024:
        raise HTTPException(status_code=400, detail="头像文件不能超过 2MB")

    # 3. 删除旧头像（释放空间）
    if user.avatar_url:
        old_filename = os.path.basename(user.avatar_url)
        old_path = os.path.join(AVATAR_DIR, old_filename)
        if os.path.isfile(old_path):
            os.remove(old_path)

    # 4. 保存新文件
    os.makedirs(AVATAR_DIR, exist_ok=True)
    filename = f"{user.id}_{uuid.uuid4().hex}{ext}"
    filepath = os.path.join(AVATAR_DIR, filename)

    async with aiofiles.open(filepath, "wb") as f:
        await f.write(content)

    # 5. 更新用户记录
    user.avatar_url = f"/static/avatars/{filename}"
    db.commit()
    db.refresh(user)

    return UserInfo(
        id=user.id,
        nickname=user.nickname,
        avatar_url=user.avatar_url,
    )


@router.post("/provider", response_model=ProviderSwitchResponse)
async def switch_provider(
    req: ProviderSwitchRequest,
    user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """切换所选 AI 模型。仅写入 user.provider_id，不涉及真实任务计费。

    Raises:
        404: provider 不存在
        503: provider 未启用/无可用 Key，或余额不足以选择付费模型
    """
    spec = providers_config.get_provider(req.provider_id)
    if spec is None:
        raise HTTPException(status_code=404, detail=f"模型不存在: {req.provider_id}")
    # 可用性判定统一走 provider_resolver.select_denial：既给出可否，也给出可直接展示
    # 的原因（积分不足 / 模型暂不可用），避免前端只能显示笼统的失败提示。
    denial = select_denial(user, spec)
    if denial:
        raise HTTPException(status_code=503, detail=denial)

    user.provider_id = spec.provider_id
    db.commit()
    return ProviderSwitchResponse(
        provider_id=spec.provider_id,
        name=spec.name,
        is_free=spec.is_free,
    )
