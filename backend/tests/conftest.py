import pytest

from app.main import app, get_map_provider
from app.maps import AmapProvider


@pytest.fixture(autouse=True)
def map_provider_is_configured():
    """默认认为配置了高德:不然测试结果会取决于本机 backend/.env 里有没有 Key。
    没发起任何请求,所以不会访问网络。需要"没配置"的测试自己覆盖成 None。"""
    app.dependency_overrides[get_map_provider] = lambda: AmapProvider("test-key")
    yield
    app.dependency_overrides.clear()
