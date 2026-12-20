# Voyage · 行程助理

国内旅游规划助手:三栏布局(历史行程 / 对话 / 行程草稿)的网页应用,固定使用黑夜配色。**只规划中国境内的行程**(含港澳台);想去境外时,助手会说明目前只支持国内,并推荐国内去处。同时它也是一个通用 AI 助手:旅游以外的问题(查资料、新闻、新品、写作、翻译等)也会回答,需要最新信息时联网搜索(见 [ADR-0007](docs/adr/0007-general-purpose-assistant.md))。后端 FastAPI,前端 React + Vite + TypeScript。

## 快速上手(从克隆到跑通)

1. 克隆仓库,安装前置要求里的 conda 与 Node.js。
2. 创建后端环境:`cd backend && conda env create -f environment.yml`。
3. 配置 Key:在仓库根目录运行 `bash scripts/setup-keys.sh`,按提示申请并粘贴 DeepSeek API Key、接口地址和模型名、腾讯地图 Key 和天气通 MCP 地址(最后一项可以跳过,天气会退到腾讯天气),最后是可选的美团 Token(回车跳过即可,不配就没有美团查询),脚本会写入 `backend/.env`(已被 git 忽略,不会入库)。必填项没有输入时会重新追问,连续 3 次仍为空就跳过这一项(不会写入空值),结束时列出跳过的项,之后重新运行即可补上;已配置的值直接按回车就保留。
4. 启动后端:`cd backend && conda activate travel-agent && uvicorn app.main:app --reload --port 8000`。
5. 启动前端(另开终端):`cd frontend && npm install && npm run dev`,打开 <http://localhost:5173>。
6. 对话试试:“想去成都玩三天”。右侧会出现行程草稿,每天带天气预报(出发日期在未来 15 天内),景点和路程耗时来自腾讯地图。
7. (可选)验证真实服务是否通了,见下文「冒烟测试」。

外部服务都是可选的,缺哪个就少哪项能力,应用仍可使用:

- **没有腾讯地图 Key:** 不提供地图工具,行程按模型知识规划,条目都标"无实时地图数据";天气只能靠天气通。
- **没有 `WEATHER_MCP_URL`:** 天气用腾讯天气,只能查今天起 7 天。
- **两个都没有:** 不提供天气工具,行程里没有天气预报。

天气来源:配置了 `WEATHER_MCP_URL` 时用天气通 MCP(中国境内含港澳台,最多未来 15 天),它失败时用腾讯天气兜底(今天起 7 天)。两者都只覆盖国内。

## 地图能力(腾讯地图)

地图、景点、路程和国内天气来自[腾讯位置服务 WebService API](https://lbs.qq.com/service/webService/webServiceGuide/overview)(接口说明整理在 `api-docs/腾讯地图Web服务API_Markdown/`)。Key 的申请:到[控制台](https://lbs.qq.com/dev/console/key/add)创建应用和 Key,在 Key 的设置里启用 **WebServiceAPI**,再到「配额管理 → 账户额度」给这个 Key **分配额度**(只创建 Key 不会自动有额度)。如果给 Key 开了「签名校验」,把它的 Secret Key 写进 `TENCENT_MAP_SK`。

助手能用的地图工具:

| 工具 | 用途 |
| --- | --- |
| `search_places` | 在城市里搜景点、餐厅、酒店 |
| `search_nearby` | 搜某个地点 1 公里内的餐厅、酒店、厕所、停车场等,带距离 |
| `get_route` | 两地之间步行 / 公交地铁 / 驾车 / 骑行的耗时和距离(驾车带过路费、公交带票价) |
| `get_travel_matrix` | 一次查几个地点(最多 6 个)两两之间的耗时,用来排一天的先后顺序 |
| `get_intercity_route` | 两个城市之间的火车等公共交通:车次、发到时间、票价 |
| `get_weather` | 逐日天气预报(腾讯天气,今天起 7 天;此刻的气象预警会一并提示) |
| `search_meituan` | 查美团和大众点评上的真实商家:餐厅、酒店、景点门票、打卡地点,每个商家带一个大众点评链接(需要 `MEITUAN_API_KEY`) |

个人开发者的额度很紧:**地点搜索每天 200 次**(`search_places`、`search_nearby` 共用),路线、距离矩阵、地理编码、关键词提示、天气等大多数接口每天 6000 次,**每秒并发 5**。距离矩阵按起终点的**对数**计量,并发也按对数算:个人 Key 一个请求最多算 5 对,所以多个地点会分成每个起点一个请求、中间留一秒,6 个地点大约要 7 秒。额度用完时工具会如实告诉助手,行程会按模型知识继续。跨城交通等能力个人 Key 不一定有权限,查不到时助手会改用联网搜索或请用户自己确认。台湾使用另一套坐标系,仍按"无实时地图数据"处理。

### 每天的路线图

行程面板里,有两个以上地点的那一天,天气下面有一条折叠的「路线图」。**点开才生成**,画出当天地点的带编号标记和按顺序连起来的折线;图画好后,条目名字前会出现同样的编号。解析不到坐标的地点不画、不占编号,图下会提示。

**行程一改,路线图自动跟着变**:展开着的时候,在面板里调整顺序、增删条目、改地点,地图会自动按新的顺序重画(连续改动只重画一次)。地名的坐标后端有缓存,只是调了顺序不会再花额度。

路线图有两种形态:

- **可拖动、缩放的交互地图(推荐)**:用腾讯地图 JavaScript API GL(接口说明整理在 `api-docs/腾讯地图JavaScriptGL_Markdown/`),在浏览器里加载。后端只返回坐标和编号(`POST /api/map/points`)以及怎么加载地图(`GET /api/map/config`)。路线是点到点的直线,不是真实道路;只能拖动和缩放,不能旋转、倾斜;用内置的深色样式。两种配法,二选一:
  - **代理(更安全)**:`TENCENT_MAP_JS_PROXY` 填你自己服务器上的代理地址,按腾讯手册「支持代理服务转发方式接入key」配好 Nginx,Key 留在服务器上,浏览器里完全没有。
  - **直接给 Key**:`TENCENT_MAP_JS_KEY` 填一把单独的 Key。它会出现在浏览器里,所以要在腾讯位置服务控制台给它设置**域名白名单**(本地开发填 `localhost`);JavaScript API GL 不需要勾选任何产品。不要和后端调 WebService 的那把(`TENCENT_MAP_KEY`)共用,后者始终不出后端。
  两个都配了以代理为准。写进 `backend/.env` 后需重启后端。
- **静态图(兜底)**:没配 `TENCENT_MAP_JS_PROXY` / `TENCENT_MAP_JS_KEY`,或者交互地图加载失败(脚本打不开、Key 不对或域名没加白名单等)时,后端用腾讯静态图画一张图(`POST /api/map/route`,每次重画都花一次静态图额度),前端只显示图片。需要在控制台「配额管理 → 账户额度」给**静态图**接口分配额度。

**导出 PDF 时每天也有路线图**(#25):`POST /api/export/pdf` 先由后端一天一天地取静态图(PDF 里只有图片本身,没有 Key 和图片地址),取好才排版;图按页面宽度缩放,下面写「地图数据:腾讯地图」,有图的那天条目前面的编号和图上一致。同一天内容没变用缓存,不重复花静态图额度。一次导出最多等 20 秒(`routemap.PDF_MAP_BUDGET`),超过的天数不放图;额度用完、被限流、网络错误、没配 `TENCENT_MAP_KEY`、台湾和境外,那一天不放图,整份 PDF 照常生成。导出一份 N 天的行程最多花 N 次静态图额度。

没配 `TENCENT_MAP_KEY` 时两个路线图接口(`/api/map/points`、`/api/map/route`)都返回 503,面板上说明原因,行程照常使用(导出 PDF 不受影响,只是没有路线图)。冒烟验证静态图:`python -m smoke.route_map`(会把图存下来,请人工看一眼)。

### 「了解更多」链接(美团和联网搜索)

每个条目下面可以有最多 3 个「了解更多」链接,点开是介绍这个地方的网页(大众点评、美团、携程、景区官网……)。**不放图片**,只放链接。美团给的短链接在电脑上只会唤起美团 App,所以美团来源的链接会换成**搜索链接**(点开是用 360 搜索「店名 城市 大众点评」,结果里就是大众点评的网页);购票、商品类的链接美团只能在 App 里买,去掉地址、只留名称和价格。链接由服务端校验:只认助手本轮用 `search_meituan` 或联网搜索真的搜到过的,编的会被丢掉;用户改了条目的地点,旧链接跟着清掉。导出的 Markdown 和 PDF 里也有(PDF 会同时印出网址)。取舍见 [ADR-0009](docs/adr/0009-meituan-and-place-links.md)。

美团用的是它的 Skill 接口(说明整理在 `api-docs/美团Skill_12_Markdown/`):问一句自然语言,返回带大众点评链接的回答。Token 在[美团开发者中心](https://developer.meituan.com/zh/v2/dev/token)申请(需要入驻个人开发者),写进 `backend/.env` 的 `MEITUAN_API_KEY`,不要提交。只做只读查询,不订酒店机票。**只覆盖中国境内**;一次查询要十几秒。没配 Key 时没有 `search_meituan`,链接只来自联网搜索。验证:`python -m smoke.meituan`。

## 前置要求

- [conda](https://docs.conda.io/)(Miniconda 即可),后端使用名为 `travel-agent` 的 Python 3.12 环境
- Node.js 20+ 与 npm

## 后端

首次使用,创建 conda 环境并安装依赖:

```bash
cd backend
conda env create -f environment.yml    # 创建 travel-agent 环境并安装全部依赖
```

Key 写在 `backend/.env`(已被 git 忽略,切勿提交)。推荐用 `bash scripts/setup-keys.sh` 引导生成,也可以手动新建该文件,变量说明见文末「环境变量」。

启动:

```bash
cd backend
conda activate travel-agent
uvicorn app.main:app --reload --port 8000
```

后端启动时会自动加载 `backend/.env`(与启动目录无关);同名的系统环境变量优先于 `.env`。

验证:访问 <http://localhost:8000/api/health>,应返回 `{"status":"ok"}`。

运行测试:

```bash
cd backend
conda activate travel-agent
pytest
```

### 冒烟测试

默认的 `pytest` 只跑带模拟数据的测试,不会访问真实服务。要验证真实调用,在 `backend/` 下手动运行(缺少 Key 时脚本会提示并跳过):

```bash
python -m smoke.deepseek     # 需要 LLM_API_KEY
python -m smoke.weather_mcp  # 需要 WEATHER_MCP_URL
python -m smoke.tencent_map  # 需要 TENCENT_MAP_KEY(也会人工检查周边搜索、耗时矩阵、跨城交通)
python -m smoke.meituan      # 需要 MEITUAN_API_KEY(三次真实查询,每次十几秒)
```

后端依赖只在 `backend/environment.yml` 中维护。新增或修改依赖后,执行 `conda env update -f environment.yml --prune`。pytest 配置在 `backend/pytest.ini`。

### 后端架构

对话由一个 [LangGraph](https://langchain-ai.github.io/langgraph/) 状态图驱动(`backend/app/agent.py`):`model` 节点调用聊天模型,模型要调用工具就进入 `tools` 节点,执行完把结果回传给模型,直到模型给出最终回复。查询类工具(天气、景点、周边、路线、耗时矩阵、跨城交通、联网搜索)最多用 6 轮,之后只允许提交行程。

```mermaid
graph TD;
    start([start]) --> model(model);
    model -.有工具调用.-> tools(tools);
    model -.没有.-> stop([end]);
    tools -.-> model;
    tools -.轮数用完.-> stop;
```

- 模型:`app/llm/model.py` 的 `build_chat_model`,用 LangChain 的 `ChatDeepSeek`(只接 DeepSeek);传输、工具调用分片、错误类型交给 `langchain-deepseek`。取舍见 [ADR-0004](docs/adr/0004-chatdeepseek-model-layer.md)。
- 工具的执行逻辑在 `app/tools.py`;提交行程时,每天的天气和路程耗时由服务端按本轮查到的数据填写或校验,不信任模型转抄。
- 每个条目上有一个「路程」框(`travel`):从这个条目到当天下一个条目,写明起点、终点、交通方式和耗时。每天的条目严格按上午、下午、晚上排序。用户可以手填路程,服务端把它锁住,助手改不了;条目被拖走后路程对不上,没手填过的助手直接重新查,手填过的助手要先问用户、每一轮都提醒。取舍见 [ADR-0008](docs/adr/0008-travel-legs.md)。
- 会话历史仍由前端每轮完整发送、由 `ConversationStore` 保存,没有用 LangGraph 的 checkpointer。取舍见 [ADR-0002](docs/adr/0002-langgraph-agent-runtime.md)。

#### 用 LangGraph Studio 可视化调试

仓库根目录的 `langgraph.json` 把图交给 [LangGraph Studio](https://langchain-ai.github.io/langgraph/concepts/langgraph_studio/):可以看图的结构、单步执行、查看每个节点前后的状态。

```bash
pip install "langgraph-cli[inmem]"   # 已记在 backend/environment.yml 里,用 conda env update 也行
langgraph dev                        # 在仓库根目录运行,地址 http://127.0.0.1:2024
```

入口是 `backend/studio.py`:它按 `backend/.env` 造出模型、地图、天气、联网搜索(和聊天接口用的是同一批,额度也是同一份),所以 Studio 里的每一次运行都会真的调用模型和地图接口。和线上聊天不同的是:没有偏好笔记(它属于某个保存的会话);输入是图的状态(`messages`、`itinerary`、`sync`、`changes` 等),不是聊天接口的请求体。LangSmith 追踪在 `langgraph.json` 里显式关闭,对话内容不会发往第三方。`langgraph dev` 运行时产生的本地数据在 `.langgraph_api/`,已被 git 忽略。

## 前端

```bash
cd frontend
npm install                 # 安装依赖
npm run dev                 # 默认 http://localhost:5173
```

页面打开后会显示「后端已连接」或「后端未连接」(需先按上文启动后端,才会显示已连接)。后端地址默认 `http://localhost:8000`,
如需修改,复制 `frontend/.env.example` 为 `frontend/.env` 并设置 `VITE_API_BASE_URL`。

其他命令:

```bash
npm test                    # 前端测试
npm run build               # 类型检查并构建
npm run lint
```

## 部署到云服务器

`docker compose up -d --build` 一条命令起前端(nginx)和后端,对外只开一个端口;公开部署自带访问口令、按浏览器隔离会话和按 IP 限流。完整步骤(买什么服务器、选什么系统镜像、装 Docker、配口令、验证、运维、安全说明)见 [docs/deploy.md](docs/deploy.md),设计取舍见 [ADR-0010](docs/adr/0010-public-deployment.md)。

## 环境变量

只列变量名,真实值写在本地 `.env`,不要提交。

| 位置 | 变量 | 说明 |
| --- | --- | --- |
| `backend/.env` | `LLM_BASE_URL` | 模型接口地址(必填,如 `https://api.deepseek.com`) |
| `backend/.env` | `LLM_API_KEY` | 模型 API Key(必填) |
| `backend/.env` | `LLM_MODEL` | 模型名(必填,如 `deepseek-chat`) |
| `backend/.env` | `WEATHER_MCP_URL` | 天气通 MCP 服务地址(阿里云市场/百炼开通后得到的 streamableHttp 地址,带访问凭证,不要提交;修改后需重启后端) |
| `backend/.env` | `TENCENT_MAP_KEY` | 腾讯地图 WebService Key(景点、周边、路程、跨城交通,以及国内城市的天气;修改后需重启后端) |
| `backend/.env` | `TENCENT_MAP_SK` | 可选。只有在腾讯位置服务控制台给这个 Key 开了「签名校验」才需要,填它的 Secret Key,不要提交 |
| `backend/.env` | `MEITUAN_API_KEY` | 可选。美团旅行助手的 Token(开发者中心申请),用来查餐厅、酒店、景点门票和大众点评链接;只在后端,不要提交 |
| `backend/.env` | `TENCENT_MAP_JS_PROXY` | 可选。浏览器里可拖动路线图用的代理地址(腾讯手册的代理方案,Key 不进浏览器,最安全)。两个都没配就用静态图 |
| `backend/.env` | `TENCENT_MAP_JS_KEY` | 可选。浏览器里可拖动路线图用的 Key(会发给浏览器,要在控制台设置域名白名单,不要和 `TENCENT_MAP_KEY` 共用;配了 `TENCENT_MAP_JS_PROXY` 时不再使用)。没配就用静态图 |
| `backend/.env` | `TRAVEL_DB_PATH` | 会话数据库路径(留空默认 `backend/data/travel.db`) |
| `backend/.env` | `ACCESS_CODE` | 可选。访问口令,配了就进入「公开部署模式」:所有接口要口令、会话按浏览器隔离、按 IP 限流(见 `docs/deploy.md`、ADR-0010)。没配时什么都不拦,本机开发照旧。至少 8 位 |
| `backend/.env` | `LIMIT_CHAT_PER_MINUTE` / `LIMIT_CHAT_PER_DAY` / `LIMIT_CHAT_PER_DAY_TOTAL` | 可选。公开部署时每个 IP 每分钟 / 每天的聊天次数,和全站每天的总数(默认 8 / 80 / 400) |
| `backend/.env` | `CORS_ORIGINS` | 可选。前后端分开部署时额外允许的前端地址,逗号分隔;用 docker-compose 部署(同一个域名)不需要 |
| `frontend/.env` | `VITE_API_BASE_URL` | 后端地址,可选。不设用 `http://localhost:8000`;设成空表示和页面同一个域名(docker-compose 部署就是这样) |
