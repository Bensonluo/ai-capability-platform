import { defineConfig } from "@playwright/test";

/** 一条龙走查回归（§12-⑤）：复用本地开发链路 ——
 *  portal dev :3000（rewrite /api/gateway/* → APISIX :9080）+ 控制面 :8100（k8s port-forward）。
 *  前置：kubectl -n cap-platform port-forward svc/apisix-gateway 9080:80
 *        kubectl -n cap-platform port-forward svc/control-plane 8100:8100
 *  dev server 已起则复用；否则自动拉起（带正确 env）。 */

export default defineConfig({
  testDir: "./e2e",
  timeout: 60_000,
  expect: { timeout: 10_000 },
  // 共享同一 dev 库（建 key 写 DB），单 worker 串行保确定性
  workers: 1,
  retries: 0,
  use: {
    baseURL: "http://localhost:3000",
    actionTimeout: 10_000,
    navigationTimeout: 20_000,
    trace: "retain-on-failure",
  },
  webServer: {
    command: "npm run dev",
    url: "http://localhost:3000",
    reuseExistingServer: true,
    timeout: 120_000,
    env: {
      NEXT_PUBLIC_CONTROL_PLANE_URL: "http://localhost:8100",
      CAP_GATEWAY_URL: "http://localhost:9080",
    },
  },
});
