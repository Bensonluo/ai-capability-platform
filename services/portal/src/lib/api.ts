/** Control-plane REST client (§5 契约). All portal pages go through here. */

export const CONTROL_PLANE_URL =
  process.env.NEXT_PUBLIC_CONTROL_PLANE_URL ?? "http://localhost:8100";

// 服务端渲染（容器内）与浏览器（外部）网络位置不同：
// SSR 走集群内地址（CAP_CONTROL_PLANE_INTERNAL，如 http://cp:8100 ClusterIP），
// 浏览器走对外入口（NEXT_PUBLIC_*，构建期烧入）。两边默认一致（本地开发）。
const SERVER_URL =
  typeof window === "undefined"
    ? (process.env.CAP_CONTROL_PLANE_INTERNAL ?? CONTROL_PLANE_URL)
    : CONTROL_PLANE_URL;

// ---- admin 会话（§12-③）：登录签发 cap_session cookie，请求附 Bearer ----

export const SESSION_COOKIE = "cap_session";

export function readSessionToken(): string {
  if (typeof document === "undefined") return "";
  const match = document.cookie.match(new RegExp(`(?:^|; )${SESSION_COOKIE}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

export function writeSessionCookie(token: string, maxAgeSeconds: number): void {
  document.cookie = `${SESSION_COOKIE}=${encodeURIComponent(token)}; max-age=${maxAgeSeconds}; path=/; SameSite=Lax`;
}

export function clearSessionCookie(): void {
  document.cookie = `${SESSION_COOKIE}=; max-age=0; path=/; SameSite=Lax`;
}

function handleUnauthorized(): void {
  // 会话过期/无效：清 cookie 回登录页（目录等公开 SSR 页不受影响）
  clearSessionCookie();
  if (typeof window !== "undefined" && window.location.pathname !== "/login") {
    window.location.assign(`/login?next=${encodeURIComponent(window.location.pathname)}`);
  }
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = readSessionToken();
  const res = await fetch(`${SERVER_URL}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...init?.headers,
    },
    cache: "no-store",
  });
  if (!res.ok) {
    if (res.status === 401 && token) handleUnauthorized();
    const text = await res.text().catch(() => "");
    throw new ApiError(res.status, text || res.statusText);
  }
  // 204 No Content（如 DELETE /keys/{id}）：空体 res.json() 会抛 SyntaxError
  if (res.status === 204) return undefined as T;
  return res.json() as Promise<T>;
}

export const api = {
  get: <T>(path: string) => request<T>(path),
  post: <T>(path: string, body?: unknown) =>
    request<T>(path, { method: "POST", body: body === undefined ? "{}" : JSON.stringify(body) }),
  patch: <T>(path: string, body: unknown) =>
    request<T>(path, { method: "PATCH", body: JSON.stringify(body) }),
  del: <T>(path: string) => request<T>(path, { method: "DELETE" }),
};

// ---- control-plane response types (mirrors app/api/* Out models) ----

export type CapabilityStatus = "dev" | "canary" | "ga" | "deprecated";

export interface CapabilitySummary {
  id: number;
  slug: string;
  display_name: string;
  category: string;
  owner_team: string;
  owner_contact: string;
  description: string;
  status: CapabilityStatus;
  pricing: Record<string, number> | null; // 计量维度 → 单价（元/单位），null = 未定价
  interaction: "sync" | "stream" | "async-job"; // 交互模式三件套(§15-⑤)
  implementation: "real" | "mock"; // 实现状态(§15 目录诚实标注)
  latest_version?: string | null;
  pool?: {
    total: number;
    healthy: number;
    zones: Record<string, { total: number; healthy: number }>;
  } | null; // 算力池摘要(脱敏,无地址)
}

export interface KeyRecord {
  id: number;
  workspace_id: number;
  key_prefix: string;
  name: string;
  scopes: Record<string, unknown>;
  status: "active" | "revoked" | "suspended";
  created_by: string;
  expires_at: string | null;
  created_at: string;
}

export interface KeyCreated extends KeyRecord {
  plaintext: string; // 仅创建时返回一次
}

// ---- 多租户：租户树（顶栏切换器数据源，GET /api/v1/tenants）----

export interface WorkspaceRef {
  id: number;
  tenant_id: number;
  name: string;
}

export interface TenantTree {
  id: number;
  name: string;
  kind: "internal" | "customer";
  contact: string;
  status: "active" | "disabled";
  workspaces: WorkspaceRef[];
}

export async function listTenants(): Promise<TenantTree[]> {
  return api.get<TenantTree[]>("/api/v1/tenants");
}

// ---- 订阅（§3.2 四级配额都挂在订阅上；GET/POST/PATCH /api/v1/subscriptions）----

export type SlaTier = "standard" | "platinum";
export type SubscriptionStatus = "active" | "expired" | "suspended";

export interface SubscriptionRecord {
  id: number;
  workspace_id: number;
  capability_id: number;
  sla_tier: SlaTier;
  quota_rpm: number;
  quota_concurrency: number;
  quota_daily: Record<string, number>;
  budget_monthly: number;
  effective_from: string | null;
  effective_to: string | null;
  status: SubscriptionStatus;
}

// ---- 用量汇总（GET /api/v1/usage/summary）----

export interface UsageSummaryRow {
  group_value: string;
  dimension: string;
  total_quantity: number;
  call_count: number;
  error_count: number;
  unit_price: number | null; // 元/单位（仅能力分组且已定价时有值）
  cost: number | null; // 元 = total_quantity × unit_price
}

export async function usageSummary(groupBy: "capability" | "tenant" | "workspace" | "dimension") {
  return api.get<UsageSummaryRow[]>(`/api/v1/usage/summary?group_by=${groupBy}`);
}

// ---- L4 月预算报告（GET /api/v1/ops/budgets；纯检查，降档为运营动作 V1 不自动）----

export interface BudgetBreachRow {
  tenant_id: number;
  month: string;
  total_quantity: number;
  budget: number;
}

export interface TenantBudgetRow {
  tenant_id: number;
  name: string;
  total_quantity: number;
  budget: number | null; // null = 不限（无正预算订阅）
  used_realtime: number | null; // 实时月用量(ingest 计数);null = 计数器不可用
}

export interface BudgetsReport {
  month: string;
  tenants_checked: number;
  breaches: BudgetBreachRow[];
  overview: TenantBudgetRow[];
}

/** 双口径对账（spike #2 产品化）：Loki 日志口径 vs reporter push 口径，按能力 */
export interface LogCheckRow {
  slug: string;
  log_count: number | null; // null = Loki 不可达/未配置
  push_count: number;
  match: boolean | null; // null = 无法对账
}

export interface LogCheckReport {
  window_minutes: number;
  loki_configured: boolean;
  rows: LogCheckRow[];
}

/** 审计日志（管理面只读；写路径 = 各 API _audit + L3 挂起） */
export interface AuditLogRow {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target_type: string;
  target_id: string;
  detail: Record<string, unknown>;
}

export interface AuditListReport {
  total: number;
  items: AuditLogRow[];
}

// §12-② 用量图表数据源（rollup 日聚合时序）
export interface UsageDailyRow {
  day: string; // YYYY-MM-DD（UTC）
  capability: string;
  total_quantity: number;
  call_count: number;
  error_count: number;
  p99_ms: number;
  cost: number; // 元（rollup cost_estimate 之和）
}

// §15-⑤ 异步任务(async-job 交互模式底座)
export interface DashboardQueueRow {
  capability_id: number | null;
  pending: number;
  running: number;
  oldest_pending_seconds: number | null;
}

export interface DashboardQueue {
  total_pending: number;
  total_running: number;
  rows: DashboardQueueRow[];
}

// GET /api/v1/dashboard/overview —— 24h 窗口聚合 + 队列 + 算力池健康
export interface DashboardCapabilityRow {
  slug: string;
  display_name: string;
  status: CapabilityStatus;
  implementation: "real" | "mock";
  interaction: "sync" | "stream" | "async-job";
  calls_window: number;
  success_rate: number | null; // 0-1，null = 窗口内无流量
  p50_ms: number | null;
  p95_ms: number | null;
  queue_pending: number;
  queue_running: number;
  backends_total: number;
  backends_healthy: number;
}

export interface DashboardOverview {
  window_hours: number;
  capabilities: DashboardCapabilityRow[];
  queue: DashboardQueue;
}

export interface AsyncJob {
  id: number;
  job_type: string;
  status: "pending" | "running" | "completed" | "failed";
  progress: number;
  payload: Record<string, unknown>;
  result: Record<string, unknown> | null;
  error: string | null;
  created_by: string;
  created_at: string;
  finished_at: string | null;
  attempts: number;
  max_attempts: number;
  backend_id: number | null;
  capability_id: number | null;
  api_key_prefix: string | null;
  idempotency_key: string | null;
}
