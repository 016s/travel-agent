import pytest

from app.main import app, get_map_provider, get_meituan, get_weather_provider
from app.maps import TencentMapProvider

from fakes import FakeWeather


@pytest.fixture(autouse=True)
def external_services_are_configured():
    """默认认为地图和天气都已配置:不然测试结果会取决于本机 backend/.env 里有没有 Key。
    都没有发起任何网络请求。需要"没配置"的测试自己覆盖成 None。"""
    app.dependency_overrides[get_map_provider] = lambda: TencentMapProvider("test-key")
    app.dependency_overrides[get_weather_provider] = lambda: FakeWeather()
    app.dependency_overrides[get_meituan] = lambda: None  # 默认没配美团:不读本机 .env,也不发真实请求
    yield
    app.dependency_overrides.clear()
