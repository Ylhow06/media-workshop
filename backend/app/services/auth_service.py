import jwt
from datetime import datetime, timedelta, UTC
from app.config import settings


def create_token(openid: str, user_id: int) -> str:
    """签发 JWT，包含 openid 和 user_id"""
    payload = {
        "sub": str(user_id),
        "openid": openid,
        "iat": datetime.now(UTC),
        "exp": datetime.now(UTC) + timedelta(hours=settings.JWT_EXPIRE_HOURS),
    }
    return jwt.encode(payload, settings.JWT_SECRET, algorithm="HS256")


def decode_token(token: str) -> dict:
    """解码 JWT，验证签名和有效期"""
    return jwt.decode(token, settings.JWT_SECRET, algorithms=["HS256"])
