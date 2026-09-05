"""v1.3 预检 plan 执行一致性（方案甲）测试。

覆盖：
- create / reuse 携带 preview_plan → task.plan 提前落库 + 单步兼容字段回填
- process_task._load_confirmed_steps / _validate_confirmed_steps 确认快照读取与强校验
"""

import json
import os

import pytest

from app.config import settings
from app.tasks.process_task import _load_confirmed_steps, _validate_confirmed_steps


def _make_uploads(client, pairs):
    """在 UPLOAD_DIR 下写测试上传文件，返回 [(fid, path), ...]"""
    out = []
    for fid, ext in pairs:
        p = os.path.join(settings.UPLOAD_DIR, f"{fid}.{ext}")
        with open(p, "wb") as f:
            f.write(b"\x00" * 100)
        out.append((fid, p))
    return out


def _cleanup(paths):
    for _, p in paths:
        if os.path.isfile(p):
            os.remove(p)


class TestCreateWithPreviewPlan:
    """POST /api/tasks 携带 preview_plan（v1.3）"""

    @pytest.mark.asyncio
    async def test_create_single_step_stores_plan_and_compat_fields(
        self, client, auth_headers, test_user_with_api_key, db_session
    ):
        """单步确认快照：task.plan 落库 + operation_type/ai_params 回填 + total_steps=1"""
        from app.models.task import Task

        uploads = _make_uploads(client, [("pp1_fid1", "mp4"), ("pp1_fid2", "png")])
        fids = [fid for fid, _ in uploads]
        plan = [{
            "operation": "add_image_watermark",
            "params": {"position": "bottom_right"},
            "sources": [{"role": "video", "ref": "up0"}, {"role": "image", "ref": "up1"}],
        }]
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={
                "file_ids": fids,
                "description": "添加图片水印",
                "original_filename": "v.mp4",
                "preview_plan": plan,
            },
        )
        assert resp.status_code == 201
        task_id = resp.json()["task_id"]
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task is not None
        assert task.plan == json.dumps({"steps": plan}, ensure_ascii=False)
        assert task.operation_type == "add_image_watermark"
        assert json.loads(task.ai_params) == {"position": "bottom_right"}

        detail = client.get(f"/api/tasks/{task_id}", headers=auth_headers).json()
        assert detail["total_steps"] == 1

        _cleanup(uploads)

    @pytest.mark.asyncio
    async def test_create_multi_step_stores_plan(
        self, client, auth_headers, test_user_with_api_key, db_session
    ):
        """多步确认快照（变速 + 图片水印，引用前序 step0）：plan 落库、不回填单步字段、total_steps=2"""
        from app.models.task import Task

        uploads = _make_uploads(client, [("pp2_fid1", "mp4"), ("pp2_fid2", "png")])
        fids = [fid for fid, _ in uploads]
        plan = [
            {"operation": "change_speed", "params": {"speed": 2.0},
             "sources": [{"role": "main", "ref": "up0"}]},
            {"operation": "add_image_watermark", "params": {"position": "bottom_right"},
             "sources": [{"role": "video", "ref": "step0"}, {"role": "image", "ref": "up1"}]},
        ]
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={
                "file_ids": fids,
                "description": "把视频变为2倍速，然后添加图片水印",
                "original_filename": "v.mp4",
                "preview_plan": plan,
            },
        )
        assert resp.status_code == 201
        task_id = resp.json()["task_id"]
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.plan == json.dumps({"steps": plan}, ensure_ascii=False)
        assert task.operation_type is None          # 多步不回填单步字段

        detail = client.get(f"/api/tasks/{task_id}", headers=auth_headers).json()
        assert detail["total_steps"] == 2
        assert detail["current_step"] is None   # pending 尚未执行，无当前步

        _cleanup(uploads)


class TestReuseWithPreviewPlan:
    """POST /api/tasks/{task_id}/reuse 携带 preview_plan（v1.3）"""

    def _create_success_task(self, db_session, client, auth_headers):
        from app.models.task import Task

        result_dir = settings.RESULT_DIR
        os.makedirs(result_dir, exist_ok=True)
        result_path = os.path.join(result_dir, "preview_plan_reuse_result.mp4")
        with open(result_path, "wb") as f:
            f.write(b"\x00" * 200)

        uploads = _make_uploads(client, [("ppr_src", "mp4")])
        resp = client.post(
            "/api/tasks",
            headers=auth_headers,
            json={"file_id": uploads[0][0], "description": "原始任务", "original_filename": "src.mp4"},
        )
        task_id = resp.json()["task_id"]
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        task.status = "success"
        task.result_path = result_path
        task.result_size = 200
        db_session.commit()
        _cleanup(uploads)
        return task_id, result_path

    @pytest.mark.asyncio
    async def test_reuse_stores_preview_plan(
        self, client, auth_headers, test_user_with_api_key, db_session
    ):
        """reuse 携带 preview_plan → 新任务 task.plan 提前落库"""
        from app.models.task import Task

        task_id, result_path = self._create_success_task(db_session, client, auth_headers)
        plan = [{"operation": "change_speed", "params": {"speed": 2.0},
                 "sources": [{"role": "main", "ref": "up0"}]}]
        resp = client.post(
            f"/api/tasks/{task_id}/reuse",
            headers=auth_headers,
            json={"description": "在结果上2倍速", "file_ids": None, "preview_plan": plan},
        )
        assert resp.status_code == 201
        new_task = db_session.query(Task).filter_by(task_id=resp.json()["task_id"]).first()
        assert new_task.plan == json.dumps({"steps": plan}, ensure_ascii=False)
        assert new_task.operation_type == "change_speed"
        assert os.path.isfile(result_path)


class TestLoadConfirmedSteps:
    """process_task._load_confirmed_steps 单元测试"""

    def test_empty_plan_returns_none(self):
        from app.models.task import Task

        t = Task(task_id="t1")
        t.plan = None
        assert _load_confirmed_steps(t) is None

    def test_malformed_plan_returns_none(self):
        from app.models.task import Task

        t = Task(task_id="t2")
        t.plan = "not-json"
        assert _load_confirmed_steps(t) is None

    def test_valid_plan_returns_steps(self):
        from app.models.task import Task

        steps = [{"operation": "reverse", "params": {}, "sources": []}]
        t = Task(task_id="t3")
        t.plan = json.dumps({"steps": steps})
        assert _load_confirmed_steps(t) == steps


class TestValidateConfirmedSteps:
    """process_task._validate_confirmed_steps 单元测试"""

    def _upload_ctx(self):
        return (
            ["/uploads/a.mp4", "/uploads/b.mp4", "/uploads/c.png"],
            ["video", "video", "image"],
        )

    def test_valid_multi_step_ok(self):
        paths, kinds = self._upload_ctx()
        steps = [
            {"operation": "merge_videos", "params": {},
             "sources": [{"role": "video", "ref": "up0"}, {"role": "video", "ref": "up1"}]},
            {"operation": "change_speed", "params": {"speed": 2.0},
             "sources": [{"role": "main", "ref": "step0"}]},
        ]
        _validate_confirmed_steps(steps, paths, kinds)  # 不应抛错

    @pytest.mark.parametrize("ref", ["up9", "step1", "foo0"])
    def test_invalid_ref_rejected(self, ref):
        paths, kinds = self._upload_ctx()
        with pytest.raises(ValueError):
            _validate_confirmed_steps(
                [{"operation": "change_speed", "params": {"speed": 2.0},
                  "sources": [{"role": "main", "ref": ref}]}],
                paths, kinds,
            )

    def test_role_type_mismatch_rejected(self):
        """role=image 却引用视频上传 → 拒绝（136 样本的静态预检）"""
        paths, kinds = self._upload_ctx()
        with pytest.raises(ValueError, match="类型不符"):
            _validate_confirmed_steps(
                [{"operation": "add_image_watermark", "params": {},
                  "sources": [{"role": "video", "ref": "up0"}, {"role": "image", "ref": "up1"}]}],
                paths, kinds,
            )

    def test_single_file_multi_sources_rejected(self):
        """单文件操作显式多 sources（136 的错误形态）→ 校验拦截"""
        paths, kinds = self._upload_ctx()
        with pytest.raises(ValueError, match="最多 1 个输入"):
            _validate_confirmed_steps(
                [{"operation": "change_speed", "params": {"speed": 2.0},
                  "sources": [{"role": "main", "ref": "up0"}, {"role": "main", "ref": "up1"}]}],
                paths, kinds,
            )

    def test_merge_too_few_sources_rejected(self):
        paths, kinds = self._upload_ctx()
        with pytest.raises(ValueError, match="至少需 2 个输入"):
            _validate_confirmed_steps(
                [{"operation": "merge_videos", "params": {},
                  "sources": [{"role": "video", "ref": "up0"}]}],
                paths, kinds,
            )

    def test_unknown_operation_rejected(self):
        paths, kinds = self._upload_ctx()
        with pytest.raises(ValueError, match="操作不受支持"):
            _validate_confirmed_steps(
                [{"operation": "hack_operation", "params": {},
                  "sources": [{"role": "main", "ref": "up0"}]}],
                paths, kinds,
            )

    def test_missing_required_param_rejected(self):
        """add_watermark 缺 text → 确认快照校验拦截（v1.3.0，对应 0917 案例）"""
        paths, kinds = ["/uploads/a.mp4"], ["video"]
        with pytest.raises(ValueError, match="缺少必要参数"):
            _validate_confirmed_steps(
                [{"operation": "add_watermark", "params": {"position": "bottom_right"},
                  "sources": [{"role": "main", "ref": "up0"}]}],
                paths, kinds,
            )

    def test_required_param_present_ok(self):
        """参数完整时校验通过（不误伤正常文字水印）"""
        paths, kinds = ["/uploads/a.mp4"], ["video"]
        _validate_confirmed_steps(
            [{"operation": "add_watermark", "params": {"text": "LOGO", "position": "top_left"},
              "sources": [{"role": "main", "ref": "up0"}]}],
            paths, kinds,
        )
