"""管线执行器测试（v1.3 / 阶段3）。

关注点：
- 单步 plan 退化为等价现有流程（成功、result_path、current_step）
- 多步 plan 链式执行：第 N 步输入 = 第 N-1 步输出；中间文件清理
- current_step 随执行推进；task.plan 落库
- 分类纠错：build 抛 ValueError（规划类）触发 replan；replan 限次
- provider 降级：user.provider_id 指向不可用 provider → 降级默认免费

process_media_task 内部用模块级 SessionLocal，测试中 monkeypatch 到 conftest 的
TestSessionLocal（共享 StaticPool 内存库）。mock build/run 需真实 touch 输出文件，
否则 executor 成功路径的 os.path.getsize 会因文件不存在抛异常。
"""

import os
import uuid
import pytest
from unittest.mock import patch, AsyncMock

import app.tasks.process_task as pt
from tests.conftest import TestSessionLocal
from app.models.user import User
from app.models.task import Task


def _touch(path):
    """创建文件（含目录）"""
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"\x00")


@pytest.fixture
def task_ctx():
    """模拟 arq ctx（仅成功路径 _schedule_cleanup 需要 redis.enqueue_job）"""
    redis = AsyncMock()
    redis.enqueue_job = AsyncMock(return_value=None)
    return {"redis": redis}


def _create_task(db, provider_id="agnes"):
    """在测试库插入一个带 user 的任务，返回 task.task_id"""
    user = User(openid=f"exec_openid_{uuid.uuid4().hex}", nickname="executor",
                provider_id=provider_id)
    db.add(user)
    db.commit()
    db.refresh(user)
    task = Task(
        user_id=user.id,
        task_id=uuid.uuid4().hex,
        original_filename="input.mp4",
        file_size=100,
        input_path="/fake/upload/input.mp4",
        task_description="测试任务",
        status="pending",
    )
    db.add(task)
    db.commit()
    db.refresh(task)
    return task.task_id, user.id


class TestExecutorLoop:
    """执行器主循环（mock AI/build/run，验证流程编排）"""

    @pytest.fixture(autouse=True)
    def _patch_session(self, monkeypatch):
        monkeypatch.setattr(pt, "SessionLocal", TestSessionLocal)

    @pytest.mark.asyncio
    async def test_single_step_degradation(self, db_session):
        """单步 plan：等价现有流程，success + result_path + current_step=1"""
        task_id, _ = _create_task(db_session)
        steps = [{"operation": "trim", "params": {"duration": "5s"}}]

        with patch.object(pt, "_resolve_effective_provider_id", return_value="agnes"):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(pt, "build_ffmpeg_command", new=AsyncMock(side_effect=self._mock_build)):
                    with patch.object(pt, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                        await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"
        assert task.result_path is not None
        assert task.result_path.endswith(f"{task.task_id}.mp4")
        assert task.current_step == 1
        assert task.plan is not None
        # 单步应映射 operation_type/ai_params（兼容字段）
        assert task.operation_type == "trim"

    @pytest.mark.asyncio
    async def test_multi_step_chain_input(self, db_session):
        """多步链式：第 2 步 build 的 input_paths = 第 1 步输出；中间文件命名"""
        task_id, _ = _create_task(db_session)
        steps = [
            {"operation": "trim", "params": {"duration": "5s"}},
            {"operation": "compress", "params": {"quality": "high"}},
        ]
        captured = []  # (input_paths, prefix, operation, out)

        async def build_track(input_paths, output_dir, prefix, operation, params):
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            captured.append((input_paths, prefix, operation, out))
            return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []

        with patch.object(pt, "_resolve_effective_provider_id", return_value="agnes"):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(pt, "build_ffmpeg_command", new=AsyncMock(side_effect=build_track)):
                    with patch.object(pt, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                        await pt.process_media_task({"redis": AsyncMock()}, task_id)

        assert len(captured) == 2
        # 第 1 步：输入为主上传文件 input.mp4
        assert captured[0][0][0].endswith("input.mp4")
        # 第 2 步：输入 = 第 1 步输出路径
        assert captured[1][0][0] == captured[0][3]
        # 中间步骤输出命名 {task_id}_step1，最终输出 {task_id}
        assert captured[0][1].endswith("_step1")
        assert captured[1][1] == task_id

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"
        assert task.current_step == 2
        assert task.result_path == captured[1][3]

    @pytest.mark.asyncio
    async def test_replan_on_build_error(self, db_session):
        """build 抛 ValueError（规划类）→ replan 一次后成功"""
        task_id, _ = _create_task(db_session)
        steps = [{"operation": "bad_op", "params": {}}]
        replan_steps = [{"operation": "trim", "params": {"duration": "5s"}}]
        build_call = {"n": 0}

        async def build_flaky(input_paths, output_dir, prefix, operation, params):
            build_call["n"] += 1
            if build_call["n"] == 1:
                raise ValueError("不支持的操作类型")
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []

        with patch.object(pt, "_resolve_effective_provider_id", return_value="agnes"):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(pt, "replan_operation", new=AsyncMock(return_value=replan_steps)):
                    with patch.object(pt, "build_ffmpeg_command", new=AsyncMock(side_effect=build_flaky)):
                        with patch.object(pt, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                            await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"

    @pytest.mark.asyncio
    async def test_replan_exhausted_fails(self, db_session):
        """replan 超限（始终抛 ValueError）→ 整单失败"""
        task_id, _ = _create_task(db_session)
        steps = [{"operation": "bad_op", "params": {}}]

        with patch.object(pt, "_resolve_effective_provider_id", return_value="agnes"):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(pt, "replan_operation", new=AsyncMock(return_value=steps)):
                    with patch.object(pt, "build_ffmpeg_command", new=AsyncMock(
                            side_effect=ValueError("总是不支持"))):
                        with patch.object(pt, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                            await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "failed"

    async def _mock_build(self, input_paths, output_dir, prefix, operation, params):
        """默认 build mock：touch 输出文件，返回单命令序列（commands 嵌套一层）"""
        out = f"{output_dir}/{prefix}.mp4"
        _touch(out)
        return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []


class TestProviderResolution:
    """provider 解析与降级（真实逻辑，不 mock）"""

    def _make_user(self, db_session, provider_id):
        u = User(openid=f"prov_{uuid.uuid4().hex}", nickname="p", provider_id=provider_id)
        db_session.add(u)
        db_session.commit()
        db_session.refresh(u)
        return u

    def _make_task(self, db_session, user_id):
        t = Task(user_id=user_id, task_id=uuid.uuid4().hex,
                 original_filename="a.mp4", file_size=1, input_path="/x/a.mp4",
                 task_description="t", status="pending")
        db_session.add(t)
        db_session.commit()
        db_session.refresh(t)
        return t

    def test_default_used_when_user_provider_missing(self, db_session):
        """user.provider_id 为 None → 落到 DEFAULT_PROVIDER_ID 且可解析"""
        u = User(openid=f"prov_none_{uuid.uuid4().hex}", nickname="p", provider_id=None)
        db_session.add(u)
        db_session.commit()
        db_session.refresh(u)
        t = self._make_task(db_session, u.id)
        pid = pt._resolve_effective_provider_id(db_session, t)
        assert pid is not None

    def test_valid_provider_resolves(self, db_session):
        """provider 有效 → 返回该 provider_id"""
        u = self._make_user(db_session, "agnes")
        t = self._make_task(db_session, u.id)
        pid = pt._resolve_effective_provider_id(db_session, t)
        assert pid == "agnes"

    def test_unknown_provider_falls_back_to_default(self, db_session):
        """provider 不存在 → 降级默认免费（agnes）"""
        u = self._make_user(db_session, "no_such_provider_zzz")
        t = self._make_task(db_session, u.id)
        pid = pt._resolve_effective_provider_id(db_session, t)
        # 默认免费 provider 应为 agnes（providers.yaml is_default）
        assert pid == "agnes"
