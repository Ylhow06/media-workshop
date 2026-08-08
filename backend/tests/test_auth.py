"""测试 JWT 认证：签发、解码、登录接口"""

import pytest
from unittest.mock import patch, AsyncMock
import jwt
from app.services.auth_service import create_token, decode_token
from app.config import settings


class TestJWTToken:
    """JWT 签发与解码"""

    def test_create_and_decode_token(self, test_user):
        """正常签发 → 解码 → 校验字段"""
        token = create_token(test_user.openid, test_user.id)
        payload = decode_token(token)

        assert payload["sub"] == str(test_user.id)
        assert payload["openid"] == test_user.openid
        assert "iat" in payload
        assert "exp" in payload

    def test_expired_token(self, test_user):
        """过期 JWT 应抛出 ExpiredSignatureError"""
        # 签发一个已过期的 token（exp 设为过去）
        expired_payload = {
            "sub": str(test_user.id),
            "openid": test_user.openid,
            "iat": 0,
            "exp": 0,  # 1970-01-01，已过期
        }
        expired_token = jwt.encode(expired_payload, settings.JWT_SECRET, algorithm="HS256")

        with pytest.raises(jwt.ExpiredSignatureError):
            decode_token(expired_token)

    def test_tampered_token(self, test_user):
        """篡改的 JWT 应抛出 InvalidTokenError"""
        token = create_token(test_user.openid, test_user.id)
        tampered = token[:-5] + "xxxxx"  # 修改末尾字符

        with pytest.raises(jwt.InvalidTokenError):
            decode_token(tampered)


class TestLoginEndpoint:
    """POST /api/auth/login 接口测试"""

    def test_login_success(self, client):
        """有效 wx code → 200 + token + user"""
        # Mock wechat_service.code2session
        with patch(
            "app.routers.auth.code2session",
            new_callable=AsyncMock,
            return_value={"openid": "new_test_openid", "session_key": "fake"},
        ):
            response = client.post("/api/auth/login", json={"code": "valid_code"})

        assert response.status_code == 200
        data = response.json()
        assert "token" in data
        assert data["user"]["id"] is not None
        assert data["user"]["has_api_key"] is False

    def test_login_invalid_code(self, client):
        """无效 wx code → 401"""
        with patch(
            "app.routers.auth.code2session",
            new_callable=AsyncMock,
            side_effect=ValueError("微信登录失败"),
        ):
            response = client.post("/api/auth/login", json={"code": "bad_code"})

        assert response.status_code == 401
        assert "微信登录失败" in response.json()["detail"]

    def test_login_same_openid_no_duplicate(self, client):
        """同一 openid 重复登录 → 用户不重复创建"""
        with patch(
            "app.routers.auth.code2session",
            new_callable=AsyncMock,
            return_value={"openid": "same_openid_repeat", "session_key": "fake"},
        ):
            # 第一次登录
            r1 = client.post("/api/auth/login", json={"code": "c1"})
            assert r1.status_code == 200
            uid1 = r1.json()["user"]["id"]

            # 第二次登录（同一 openid）
            r2 = client.post("/api/auth/login", json={"code": "c2"})
            assert r2.status_code == 200
            uid2 = r2.json()["user"]["id"]

            # 用户 ID 应相同（不重复创建）
            assert uid1 == uid2


class TestJWTGuard:
    """JWT 鉴权守卫测试"""

    def test_missing_auth_header(self, client):
        """不携带 Authorization Header → 401/403/422"""
        response = client.get("/api/tasks")
        assert response.status_code in (401, 403, 422)

    def test_expired_token_returns_401(self, client, test_user):
        """携带已过期 JWT → 401"""
        expired_payload = {
            "sub": str(test_user.id),
            "openid": test_user.openid,
            "iat": 0,
            "exp": 0,
        }
        expired_token = jwt.encode(expired_payload, settings.JWT_SECRET, algorithm="HS256")

        response = client.get(
            "/api/tasks",
            headers={"Authorization": f"Bearer {expired_token}"},
        )
        assert response.status_code == 401
        assert "登录已过期" in response.json()["detail"]

    def test_invalid_token_returns_401(self, client, test_user):
        """携带被篡改 JWT → 401"""
        token = create_token(test_user.openid, test_user.id)
        tampered = token[:-5] + "xxxxx"

        response = client.get(
            "/api/tasks",
            headers={"Authorization": f"Bearer {tampered}"},
        )
        assert response.status_code == 401
        assert "无效的登录凭证" in response.json()["detail"]

    def test_valid_token_passes(self, client, auth_headers):
        """携带有效 JWT → get_current_user 正常返回"""
        response = client.get("/api/tasks", headers=auth_headers)

        # 应该能通过鉴权，只是列表为空
        assert response.status_code == 200
        assert response.json()["total"] == 0
