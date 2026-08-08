import httpx
from app.config import settings


async def code2session(code: str) -> dict:
    """调用微信 code2session 接口，用临时 code 换取 openid 和 session_key"""
    import logging
    logger = logging.getLogger(__name__)
    logger.info(f"向微信发送 code2session 请求...")
    async with httpx.AsyncClient(timeout=15.0, trust_env=False) as client:
        response = await client.get(
            "https://api.weixin.qq.com/sns/jscode2session",
            params={
                "appid": settings.WECHAT_APPID,
                "secret": settings.WECHAT_SECRET,
                "js_code": code,
                "grant_type": "authorization_code",
            },
        )
        logger.info(f"微信响应 status={response.status_code}")
        data = response.json()
        logger.info(f"微信响应 body: errcode={data.get('errcode', 'N/A')}")

        if "errcode" in data and data["errcode"] != 0:
            raise ValueError(f"微信登录失败: {data.get('errmsg', '未知错误')}")

        return data
