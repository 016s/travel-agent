# WMTS栅格瓦片服务

来源：https://lbs.qq.com/service/webService/webServiceGuide/WMTS

整理依据：2026-12-07 的原文归档。保留请求、参数、返回字段、限制和示例；省略图片、页面操作按钮。返回字段表中的 `↳` 表示原表的嵌套层级。原站示例可能包含注释、省略项或占位 Key，不能一律作为可直接执行的 JSON。

## 概述

提供以OGC标准的WMTS栅格瓦片服务。<br> WMTS是OGC组织（开放地理空间信息联盟 Open Geospatial Consortium）制定的一套Web地图瓦片服务（Web Map Tile Service）协议，使得开发者可以在自己的系统中方便的加载来自第三方、符合该协议标准的栅格地图。 <br> <br><br>

**注**：<br> 本服务属于高级付费服务，如需试用请[提交商务合作](https://lbs.qq.com/dev/console/ticket/create?name=%E5%95%86%E5%8A%A1%E5%90%88%E4%BD%9C)开通服务试用。<br><br>

## GetCapabilities(获取服务的元信息)

## 请求地址

**基础底图**

```
https://apis.map.qq.com/maptile/base/wmts?
```

**请求示例**

```
https://apis.map.qq.com/maptile/base/wmts?
request=GetCapabilities&
service=WMTS&
key=DXHBZ-B2OAF-*****
```

## 请求参数

| 参数 | 必选 | 说明 | 示例 |
| --- | --- | --- | --- |
| SERVICE | 是 | 栅格地图固定填写：WMTS（注意为大写） | service=WMTS |
| REQUEST | 是 | 获取元数据信息，固定填写：GetCapabilities | request=GetCapabilities |
| KEY | 是 | 开发者调用服务的身份标识 ，<br>可在控制台[Key管理界面](https://lbs.qq.com/console/mykey.html?console=mykey)自行创建，<br>且需要开启WebServiceAPI功能，并具备该接口权限即可使用 | KEY=DXHBZ-B2OAF-***** |

## 响应结果

返回标准OGC定义的Capabilities信息（XML格式）

## GetTile(获取切片)

## 请求地址

**基础底图**

```
https://apis.map.qq.com/maptile/base/wmts?
```

**请求示例**

```
https://apis.map.qq.com/maptile/base/wmts?
SERVICE=WMTS&
REQUEST=GetTile&
VERSION=1.0.0&
LAYER=default&
STYLE=default&
FORMAT=image/png&
TILEMATRIXSET=EPSG:3857&
TILEMATRIX=11&
TILEROW=431&
TILECOL=2107&
key=DXHBZ-B2OAF-*****
```

## 请求参数

| 参数 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| SERVICE | 是 | 栅格地图固定填写：WMTS（注意为大写） | SERVICE=WMTS |
| REQUEST | 是 | 取图固定填写：GetTile | REQUEST=GetTile |
| VERSION | 否 | 版本号，当前：1.0.0 | VERSION=1.0.0 |
| LAYER | 是 | 图层，目前支持：<br>default：默认 | LAYER=default |
| STYLE | 是 | 样式，目前支持：<br>default：默认 | STYLE=default |
| FORMAT | 是 | 返回格式，目前支持：<br>1. 基础地图、道路与文字标注：image/png<br> | FORMAT=image/png |
| TILEMATRIXSET | 是 | 瓦片矩形设置，支持：<br>EPSG:3857 | EPSG:3857 |
| TILEMATRIX | 是 | 缩放级别 | 11 |
| TILEROW | 是 | 行 | 431 |
| TILECOL | 是 | 列 | 2107 |
| KEY | 是 | 开发者调用服务的身份标识 ，<br>可在控制台[Key管理界面](https://lbs.qq.com/console/mykey.html?console=mykey)自行创建，<br>且需要开启WebServiceAPI功能 | key=OB4BZ-D4W3U-***** |

