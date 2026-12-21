import pytest

from app import guard, turns
from app.main import app, get_map_provider, get_meituan, get_store, get_weather_provider
from app.maps import TencentMapProvider
from app.store import ConversationStore

from fakes import FakeWeather


@pytest.fixture(autouse=True)
def public_mode_is_off_by_default(monkeypatch):
    """默认不是公开部署模式:backend/.env 里配了 ACCESS_CODE 的话,所有测试都会被口令拦住。
    需要它的测试(test_access_guard_api.py)自己 monkeypatch.setenv。限流计数每个测试都清零。"""
    for name in ("ACCESS_CODE", "REQUIRE_ACCESS_CODE", "LIMIT_CHAT_PER_MINUTE", "LIMIT_CHAT_PER_DAY", "LIMIT_CHAT_PER_DAY_TOTAL", "CORS_ORIGINS"):
        monkeypatch.delenv(name, raising=False)
    guard.reset()
    yield


@pytest.fixture(autouse=True)
def external_services_are_configured():
    """默认认为地图和天气都已配置:不然测试结果会取决于本机 backend/.env 里有没有 Key。
    都没有发起任何网络请求。需要"没配置"的测试自己覆盖成 None。"""
    app.dependency_overrides[get_map_provider] = lambda: TencentMapProvider("test-key")
    app.dependency_overrides[get_weather_provider] = lambda: FakeWeather()
    app.dependency_overrides[get_meituan] = lambda: None  # 默认没配美团:不读本机 .env,也不发真实请求
    yield
    app.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def isolated_store_and_fast_retries(tmp_path, monkeypatch):
    """每个测试用自己的 SQLite 文件(业务表和 checkpoint 都在里面),不碰 backend/data/travel.db;
    自动重试的退避时间在测试里设成 0,不然每个失败用例都要真等几秒。"""
    import app.main as main_module

    store = ConversationStore(tmp_path / "travel.db")
    app.dependency_overrides[get_store] = lambda: store
    main_module._managers.clear()
    monkeypatch.setattr(turns, "RETRY_DELAYS", (0.0, 0.0))
    yield
    main_module._managers.clear()
