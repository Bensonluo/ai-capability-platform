# syntax=docker/dockerfile:1
# Portal 镜像：npm ci(npmmirror) → next build → standalone 运行层
# NEXT_PUBLIC_* 是构建期变量：目录页连哪个控制面在 build 时烧进前端

FROM node:22-alpine AS builder
ENV npm_config_registry=https://registry.npmmirror.com
WORKDIR /app
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
ARG NEXT_PUBLIC_CONTROL_PLANE_URL=http://localhost:8100
ENV NEXT_PUBLIC_CONTROL_PLANE_URL=$NEXT_PUBLIC_CONTROL_PLANE_URL
RUN npm run build

FROM node:22-alpine
WORKDIR /app
ENV NODE_ENV=production \
    PORT=8200 \
    HOSTNAME=0.0.0.0
COPY --from=builder /app/.next/standalone ./
COPY --from=builder /app/.next/static ./.next/static
EXPOSE 8200
CMD ["node", "server.js"]
