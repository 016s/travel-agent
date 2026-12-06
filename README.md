# Voyage · 行程助理

国内旅游规划助手:三栏布局(历史行程 / 对话 / 行程草稿)的网页应用,支持黑夜与白天两种主题。**只规划中国境内的行程**(含港澳台);想去境外时,助手会说明目前只支持国内,并推荐国内去处。后端 FastAPI,前端 React + Vite + TypeScript。

## 快速上手(从克隆到跑通)

1. 克隆仓库,安装前置要求里的 conda 与 Node.js。
2. 创建后端环境:`cd backend && conda env create -f environment.yml`。
3. 配置 Key:在仓库根目录运行 `bash scripts/setup-keys.sh`,按提示申请并粘贴 DeepSeek Key、高德 Key 和天气通 MCP 地址(最后一项可以跳过,天气会退到高德天气),脚本会写入 `backend/.env`(已被 git 忽略,不会入库)。某一项没有输入时会重新追问,连续 3 次仍为空就跳过这一项(不会写入空值),结束时列出跳过的项,之后重新运行即可补上;已配置的 Key 直接按回车就保留。
4. 启动后端:`cd backend && conda activate travel-agent && uvicorn app.main:app --reload --port 8000`。
5. 启动前端(另开终端):`cd frontend && npm install && npm run dev`,打开 <http://localhost:5173>。
6. 对话试试:“想去成都玩三天”。右侧会出现行程草稿,每天带天气预报(出发日期在未来 15 天内),景点和路程耗时来自高德。
7. (可选)验证真实服务是否通了,见下文「冒烟测试」。

外部服务都是可选的,缺哪个就少哪项能力,应用仍可使用:

- **没有高德 Key:** 不提供地图工具,行程按模型知识规划,条目都标"无实时地图数据";天气只能靠天气通。
- **没有 `WEATHER_MCP_URL`:** 天气用高德天气,只能查今天起 4 天。
- **两个都没有:** 不提供天气工具,行程里没有天气预报。

天气来源:配置了 `WEATHER_MCP_URL` 时用天气通 MCP(中国境内含港澳台,最多未来 15 天),它失败时用高德天气兜底(今天起 4 天)。两者都只覆盖国内。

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
python -m smoke.amap         # 需要 AMAP_API_KEY
```

后端依赖只在 `backend/environment.yml` 中维护。新增或修改依赖后,执行 `conda env update -f environment.yml --prune`。pytest 配置在 `backend/pytest.ini`。

### 后端架构

对话由一个 [LangGraph](https://langchain-ai.github.io/langgraph/) 状态图驱动(`backend/app/agent.py`):`model` 节点调用聊天模型,模型要调用工具就进入 `tools` 节点,执行完把结果回传给模型,直到模型给出最终回复。查询类工具(天气、景点、路线)最多用 6 轮,之后只允许提交行程。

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
- 会话历史仍由前端每轮完整发送、由 `ConversationStore` 保存,没有用 LangGraph 的 checkpointer。取舍见 [ADR-0002](docs/adr/0002-langgraph-agent-runtime.md)。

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

## 环境变量

只列变量名,真实值写在本地 `.env`,不要提交。

| 位置 | 变量 | 说明 |
| --- | --- | --- |
| `backend/.env` | `LLM_BASE_URL` | 模型接口地址(必填,如 `https://api.deepseek.com`) |
| `backend/.env` | `LLM_API_KEY` | 模型 API Key(必填) |
| `backend/.env` | `LLM_MODEL` | 模型名(必填,如 `deepseek-chat`) |
| `backend/.env` | `WEATHER_MCP_URL` | 天气通 MCP 服务地址(阿里云市场/百炼开通后得到的 streamableHttp 地址,带访问凭证,不要提交;修改后需重启后端) |
| `backend/.env` | `AMAP_API_KEY` | 高德地图 Key(景点、路程,以及国内城市的天气;修改后需重启后端) |
| `backend/.env` | `TRAVEL_DB_PATH` | 会话数据库路径(留空默认 `backend/data/travel.db`) |
| `frontend/.env` | `VITE_API_BASE_URL` | 后端地址,可选 |
