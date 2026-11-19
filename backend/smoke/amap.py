"""真实调用高德,验证景点搜索、路程耗时,以及境外城市返回无覆盖。"""

import asyncio

from app.maps import AmapProvider, MapError, NoCoverageError

from ._common import fail, ok, require_env


async def main() -> None:
    provider = AmapProvider(require_env("AMAP_API_KEY"))
    try:
        places = await provider.search_places("成都", "景点")
        if not places:
            fail("成都:没有搜到景点")
        ok(f"成都景点:{', '.join(p.name for p in places[:3])}")

        route = await provider.route("成都", "宽窄巷子", "武侯祠", "transit")
        ok(f"宽窄巷子 → 武侯祠:公交约 {route.minutes} 分钟")
    except MapError as e:
        fail(str(e))

    try:
        await provider.search_places("东京", "景点")
    except NoCoverageError:
        ok("东京:返回无覆盖(符合预期)")
    except MapError as e:
        fail(f"东京:{e}")
    else:
        fail("东京:应当返回无覆盖,却搜到了结果")


asyncio.run(main())
