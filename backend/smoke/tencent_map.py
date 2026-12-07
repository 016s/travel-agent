"""真实调用腾讯地图,验证景点搜索、路程耗时、国内天气,境外城市和台湾返回无覆盖,
并人工检查三个新能力:周边搜索、多地点耗时矩阵、跨城交通。

需要 TENCENT_MAP_KEY(可选 TENCENT_MAP_SK,控制台给这个 Key 开了签名校验才要)。
Key 要在腾讯位置服务控制台启用 WebServiceAPI 并分配额度。个人开发者:地点搜索每天只有 200 次,
这个脚本会用掉其中十来次。

「人工看」的几段只打印结果,不判对错:周边搜索的距离是否由近到远、耗时矩阵的数字是否合理、
跨城方案有没有车次。跨城交通个人 Key 不一定有权限,查不到时只提示,不算失败。
"""

import asyncio
import os

from app.maps import MapError, NoCoverageError, TencentMapProvider
from app.weather import TencentWeatherProvider, WeatherError, WeatherNotCovered

from ._common import fail, ok, require_env


async def main() -> None:
    provider = TencentMapProvider(
        require_env("TENCENT_MAP_KEY"), secret_key=os.environ.get("TENCENT_MAP_SK", "").strip() or None
    )
    try:
        places = await provider.search_places("成都", "景点")
        if not places:
            fail("成都:没有搜到景点")
        ok(f"成都景点:{', '.join(p.name for p in places[:3])}")

        route = await provider.route("成都", "宽窄巷子", "武侯祠", "transit")
        fare = f",票价约 {route.fare_yuan:g} 元" if route.fare_yuan else ""
        ok(f"宽窄巷子 → 武侯祠:公交约 {route.minutes} 分钟,{route.distance_m} 米{fare}")
        route = await provider.route("成都", "宽窄巷子", "武侯祠", "driving")
        toll = f",过路费约 {route.toll_yuan:g} 元" if route.toll_yuan else ""
        ok(f"宽窄巷子 → 武侯祠:驾车约 {route.minutes} 分钟,{route.distance_m} 米{toll}")
    except MapError as e:
        fail(str(e))

    weather = TencentWeatherProvider(provider)
    try:
        forecast = await weather.forecast("成都", None, 3)
        first = forecast.days[0]
        ok(f"成都天气({forecast.place}):{first.date} {first.summary} {first.temp_min}~{first.temp_max}℃")
        print(f"  人工看:此刻的气象预警 {forecast.alerts or '无'}")
    except WeatherError as e:
        fail(f"成都天气:{e}")
    try:
        await weather.forecast("东京", None, 1)
    except WeatherNotCovered:
        ok("东京天气:腾讯天气不覆盖境外(符合预期)")
    except WeatherError as e:
        fail(f"东京天气:{e}")
    else:
        fail("东京天气:应当返回不覆盖,却查到了结果")

    for city in ("东京", "台北"):
        try:
            await provider.search_places(city, "景点")
        except NoCoverageError:
            ok(f"{city}:返回无覆盖(符合预期)")
        except MapError as e:
            fail(f"{city}:{e}")
        else:
            fail(f"{city}:应当返回无覆盖,却搜到了结果")

    # 同名取舍:西安是西安市(陕西),不是辽源的西安区;朝阳是辽宁的朝阳市
    for name, expected in (("西安", "陕西"), ("朝阳", "辽宁")):
        located = await provider.locate_city(name)
        print(f"  人工看:{name} -> {located.address}(adcode {located.adcode}),应当在{expected}")

    # --- 新能力,人工看 ---
    try:
        nearby = await provider.search_nearby("成都", "宽窄巷子", "火锅", 1000)
        if not nearby.places:
            fail("宽窄巷子周边没有搜到火锅")
        ok(f"「{nearby.center}」周边的火锅 {len(nearby.places)} 家(人工看:距离是否从近到远、都在 1000 米内)")
        for p in nearby.places[:5]:
            print(f"  - {p.name} | {p.address} | {p.distance_m} 米")

        names = ["宽窄巷子", "武侯祠", "成都大熊猫繁育研究基地", "杜甫草堂"]
        matrix = await provider.travel_matrix("成都", names, "driving")
        ok("成都 4 个景点的驾车耗时矩阵(分钟,人工看:对称性大致合理、对角线为 0、熊猫基地离其他都远)")
        print("  " + " " * 14 + "".join(f"{n[:6]:>10}" for n in names))
        for i, row in enumerate(matrix.minutes):
            print(f"  {names[i][:8]:<14}" + "".join(f"{'-' if m is None else m:>10}" for m in row))
    except MapError as e:
        fail(str(e))

    try:
        options = await provider.intercity("成都", "重庆")
    except MapError as e:
        print(f"跳过:成都 → 重庆跨城交通查询失败({e});个人 Key 可能没有这个功能的权限。")
    else:
        if not options:
            print("成都 → 重庆:没有查到方案(可能这个 Key 不支持跨城公交查询)。")
        else:
            ok(f"成都 → 重庆:{len(options)} 个方案(人工看:有车次、发到时间、票价)")
            for n, option in enumerate(options, 1):
                price = f",票价约 {option.price_yuan:g} 元" if option.price_yuan else ""
                print(f"  方案{n}:{option.minutes} 分钟{price}")
                for leg in option.legs:
                    print(f"    - {leg}")


asyncio.run(main())
