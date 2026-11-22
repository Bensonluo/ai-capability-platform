import { test, expect, Page } from "@playwright/test";

/** 一条龙走查回归（§12-⑤，M3 手动走查的可重复版）：
 *  登录 → 目录（搜索筛选）→ 详情（契约）→ 订阅页建 key（明文一次显示）→
 *  Playground 试调（网关生产路径，画框）→ 新 key 直打网关 200 / 错 key 401 → 用量页渲染。
 *
 *  环境前置（config 注释）：网关 9080 / 控制面 8100 port-forward + dev server 3000。
 *  控制面已开启管理面门禁（§12-③），页面与 API 均需 admin 登录。 */

const CAP_SLUG = "cv-order-recognizer";
const CONTROL_PLANE = "http://localhost:8100";
const GATEWAY = "http://localhost:9080";
const ADMIN_PASSWORD = process.env.E2E_ADMIN_PASSWORD ?? "";
// 1×1 png —— mock 内核对任意输入返回固定 3 框
const PIXEL_PNG =
  "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==";

interface TenantTree {
  id: number;
  name: string;
  workspaces: { id: number; name: string }[];
}

/** 控制面 API 登录 → Bearer 头（供 request fixture 直调管理面） */
async function apiLogin(): Promise<string> {
  if (!ADMIN_PASSWORD) throw new Error("E2E_ADMIN_PASSWORD 未设置(测试需要管理员密码)");
  const res = await fetch(`${CONTROL_PLANE}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ password: ADMIN_PASSWORD }),
  });
  if (!res.ok) throw new Error(`control-plane login failed: HTTP ${res.status}`);
  return (await res.json()).token as string;
}

/** 门户 UI 登录（覆盖登录页流程本身） */
async function uiLogin(page: Page, next = "/catalog") {
  test.skip(!ADMIN_PASSWORD, "E2E_ADMIN_PASSWORD 未设置,跳过");
  await page.goto(`/login?next=${encodeURIComponent(next)}`);
  await page.getByLabel("管理员密码").fill(ADMIN_PASSWORD);
  await page.getByRole("button", { name: "登录" }).click();
  await page.waitForURL(next);
}

test("目录：加载 + 搜索命中 + 空态 + 清除筛选复位", async ({ page }) => {
  await uiLogin(page, "/catalog");
  await expect(page.getByRole("heading", { name: "能力目录" })).toBeVisible();
  const card = page.locator(`a[href='/catalog/${CAP_SLUG}']`);
  await expect(card).toBeVisible();
  await expect(page.getByText(/个能力/)).toBeVisible(); // 能力数随平台演进增长,不写死

  await page.getByRole("searchbox", { name: "搜索能力" }).fill("zzz-不存在的词");
  await expect(page.getByText("无匹配能力")).toBeVisible();
  await page.getByRole("button", { name: "清除筛选" }).click();
  await expect(card).toBeVisible();

  // 空态用「已下线」(当前无 deprecated 能力;doc-extractor 占据灰度中,不可再当空态样本)
  await page.getByRole("button", { name: "已下线" }).click();
  await expect(page.getByText("无匹配能力")).toBeVisible();
  await page.getByRole("button", { name: "全部状态" }).click();
  await expect(card).toBeVisible();
});

test("详情：契约 schema 字段表与版本历史渲染", async ({ page }) => {
  await uiLogin(page, `/catalog/${CAP_SLUG}`);
  await expect(page.getByRole("heading", { name: "订单小票识别", level: 1 })).toBeVisible();
  await expect(page.getByText("接口契约（OpenAPI）")).toBeVisible();
  await expect(page.getByText("请求体")).toBeVisible();
  await expect(page.getByText("image_b64")).toBeVisible();
  await expect(page.getByText("版本历史")).toBeVisible();
});

test("一条龙：建 key（明文一次）→ Playground 试调 → 新 key 直打网关 → 用量页", async ({
  page,
  request,
}) => {
  const token = await apiLogin();
  const authHeaders = { Authorization: `Bearer ${token}` };

  // 工作区 id 从控制面解析（不硬编码 spike 数据）
  const tenants = (await (
    await request.get(`${CONTROL_PLANE}/api/v1/tenants`, { headers: authHeaders })
  ).json()) as TenantTree[];
  const tenant = tenants[0];
  const workspace = tenant.workspaces[0];
  test.skip(!workspace, "无租户/工作区数据（先在管理页建）");

  // 页面代码运行前种入工作区选择（localStorage 键 cap.workspace.v1）
  await page.addInitScript(
    ([tid, wid]: number[]) => {
      localStorage.setItem("cap.workspace.v1", JSON.stringify({ tenantId: tid, workspaceId: wid }));
    },
    [tenant.id, workspace.id],
  );

  // ① 订阅页 UI 建 key，明文仅一次显示
  await uiLogin(page, "/subscriptions");
  await page.getByRole("button", { name: "新建密钥" }).click();
  await page.getByPlaceholder("如 production-key").fill("e2e-walkthrough");
  await page.locator("section[aria-label='密钥']").getByRole("button", { name: "创建", exact: true }).click();
  const banner = page.getByText("密钥明文仅此一次显示");
  await expect(banner).toBeVisible();
  // 明文条 code 有 flex-1 类；表格里的 key 前缀 code 是 text-xs 小片，不会混入
  const plaintext = (
    await page.locator("section[aria-label='密钥'] code.flex-1").innerText()
  ).trim();
  expect(plaintext).toMatch(/^cap_/);
  await page.getByRole("button", { name: "我已保存" }).click();

  // ② Playground 试调 —— 走 portal rewrite → 网关生产路径（key-auth/限流/计量）
  await page.goto(`/playground?capability=${CAP_SLUG}`);
  await page.getByLabel(/API Key/).fill(plaintext);
  await page.getByRole("button", { name: "调用" }).click();
  await expect(page.getByText("HTTP 200")).toBeVisible({ timeout: 20_000 });
  // 0.2.x 真实内核:小票样例 → 4 要素框(订单号/日期/商户/金额)
  await expect(page.getByText(/要素\/识别框叠加 · 4 个/)).toBeVisible();
  const respBody = await page.locator("pre").last().innerText();
  expect(respBody).toContain("OD");

  // ③ 新 key 直打网关 200；错 key 401
  const gwOk = await request.post(`${GATEWAY}/api/${CAP_SLUG}/predict`, {
    headers: { apikey: plaintext, "Content-Type": "application/json" },
    data: { image_b64: PIXEL_PNG, locale: "zh-CN" },
  });
  expect(gwOk.status()).toBe(200);
  const boxes = (await gwOk.json()).boxes;
  expect(Array.isArray(boxes)).toBe(true);

  const gwBad = await request.post(`${GATEWAY}/api/${CAP_SLUG}/predict`, {
    headers: { apikey: "cap_e2e_invalid_key", "Content-Type": "application/json" },
    data: { image_b64: PIXEL_PNG },
  });
  expect(gwBad.status()).toBe(401);

  // ④ 用量页渲染（刚发生的调用已入库，明细表有数据行 + 花费列）
  await page.goto("/usage");
  await expect(page.getByRole("heading", { name: "用量" })).toBeVisible();
  await expect(page.locator("table tbody tr").first()).toBeVisible();
});

test("医药合规样例:doc-extractor 发票真识别(字段+画框+计量)", async ({ page, request }) => {
  await uiLogin(page, "/playground?capability=doc-extractor");
  // key 从 API 签发(复用一条龙流程的模式)
  const token = await apiLogin();
  const headers = { Authorization: `Bearer ${token}` };
  const tenants = (await (
    await request.get(`${CONTROL_PLANE}/api/v1/tenants`, { headers })
  ).json()) as TenantTree[];
  const ws = tenants[0].workspaces[0];
  const keyRes = await request.post(`${CONTROL_PLANE}/api/v1/keys`, {
    headers,
    data: { workspace_id: ws.id, name: "doc-extractor-e2e" },
  });
  const plaintext = (await keyRes.json()).plaintext as string;

  await page.getByLabel(/API Key/).fill(plaintext);
  await page.getByRole("button", { name: "调用" }).click();
  await expect(page.getByText("HTTP 200")).toBeVisible({ timeout: 30_000 });
  // 真实算法:8 要素框叠加 + 结构化字段
  await expect(page.getByText(/要素\/识别框叠加 · 8 个/)).toBeVisible();
  const body = await page.locator("pre").last().innerText();
  expect(body).toContain('"doc_type":"invoice"');
  expect(body).toContain("invoice_no");
  expect(body).toContain("total_amount");
});
