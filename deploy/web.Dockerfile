# 前端镜像:先构建静态文件,再交给 nginx(同时把 /api 转给后端)。构建上下文是仓库根目录。
ARG NODE_IMAGE=node:24-alpine
ARG NGINX_IMAGE=nginxinc/nginx-unprivileged:alpine

FROM ${NODE_IMAGE} AS build
# 同 PyPI:国内默认用 npmmirror,在国外构建可以改回 https://registry.npmjs.org
ARG NPM_REGISTRY=https://registry.npmmirror.com
WORKDIR /w
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund --registry "${NPM_REGISTRY}"
COPY frontend/ ./
# 留空 = 前端用和页面同一个域名访问后端,不需要配跨域(nginx 把 /api 转过去)
ENV VITE_API_BASE_URL=""
RUN npm run build

# unprivileged 版本不用 root 跑,监听 8080
FROM ${NGINX_IMAGE}
COPY deploy/nginx.conf /etc/nginx/conf.d/default.conf
COPY --from=build /w/dist /usr/share/nginx/html
EXPOSE 8080
