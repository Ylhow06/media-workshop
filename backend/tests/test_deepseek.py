"""测试 DeepSeek Function Calling 参数解析"""

import json
import pytest
from unittest.mock import patch, AsyncMock, MagicMock

from app.services.deepseek_service import (
    get_operation_params,
    UNSUPPORTED_MESSAGE,
)


def _build_mock_response(operation, **extra_params):
    """构建模拟的 DeepSeek API 响应的 httpx Response mock"""
    params = {"operation": operation, **extra_params}
    body = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": "execute_media_task",
                                "arguments": json.dumps(params, ensure_ascii=False),
                            }
                        }
                    ]
                }
            }
        ]
    }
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


class TestOperationParams:
    """参数解析测试（四种操作 + 异常场景）"""

    @pytest.mark.asyncio
    async def test_convert_format_mp3(self):
        """'转成MP3' → convert_format + output_format: mp3"""
        mock_resp = _build_mock_response("convert_format", output_format="mp3")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "把这个视频转成MP3格式", "video.mp4"
            )

        assert operation == "convert_format"
        assert params == {"output_format": "mp3"}

    @pytest.mark.asyncio
    async def test_convert_format_mp4(self):
        """'转成MP4' → convert_format + output_format: mp4"""
        mock_resp = _build_mock_response("convert_format", output_format="mp4")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "转换成MP4", "video.avi"
            )

        assert operation == "convert_format"
        assert params == {"output_format": "mp4"}

    @pytest.mark.asyncio
    async def test_trim(self):
        """'裁剪前30秒' → trim + start_time + duration"""
        mock_resp = _build_mock_response(
            "trim", start_time="00:00:00", duration="00:00:30"
        )
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "裁剪前30秒", "clip.mp4"
            )

        assert operation == "trim"
        assert "start_time" in params
        assert "duration" in params

    @pytest.mark.asyncio
    async def test_adjust_resolution(self):
        """'调整分辨率为720p' → adjust_resolution + target_resolution: 720p"""
        mock_resp = _build_mock_response(
            "adjust_resolution", target_resolution="720p"
        )
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "调整分辨率为720p", "hd.mp4"
            )

        assert operation == "adjust_resolution"
        assert params == {"target_resolution": "720p"}

    @pytest.mark.asyncio
    async def test_extract_audio(self):
        """'提取视频中的音频' → extract_audio"""
        mock_resp = _build_mock_response("extract_audio")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "提取视频中的音频", "concert.mp4"
            )

        assert operation == "extract_audio"
        assert params == {}

    @pytest.mark.asyncio
    async def test_unsupported_operation(self):
        """不支持的操作 → ValueError"""
        mock_resp = _build_mock_response("unsupported")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            with pytest.raises(ValueError, match=UNSUPPORTED_MESSAGE):
                await get_operation_params(
                    "sk-test", "帮我剪辑一段VLOG", "vlog.mp4"
                )

    @pytest.mark.asyncio
    async def test_empty_choices(self):
        """API 返回空 choices → ValueError"""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {"choices": []}
        mock_resp.raise_for_status = MagicMock()
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            with pytest.raises(ValueError, match="无有效响应"):
                await get_operation_params("sk-test", "测试", "test.mp4")

    @pytest.mark.asyncio
    async def test_no_tool_calls(self):
        """API 返回无 tool_calls → ValueError"""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "没有工具调用"}}]
        }
        mock_resp.raise_for_status = MagicMock()
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            with pytest.raises(ValueError, match="未生成处理参数"):
                await get_operation_params("sk-test", "测试", "test.mp4")
