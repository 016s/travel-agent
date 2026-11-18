# Voyage · 行程助理

三栏布局(历史行程 / 对话 / 行程草稿)的旅游规划网页应用,支持黑夜与白天两种主题。后端 FastAPI,前端 React + Vite + TypeScript。

## 前置要求

- [conda](https://docs.conda.io/)(Miniconda 即可),后端使用名为 `travel-agent` 的 Python 3.12 环境
- Node.js 20+ 与 npm

## 后端

首次使用,创建 conda 环境并安装依赖:

```bash
cd backend
conda env create -f environment.yml    # 创建 travel-agent 环境并安装全部依赖
```

在 `backend/` 下新建 `.env` 文件(已被 git 忽略,切勿提交),填入真实值,变量说明见文末「环境变量」。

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

后端依赖只在 `backend/environment.yml` 中维护。新增或修改依赖后,执行 `conda env update -f environment.yml --prune`。pytest 配置在 `backend/pytest.ini`。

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
| `backend/.env` | `LLM_BASE_URL` | 模型接口地址(留空默认 DeepSeek) |
| `backend/.env` | `LLM_API_KEY` | 模型 API Key(必填) |
| `backend/.env` | `LLM_MODEL` | 模型名(留空默认 deepseek-chat) |
| `backend/.env` | `AMAP_API_KEY` | 高德地图 Key |
| `backend/.env` | `TRAVEL_DB_PATH` | 会话数据库路径(留空默认 `backend/data/travel.db`) |
| `frontend/.env` | `VITE_API_BASE_URL` | 后端地址,可选 |
