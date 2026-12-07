# 名称与地址匹配真实性校验API

来源：https://lbs.qq.com/service/webService/webServiceGuide/address/name_address_analy

整理依据：2026-12-07 的原文归档。保留请求、参数、返回字段、限制和示例；省略图片、页面操作按钮。返回字段表中的 `↳` 表示原表的嵌套层级。原站示例可能包含注释、省略项或占位 Key，不能一律作为可直接执行的 JSON。

## 地点名称与地址匹配真实性校验API

## 概要

本服务提供根据输入地点 **名称** 与 **地址** 进行匹配真实性验证的能力。<br> 如：<br> 中国技术交易大厦<br> 与地址：北京市海淀区北四环西路66号，为真实匹配。<br> 海龙大厦<br> 与地址：北京市海淀区北四环西路66号，为非真实匹配。<br> <br>

## 使用指南

1. 如需试用或购买，请先进行 [企业认证](https://lbs.qq.com/dev/console/user/info)，并通过 [提交工单](https://lbs.qq.com/dev/console/ticket/create?name=WebService%20API) 咨询（工单中请写明申请接口及URL、key、应用场景详细描述）。<br> 2. 本接口为WebServiceAPI的形态，是基于HTTPS/HTTP协议的数据接口，开发者可以使用任何客户端、服务器和开发语言，按照接口文档构建HTTPS请求，调用并获取计算结果（支持JSON结构），详细请参考 [WebServiceAPI入门指南](../00_接入与鉴权/01_概述.md) <br><br>

## 请求参数

### 请求URL

**请求方式：GET** 请求URL：[https://apis.map.qq.com/ws/smart_address/name_address_analy](https://apis.map.qq.com/ws/smart_address/name_address_analy)

### 请求参数

| 参数 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| name | 是 | 地点名称 | name=海龙大厦 |
| address | 是 | 地址 | address=北京市海淀区北四环西路66号 |
| key | 是 | 开发者调用服务的身份标识 ，可在控制台Key管理<br>界面自行创建，且需要开启WebServiceAPI功能。 | key=OB4BZ-D4W3U-B7VVO-4PJWW-6TKDJ-* |
| output | 否 | 返回格式：支持JSON/JSONP，默认JSON | output=json |
| callback | 否 | JSONP方式回调函数 | callback=function1 |

## 响应结果

| 名称 | 类型 | 必有 | 说明 |
| --- | --- | --- | --- |
| status | number | 是 | 状态码，0为正常，其它为异常，详细请参阅[状态码说明](../00_接入与鉴权/68_状态码说明（status）.md) |
| message | string | 是 | 状态说明 |
| request_id | string | 是 | 本次请求的唯一标识，用于问题排查 |
| result | object | 是 | 处理结果 |
| - score | number | 否 | 匹配真实性得分，取值范围： <br>-1 未知，无法判断地址真伪 <br>0~1 有验真结果，且数值越 大越可信 |

## 调用示例

**请求示例**

[https://apis.map.qq.com/ws/smart_address/name_address_analy?name=海龙大厦&address=北京市海淀区北四环西路66号&key=OB4BZ-D4W3U-B7VVO-4PJWW-*](https://apis.map.qq.com/ws/smart_address/name_address_analy?name=%E6%B5%B7%E9%BE%99%E5%A4%A7%E5%8E%A6&address=%E5%8C%97%E4%BA%AC%E5%B8%82%E6%B5%B7%E6%B7%80%E5%8C%BA%E5%8C%97%E5%9B%9B%E7%8E%AF%E8%A5%BF%E8%B7%AF66%E5%8F%B7&key=OB4BZ-D4W3U-B7VVO-4PJWW-*)

