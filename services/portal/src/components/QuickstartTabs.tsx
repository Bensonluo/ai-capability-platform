"use client";

/** Quickstart 代码 tabs（curl / Python）—— 一键复制，OpenAI/Replicate 详情页模式 */

import { useState } from "react";

function snippet(kind: "curl" | "python", slug: string): string {
  const body = '{"image_url": "https://example.com/order.jpg"}';
  if (kind === "curl") {
    return [
      `curl -X POST "$CAP_PORTAL/api/gateway/${slug}/predict" \\`,
      `  -H "apikey: $CAP_API_KEY" \\`,
      `  -H "Content-Type: application/json" \\`,
      `  -d '${body}'`,
    ].join("\n");
  }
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

export default function QuickstartTabs({ slug }: { slug: string }) {
  const [tab, setTab] = useState<"curl" | "python">("curl");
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
          {(["curl", "python"] as const).map((t) => (
            <button
              key={t}
              onClick={() => setTab(t)}
              className={`rounded px-2.5 py-1 ${
                tab === t
                  ? "bg-slate-950 text-white"
                  : "text-fog-600 hover:text-ink"
              }`}
            >
              {t === "curl" ? "curl" : "Python"}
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
