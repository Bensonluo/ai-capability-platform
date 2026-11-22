import type { NextConfig } from "next";

// 网关地址（APISIX）。portal 同机房部署时用集群内地址。
const GATEWAY_URL = process.env.CAP_GATEWAY_URL ?? "http://localhost:9080";

const nextConfig: NextConfig = {
  // Docker 镜像用 standalone 产物（§9 portal 容器只带 .next/standalone）
  output: "standalone",
  async rewrites() {
    // playground 在线调用走网关生产路径（key-auth + 限流 + 计量），
    // rewrite 代理避免浏览器 CORS，且不暴露网关地址给前端。
    return [
      {
        source: "/api/gateway/:path*",
        destination: `${GATEWAY_URL}/api/:path*`,
      },
    ];
  },
};

export default nextConfig;
