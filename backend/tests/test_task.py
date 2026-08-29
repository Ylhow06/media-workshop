"""测试任务 API：多文件上传、task_files CRUD、file_ids 兼容。"""

import os
import pytest
from unittest.mock import patch, AsyncMock

from app.config import settings
from app.models.task_file import TaskFile
from sqlalchemy import text


class TestCreateTask:
    """POST /api/tasks 测试（多文件 + 向后兼容）"""

    @pytest.mark.asyncio
    async def test_create_single_file_via_file_id(self, client, auth_headers, test_user_with_api_key):
        """file_id 单文件（v1.1.3 兼容路径）"""
        # 模拟上传文件已存在
        upload_dir = settings.UPLOAD_DIR
        fid = "single_file_id"
        filepath = os.path.join(upload_dir, f"{fid}.mp4")
        with open(filepath, "wb") as f:
            f.write(b"\x00" * 100)

        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_id": fid, "description": "转成MP3", "original_filename": "video.mp4"},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert "task_id" in data
        assert data["status"] == "pending"

        # 清理
        os.remove(filepath)

    @pytest.mark.asyncio
    async def test_create_multi_file_via_file_ids(self, client, auth_headers, test_user_with_api_key):
        """file_ids 多文件（v1.2.0 新路径）→ 创建成功 + 查询返回 files"""
        upload_dir = settings.UPLOAD_DIR
        fids = ["mfid1", "mfid2"]
        paths = []
        for fid in fids:
            p = os.path.join(upload_dir, f"{fid}.mp4")
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
            paths.append(p)

        # 创建任务
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_ids": fids, "description": "合并这两个视频", "original_filename": "v1.mp4"},
        )
        assert resp.status_code == 201
        task_id = resp.json()["task_id"]

        # 通过 GET 验证 files 字段
        get_resp = client.get(f"/api/tasks/{task_id}", headers=auth_headers)
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["files"] is not None
        assert len(data["files"]) == 2
        assert data["files"][0]["seq"] == 0
        assert data["files"][1]["seq"] == 1
        assert data["files"][0]["kind"] == "video"
        assert data["files"][1]["kind"] == "video"

        # 清理
        for p in paths:
            os.remove(p)

    @pytest.mark.asyncio
    async def test_create_neither_file_id_nor_file_ids(self, client, auth_headers, test_user_with_api_key):
        """两者都为空 → 400"""
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"description": "随便", "original_filename": "x.mp4"},
        )
        assert resp.status_code == 400
        assert "file_ids 不能为空" in resp.json()["detail"]

    @pytest.mark.asyncio
    async def test_create_file_not_found(self, client, auth_headers, test_user_with_api_key):
        """file_id 不存在 → 400"""
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_id": "nonexistent_xyz", "description": "转MP3"},
        )
        assert resp.status_code == 400
        assert "不存在或已过期" in resp.json()["detail"]


class TestGetTask:
    """GET /api/tasks/{task_id} 测试"""

    @pytest.mark.asyncio
    async def test_get_task_returns_files(self, client, auth_headers, test_user_with_api_key):
        """创建多文件任务后查询，files 字段非空"""
        upload_dir = settings.UPLOAD_DIR
        fids = ["gfid1", "gfid2"]
        paths = []
        for fid in fids:
            p = os.path.join(upload_dir, f"{fid}.mp3")
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
            paths.append(p)

        # 创建任务
        create_resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_ids": fids, "description": "合并音频", "original_filename": "a1.mp3"},
        )
        task_id = create_resp.json()["task_id"]

        # 查询详情
        get_resp = client.get(f"/api/tasks/{task_id}", headers=auth_headers)
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["files"] is not None
        assert len(data["files"]) == 2
        assert data["files"][0]["seq"] == 0
        assert data["files"][0]["kind"] == "audio"
        assert data["files"][1]["seq"] == 1

        # 清理
        for p in paths:
            os.remove(p)

    @pytest.mark.asyncio
    async def test_get_single_file_task_has_files(self, client, auth_headers, test_user_with_api_key):
        """单文件任务的 files 字段仍返回（兼容）"""
        upload_dir = settings.UPLOAD_DIR
        fid = "singlesfid"
        p = os.path.join(upload_dir, f"{fid}.mp4")
        with open(p, "wb") as f:
            f.write(b"\x00" * 100)

        create_resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_id": fid, "description": "转MP3", "original_filename": "video.mp4"},
        )
        task_id = create_resp.json()["task_id"]

        get_resp = client.get(f"/api/tasks/{task_id}", headers=auth_headers)
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["files"] is not None
        assert len(data["files"]) == 1
        assert data["files"][0]["seq"] == 0

        os.remove(p)

    @pytest.mark.asyncio
    async def test_get_task_sanitizes_all_input_paths(self, client, auth_headers, test_user_with_api_key, db_session):
        """多文件任务的 ffmpeg 命令脱敏覆盖所有输入路径（input0/input1/...）"""
        upload_dir = settings.UPLOAD_DIR
        fids = ["sfid1", "sfid2"]
        paths = []
        for fid in fids:
            p = os.path.join(upload_dir, f"{fid}.mp4")
            with open(p, "wb") as f:
                f.write(b"\x00" * 100)
            paths.append(p)

        create_resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_ids": fids, "description": "合并视频", "original_filename": "v1.mp4"},
        )
        task_id = create_resp.json()["task_id"]

        # 手动给任务写入含两个输入路径的 ffmpeg 命令（模拟合并）
        from app.models.task import Task
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        cmd = (f"ffmpeg -y -i {paths[0]} -i {paths[1]} "
               f"-filter_complex concat=n=2:v=1:a=1 output.mp4")
        task.ffmpeg_command = cmd
        db_session.commit()

        get_resp = client.get(f"/api/tasks/{task_id}", headers=auth_headers)
        assert get_resp.status_code == 200
        display_cmd = get_resp.json()["ffmpeg_command"]
        # 两个输入路径都脱敏为 input0/input1，且不含真实路径
        assert paths[0] not in display_cmd
        assert paths[1] not in display_cmd
        assert "input0" in display_cmd
        assert "input1" in display_cmd

        for p in paths:
            os.remove(p)


class TestUploadImage:
    """upload 接口图片支持测试"""

    @pytest.mark.asyncio
    async def test_upload_png_image(self, client, auth_headers):
        """上传 PNG 图片成功"""
        resp = client.post(
            "/api/upload",
            headers=auth_headers,
            files={"file": ("logo.png", b"\x89PNG\r\n\x1a\n", "image/png")},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["kind"] == "image"
        assert data["file_size"] > 0
        # 清理
        import os
        from app.config import settings
        os.remove(data["input_path"])

    @pytest.mark.asyncio
    async def test_upload_jpg_image(self, client, auth_headers):
        """上传 JPG 图片成功"""
        resp = client.post(
            "/api/upload",
            headers=auth_headers,
            files={"file": ("photo.jpg", b"\xff\xd8\xff", "image/jpeg")},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["kind"] == "image"
        os.remove(data["input_path"])

    @pytest.mark.asyncio
    async def test_upload_image_too_large(self, client, auth_headers):
        """上传图片超过 10MB → 413"""
        big_content = b"\x00" * (11 * 1024 * 1024)  # 11MB
        resp = client.post(
            "/api/upload",
            headers=auth_headers,
            files={"file": ("big.png", big_content, "image/png")},
        )
        assert resp.status_code == 413

    @pytest.mark.asyncio
    async def test_upload_unsupported_format(self, client, auth_headers):
        """上传不支持的格式 → 400"""
        resp = client.post(
            "/api/upload",
            headers=auth_headers,
            files={"file": ("doc.pdf", b"%PDF-1.4", "application/pdf")},
        )
        assert resp.status_code == 400
        assert "不支持的文件格式" in resp.json()["detail"]


class TestDeleteUploadedFile:
    """删除已上传文件接口（清理多文件上传中途失败的孤儿文件）"""

    @pytest.mark.asyncio
    async def test_delete_unreferenced_file(self, client, auth_headers):
        """删除未被任务引用的上传文件成功"""
        upload_dir = settings.UPLOAD_DIR
        fid = "del_orphan_fid"
        p = os.path.join(upload_dir, f"{fid}.mp4")
        with open(p, "wb") as f:
            f.write(b"\x00" * 100)
        assert os.path.isfile(p)

        resp = client.delete(f"/api/upload/{fid}", headers=auth_headers)
        assert resp.status_code == 200
        assert not os.path.isfile(p)   # 文件已删除

    @pytest.mark.asyncio
    async def test_delete_nonexistent_file(self, client, auth_headers):
        """文件不存在 → 404"""
        resp = client.delete("/api/upload/nonexistent_xyz", headers=auth_headers)
        assert resp.status_code == 404

    @pytest.mark.asyncio
    async def test_delete_task_referenced_file_blocked(self, client, auth_headers, test_user_with_api_key):
        """已被任务引用的文件不允许删除 → 400"""
        upload_dir = settings.UPLOAD_DIR
        fid = "del_ref_fid"
        p = os.path.join(upload_dir, f"{fid}.mp4")
        with open(p, "wb") as f:
            f.write(b"\x00" * 100)

        # 创建任务引用该文件
        create_resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_id": fid, "description": "转MP3"},
        )
        assert create_resp.status_code == 201

        # 删除应被拒绝
        resp = client.delete(f"/api/upload/{fid}", headers=auth_headers)
        assert resp.status_code == 400
        assert "已被任务引用" in resp.json()["detail"]
        # 文件仍在
        assert os.path.isfile(p)

        os.remove(p)
