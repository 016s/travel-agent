# 地址纠正补全API

来源：https://lbs.qq.com/service/webService/webServiceGuide/address/address_complete

整理依据：2026-12-07 的原文归档。保留请求、参数、返回字段、限制和示例；省略图片、页面操作按钮。返回字段表中的 `↳` 表示原表的嵌套层级。原站示例可能包含注释、省略项或占位 Key，不能一律作为可直接执行的 JSON。

## 地址纠正补全API 文档

## 概要

地址纠正补全服务对输入地址的行政区划、路名、路号进行纠正或补全，使得地址更标准完整。 <br><br>

## 使用指南

1. 如需试用或购买，请先进行 [企业认证](https://lbs.qq.com/dev/console/user/info)，并通过 [提交工单](https://lbs.qq.com/dev/console/ticket/create?name=WebService%20API) 咨询（工单中请写明申请接口及URL、key、应用场景详细描述）。<br> 2. 本接口为WebServiceAPI的形态，是基于HTTPS/HTTP协议的数据接口，开发者可以使用任何客户端、服务器和开发语言，按照接口文档构建HTTPS请求，调用并获取计算结果（支持JSON结构），详细请参考 [WebServiceAPI入门指南](../00_接入与鉴权/01_概述.md) <br><br>

## 请求参数

### 请求URL

**请求方式：GET** 请求URL：[https://apis.map.qq.com/ws/smart_address/address_complete](https://apis.map.qq.com/ws/smart_address/address_complete)

### 请求参数

| 参数 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| address | 是 | 要进行补全的地址 | address=北京市朝阳区平房镇青年路 1 号北京市朝阳区平房乡姚家园村民委 |
| key | 是 | 开发者调用服务的身份标识 ，可在控制台Key管理界面自行创建，且需要开启WebServiceAPI功能。 | key=OB4BZ-D4W3U-B7VVO-4PJWW-***** |
| output | 否 | 返回格式：支持JSON/JSONP，默认JSON | output=json |
| callback | 否 | JSONP方式回调函数 | callback=function1 |

## 响应结果

| 名称 | 类型 | 必有 | 说明 |
| --- | --- | --- | --- |
| status | number | 是 | 状态码，0为正常，其它为异常，详细请参阅[状态码说明](../00_接入与鉴权/68_状态码说明（status）.md) |
| message | string | 是 | 状态说明 |
| request_id | string | 是 | 本次请求的唯一标识，用于问题排查 |
| result | object | 是 | 地址解析结果 |
| - **ad_code** | string | 否 | 行政区划代码 |
| - **province** | string | 否 | 省份-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **city** | string | 否 | 城市-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **district** | string | 否 | 区县-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **town** | string | 否 | 乡镇/街道-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **village** | string | 否 | 村庄-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **road** | string | 否 | 道路-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - **street_number** | string | 否 | 门牌-纠正补全信息 |
| - - name | string | 否 | 纠正/补全名称 |
| - - status | string | 否 | 状态，取值为： <br>ORIGINAL 原始地址结果 <br>FIXRESULT 纠正后结果 <br>SUPRESULT 补全后结果 <br>UNK 未知 |
| - completed_address | string | 否 | 经过纠正补全处理后的地址 |

## 调用示例

**请求示例**

[https://apis.map.qq.com/ws/smart_address/address_complete?address=北京市朝阳区平房镇青年路1号北京市朝阳区平房乡姚家园村民委&key=OB4BZ-D4W3U-B7VVO-*****](https://apis.map.qq.com/ws/smart_address/address_complete?address=%E5%8C%97%E4%BA%AC%E5%B8%82%E6%9C%9D%E9%98%B3%E5%8C%BA%E5%B9%B3%E6%88%BF%E9%95%87%E9%9D%92%E5%B9%B4%E8%B7%AF1%E5%8F%B7%E5%8C%97%E4%BA%AC%E5%B8%82%E6%9C%9D%E9%98%B3%E5%8C%BA%E5%B9%B3%E6%88%BF%E4%B9%A1%E5%A7%9A%E5%AE%B6%E5%9B%AD%E6%9D%91%E6%B0%91%E5%A7%94&key=OB4BZ-D4W3U-B7VVO-*****)

