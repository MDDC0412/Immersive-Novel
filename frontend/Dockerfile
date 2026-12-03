# 前端镜像：先构建静态产物，再交给 nginx。
# 用 npm：仓库里的 node_modules 与 package-lock.json 都是 npm 生成的，
# pnpm 在部分环境会因 esbuild 目录改名报 EPERM（见 AGENTS.md 遗留项）。
FROM node:24-alpine AS build

WORKDIR /web

COPY package.json package-lock.json ./
# ci 更快也更可复现；lock 与 package.json 不同步时退回 install
RUN npm ci --no-audit --no-fund || npm install --no-audit --no-fund

COPY . .
RUN npm run build

FROM nginx:alpine
COPY --from=build /web/dist /usr/share/nginx/html
COPY nginx.conf /etc/nginx/conf.d/default.conf
EXPOSE 80
