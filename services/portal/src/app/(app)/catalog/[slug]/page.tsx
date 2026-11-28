import Link from "next/link";
import { api, type CapabilitySummary } from "@/lib/api";
import { statusBadgeClass, statusLabel } from "@/lib/capability-status";
import CapabilityStats from "@/components/CapabilityStats";
import QuickstartTabs from "@/components/QuickstartTabs";

export const dynamic = "force-dynamic";

interface VersionRow {
  id: number;
  version: string;
  status: string;
  git_sha: string;
  created_at: string;
}

type Schema = Record<string, unknown> | undefined;

/** 从 OpenAPI 契约里解出请求/响应 schema（$ref → components.schemas） */
function extractSchemas(contract: Record<string, unknown>): { req?: Schema; res?: Schema } {
  const paths = contract.paths as Record<string, Record<string, unknown>> | undefined;
  const components = contract.components as { schemas?: Record<string, Schema> } | undefined;
  let post: Record<string, unknown> | undefined;
  for (const ops of Object.values(paths ?? {})) {
    if (ops.post) {
      post = ops.post as Record<string, unknown>;
      break;
    }
  }
  const deref = (schema: Schema): Schema => {
    const ref = (schema as { $ref?: string } | undefined)?.$ref;
    if (!ref) return schema;
    const name = ref.split("/").pop();
    return components?.schemas?.[name as string];
  };
  const body = post as
    | { requestBody?: { content?: Record<string, { schema?: Schema }> } }
    | undefined;
  const responses = post as
    | Record<string, { content?: Record<string, { schema?: Schema }> }>
    | undefined;
  const req = deref(body?.requestBody?.content?.["application/json"]?.schema);
  const res = deref(
    responses?.["200"]?.content?.["application/json"]?.schema ??
      responses?.["default"]?.content?.["application/json"]?.schema,
  );
  return { req, res };
}

function SchemaTable({ title, schema }: { title: string; schema?: Schema }) {
  if (!schema) return null;
  const props = schema.properties as Record<string, Record<string, unknown>> | undefined;
  const required = (schema.required as string[]) ?? [];
  return (
    <div>
      <p className="text-sm font-medium text-ink">{title}</p>
      {props ? (
        <div className="overflow-x-auto mt-2">
          <table className="w-full min-w-[480px] text-left text-sm">
            <thead className="border-b border-rule text-xs text-fog-400">
              <tr>
                <th className="py-1.5">字段</th>
                <th>类型</th>
                <th>必填</th>
                <th>说明</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(props).map(([name, p]) => (
                <tr key={name} className="border-b border-rule">
                  <td className="py-2 font-mono text-xs text-ink">{name}</td>
                  <td className="font-mono text-xs text-fog-600">
                    {String(p.type ?? (p.$ref ? "ref" : "—"))}
                  </td>
                  <td>{required.includes(name) ? <span className="text-amber-700">必填</span> : "可选"}</td>
                  <td className="text-fog-600">{String(p.description ?? "—")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <pre className="mt-2 overflow-x-auto rounded bg-slate-950 p-3 font-mono text-xs text-slate-300">
          {JSON.stringify(schema, null, 2)}
        </pre>
      )}
    </div>
  );
}

export default async function CapabilityDetailPage({
  params,
}: {
  params: Promise<{ slug: string }>;
}) {
  const { slug } = await params;

  let cap: CapabilitySummary | null = null;
  let versions: VersionRow[] = [];
  let contract: Record<string, unknown> | null = null;
  let error = "";
  try {
    cap = await api.get<CapabilitySummary>(`/api/v1/catalog/capabilities/${slug}`);
  } catch (e) {
    error = e instanceof Error ? e.message : String(e);
  }
  if (cap) {
    versions = await api
      .get<VersionRow[]>(`/api/v1/catalog/capabilities/${slug}/versions`)
      .catch(() => []);
    contract = await api
      .get<Record<string, unknown>>(`/api/v1/catalog/capabilities/${slug}/openapi`)
      .catch(() => null);
  }

  if (error || !cap) {
    return (
      <div className="rounded-lg border border-rose-200 bg-rose-50 p-6 text-sm text-rose-700">
        能力不存在或控制面不可达（{error || slug}）。<Link href="/catalog" className="underline">返回目录</Link>
      </div>
    );
  }

  const schemas = contract ? extractSchemas(contract) : {};

  return (
    <div>
      <nav className="text-xs text-fog-400">
        <Link href="/catalog" className="hover:text-ink">能力目录</Link>
        <span className="mx-1.5">/</span>
        <span className="text-fog-600">{cap.display_name}</span>
      </nav>

      <div className="mt-3 flex flex-wrap items-center gap-3">
        <h1 className="text-2xl font-semibold">{cap.display_name}</h1>
        <span className={`rounded-full px-2.5 py-0.5 text-xs ${statusBadgeClass(cap.status)}`}>
          {statusLabel(cap.status)}
        </span>
        <span className="rounded bg-paper px-2 py-0.5 font-mono text-xs text-brand-700">
          {cap.category}
        </span>
        {cap.latest_version && (
          <span className="text-xs text-fog-400">
            最新版本 <span className="font-mono text-fog-600">{cap.latest_version}</span>
          </span>
        )}
      </div>
      <p className="mt-2 max-w-3xl text-sm text-fog-600">{cap.description || "稳定 HTTP 接口 · 按量计量"}</p>
      <p className="mt-1 text-xs text-fog-400">
        归属团队 {cap.owner_team || "—"}
        {cap.owner_contact ? ` · 联系方式 ${cap.owner_contact}` : ""}
        {cap.pricing
          ? " · 计价 " +
            Object.entries(cap.pricing)
              .map(([dim, price]) => `${dim} ¥${price}/单位`)
              .join("、")
          : ""}
      </p>
      <CapabilityStats slug={cap.slug} />

      {/* 算力池摘要（脱敏，无地址）：本地卡 / 云 GPU 健康数 */}
      {cap.pool && (
        <div className="mt-4 flex flex-wrap items-center gap-x-6 gap-y-2 rounded-xl border border-rule bg-card px-4 py-3 text-sm">
          <span className="text-xs font-medium text-fog-600">算力池</span>
          <span>
            执行点{" "}
            <span className={`font-semibold tabular-nums ${cap.pool.healthy === 0 ? "text-amber-700" : ""}`}>
              {cap.pool.healthy}/{cap.pool.total}
            </span>{" "}
            <span className="text-xs text-fog-400">健康</span>
          </span>
          {Object.entries(cap.pool.zones).map(([zone, s]) => (
            <span key={zone} className="text-xs text-fog-600">
              {zone === "local" ? "本地卡" : zone === "cloud" ? "云 GPU" : zone}{" "}
              <span className="tabular-nums">
                {s.healthy}/{s.total}
              </span>
            </span>
          ))}
          <span className="text-xs text-fog-400">
            {cap.pool.healthy === 0 ? "全部不健康：调用将失败，任务会排队等待恢复" : "不健康执行点自动摘出路由池"}
          </span>
        </div>
      )}

      <div className="mt-5 flex flex-wrap gap-3">
        <Link
          href={`/playground?capability=${cap.slug}`}
          className="rounded bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700"
        >
          去 Playground 试
        </Link>
        <Link
          href="/workbench"
          className="rounded border border-rule-strong px-4 py-2 text-sm text-fog-600 hover:bg-brand-50"
        >
          获取 API Key
        </Link>
      </div>

      <div className="mt-8 grid grid-cols-1 gap-6 lg:grid-cols-2">
        <section className="min-w-0 space-y-4">
          <h2 className="text-sm font-medium text-fog-600">快速开始</h2>
          <QuickstartTabs slug={cap.slug} />
          <p className="text-xs text-fog-400">
            环境变量：<code className="font-mono">CAP_PORTAL</code> 为平台入口域名；
            <code className="font-mono">CAP_API_KEY</code> 在工作台创建。
          </p>
        </section>

        <section className="min-w-0 space-y-4">
          <h2 className="text-sm font-medium text-fog-600">接口契约（OpenAPI）</h2>
          {contract ? (
            schemas.req || schemas.res ? (
              <div className="space-y-4 rounded-xl border border-rule bg-card p-4">
                <SchemaTable title="请求体" schema={schemas.req} />
                <SchemaTable title="响应体" schema={schemas.res} />
              </div>
            ) : (
              // 契约不是标准 OpenAPI（如版本流早期的摘要 stub）→ 原样展示，不留空卡
              <pre className="overflow-x-auto rounded-xl border border-rule bg-slate-950 p-4 font-mono text-xs text-slate-300">
                {JSON.stringify(contract, null, 2)}
              </pre>
            )
          ) : (
            <p className="rounded-xl border border-dashed border-rule-strong p-4 text-xs text-fog-400">
              该能力尚未发布 OpenAPI 契约（版本管理页可上传）。
            </p>
          )}
        </section>
      </div>

      <section className="mt-8">
        <h2 className="text-sm font-medium text-fog-600">版本历史</h2>
        {versions.length > 0 ? (
          <div className="overflow-x-auto mt-2">
            <table className="w-full min-w-[520px] text-left text-sm">
              <thead className="border-b border-rule text-xs text-fog-400">
                <tr>
                  <th className="py-2">版本</th>
                  <th>状态</th>
                  <th>Git SHA</th>
                  <th>发布时间</th>
                </tr>
              </thead>
              <tbody>
                {versions.map((v) => (
                  <tr key={v.id} className="border-b border-rule">
                    <td className="py-2 font-mono text-xs">{v.version}</td>
                    <td className="text-fog-600">{v.status}</td>
                    <td className="font-mono text-xs text-fog-400">{v.git_sha.slice(0, 8)}</td>
                    <td className="text-fog-600">{new Date(v.created_at).toLocaleString("zh-CN")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        ) : (
          <p className="mt-2 text-xs text-fog-400">暂无版本记录</p>
        )}
      </section>
    </div>
  );
}
