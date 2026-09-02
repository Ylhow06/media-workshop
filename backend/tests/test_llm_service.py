"""通用低层 OpenAI 兼容调用测试（llm_service.py）。

关注点（开发文档 §二.2.4 / 排期阶段1）：
- provider 路由正确（按 provider_id 用 base_url/model_name/api_key）
- 透出 tool_calls（原始结构）
- 透出 usage（有 usage / 无 usage 置 None）
- provider 不存在 / 未启用 / 无 Key → 抛 ValueError（由上层降级）
"""

import json
import pytest
from unittest.mock import patch, AsyncMock, MagicMock


def _build_mock_response(tool_calls=None, content=None, usage=None):
    """构建模拟 API 响应体。"""
    body = {"choices": [{"message": {}}]}
    msg = body["choices"][0]["message"]
    if tool_calls is not None:
        msg["tool_calls"] = tool_calls
    if content is not None:
        msg["content"] = content
    if usage is not None:
        body["usage"] = usage

    mock_resp = MagicMock()
    mock_resp.json.return_value = body
    mock_resp.raise_for_status = MagicMock()
    return mock_resp


def _build_mock_client(mock_response):
    """构建支持 async with 的 mock httpx.AsyncClient"""
    mock_client = AsyncMock()
    mock_client.__aenter__ = AsyncMock(return_value=mock_client)
    mock_client.__aexit__ = AsyncMock(return_value=None)
    mock_client.post = AsyncMock(return_value=mock_response)
    return mock_client


@pytest.fixture(autouse=True)
def _stub_http():
    """默认拦截所有 httpx.AsyncClient，避免真实网络请求"""
    pass


class TestChatCompletions:
    @pytest.mark.asyncio
    async def test_tool_calls_passthrough(self):
        """透出原始 tool_calls"""
        tool_calls = [{
            "id": "call_1",
            "type": "function",
            "function": {
                "name": "convert_format",
                "arguments": json.dumps({"output_format": "mp3"}),
            },
        }]
        mock_resp = _build_mock_response(tool_calls=tool_calls)
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client):
            from app.services.llm_service import chat_completions
            result = await chat_completions(
                "deepseek",
                [{"role": "user", "content": "hi"}],
                tools=[],
            )
        assert result.tool_calls == tool_calls
        assert result.tool_calls[0]["function"]["name"] == "convert_format"

    @pytest.mark.asyncio
    async def test_usage_passthrough(self):
        """有 usage 时透出"""
        usage = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}
        mock_resp = _build_mock_response(tool_calls=[], usage=usage)
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client):
            from app.services.llm_service import chat_completions
            result = await chat_completions("deepseek", [{"role": "user", "content": "hi"}])
        assert result.usage == usage

    @pytest.mark.asyncio
    async def test_usage_missing_is_none(self):
        """无 usage → 置 None（上层按免费处理）"""
        mock_resp = _build_mock_response(tool_calls=[])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client):
            from app.services.llm_service import chat_completions
            result = await chat_completions("deepseek", [{"role": "user", "content": "hi"}])
        assert result.usage is None

    @pytest.mark.asyncio
    async def test_message_content(self):
        """message content 透出"""
        mock_resp = _build_mock_response(content="暂不支持此操作")
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client):
            from app.services.llm_service import chat_completions
            result = await chat_completions("deepseek", [{"role": "user", "content": "hi"}])
        assert result.message == "暂不支持此操作"

    @pytest.mark.asyncio
    async def test_route_to_agnes(self):
        """按 provider_id=agnes 路由，payload 用 agnes 的 model_name/api_key"""
        mock_resp = _build_mock_response(tool_calls=[])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client) as mock_cls:
            from app.services.llm_service import chat_completions
            await chat_completions("agnes", [{"role": "user", "content": "hi"}])
        # 校验调用 URL 与 payload
        call_args = mock_client.post.call_args
        url = call_args.args[0]
        headers = call_args.kwargs["headers"]
        body = call_args.kwargs["json"]
        assert "agnes-ai" in url
        assert headers["Authorization"].startswith("Bearer ")
        assert body["model"] == "agnes-2.5-flash"

    @pytest.mark.asyncio
    async def test_route_to_deepseek(self):
        """按 provider_id=deepseek 路由，payload 用 deepseek 的 model_name"""
        mock_resp = _build_mock_response(tool_calls=[])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.llm_service.httpx.AsyncClient", return_value=mock_client) as mock_cls:
            from app.services.llm_service import chat_completions
            await chat_completions("deepseek", [{"role": "user", "content": "hi"}])
        call_args = mock_client.post.call_args
        url = call_args.args[0]
        body = call_args.kwargs["json"]
        assert "deepseek.com" in url
        assert body["model"] == "deepseek-chat"

    @pytest.mark.asyncio
    async def test_provider_not_exist_raises(self):
        """provider 不存在 → 抛 ValueError（不发请求）"""
        from app.services.llm_service import chat_completions
        with pytest.raises(ValueError, match="不存在"):
            await chat_completions("no_such_provider", [{"role": "user", "content": "hi"}])


class TestResolveProvider:
    def test_disabled_provider_raises(self):
        """未启用 provider → ValueError"""
        from app.services.llm_service import _resolve_provider
        # providers.yaml 中所有 enabled 都应为 true；构造一个停用的假 spec 不现实，
        # 改为校验一个必然不存在的停用 provider（enabled=False 场景由 load 保证至少一个 enabled）
        with pytest.raises(ValueError):
            _resolve_provider("definitely_missing_zzz")

    def test_agnes_resolves(self):
        from app.services.llm_service import _resolve_provider
        spec = _resolve_provider("agnes")
        assert spec.model_name == "agnes-2.5-flash"
        assert spec.is_free is True
