# 我的数据API_关联文档

来源：https://lbs.qq.com/api/consoleDoc/myData/myDataManage

整理依据：2026-12-07 的原文归档。保留请求、参数、返回字段、限制和示例；省略图片、页面操作按钮。返回字段表中的 `↳` 表示原表的嵌套层级。原站示例可能包含注释、省略项或占位 Key，不能一律作为可直接执行的 JSON。

> 这是旧导航跳转到的关联数据存储文档，不是当前 WebService 主导航的基础服务。

## 概述

“我的数据” 是为 地点云、数据可视化图层等应用提供位置数据存储、管理的基础功能模块。

“我的数据” 针对不同数据格式数据表的形式进行存储，目前包括：

1. 可视化图层 - 热力图数据（普通热力及蜂窝热力）
2. 可视化图层 - OD数据（起终点数据，用于弧线形式展现的迁移图）
3. 地点云数据

提供数据管理API，实现与您的系统进行对接，现支持：

1. 对热力数据、弧线数据进行管理（见下文）
2. 地点云数据：请继续使用 [地点云 - 存储API](https://lbs.qq.com/service/placeCloud/placeCloudGuide/cloudDataManage) <br>

**注意：mydata相关接口，目前不支持设置白名单与签名校验。**

## 数据表 - 创建/修改/删除

目前创建、修改、删除数据表暂不提供API，但您可在控制台 &gt; 数据管理 &gt; [我的数据](https://lbs.qq.com/dev/console/dataManage/myData) 中，对数据表进行操作，另外在可视化图层上传数据时可自动建表。

## 数据表 - 查询

查询指定key具备访问权限的数据表信息

### 请求URL

请求方式：GET<br> URL：[https://apis.map.qq.com/mydata/table/list](https://apis.map.qq.com/mydata/table/list)

### 请求参数

| 名称 | 必填 | 说明 | 示例 |
| --- | --- | --- | --- |
| key | 是 | 开发密钥（Key） | key=OB4BZ-D4W3U-*** |
| table_id | 否 | 指定table_id筛选，缺省则不限制 | table_id=5d3581dc6… |
| table_type | 否 | 按数据表类型筛选，缺省则不限制<br>取值：1：地点云数据，2：热力数据，3：起终点OD数据 | table_type=1 |
| page_index | 否 | 页码，默认1 | page_index=1 |
| page_size | 否 | 每页条数（数据表个数）取值范围10-50，默认10 | page_size=10 |
| output | 否 | 返回格式：支持JSON/JSONP，默认JSON | output=jsonp |
| callback | 否 | JSONP方式回调函数 | callback=cb_function |

### 响应结果 - 热力数据表

```javascript
{
    "status": 0,        //状态码，0为成功，非0为请求失败（详细信息请参看message）
    "message": "成功",   //对请求结果的描述信息
    "result": {
        "count": 10,     //查询到的数据表总数
        "tables": [     //查询到的有权访问的表及其结构
            {
                "table_id": "5d3581dc6ce89813ed0b2cbd",  //表ID（table_id）
                "table_name": "城市热力统计",   //表名
                "data_count": 51246,          //表中数据量
                "create_time": 1563787740,   //表创建时间
                "update_time": 1563789253,   //表修改时间
                "use_for":[
                    {
                        "service":"DATA_LAYER",  //可视化图层
                        "layer_id":"123456" //图层id
                    }
                ]
            }
        ]
    }
}
```

### 响应结果 - OD数据表

```javascript
{
    "status": 0,        //状态码，0为成功，非0为请求失败（详细信息请参看message）
    "message": "成功",  //对请求结果的描述信息
    "result": {
        "count": 10,     //查询到的数据表总数
        "tables": [     //查询到的有权访问的表及其结构
            {
                "table_id": "5d3581dc6ce89813ed0b2cbd",  //表ID（table_id）
                "table_name": "迁徙图",   //表名
                "data_count": 12345,         //表中数据量
                "create_time": 1563787740,   //表创建时间
                "update_time": 1563789253,   //表修改时间
                "use_for":[
                    {
                        "service":"DATA_LAYER",  //可视化图层
                        "layer_id":"123456" //图层id
                    }
                ]
            }
        ]
    }
}
```

### 响应结果 - 地点云数据表

```javascript
{
    "status": 0,        //状态码，0为成功，非0为请求失败（详细信息请参看message）
    "message": "成功",  //对请求结果的描述信息
    "result": {
        "count": 10,     //查询到的数据表总数
        "tables": [     //查询到的有权访问的表及其结构
            {
                "create_time": 1563787740,  //表创建时间
                "data_count": 4,            //表中数据量
                "table_id": "5d3581dc6ce89813ed0b2cbd",  //表ID（table_id）
                "table_name": "营业网点",   //表名
                "unique_ud_id": 1,          //启用ud_id唯一性约束
                "update_time": 1563789253,  //表修改时间
                "x": {           //自定义字段
                    "price": {    //字段price的定义
                        "comment": "人均消费",      //字段注释（用于备忘）
                        "create_time": 1563789253,  //字段创建时间
                        "default": 0,      //默认值
                        "is_index": 0,     //是否为云搜索筛选排序字段（数值型）
                        "type": string,    //字段类型为数值
                        "update_time": 1563789253   //字段更新时间
                    }
                }
            }
        ]
    }
}
```

## 数据操作 - 添加/更新

### 请求URL

请求方式：POST <br> 请求内容类型：content-type:application/json <br> URL：[https://apis.map.qq.com/mydata/data/create](https://apis.map.qq.com/mydata/data/create)

**注：**若要进行全表覆盖的数据大于1000条，可第一次发送数据时action_type设置全表覆盖，发送前1000条上来，之后的数据action_type调整为追加，将后续全部数据追加到表中

### 请求参数

注：地点云数据管理，请使用[地点云存储API](https://lbs.qq.com/service/placeCloud/placeCloudGuide/cloudDataManage)（本套API暂不支持地点云）

**示例说明1：弧线图数据（OD数据）格式**

```javascript
{
    "key":"OB4BZ-D4W3U-***",    //开发密钥（Key），注意使用的key必须有对指定表的写入权限
    "table_id":"xxxx",   //数据表ID
    "action_type":1,  //操作类型：1追加数据[默认]，2全表覆盖
    "data":[
        //起点纬度，起点经度，终点纬度，终点经度，权重值
        [39.90469,116.40717,29.56471,106.55073,1.0],
        [39.923008,116.349335,36.590833,116.982422,1.0],
       //其它省略
    ]
}
```

**示例说明2：热力数据格式**

```javascript
{
    "key":"OB4BZ-D4W3U-***",    //开发密钥（Key），注意使用的key必须有对指定表的写入权限
    "table_id":"xxxx",   //数据表ID
    "action_type":1,     //操作类型：1追加数据[默认]，2全表覆盖
    "data":[
        //纬度，经度，权重值
        [39.9865,116.2769,1.0],
        [39.9876,116.2648,1.0],
       //其它省略
    ]
}
```

### 响应结果

```javascript
{
    "status": 0,         //状态码，0为成功，非0为请求失败
    "message": "ok",     //状态说明
    "request_id": "9c5ee6598d2942d9d6f764b583c04a",     //本次请求的唯一标识，由系统自动生成，用于追查结果有异常时使用
    "result": {
        "count": 2,    //创建成功的数据数量
        "failure": [    //创建失败的数据数组
            {
                "status": 3421,     //状态码
                "message": "数据参数data格式错误",   //状态说明
                "row_idx": 2    //数据索引
            }
        ],
        "success": [     //创建成功的数据数组
            {
                "id": "617bb9a65329ab68b252efc9",    //数据id
                "row_idx": 0     //数据索引
            },
            {
                "id": "617bb9a65329ab68b252efca", 
                "row_idx": 1
            }
          //其他省略
        ]
    }
}
```

