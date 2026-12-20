# 部署到云服务器(公开演示站)

目标:把项目放到一台国内云服务器上,面试时发一个网址 + 一个口令,面试官点开就能试。设计取舍见 [ADR-0010](adr/0010-public-deployment.md)。

```
面试官的浏览器 ──(口令 + 浏览器标识)──▶ 服务器 80 端口
                                         │ nginx(web 容器):页面直接给,/api 转给后端,粗限流
                                         ▼
                                       backend 容器(FastAPI,不对外):口令校验、会话隔离、按 IP 限流
                                         ├─ SQLite(数据卷 travel-data)
                                         └─ DeepSeek / 天气通 / 腾讯地图 / 美团(密钥只在这个容器里)
```

## 1. 买服务器

| 项 | 选择 |
| --- | --- |
| **系统镜像** | **Ubuntu Server 22.04 LTS 或 24.04 LTS,64 位(x86_64)**,选纯系统镜像。不要选 Windows Server、宝塔等面板类应用镜像、CentOS(已停止维护) |
| 配置 | 2 核 2 GB 内存、40 GB 系统盘就够(后端限制了 1 GB 内存);带宽 3 Mbps 以上,聊天是文字流,页面静态文件很小 |
| 地域 | 面试官在国内就选国内。**没有备案的域名不能指向国内服务器,用 IP 访问不受影响**;如果你想要域名和 HTTPS 又不想备案,可以考虑香港节点(访问 Docker Hub、GitHub 也更顺畅,国内访问延迟一般可接受) |
| 登录方式 | 创建时选 **SSH 密钥**,不要用密码登录 |
| 安全组 / 防火墙 | 只放行 **22(SSH,最好限制成你自己的 IP)和 80(网页)**。**不要放行 8000**:后端必须只能经过 nginx 访问,否则按 IP 限流可以被绕过 |
| 费用提醒 | 个人活动期的新用户价通常很便宜,但续费价高;面试季结束可以直接释放实例 |

## 2. 服务器上装 Docker

用 SSH 登录后(`ssh -i 你的密钥 ubuntu@服务器IP`,用户名以云厂商给的为准):

```bash
# 官方脚本;国内服务器可以加 --mirror Aliyun 走阿里云的源
curl -fsSL https://get.docker.com | sudo sh -s -- --mirror Aliyun
sudo usermod -aG docker $USER   # 退出再重新登录一次才生效
docker compose version          # 能显示版本就装好了
```

**拉不动基础镜像(`python:3.12-slim` 等)时**:Docker Hub 在国内常常不通。到云厂商控制台找「容器镜像服务 → 镜像加速器」,把给你的地址写进 `/etc/docker/daemon.json` 并 `sudo systemctl restart docker`:

```json
{ "registry-mirrors": ["https://你的加速器地址"] }
```

或者不用加速器,构建时指定可访问的镜像仓库前缀:`PYTHON_IMAGE=<前缀>/python:3.12-slim NODE_IMAGE=<前缀>/node:24-alpine NGINX_IMAGE=<前缀>/nginxinc/nginx-unprivileged:alpine docker compose build`。

## 3. 拿代码、写配置

```bash
git clone https://github.com/016s/travel-agent.git && cd travel-agent
bash scripts/setup-keys.sh          # 交互式向导,写 backend/.env(DeepSeek 的 Key、接口地址、模型名,天气通 MCP 地址,腾讯地图 Key;美团 Token 可选)
```

向导会问 DeepSeek 的 API Key、接口地址(`LLM_BASE_URL`)和模型名(`LLM_MODEL`),以及天气通地址、腾讯地图 Key,最后是可选的美团 Token(回车跳过)。还差**访问口令**(**至少 8 位,别和任何别的密码一样**),往 `backend/.env` 末尾追加一行。追加之前先补一个换行:文件末尾没有换行时,新内容会粘到上一行的值后面,把那个 Key 弄坏,而且看起来没有任何异常:

```bash
[ -n "$(tail -c1 backend/.env)" ] && echo >> backend/.env
echo "ACCESS_CODE=$(openssl rand -base64 12 | tr -d '/+=')" >> backend/.env
grep -c '^ACCESS_CODE=' backend/.env   # 应该输出 1;口令本身用 grep ACCESS_CODE backend/.env 看,发给面试官
```

> 用 DeepSeek 官方服务时接口地址填 `https://api.deepseek.com`,模型名填 `deepseek-chat`(或控制台上开通的其他模型名)。

可选的调整(都写在 `backend/.env`):

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `LIMIT_CHAT_PER_MINUTE` | 8 | 每个 IP 每分钟最多发几轮聊天 |
| `LIMIT_CHAT_PER_DAY` | 80 | 每个 IP 每天最多几轮。**同一个公司网络出口 IP 一样,几位面试官共用这个数** |
| `LIMIT_CHAT_PER_DAY_TOTAL` | 400 | 全站每天最多几轮,用完后当天所有人都不能聊 |

行程面板里可拖动的交互地图复用 `TENCENT_MAP_KEY`(这把 Key 会出现在浏览器里)。用域名访问时在腾讯控制台给它设好域名白名单即可;用 IP 访问时若没法加白名单,页面会显示地图鉴权失败的提示,可考虑不配 Key 改用静态图(功能完整,只是不能拖动)。

`backend/.env` 不会进入镜像,也不会被提交到 Git(已在 `.gitignore`)。

## 4. 启动与验证

```bash
docker compose up -d --build     # 第一次要几分钟:下载基础镜像、装依赖、构建前端
docker compose ps                # backend 应该是 healthy,web 是 running
```

验证(把 `服务器IP` 和 `口令` 换成你的):

```bash
curl -s http://服务器IP/api/health                                   # {"status":"ok"}
curl -s -o /dev/null -w "%{http_code}\n" http://服务器IP/api/conversations   # 401:没有口令被拦住
curl -s -H "X-Access-Code: 口令" -H "X-Client-Id: $(openssl rand -hex 16)" http://服务器IP/api/conversations   # []
```

再用浏览器打开 `http://服务器IP`:应该先看到口令页,输入后进入正常界面;发一句话,回复应该是一个字一个字出来的(不是等很久后一次性出现)。

**backend 起不来**:`docker compose logs backend`。如果提示「必须配置 ACCESS_CODE」或「太短」,这是故意的,按提示补上口令再 `docker compose up -d`。

## 5. 发给面试官

- 网址:`http://服务器IP`;口令:你设置的 `ACCESS_CODE`。
- 告诉对方:这是演示站,每人每天有使用次数限制;他们的行程只有自己的浏览器能看到。
- **没有 HTTPS 时口令是明文传输的**(见下面「安全说明」),所以口令要用专门为这件事生成的,面试结束后改掉。
- 万一现场网络或额度出问题,准备一段演示录屏兜底。

## 6. 日常运维

```bash
docker compose logs -f backend              # 看后端日志:访问记录、错误、联网搜索结果数、来源被改成「未确认」的原因。不含 Key,但有搜索词和地名
docker compose logs -t --since 30m backend | grep -E "联网搜索|没有有效来源|POST /api/chat"   # 带时间,按时间对应是哪一次对话
docker compose logs -f web                  # nginx 访问日志
git pull && docker compose up -d --build    # 更新到新版本(会话数据在数据卷里,不会丢)
docker compose up -d backend                # 改了 backend/.env 之后用它(限流计数也会清零)。注意:`restart` 不会重新读 .env,改了也不生效
docker compose down                         # 停止(数据保留);加 -v 会连数据库一起删掉
```

**换口令**:改 `backend/.env` 里的 `ACCESS_CODE`,`docker compose up -d` 重启后端。已经在用的人下次请求会收到 401,界面自动弹出口令页。

**备份数据库**(可选):

```bash
docker run --rm -v travel-agent_travel-data:/data -v "$PWD":/backup alpine cp /data/travel.db /backup/travel.db.bak
```

## 7. 安全说明:保护了什么,没保护什么

已经做到的:

- 没有口令的请求一律 401;口令输错 10 次锁 10 分钟;口令太短或没配,后端拒绝启动。
- 每个浏览器只能看到自己的行程和偏好笔记;别人的会话和不存在的一样回 404。
- 按 IP 限制聊天、导出 PDF、路线图的次数,聊天另有全站每天总数,额度不会被一个人刷光。
- 所有密钥只在后端容器的环境变量里,不进镜像、不进 Git、不发给浏览器;日志里对 Key 脱敏;LangSmith 追踪在 compose 里强制关闭(优先于 `backend/.env`,本机调试开着它也不会带到线上),对话内容不会发给第三方。
- 容器用非 root、只读文件系统、去掉全部特权运行;后端端口不对外。

**没有解决的**(需要你知道):

- **HTTP 明文**:没有域名和证书时,口令和聊天内容在网络上不加密,在公共 WiFi 等能被监听的网络里会被看到。口令只防路人和爬虫。有域名并备案后,在 nginx 上加证书(把证书挂进 web 容器、`listen 8443 ssl`、compose 里映射 443)即可。
- **限流在内存里**:重启后清零;只能跑一个后端进程。
- **你自己的额度**:DeepSeek、联网搜索按次计费,腾讯地图个人 Key 地点搜索每天只有 200 次(用完后行程退回模型知识并如实标注)。请在两边的控制台设置余额提醒或额度上限。
- 没有做过压力测试。

## 8. 在自己电脑上预演

```bash
# 项目根目录;需要 backend/.env 里有 ACCESS_CODE
WEB_PORT=8080 docker compose up --build
# 浏览器打开 http://localhost:8080
```

## 9. 常见问题

| 现象 | 原因和处理 |
| --- | --- |
| `docker compose build` 卡在拉基础镜像 | 见第 2 节,配镜像加速器或指定镜像前缀 |
| `pip` / `npm` 下载慢或失败 | 默认已经用阿里云 PyPI 和 npmmirror;在国外构建时改回官方:`PIP_INDEX_URL=https://pypi.org/simple NPM_REGISTRY=https://registry.npmjs.org docker compose build` |
| 浏览器打不开 `http://服务器IP` | 安全组没放行 80;或服务器上的防火墙(`sudo ufw status`)拦了;`docker compose ps` 看 web 是否在运行 |
| 回复一次性出现,不是逐字 | 前面又套了别的代理(CDN、云厂商的负载均衡)在缓冲;直接用服务器 IP 访问确认 |
| 所有访客都显示 429 | 看起来像同一个 IP(IPv6 经 Docker 用户态代理会丢失来源 IP);安全组只放行 IPv4,或调大 `LIMIT_*` |
| 面试官说「请求太频繁」 | 触发了限流,等一分钟;当天次数用完要等第二天,或调大 `LIMIT_CHAT_PER_DAY` 后重启后端 |
| 口令页一直提示口令不对 | 注意首尾空格;输错太多会被锁 10 分钟(`docker compose up -d --force-recreate backend` 可立即清零) |
