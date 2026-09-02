"""平台 AI 模型 YAML 加载器测试（provider_config.py）。

关注点：
- 合法 YAML 启动时能正确加载（含占位符解析）
- pydantic schema 校验拦截非法配置
- 文件缺失时明确报错
- enabled 条目的 api_key/base_url 占位符解析失败（环境变量缺失）时 fail-fast
- 模块级 providers_config 可被调用方直接使用
"""

import os
import tempfile
from pathlib import Path

import pytest
import yaml


@pytest.fixture
def yaml_path():
    """默认 providers.yaml 路径（相对项目 backend/ 根目录）"""
    return Path(__file__).resolve().parent.parent / "app" / "config" / "providers.yaml"


@pytest.fixture
def valid_yaml_content():
    """从磁盘读取一份合法 YAML，作为后续修改的基准"""
    path = Path(__file__).resolve().parent.parent / "app" / "config" / "providers.yaml"
    return path.read_text(encoding="utf-8")


def _write_tmp(data: dict) -> str:
    """把 dict 写入临时 YAML 并返回路径"""
    f = tempfile.NamedTemporaryFile(suffix=".yaml", delete=False, mode="w", encoding="utf-8")
    try:
        f.write(yaml.dump(data, allow_unicode=True))
        return f.name
    finally:
        f.close()


def _import_module_loader():
    from app.services.provider_config import load_providers_config
    return load_providers_config


# ── 基础功能 ───────────────────────────────────────────────────────


class TestLoadSuccess:
    def test_module_level_config_is_loaded(self):
        """模块导入即触发加载，providers_config 是 ProvidersConfig 实例"""
        from app.services.provider_config import providers_config
        assert providers_config is not None
        assert len(providers_config.providers) >= 1

    def test_agnes_default_free(self):
        from app.services.provider_config import providers_config
        agnes = providers_config.get_provider("agnes")
        assert agnes is not None
        assert agnes.is_free is True
        assert agnes.credit_multiplier == 0.0

    def test_default_is_agnes(self):
        from app.services.provider_config import providers_config
        default = providers_config.get_default()
        assert default is not None
        assert default.provider_id == "agnes"
        assert default.is_default is True

    def test_placeholder_resolved(self):
        """enabled 条目的 api_key 应解析为环境变量值（非 ${VAR} 字面量）"""
        from app.services.provider_config import providers_config
        for p in providers_config.providers:
            if p.enabled:
                assert "${" not in p.api_key, f"{p.provider_id} api_key 未解析占位符"
                assert p.api_key.strip() != ""
                assert "${" not in p.base_url, f"{p.provider_id} base_url 未解析占位符"


# ── 查询辅助 ───────────────────────────────────────────────────────


class TestQueryHelpers:
    def test_get_provider_missing_returns_none(self):
        from app.services.provider_config import providers_config
        assert providers_config.get_provider("no_such_provider") is None

    def test_get_default_unique(self):
        from app.services.provider_config import providers_config
        defaults = [p for p in providers_config.providers if p.is_default]
        assert len(defaults) == 1


# ── 错误场景 ───────────────────────────────────────────────────────


class TestValidationError:
    def test_missing_file_raises(self):
        from app.services.provider_config import load_providers_config
        with pytest.raises(FileNotFoundError):
            load_providers_config("/nonexistent/path/providers.yaml")

    def test_missing_providers_section(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        del data["providers"]
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError):
                load(path)
        finally:
            os.unlink(path)

    def test_duplicate_provider_id(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        data["providers"].append(dict(data["providers"][0]))
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="唯一"):
                load(path)
        finally:
            os.unlink(path)

    def test_no_default(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        for p in data["providers"]:
            p["is_default"] = False
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="is_default"):
                load(path)
        finally:
            os.unlink(path)

    def test_multiple_default(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        for p in data["providers"]:
            p["is_default"] = True
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="is_default"):
                load(path)
        finally:
            os.unlink(path)

    def test_no_enabled(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        for p in data["providers"]:
            p["enabled"] = False
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="enabled"):
                load(path)
        finally:
            os.unlink(path)

    def test_default_not_enabled(self, valid_yaml_content):
        data = yaml.safe_load(valid_yaml_content)
        for p in data["providers"]:
            if p.get("is_default"):
                p["enabled"] = False
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="enabled"):
                load(path)
        finally:
            os.unlink(path)

    def test_placeholder_env_missing_fails(self, valid_yaml_content):
        """enabled 条目占位符指向的环境变量缺失 → 拒启（fail-fast）"""
        import os
        data = yaml.safe_load(valid_yaml_content)
        # 新增一个 enabled provider，其 api_key 引用不存在的变量
        data["providers"].append({
            "name": "Bad Provider",
            "provider_id": "bad_provider",
            "base_url": "https://x.example.com/v1",
            "api_key": "${NO_SUCH_ENV_VAR_ABC}",
            "model_name": "x",
            "credit_multiplier": 1.0,
            "is_free": False,
            "is_default": False,
            "enabled": True,
        })
        # 确保该变量确实不存在
        os.environ.pop("NO_SUCH_ENV_VAR_ABC", None)
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="未设置|为空|拒启"):
                load(path)
        finally:
            os.unlink(path)

    def test_placeholder_empty_env_fails(self, valid_yaml_content, monkeypatch):
        """占位符指向的变量存在但为空 → 拒启"""
        data = yaml.safe_load(valid_yaml_content)
        data["providers"].append({
            "name": "Bad Provider",
            "provider_id": "bad_provider2",
            "base_url": "${EMPTY_BASE_URL}",
            "api_key": "sk-test",
            "model_name": "x",
            "credit_multiplier": 1.0,
            "is_free": False,
            "is_default": False,
            "enabled": True,
        })
        monkeypatch.setenv("EMPTY_BASE_URL", "   ")
        path = _write_tmp(data)
        try:
            load = _import_module_loader()
            with pytest.raises(RuntimeError, match="未设置|为空|拒启"):
                load(path)
        finally:
            os.unlink(path)


# ── 调用方集成 ─────────────────────────────────────────────────────


class TestIntegration:
    def test_can_import_and_use(self):
        """验证典型调用路径不会在运行时失败"""
        from app.services.provider_config import providers_config
        names = [p.provider_id for p in providers_config.providers]
        assert "agnes" in names
        assert "deepseek" in names

        agnes = providers_config.get_provider("agnes")
        assert agnes.model_name == "agnes-2.5-flash"
        assert agnes.credit_multiplier == 0.0
        assert agnes.is_free is True
