# AOI边界查询

来源：https://lbs.qq.com/service/webService/webServiceGuide/search/aoi

整理依据：2026-12-07 的原文归档。保留请求、参数、返回字段、限制和示例；省略图片、页面操作按钮。返回字段表中的 `↳` 表示原表的嵌套层级。原站示例可能包含注释、省略项或占位 Key，不能一律作为可直接执行的 JSON。

## 概述

查询AOI的轮廓点串，例如某公园、某大厦的轮廓数据。<br>   **注**：<br> 本服务属于高级付费服务，如需试用请[提交商务合作](https://lbs.qq.com/dev/console/ticket/create?name=%E5%95%86%E5%8A%A1%E5%90%88%E4%BD%9C)开通服务试用。<br>

## 请求URL

该请求为GET请求

https://apis.map.qq.com/ws/place/v1/aoi

## 请求参数

| 名称 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| key | 是 | 开发密钥（Key） | key=OB4BZ-D4W3U-***** |
| id | 是 | 要查询边界的POI ID，POI ID可以通过检索POI的方式获得 | id=454577250844860432 |
| page_index | 否 | 页码，从1开始，最大页码需通过count进行计算，必须与page_size同时使用 | page_index=1 |
| page_size | 否 | 每页条数，取值范围1-20，必须与page_index 同时使用 | page_size=10 |
| output | 否 | 返回格式：支持JSON/JSONP，默认JSON | output=json |
| callback | 否 | JSONP方式回调函数 | callback=function1 |

## 响应结果

| 名称 | 类型 | 必有 | 说明 |
| --- | --- | --- | --- |
| status | number | 是 | 状态码，0为正常，其它为异常，详细请参阅[状态码说明](../00_接入与鉴权/68_状态码说明（status）.md) |
| message | string | 是 | 状态说明 |
| request_id | string | 是 | 本次请求的唯一标识 |
| result | object | 是 | 检索结果 |
| ↳ count | number | 是 | 数量 |
| ↳ data | object | 否 | 结果数组 |
| ↳ ↳ id | string | 否 | POI ID |
| ↳ ↳ title | string | 否 | POI名称 |
| ↳ ↳ address | string | 否 | POI地址 |
| ↳ ↳ tel | string | 否 | 电话 |
| ↳ ↳ category | string | 否 | POI分类 |
| ↳ ↳ type | string | 否 | 类型 |
| ↳ ↳ location | object | 是 | 经纬度坐标 |
| ↳ ↳ ↳ lat | number | 是 | 纬度 |
| ↳ ↳ ↳ lng | number | 是 | 经度 |
| ↳ ↳ ad_info | object | 否 | 行政区划信息 |
| ↳ ↳ ↳ adcode | string | 是 | 行政区划代码，规则详见：行政区划代码说明 |
| ↳ ↳ ↳ province | string | 否 | 省 / 直辖市 |
| ↳ ↳ ↳ city | object | 否 | 市 / 地级区 及同级行政区划，如果当前城市为省直辖县级区划，city与district字段均会返回此城市注：省直辖县级区划adcode第3和第4位分别为9、0，如济源市adcode为419001 |
| ↳ ↳ ↳ district | string | 否 | 区 / 县级市 及同级行政区划 |
| ↳ ↳ polygon | array | 否 | 经纬度点串结果 |
| ↳ ↳ ↳ type | string | 是 | 类型 |
| ↳ ↳ ↳ coordinates | string | 否 | 点串 |

## 调用示例

//GET请求示例，注意参数值要进行URL编码 [https://apis.map.qq.com/ws/place/v1/aoi?id=454577250844860432&key=OB4BZ-D4W3U-*****](https://apis.map.qq.com/ws/place/v1/aoi?id=454577250844860432&key=OB4BZ-D4W3U-*****)

