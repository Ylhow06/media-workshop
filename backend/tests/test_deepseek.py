"""测试 DeepSeek Function Calling 参数解析"""

import json
import pytest
from unittest.mock import patch, AsyncMock, MagicMock

from app.services.deepseek_service import (
    get_operation_params,
    UNSUPPORTED_MESSAGE,
)


def _build_mock_response(tool_name: str, **params):
    """构建模拟的 DeepSeek API 响应的 httpx Response mock。

    v1.1.0: tool_name 直接作为 function name，不再嵌套 operation 字段。
    """
    body = {
        "choices": [
            {
                "message": {
                    "tool_calls": [
                        {
                            "function": {
                                "name": tool_name,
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
    """参数解析测试（10 种操作 + 异常场景）"""

    # ── v1.0.0 保留 ──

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

    # ── v1.1.0 新增 ──

    @pytest.mark.asyncio
    async def test_add_watermark(self):
        """'添加水印' → add_watermark"""
        mock_resp = _build_mock_response(
            "add_watermark", text="test", position="bottom_right"
        )
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "在右下角添加test水印", "video.mp4"
            )

        assert operation == "add_watermark"
        assert params["text"] == "test"

    @pytest.mark.asyncio
    async def test_change_speed(self):
        """'加速2倍' → change_speed"""
        mock_resp = _build_mock_response("change_speed", speed=2.0)
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "把视频加速2倍", "video.mp4"
            )

        assert operation == "change_speed"
        assert params["speed"] == 2.0

    @pytest.mark.asyncio
    async def test_rotate(self):
        """'旋转90度' → rotate"""
        mock_resp = _build_mock_response("rotate", action="rotate_90")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "旋转90度", "video.mp4"
            )

        assert operation == "rotate"
        assert params["action"] == "rotate_90"

    @pytest.mark.asyncio
    async def test_adjust_volume(self):
        """'音量调低一半' → adjust_volume"""
        mock_resp = _build_mock_response("adjust_volume", volume=0.5)
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "音量调低一半", "audio.mp3"
            )

        assert operation == "adjust_volume"
        assert params["volume"] == 0.5

    @pytest.mark.asyncio
    async def test_compress(self):
        """'压缩视频' → compress"""
        mock_resp = _build_mock_response("compress", quality="high")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "视频体积太大了帮忙压一下", "video.mp4"
            )

        assert operation == "compress"
        assert params["quality"] == "high"

    @pytest.mark.asyncio
    async def test_crop(self):
        """'裁成16:9' → crop"""
        mock_resp = _build_mock_response("crop", aspect_ratio="16:9")
        mock_client = _build_mock_client(mock_resp)

        with patch(
            "app.services.deepseek_service.httpx.AsyncClient",
            return_value=mock_client,
        ):
            operation, params = await get_operation_params(
                "sk-test", "裁成16:9", "video.mp4"
            )

        assert operation == "crop"
        assert params["aspect_ratio"] == "16:9"

    # ── 异常场景 ──

    @pytest.mark.asyncio
    async def test_unsupported_operation(self):
        """不支持的操作（无 tool_calls） → ValueError(UNSUPPORTED_MESSAGE)"""
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "暂不支持此操作"}}]
        }
        mock_resp.raise_for_status = MagicMock()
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
        """API 返回无 tool_calls → ValueError(UNSUPPORTED_MESSAGE)"""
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
            with pytest.raises(ValueError, match=UNSUPPORTED_MESSAGE):
                await get_operation_params("sk-test", "测试", "test.mp4")
