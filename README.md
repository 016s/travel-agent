# 旅游规划 Agent

左侧聊天、右侧行程面板的旅游规划网页应用。后端 FastAPI,前端 React + Vite + TypeScript。

## 前置要求

- [uv](https://docs.astral.sh/uv/)(Python 依赖管理,会自动安装 Python 3.12)
- Node.js 20+ 与 npm

## 后端

```bash
cd backend
cp .env.example .env        # 然后填入真实的 Key(.env 已被 git 忽略)
uv sync                     # 安装依赖
uv run uvicorn app.main:app --reload --port 8000
```

后端启动时会自动加载 `backend/.env`(与启动目录无关);同名的系统环境变量优先于 `.env`。

不使用 uv 时,也可以用 conda 的 Python 3.12 环境运行(需自行安装 `fastapi`、`uvicorn[standard]`、`httpx`、`python-dotenv`):

```bash
cd backend
conda activate <环境名>
uvicorn app.main:app --reload --port 8000
```

验证:访问 <http://localhost:8000/api/health>,应返回 `{"status":"ok"}`。

运行测试:

```bash
cd backend
uv run pytest
```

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
| `backend/.env` | `LLM_BASE_URL` | 模型接口地址(默认 DeepSeek) |
| `backend/.env` | `LLM_API_KEY` | 模型 API Key |
| `backend/.env` | `LLM_MODEL` | 模型名 |
| `backend/.env` | `AMAP_API_KEY` | 高德地图 Key |
| `frontend/.env` | `VITE_API_BASE_URL` | 后端地址,可选 |
