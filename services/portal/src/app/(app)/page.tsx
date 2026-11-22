import Link from "next/link";
import {
  api,
  listTenants,
  type CapabilitySummary,
  type TenantTree,
  type UsageSummaryRow,
} from "@/lib/api";

export const dynamic = "force-dynamic";

/** 落地页（演示第一屏）。
 *  hero 放产品的真实工作对象：一张被识别的小票 + 结构化返回读数（CEO 一眼懂平台做什么）。
 *  运行数据做成「仪器读数行」——无盒子，竖细线分隔；接入三步是真序列 → 横向时间线。
 *  统计任一数据源失败 → 该组降级为 —，不阻塞整页渲染。 */

const STEPS = [
  {
    title: "选能力，订阅",
    body: "在能力目录选择所需能力，订阅即绑定四级配额：RPM 限流 / 并发上限 / 日配额 / 月预算。",
  },
  {
    title: "创建密钥",
    body: "订阅下创建 API Key，明文仅显示一次；支持随时轮换与吊销，状态全程可查。",
  },
  {
    title: "HTTP 调用",
    body: "标准 REST 接口经统一网关：key-auth 鉴权、限流、计量上报——在线试用与生产同路径。",
  },
];

/** 小票识别示意：归一化坐标（x/y/w/h）与在线试用 canned 结果同源。 */
const BOXES = [
  {
    label: "单号 96%",
    className: "left-[8%] top-[10%] h-[6%] w-[52%]",
    tag: "right-full mr-1.5 text-right",
  },
  {
    label: "日期 93%",
    className: "left-[10%] top-[19%] h-[5%] w-[40%]",
    tag: "right-full mr-1.5 text-right",
  },
  {
    label: "总金额 94%",
    className: "left-[55%] top-[72%] h-[7%] w-[37%]",
    tag: "left-full ml-1.5 text-left",
  },
];

export default async function HomePage() {
  const [caps, usage, tenants] = await Promise.all([
    api.get<CapabilitySummary[]>("/api/v1/catalog/capabilities").catch(() => []),
    api
      .get<UsageSummaryRow[]>("/api/v1/usage/summary?group_by=capability")
      .catch(() => []),
    listTenants().catch(() => [] as TenantTree[]),
  ]);

  const totalCalls = usage.reduce((s, r) => s + r.call_count, 0);
  const totalQty = usage.reduce((s, r) => s + Number(r.total_quantity), 0);
  const workspaces = tenants.reduce((s, t) => s + t.workspaces.length, 0);
  const gaCount = caps.filter((c) => c.status === "ga").length;

  const stats: { label: string; value: string; hint?: string }[] = [
    { label: "已上线能力", value: String(caps.length), hint: `GA ${gaCount}` },
    { label: "累计调用", value: totalCalls.toLocaleString("zh-CN") },
    { label: "计量总量", value: totalQty.toLocaleString("zh-CN"), hint: "张 / 次" },
    { label: "租户 / 工作区", value: `${tenants.length} / ${workspaces}` },
  ];

  return (
    <div>
      {/* Hero：左定位 + 右「产品的真实工作对象」——小票识别示意 */}
      <section className="grid grid-cols-1 items-center gap-10 pt-8 lg:grid-cols-[minmax(0,1fr)_auto]">
        <div>
          <p className="text-sm font-medium text-brand-700">公司内部 · 统一 AI 能力门户</p>
          <h1 className="mt-3 text-4xl font-semibold leading-tight tracking-tight">
            AI 能力聚合与治理平台
          </h1>
          <p className="mt-4 max-w-xl text-base leading-relaxed text-fog-600">
            统一能力目录、订阅密钥、网关计量与用量审计。内部团队以标准 HTTP
            接口调用平台 AI 能力，按张 / 按次计量，配额与治理策略集中管理。
          </p>
          <div className="mt-8 flex flex-wrap gap-3">
            <Link
              href="/catalog"
              className="rounded-md bg-brand-600 px-5 py-2.5 text-sm font-medium text-white transition hover:bg-brand-700"
            >
              浏览能力目录
            </Link>
            <Link
              href="/playground"
              className="rounded-md border border-rule-strong bg-card px-5 py-2.5 text-sm font-medium text-ink transition hover:border-fog-400"
            >
              在线试用
            </Link>
          </div>
        </div>

        {/* 识别示意：输入（小票 + 识别框）→ 输出（结构化 JSON） */}
        <div className="flex flex-wrap items-center justify-center gap-5">
          <figure className="m-0">
            <div className="relative aspect-[3/4] w-44 rounded-md border border-rule bg-card p-4 shadow-card">
              <p className="text-center text-xs font-semibold">盛华超市</p>
              <p className="mt-0.5 text-center text-[10px] text-fog-400">收银小票（示意）</p>
              <div className="mt-3 space-y-2" aria-hidden>
                <div className="h-1.5 w-4/5 rounded bg-rule" />
                <div className="h-1.5 w-3/5 rounded bg-rule" />
                <div className="h-1.5 w-2/3 rounded bg-rule" />
              </div>
              <div className="absolute inset-x-4 top-[32%] border-t border-dashed border-rule-strong" aria-hidden />
              <div className="absolute inset-x-4 bottom-[14%] flex items-baseline justify-between">
                <span className="text-[11px] text-fog-600">合计</span>
                <span className="text-sm font-semibold tabular-nums">¥136.50</span>
              </div>
              <p className="absolute inset-x-4 bottom-[6%] text-[9px] text-fog-400">
                单号 SH2024111700042
              </p>
              <p className="absolute inset-x-4 bottom-[2%] text-[9px] text-fog-400">2026-11-17 14:32</p>
              {BOXES.map((b) => (
                <span
                  key={b.label}
                  aria-hidden
                  className={`absolute rounded-sm border-2 border-[#0d9488] bg-[#0d9488]/5 ${b.className}`}
                >
                  <span
                    className={`absolute top-1/2 -translate-y-1/2 whitespace-nowrap text-[10px] font-medium text-brand-700 ${b.tag}`}
                  >
                    {b.label}
                  </span>
                </span>
              ))}
            </div>
            <figcaption className="mt-2 text-center text-xs text-fog-400">
              输入 · 订单小票
            </figcaption>
          </figure>

          <div className="min-w-0">
            <pre className="overflow-x-auto rounded-md bg-ink p-4 text-xs leading-relaxed text-[#DCE4E2]">
              <code>{`{
  "fields": {
    "order_no": "SH2024111700042",
    "date":     "2026-11-17",
    "total":    "136.50"
  },
  "boxes": 3,
  "usage": "1 张"
}`}</code>
            </pre>
            <p className="mt-2 text-center text-xs text-fog-400">返回 · 结构化字段与坐标</p>
          </div>
        </div>
      </section>

      {/* 仪器读数行：无盒子，竖细线分隔，数字一等公民 */}
      <section aria-label="平台运行数据" className="mt-10 border-y border-rule">
        <dl className="grid grid-cols-2 lg:grid-cols-4 lg:divide-x lg:divide-rule">
          {stats.map((s) => (
            <div key={s.label} className="py-5 pr-4 pl-5 first:pl-0 last:pr-0">
              <dt className="text-xs text-fog-400">{s.label}</dt>
              <dd className="mt-1 text-2xl font-semibold tabular-nums">
                {s.value}
                {s.hint && (
                  <span className="ml-1.5 text-xs font-normal text-fog-400">{s.hint}</span>
                )}
              </dd>
            </div>
          ))}
        </dl>
      </section>

      {/* 接入三步：真序列 → 横向时间线，细规线连接 */}
      <section aria-label="接入流程" className="mt-12">
        <h2 className="text-base font-semibold">三步接入</h2>
        <ol className="mt-6 grid grid-cols-1 gap-8 md:grid-cols-3 md:gap-6">
          {STEPS.map((s, i) => (
            <li key={s.title}>
              <div className="flex items-center gap-3">
                <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-full border border-brand-200 bg-brand-50 text-xs font-semibold tabular-nums text-brand-700">
                  {i + 1}
                </span>
                {i < STEPS.length - 1 && (
                  <span aria-hidden className="hidden h-px flex-1 bg-rule md:block" />
                )}
              </div>
              <h3 className="mt-3 text-sm font-semibold">{s.title}</h3>
              <p className="mt-1.5 text-sm leading-relaxed text-fog-600">{s.body}</p>
            </li>
          ))}
        </ol>
      </section>

      {/* 治理脚注 */}
      <section className="mt-12 border-t border-rule pt-5 text-sm leading-relaxed text-fog-600">
        全部调用经网关计量上报，「用量」页按能力 / 租户 / 工作区 / 密钥多维聚合；密钥挂起、配额变更、版本发布等治理动作全程审计留痕。
      </section>
    </div>
  );
}
