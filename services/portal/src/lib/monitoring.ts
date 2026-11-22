/** Prometheus 查询客户端(§15-② 运营看板:按能力切面的实时监控,门户原生)。
 *  服务端使用:dev 走 CAP_PROMETHEUS_URL(localhost:9095 port-forward),
 *  集群走 CAP_PROMETHEUS_INTERNAL(kps-kube-prometheus-stack-prometheus:9090)。
 *  Grafana 保持 vanilla 供运维深潜;产品内的运营看板 = 门户页面,不依赖外部 UI。 */

const INTERNAL =
  process.env.CAP_PROMETHEUS_INTERNAL ??
  "http://kps-kube-prometheus-stack-prometheus.cap-observability:9090";
const PUBLIC_URL = process.env.CAP_PROMETHEUS_URL ?? "http://localhost:9095";

const BASE = typeof window === "undefined" ? INTERNAL : PUBLIC_URL;

export interface InstantSample {
  metric: Record<string, string>;
  value: [number, string];
}

export interface RangeSample {
  metric: Record<string, string>;
  values: [number, string][];
}

async function promQuery<T>(endpoint: string, params: Record<string, string>): Promise<T> {
  // Prometheus HTTP API 信封:{status, data:{result, resultType}} —— 本函数解包到 result
  const qs = new URLSearchParams(params).toString();
  const res = await fetch(`${BASE}${endpoint}?${qs}`, { cache: "no-store" });
  if (!res.ok) throw new Error(`prometheus ${res.status}`);
  const body = (await res.json()) as { status: string; data: { result: T } };
  if (body.status !== "success") throw new Error("prometheus query failed");
  return body.data.result;
}

/** 即时查询(当前值)。失败/超时由调用方降级(监控数据缺失不阻塞页面)。
 *  NaN 样本(0/0 除零)被过滤 —— 无 5xx 流量时错误率查询返回 NaN,调用方视为无数据。 */
export function queryInstant(query: string): Promise<InstantSample[]> {
  return promQuery<InstantSample[]>("/api/v1/query", { query }).then((result) =>
    result.filter((s) => Number(s.value[1]) === Number(s.value[1])),  // NaN 过滤
  );
}

/** 区间查询(1h 走势,60 点)。 */
export function queryRange(query: string, hours = 1, stepSeconds = 60): Promise<RangeSample[]> {
  const end = Math.floor(Date.now() / 1000);
  return promQuery<RangeSample[]>("/api/v1/query_range", {
    query,
    start: String(end - hours * 3600),
    end: String(end),
    step: String(stepSeconds),
  });
}

// ---- 按能力切面的标准查询(与网关/内核指标标签严格对应,见 deploy/42+71) ----

/** 每能力 5m 平均 QPS(网关路由切面,matched_uri 含能力 slug) */
export const QPS_BY_URI = "sum(rate(apisix_http_status[5m])) by (matched_uri)";

/** 每能力 5m 错误率(5xx 占比) */
export const ERROR_RATE_BY_URI =
  'sum(rate(apisix_http_status{code=~"5.."}[5m])) by (matched_uri) / sum(rate(apisix_http_status[5m])) by (matched_uri)';

/** 每能力 5m P99 延迟(能力内核直方图,service_name=能力 slug) */
export const P99_BY_SERVICE =
  'histogram_quantile(0.99, sum(rate(bentoml_service_request_duration_seconds_bucket[5m])) by (le, service_name))';

/** 从 matched_uri 提取能力 slug:/api/<slug>/* → slug;其他(/ 等)返回 null */
export function slugFromUri(uri: string | undefined): string | null {
  if (!uri) return null;
  const m = uri.match(/^\/api\/([a-z0-9-]+)\/\*/);
  return m ? m[1] : null;
}
