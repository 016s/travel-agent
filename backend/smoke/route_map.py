"""真实调用腾讯静态图,画一天的路线图,存成 JPEG 供人工看。

需要 TENCENT_MAP_KEY(可选 TENCENT_MAP_SK),并且在腾讯位置服务控制台给这个 Key 分配了静态图的额度
(只创建 Key 不会有额度,响应头里的额度显示 0 时请求也可能成功,但正式用之前要分配)。
这个脚本会花几次关键词提示和一次静态图的额度。

自动判断:返回的是真正的 JPEG、有图、编号和地名一一对应、解析不到的地名被跳过。
「人工看」:打开打印出的图片路径,检查标记编号、折线顺序、缩放是否合理(景点都在图里、没有被边缘截掉)。
用法:python -m smoke.route_map [输出目录](缺省为系统临时目录)
"""

import asyncio
import os
import sys
import tempfile
from pathlib import Path

from app.maps import MapError, TencentMapProvider
from app.routemap import draw_route_map

from ._common import fail, ok, require_env

# 成都一天:顺序故意不是地理上最顺路的,图上的折线能看出顺序
DAY = ["宽窄巷子", "武侯祠", "锦里", "杜甫草堂", "成都大熊猫繁育研究基地"]


async def main(out_dir: Path) -> None:
    provider = TencentMapProvider(
        require_env("TENCENT_MAP_KEY"), secret_key=os.environ.get("TENCENT_MAP_SK", "").strip() or None
    )
    drawn = await draw_route_map(provider, "成都", DAY)
    if drawn.image is None:
        fail(f"没有画出图:{drawn.message}")
    if drawn.mime != "image/jpeg":
        fail(f"返回的不是 JPEG:{drawn.mime}")
    ok(f"成都 {len(DAY)} 个景点:图 {len(drawn.image) // 1024} KB,编号 {drawn.labels}")
    path = out_dir / "route_map_chengdu.jpg"
    path.write_bytes(drawn.image)
    print(f"  人工看:{path}(标记编号、折线顺序、缩放是否合理)")

    # 解析不到的地名:跳过、不占编号,其余照常画
    mixed = ["宽窄巷子", "这个地名肯定不存在xyz", "武侯祠"]
    drawn = await draw_route_map(provider, "成都", mixed)
    if drawn.labels != ["1", None, "2"]:
        fail(f"解析不到的地名没有被跳过:{drawn.labels}")
    ok("解析不到的地名被跳过,编号连续")

    # 缓存:同一组地点不再请求
    before = len(provider.route_maps)
    again = await draw_route_map(provider, "成都", DAY)
    if again.image is None or len(provider.route_maps) != before:
        fail("同一组地点应当命中缓存")
    ok("同一组地点命中缓存,没有再花额度")

    # 台湾:没有实时地图数据,不出图
    taipei = await draw_route_map(provider, "台北", ["台北101", "故宫博物院"])
    if taipei.image is not None:
        fail("台湾不应该出图")
    ok(f"台北:不出图({taipei.message})")


if __name__ == "__main__":
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="route_map_"))
    target.mkdir(parents=True, exist_ok=True)
    try:
        asyncio.run(main(target))
    except MapError as e:
        fail(str(e))
