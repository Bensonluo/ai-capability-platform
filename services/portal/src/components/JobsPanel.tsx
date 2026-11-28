"use client";

/** 异步任务面板(§15-⑤ async-job 交互模式):提交/列表/进度/结果。
 *  数据源 /api/v1/jobs(管理面);3s 轮询刷新进行中任务。
 *  编排列:尝试次数(重试退避后回到排队)/实际执行的算力后端(卡#id)。 */

import { useCallback, useEffect, useState } from "react";
import { api, type AsyncJob } from "@/lib/api";
import { SAMPLE_INVOICE_B64 } from "@/lib/sampleInvoice";

const EXAMPLE_PAYLOAD = JSON.stringify(
  { inputs: [{ image_b64: SAMPLE_INVOICE_B64, doc_type: "invoice" }] },
  null,
  2,
);

const STATUS_STYLE: Record<string, string> = {
  pending: "text-fog-600",
  running: "text-sky-700",
  completed: "text-emerald-700",
  failed: "text-rose-700",
};

const STATUS_CN: Record<string, string> = {
  pending: "排队中",
  running: "执行中",
  completed: "已完成",
  failed: "失败",
};

export default function JobsPanel() {
  const [jobs, setJobs] = useState<AsyncJob[] | null>(null);
  const [error, setError] = useState("");
  const [jobType, setJobType] = useState("batch_document_extract");
  const [payload, setPayload] = useState(EXAMPLE_PAYLOAD);
  const [busy, setBusy] = useState(false);
  const [openId, setOpenId] = useState<number | null>(null);

  const load = useCallback(() => {
    api
      .get<AsyncJob[]>("/api/v1/jobs?limit=20")
      .then(setJobs)
      .catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  useEffect(() => {
    load();
    const t = setInterval(load, 3000); // 进行中任务 3s 轮询
    return () => clearInterval(t);
  }, [load]);

  async function submit() {
    setBusy(true);
    setError("");
    try {
      const parsed = JSON.parse(payload) as Record<string, unknown>;
      await api.post("/api/v1/jobs", { job_type: jobType, payload: parsed });
      load();
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="flex flex-wrap items-baseline gap-3">
        <h2 className="text-lg font-semibold">异步任务</h2>
        <select
          value={jobType}
          onChange={(e) => setJobType(e.target.value)}
          className="rounded border border-rule-strong bg-card px-2 py-1 text-xs"
        >
          <option value="batch_document_extract">batch_document_extract(文档批处理)</option>
        </select>
        <span className="text-xs text-fog-400">3s 自动刷新</span>
        {error && <span className="text-xs text-rose-700">{error}</span>}
      </div>

      {/* 提交表单:payload JSON(文档批处理 = inputs 数组) */}
      <div className="mt-3 rounded-xl border border-rule bg-card p-4">
        <textarea
          value={payload}
          onChange={(e) => setPayload(e.target.value)}
          rows={3}
          spellCheck={false}
          className="w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
          aria-label="任务 payload(JSON)"
        />
        <button
          onClick={submit}
          disabled={busy}
          className="mt-2 rounded bg-brand-600 px-3 py-1.5 text-xs font-medium text-white hover:bg-brand-700 disabled:opacity-50"
        >
          {busy ? "提交中…" : "提交任务"}
        </button>
      </div>

      {jobs === null ? (
        <p className="mt-4 text-sm text-fog-400">加载中…</p>
      ) : jobs.length === 0 ? (
        <p className="mt-4 text-sm text-fog-400">暂无任务</p>
      ) : (
        <table className="mt-4 w-full min-w-[560px] text-left text-sm">
          <thead className="border-b border-rule text-xs text-fog-400">
            <tr>
              <th className="py-2">ID</th>
              <th>类型</th>
              <th>状态</th>
              <th className="text-right">尝试</th>
              <th className="text-right">进度</th>
              <th>提交时间</th>
              <th>结果</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((j) => (
              <tr key={j.id} className="border-b border-rule align-top">
                <td className="py-2.5 font-mono text-xs">{j.id}</td>
                <td className="font-mono text-xs">{j.job_type}</td>
                <td className={`text-xs ${STATUS_STYLE[j.status] ?? ""}`}>
                  {j.status === "pending" && j.attempts > 0
                    ? `重试排队（${j.attempts}/${j.max_attempts}）`
                    : (STATUS_CN[j.status] ?? j.status)}
                </td>
                <td className="text-right tabular-nums text-fog-600">
                  {j.attempts}/{j.max_attempts}
                  {j.backend_id !== null && (
                    <span className="ml-1 font-mono text-[10px] text-fog-400">卡#{j.backend_id}</span>
                  )}
                </td>
                <td className="text-right tabular-nums">{(j.progress * 100).toFixed(0)}%</td>
                <td className="text-xs tabular-nums text-fog-600">
                  {j.created_at.replace("T", " ").slice(0, 19)}
                </td>
                <td className="max-w-xs">
                  {j.error ? (
                    <span className="font-mono text-xs text-rose-700" title={j.error}>
                      {j.error.slice(0, 60)}
                    </span>
                  ) : j.result ? (
                    <button
                      onClick={() => setOpenId(openId === j.id ? null : j.id)}
                      className="font-mono text-xs text-brand-700 underline underline-offset-2"
                    >
                      {openId === j.id ? "收起" : `查看(${j.result.success ?? 0}成功)`}
                    </button>
                  ) : (
                    <span className="text-xs text-fog-400">—</span>
                  )}
                  {openId === j.id && j.result && (
                    <pre className="mt-1 max-h-40 overflow-auto rounded bg-slate-950 p-2 font-mono text-[10px] leading-relaxed text-slate-300">
                      {JSON.stringify(j.result, null, 2)}
                    </pre>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}
