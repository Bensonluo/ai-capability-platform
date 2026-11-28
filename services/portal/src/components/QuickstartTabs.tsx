"use client";

/** Quickstart 代码 tabs（curl / Python / 异步任务）—— 一键复制，OpenAI/Replicate 详情页模式。
 *  「异步任务」页展示业务方长任务协议：/api/v1/tasks 提交（幂等键）→ 轮询 → 可选回调，
 *  以及大文件预签名直传（文件不经过平台带宽）。 */

import { useState } from "react";

type Tab = "curl" | "python" | "async";

function snippet(kind: Tab, slug: string): string {
  const body = '{"image_url": "https://example.com/order.jpg"}';
  if (kind === "curl") {
    return [
      `curl -X POST "$CAP_PORTAL/api/gateway/${slug}/predict" \\`,
      `  -H "apikey: $CAP_API_KEY" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -d '${body}'`,
    ].join("\n");
  }
  if (kind === "python") {
    return [
      `import os, requests`,
      ``,
      `resp = requests.post(`,
      `    f"{os.environ['CAP_PORTAL']}/api/gateway/${slug}/predict",`,
      `    headers={"apikey": os.environ["CAP_API_KEY"]},`,
      `    json={"image_url": "https://example.com/order.jpg"},`,
      `    timeout=30,`,
      `)`,
      `resp.raise_for_status()`,
      `print(resp.json())`,
    ].join("\n");
  }
  return [
    `# —— 长任务（视频分析/批处理）走异步协议，不占网关超时 ——`,
    ``,
    `# 1) 大文件先直传对象存储（文件不经过平台带宽）`,
    `curl -X POST "$CAP_PORTAL/api/v1/uploads" \\`,
    `  -H "X-API-Key: $CAP_API_KEY" \\`,
    `  -d '{"filename": "meeting-room-3.mp4"}'`,
    `#    -> 拿到 upload_url(PUT 直传,1h 有效) 和 storage_uri(s3://bucket/...)`,
    ``,
    `# 2) 提交任务：Idempotency-Key 保证网络重试不会重复执行`,
    `curl -X POST "$CAP_PORTAL/api/v1/tasks" \\`,
    `  -H "X-API-Key: $CAP_API_KEY" \\`,
    `  -H "Idempotency-Key: meeting-2026-12-01-room3" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '{"capability_slug": "${slug}",`,
    `       "request": {"video_url": "s3://bucket/cap-uploads/.../meeting-room-3.mp4"},`,
    `       "callback_url": "https://your.app/hooks/cap"}'`,
    `#    -> {"task_id": 42, "status": "pending", "queue_position": 1}`,
    ``,
    `# 3) 轮询状态（或接收 HMAC 签名的回调）`,
    `curl "$CAP_PORTAL/api/v1/tasks/42" -H "X-API-Key: $CAP_API_KEY"`,
    `#    -> pending -> running -> completed(result) | failed(error)`,
    ``,
    `# 说明：月预算到线的租户提交返回 429；排队位置随任务进度变化。`,
  ].join("\n");
}

const TAB_LABEL: Record<Tab, string> = {
  curl: "curl",
  python: "Python",
  async: "异步任务",
};

export default function QuickstartTabs({ slug }: { slug: string }) {
  const [tab, setTab] = useState<Tab>("curl");
  const [copied, setCopied] = useState(false);
  const code = snippet(tab, slug);

  async function copy() {
    await navigator.clipboard.writeText(code);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  }

  return (
    <div className="rounded-xl border border-rule bg-card">
      <div className="flex items-center justify-between border-b border-rule px-4 py-2">
        <div className="flex gap-1 text-xs">
          {(["curl", "python", "async"] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={`rounded px-2.5 py-1 ${
                tab === t
                  ? "bg-slate-950 text-white"
                  : "text-fog-600 hover:text-ink"
              }`}
            >
              {TAB_LABEL[t]}
            </button>
          ))}
        </div>
        <button
          onClick={copy}
          className="rounded border border-rule-strong px-2 py-1 text-xs text-fog-600 hover:bg-brand-50"
        >
          {copied ? "已复制 ✓" : "复制"}
        </button>
      </div>
      <pre className="overflow-x-auto rounded-b-lg bg-slate-950 p-4 font-mono text-xs leading-relaxed text-slate-300">{code}</pre>
    </div>
  );
}
