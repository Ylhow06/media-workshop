"""测试 DeepSeek / Agnes Function Calling 参数解析。

v1.2.0 变更：
- get_operation_params 第三参数从 filename(str) 改为 filenames(list[str])
- UNSUPPORTED_MESSAGE 从 prompts.py 导入（共享层）
"""

import json
import pytest
from unittest.mock import patch, AsyncMock, MagicMock

from app.services.prompts import UNSUPPORTED_MESSAGE
from app.services.deepseek_service import get_operation_params as deepseek_get_params
from app.services.agnes_service import get_operation_params as agnes_get_params


def _build_mock_response(tool_name: str, **params):
    """构建模拟 API 响应的 httpx Response mock。"""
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


class TestDeepSeekOperationParams:
    """DeepSeek 服务参数解析测试（多文件签名适配）"""

    @pytest.mark.asyncio
    async def test_convert_format_mp3(self):
        mock_resp = _build_mock_response("convert_format", output_format="mp3")
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await deepseek_get_params(
                "sk-test", "把这个视频转成MP3格式", ["video.mp4"]
            )
        assert operation == "convert_format"
        assert params == {"output_format": "mp3"}

    @pytest.mark.asyncio
    async def test_trim(self):
        mock_resp = _build_mock_response("trim", start_time="00:00:00", duration="00:00:30")
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await deepseek_get_params(
                "sk-test", "裁剪前30秒", ["clip.mp4"]
            )
        assert operation == "trim"
        assert "start_time" in params
        assert "duration" in params

    @pytest.mark.asyncio
    async def test_add_watermark(self):
        mock_resp = _build_mock_response("add_watermark", text="test", position="bottom_right")
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await deepseek_get_params(
                "sk-test", "在右下角添加test水印", ["video.mp4"]
            )
        assert operation == "add_watermark"
        assert params["text"] == "test"

    @pytest.mark.asyncio
    async def test_merge_videos(self):
        """新增：合并视频"""
        mock_resp = _build_mock_response("merge_videos", file_indices=[0, 1])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await deepseek_get_params(
                "sk-test", "把这两个视频合并", ["v1.mp4", "v2.mp4"]
            )
        assert operation == "merge_videos"
        assert params["file_indices"] == [0, 1]

    @pytest.mark.asyncio
    async def test_replace_audio(self):
        """新增：替换音轨"""
        mock_resp = _build_mock_response("replace_audio", video_index=0, audio_index=1)
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await deepseek_get_params(
                "sk-test", "换背景音乐", ["video.mp4", "audio.mp3"]
            )
        assert operation == "replace_audio"
        assert params == {"video_index": 0, "audio_index": 1}

    @pytest.mark.asyncio
    async def test_unsupported_operation(self):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "暂不支持此操作"}}]
        }
        mock_resp.raise_for_status = MagicMock()
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(ValueError, match=UNSUPPORTED_MESSAGE):
                await deepseek_get_params(
                    "sk-test", "帮我剪辑一段VLOG", ["vlog.mp4"]
                )

    @pytest.mark.asyncio
    async def test_no_tool_calls(self):
        mock_resp = MagicMock()
        mock_resp.json.return_value = {
            "choices": [{"message": {"content": "没有工具调用"}}]
        }
        mock_resp.raise_for_status = MagicMock()
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client):
            with pytest.raises(ValueError, match=UNSUPPORTED_MESSAGE):
                await deepseek_get_params("sk-test", "测试", ["test.mp4"])

    @pytest.mark.asyncio
    async def test_multi_file_context_in_request(self):
        """验证多文件时 user message 包含文件名列表"""
        mock_resp = _build_mock_response("merge_videos", file_indices=[0, 1])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.deepseek_service.httpx.AsyncClient", return_value=mock_client) as mock_cls:
            await deepseek_get_params(
                "sk-test", "合并视频", ["a.mp4", "b.mp4", "c.mp3"]
            )
        # 检查传入 httpx 的 json 参数中是否包含文件列表
        call_args = mock_client.post.call_args
        user_content = call_args.kwargs["json"]["messages"][1]["content"]
        assert "0: a.mp4" in user_content
        assert "1: b.mp4" in user_content
        assert "2: c.mp3" in user_content


class TestAgnesOperationParams:
    """Agnes 服务参数解析测试（与 DeepSeek 对称）"""

    @pytest.mark.asyncio
    async def test_convert_format(self):
        mock_resp = _build_mock_response("convert_format", output_format="wav")
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.agnes_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await agnes_get_params(
                "agnes-key", "转成WAV", ["audio.mp3"]
            )
        assert operation == "convert_format"
        assert params == {"output_format": "wav"}

    @pytest.mark.asyncio
    async def test_mix_audio(self):
        """新增：混音"""
        mock_resp = _build_mock_response("mix_audio", file_indices=[0, 1])
        mock_client = _build_mock_client(mock_resp)
        with patch("app.services.agnes_service.httpx.AsyncClient", return_value=mock_client):
            operation, params = await agnes_get_params(
                "agnes-key", "把两段音频混在一起", ["a.mp3", "b.mp3"]
            )
        assert operation == "mix_audio"
        assert params["file_indices"] == [0, 1]
