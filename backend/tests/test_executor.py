"""管线执行器测试。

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

import asyncio
import json
import os
import uuid
import pytest
from unittest.mock import patch, AsyncMock

import app.services.executor as ex
import app.tasks.process_task as pt
from tests.conftest import TestSessionLocal
from app.config import settings
from app.models.user import User
from app.models.task import Task
from app.services.provider_config import ProviderSpec


# 执行器用例统一 mock 的生效 provider（避免依赖 providers.yaml 的真实 Key/余额）
_PLAN_SPEC = ProviderSpec(
    name="测试模型", provider_id="agnes", base_url="http://test.local/v1",
    api_key="sk-test", model_name="test-model", is_free=True,
)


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


def _create_task(db, provider_id="agnes", upload_dir="/fake/upload", filename="input.mp4"):
    """在测试库插入一个带 user 的任务，返回 task.task_id"""
    user = User(openid=f"exec_openid_{uuid.uuid4().hex}", nickname="executor",
                provider_id=provider_id)
    db.add(user)
    db.commit()
    db.refresh(user)
    upload_path = os.path.join(upload_dir, filename)
    task = Task(
        user_id=user.id,
        task_id=uuid.uuid4().hex,
        original_filename=filename,
        file_size=100,
        input_path=upload_path,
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
        steps = [{"operation": "trim", "params": {"duration": "5s"},
                  "sources": [{"role": "main", "ref": "up0"}]}]

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(side_effect=self._mock_build)):
                    with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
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
            {"operation": "trim", "params": {"duration": "5s"},
             "sources": [{"role": "main", "ref": "up0"}]},
            {"operation": "compress", "params": {"quality": "high"},
             "sources": [{"role": "main", "ref": "step0"}]},
        ]
        captured = []  # (input_paths, prefix, operation, out)

        async def build_track(input_paths, output_dir, prefix, operation, params):
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            captured.append((input_paths, prefix, operation, out))
            return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(side_effect=build_track)):
                    with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                        await pt.process_media_task({"redis": AsyncMock()}, task_id)

        assert len(captured) == 2
        # 第 1 步：输入为主上传文件 input.mp4
        assert captured[0][0][0].endswith("input.mp4")
        # 第 2 步：输入 = 第 1 步输出路径（sources 引用 step0 被解析）
        assert captured[1][0][0] == captured[0][3]
        # 中间步输出到 RESULT_DIR/{task_id}/step1，末步输出 {task_id}（sources 引用依赖该布局）
        assert captured[0][1] == "step1"
        assert captured[0][3].endswith(f"{task_id}/step1.mp4")
        assert captured[1][1] == task_id
        assert captured[1][3].endswith(f"{task_id}.mp4")

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"
        assert task.current_step == 2
        assert task.result_path == captured[1][3]
        # ffmpeg_command 完整保留每步命令（换行分隔），供详情页回放全链路
        assert task.ffmpeg_command is not None
        assert "\n" in task.ffmpeg_command
        cmd_lines = task.ffmpeg_command.split("\n")
        assert len(cmd_lines) == 2
        assert cmd_lines[0] == " ".join(["ffmpeg", "-y", "-i", captured[0][0][0], captured[0][3]])
        assert cmd_lines[1] == " ".join(["ffmpeg", "-y", "-i", captured[1][0][0], captured[1][3]])

    @pytest.mark.asyncio
    async def test_multi_file_step_then_chain(self, db_session):
        """【B2 回归】先多文件合并（sources 引用 up0+up1）、再压缩前序输出（step0）：
        中间步骤能吃到多个上传文件，且后续步骤可引用其输出。
        """
        from app.models.task_file import TaskFile
        task_id, _ = _create_task(db_session)
        # 为该任务补两条 task_files（多文件输入），_get_task_inputs 会读它
        for seq, (fid, ext) in enumerate([("a1", ".mp4"), ("a2", ".mp4")]):
            db_session.add(TaskFile(
                task_id=task_id, file_id=fid, input_path=f"/fake/upload/{fid}{ext}",
                original_filename=f"{fid}{ext}", file_size=10, seq=seq, kind="video",
            ))
        db_session.commit()

        steps = [
            {"operation": "merge_videos", "params": {},
             "sources": [{"role": "video", "ref": "up0"}, {"role": "video", "ref": "up1"}]},
            {"operation": "compress", "params": {"quality": "high"},
             "sources": [{"role": "main", "ref": "step0"}]},
        ]
        captured = []  # (input_paths, prefix, operation)

        async def build_track(input_paths, output_dir, prefix, operation, params):
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            captured.append((list(input_paths), prefix, operation, out))
            return [["ffmpeg", "-y"] + [x for _i, p in enumerate(input_paths) for x in ("-i", p)] + [out]], out, []

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(side_effect=build_track)):
                    with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                        await pt.process_media_task({"redis": AsyncMock()}, task_id)

        assert len(captured) == 2
        # 第 1 步 merge：输入 = up0 + up1 两个上传文件
        assert len(captured[0][0]) == 2
        assert all(p.endswith(".mp4") for p in captured[0][0])
        assert captured[0][0][0].endswith("a1.mp4") and captured[0][0][1].endswith("a2.mp4")
        # 第 2 步 compress：输入 = 第 1 步输出（step0 引用被解析）
        assert captured[1][0][0] == captured[0][3]
        assert captured[0][1] == "step1"          # 中间输出在 RESULT_DIR/{task_id}/step1

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"
        assert task.current_step == 2
        assert task.result_path == captured[1][3]

    @pytest.mark.asyncio
    async def test_linear_chain_off_by_one_forward_ref_fallback(self, db_session):
        """修复真实故障：'合并两视频后2倍速'。
        AI 对紧邻上一步常写成 step1（1 起），但 executor 是 0 起，导致前向引用被误判。
        单输入步骤遇到前向引用应回退到链式默认（上一步输出），而不是让任务失败。
        """
        from app.models.task_file import TaskFile
        task_id, _ = _create_task(db_session)
        for seq, (fid, ext) in enumerate([("a1", ".mp4"), ("a2", ".mp4")]):
            db_session.add(TaskFile(
                task_id=task_id, file_id=fid, input_path=f"/fake/upload/{fid}{ext}",
                original_filename=f"{fid}{ext}", file_size=10, seq=seq, kind="video",
            ))
        db_session.commit()

        steps = [
            # 第 1 步 merge：AI 正确给 sources 引用 up0+up1
            {"operation": "merge_videos", "params": {},
             "sources": [{"role": "video", "ref": "up0"}, {"role": "video", "ref": "up1"}]},
            # 第 2 步 speed：AI 把上一步输出误写成 step1（应为 step0）→ 触发前向引用回退
            {"operation": "change_speed", "params": {"speed": 2.0},
             "sources": [{"role": "main", "ref": "step1"}]},
        ]
        captured = []  # (input_paths, prefix, operation)

        async def build_track(input_paths, output_dir, prefix, operation, params):
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            captured.append((list(input_paths), prefix, operation, out))
            return [["ffmpeg", "-y"] + [x for _i, p in enumerate(input_paths) for x in ("-i", p)] + [out]], out, []

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(side_effect=build_track)):
                    with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                        await pt.process_media_task({"redis": AsyncMock()}, task_id)

        assert len(captured) == 2
        # speed 步回退到上一步输出（merge 产物），不再因 step1 前向引用而失败
        assert captured[1][0][0] == captured[0][3]

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"
        assert task.result_path == captured[1][3]

    @pytest.mark.asyncio
    async def test_replan_on_build_error(self, db_session):
        """build 抛 ValueError（规划类）→ replan 一次后成功"""
        task_id, _ = _create_task(db_session)
        steps = [{"operation": "bad_op", "params": {}, "sources": []}]
        replan_steps = [{"operation": "trim", "params": {"duration": "5s"},
                         "sources": [{"role": "main", "ref": "up0"}]}]
        build_call = {"n": 0}

        async def build_flaky(input_paths, output_dir, prefix, operation, params):
            build_call["n"] += 1
            if build_call["n"] == 1:
                raise ValueError("不支持的操作类型")
            out = f"{output_dir}/{prefix}.mp4"
            _touch(out)
            return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "replan_operation", new=AsyncMock(return_value=replan_steps)):
                    with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(side_effect=build_flaky)):
                        with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                            await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success"

    @pytest.mark.asyncio
    async def test_replan_exhausted_fails(self, db_session):
        """replan 超限（始终抛 ValueError）→ 整单失败"""
        task_id, _ = _create_task(db_session)
        steps = [{"operation": "bad_op", "params": {}}]

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "replan_operation", new=AsyncMock(return_value=steps)):
                    with patch.object(ex, "build_ffmpeg_command", new=AsyncMock(
                            side_effect=ValueError("总是不支持"))):
                        with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))):
                            await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "failed"

    @pytest.mark.asyncio
    async def test_multi_step_real_build_whitelist(self, db_session, monkeypatch, tmp_path):
        """【B1 回归】真走 build_ffmpeg_command（不 mock），验证第 2 步输入
        RESULT_DIR/{task_id}/ 的中间产物不被白名单拒绝。

        这是原 B1 bug 的针对性用例：旧白名单只放行 UPLOAD_DIR，第 2 步输入为
        上一步写到 RESULT_DIR 的中间文件 → 被 ValueError("非法输入路径") 拒绝。
        此处用真实 build（仅 mock run_ffmpeg），覆盖真实白名单路径判断。
        """
        upload_dir = str(tmp_path / "uploads")
        result_dir = str(tmp_path / "results")
        os.makedirs(upload_dir, exist_ok=True)
        os.makedirs(result_dir, exist_ok=True)
        upload_file = os.path.join(upload_dir, "input.mp4")
        with open(upload_file, "wb") as f:
            f.write(b"\x00" * 64)
        monkeypatch.setattr(settings, "UPLOAD_DIR", upload_dir)
        monkeypatch.setattr(settings, "RESULT_DIR", result_dir)

        task_id, _ = _create_task(db_session, upload_dir=upload_dir, filename="input.mp4")
        steps = [
            {"operation": "trim", "params": {"duration": "5s"},
             "sources": [{"role": "main", "ref": "up0"}]},
            {"operation": "compress", "params": {"quality": "high"},
             "sources": [{"role": "main", "ref": "step0"}]},
        ]

        async def fake_run(cmd):
            # 真实 build 只生成命令不落盘；mock run 时 touch 输出文件（cmd 末参即输出）
            _touch(cmd[-1])
            return True, ""

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "run_ffmpeg", side_effect=fake_run):
                    # 不 patch build_ffmpeg_command → 走真实白名单
                    await pt.process_media_task({"redis": AsyncMock()}, task_id)

        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "success", f"任务应成功（B1 白名单已放行 RESULT_DIR），error={task.error_message}"
        assert task.current_step == 2
        # 中间产物目录应在任务结束后被清理
        assert not os.path.isdir(os.path.join(result_dir, task_id))

    async def _mock_build(self, input_paths, output_dir, prefix, operation, params):
        """默认 build mock：touch 输出文件，返回单命令序列（commands 嵌套一层）"""
        out = f"{output_dir}/{prefix}.mp4"
        _touch(out)
        return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []


class TestTaskCancellation:
    """【回归】arq job_timeout 到点会 cancel 协程（CancelledError 属 BaseException），
    必须落库 failed，否则任务永远停在 processing、前端无限轮询。"""

    @pytest.fixture(autouse=True)
    def _patch_session(self, monkeypatch):
        monkeypatch.setattr(pt, "SessionLocal", TestSessionLocal)

    @pytest.mark.asyncio
    async def test_cancel_marks_task_failed(self, db_session, monkeypatch, tmp_path):
        upload_dir = str(tmp_path / "uploads")
        result_dir = str(tmp_path / "results")
        os.makedirs(upload_dir, exist_ok=True)
        os.makedirs(result_dir, exist_ok=True)
        upload_file = os.path.join(upload_dir, "input.mp4")
        _touch(upload_file)
        monkeypatch.setattr(settings, "UPLOAD_DIR", upload_dir)
        monkeypatch.setattr(settings, "RESULT_DIR", result_dir)

        task_id, _ = _create_task(db_session, upload_dir=upload_dir)
        steps = [{"operation": "trim", "params": {"duration": "5s"},
                  "sources": [{"role": "main", "ref": "up0"}]}]

        async def mock_build(input_paths, out_dir, out_name, operation, params):
            out = f"{out_dir}/{out_name}.mp4"
            return [["ffmpeg", "-y", "-i", input_paths[0], out]], out, []

        async def cancelled_run(cmd):
            # 模拟 arq 到点取消：协程在 ffmpeg 执行中被 cancel
            raise asyncio.CancelledError()

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(pt, "plan_operation", new=AsyncMock(return_value=steps)):
                with patch.object(ex, "build_ffmpeg_command", side_effect=mock_build):
                    with patch.object(ex, "run_ffmpeg", side_effect=cancelled_run):
                        with pytest.raises(asyncio.CancelledError):
                            await pt.process_media_task({"redis": AsyncMock()}, task_id)

        db_session.expire_all()
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        assert task.status == "failed", f"取消后任务应落 failed，实际 {task.status}"
        assert task.error_message and "超时" in task.error_message
        assert task.completed_at is not None
        # 输入文件与中间产物目录同样被清理
        assert not os.path.isfile(upload_file)
        assert not os.path.isdir(os.path.join(result_dir, task_id))


class TestInvalidSnapshotParams:
    """客户端直传的确认快照可能夹带越界/注入参数。

    快照校验（validate_steps）只查结构、操作名与必填键，参数取值由契约在 build 期把关：
    非法值必须让本步失败，且**不得**产出任何 ffmpeg 命令。
    """

    @pytest.fixture(autouse=True)
    def _patch_session(self, monkeypatch):
        monkeypatch.setattr(pt, "SessionLocal", TestSessionLocal)

    @pytest.mark.asyncio
    async def test_expression_resolution_rejected_before_ffmpeg(self, db_session, monkeypatch, tmp_path):
        upload_dir = str(tmp_path / "uploads")
        result_dir = str(tmp_path / "results")
        os.makedirs(upload_dir, exist_ok=True)
        os.makedirs(result_dir, exist_ok=True)
        _touch(os.path.join(upload_dir, "input.mp4"))
        monkeypatch.setattr(settings, "UPLOAD_DIR", upload_dir)
        monkeypatch.setattr(settings, "RESULT_DIR", result_dir)

        task_id, _ = _create_task(db_session, upload_dir=upload_dir)
        task = db_session.query(Task).filter_by(task_id=task_id).first()
        # 「64*64」会被 ffmpeg 当表达式求值成 4096（并可借逗号注入滤镜链）
        task.plan = json.dumps({"steps": [{
            "operation": "adjust_resolution",
            "params": {"target_resolution": "64*64"},
            "sources": [{"role": "main", "ref": "up0"}],
        }]}, ensure_ascii=False)
        db_session.commit()

        with patch.object(pt, "resolve_for_call", return_value=_PLAN_SPEC):
            with patch.object(ex, "run_ffmpeg", new=AsyncMock(return_value=(True, ""))) as run_ffmpeg:
                with patch.object(ex, "replan_operation", new=AsyncMock(return_value=None)) as replan:
                    await pt.process_media_task({"redis": AsyncMock()}, task_id)

        assert run_ffmpeg.call_count == 0, "非法参数不得进入 ffmpeg 执行"
        # 失败原因（透传给 replan 的 error）要能指明是哪个参数、值是什么
        err = replan.call_args.args[6]
        assert "目标分辨率" in err and "64*64" in err

        db_session.expire_all()
        assert db_session.query(Task).filter_by(task_id=task_id).first().status == "failed"
