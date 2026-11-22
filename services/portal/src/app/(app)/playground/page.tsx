"use client";

/** 在线试用：与生产同路径（网关 key-auth + 限流 + 计量）。
 *  OpenAI Playground 模式：能力选择（支持 ?capability= 深链）/ key / 请求体，
 *  响应 pane 显示 HTTP 状态 + 客户端耗时 + curl 一键复制。 */

import { Suspense, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useSearchParams } from "next/navigation";
import { api, type CapabilitySummary } from "@/lib/api";
import { SAMPLE_INVOICE_PAYLOAD } from "@/lib/sampleInvoice";
import { StreamJSONDecoder } from "@/lib/stream-json";
import { SAMPLE_RECEIPT_PAYLOAD } from "@/lib/sampleReceipt";

interface InvokeResult {
  status: number;
  latencyMs: number;
  body: string;
}

function PlaygroundInner() {
  const searchParams = useSearchParams();
  const deepLink = searchParams.get("capability");

  const [capabilities, setCapabilities] = useState<CapabilitySummary[]>([]);
  const [slug, setSlug] = useState("");
  const [key, setKey] = useState("");
  const [payload, setPayload] = useState(
    '{"image_b64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "locale": "zh-CN"}'
  );
  const [result, setResult] = useState<InvokeResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [streamText, setStreamText] = useState("");
  const startRef = useRef(0);
  const fileRef = useRef<HTMLInputElement>(null);

  // 文件 → base64 填入请求体（保留既有 locale），预览由 previewUrl 自动派生
  const readFile = useCallback((file: File) => {
    const reader = new FileReader();
    reader.onload = () => {
      const b64 = String(reader.result).split(",")[1] ?? "";
      let locale = "zh-CN";
      try {
        locale = JSON.parse(payload).locale ?? "zh-CN";
      } catch {
        /* 旧 payload 非法则回默认 */
      }
      setPayload(JSON.stringify({ image_b64: b64, locale }, null, 2));
    };
    reader.onerror = () => setError(`读取文件失败：${file.name}`);
    reader.readAsDataURL(file);
  }, [payload]);

  // 会话级记住 key：仅存本标签页 sessionStorage，关闭即清除
  useEffect(() => {
    const saved = sessionStorage.getItem("cap.playgroundKey");
    if (saved) setKey(saved);
  }, []);
  useEffect(() => {
    if (key) sessionStorage.setItem("cap.playgroundKey", key);
    else sessionStorage.removeItem("cap.playgroundKey");
  }, [key]);

  useEffect(() => {
    api
      .get<CapabilitySummary[]>("/api/v1/catalog/capabilities")
      .then((caps) => {
        setCapabilities(caps);
        const initial = deepLink && caps.find((c) => c.slug === deepLink);
        setSlug(initial ? initial.slug : (caps[0]?.slug ?? ""));
      })
      .catch(() => setCapabilities([]));
  }, [deepLink]);

// 能力切换 → 该能力的默认样例 payload(doc-extractor 用合成发票;其余回通用小图)
useEffect(() => {
  if (!slug) return;
  const defaultPayload =
    slug === "doc-extractor"
      ? SAMPLE_INVOICE_PAYLOAD
      : slug === "cv-order-recognizer"
        ? SAMPLE_RECEIPT_PAYLOAD
        : slug === "llm-demo"
          ? JSON.stringify({ prompt: "平台是什么", max_tokens: 64 }, null, 2)
          : '{"image_b64": "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==", "locale": "zh-CN"}';
  setPayload(defaultPayload);
}, [slug]);

  // 流式能力(interaction=stream):fetch reader 逐帧渲染(打字机),流末显示统计
  const invokeStream = useCallback(async () => {
    setBusy(true);
    setError("");
    setResult(null);
    setStreamText("");
    startRef.current = performance.now();
    try {
      const res = await fetch(`/api/gateway/${slug}/stream_predict`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "apikey": key },
        body: payload,
      });
      if (!res.ok || !res.body) {
        const text = await res.text().catch(() => "");
        setError(`HTTP ${res.status} ${text.slice(0, 120)}`);
        return;
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      const jsonDecoder = new StreamJSONDecoder();
      let n = 0;
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        for (const obj of jsonDecoder.feed(decoder.decode(value, { stream: true }))) {
          n += 1;
          if (typeof obj.delta === "string") {
            setStreamText((prev) => prev + (obj.delta as string));
          }
        }
      }
      setResult({
        status: res.status,
        latencyMs: Math.round(performance.now() - startRef.current),
        body: `流式完成:${n} 帧`,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [slug, key, payload]);

  const invoke = useCallback(async () => {
    setBusy(true);
    setError("");
    setResult(null);
    startRef.current = performance.now();
    try {
      const res = await fetch(`/api/gateway/${slug}/predict`, {
        method: "POST",
        headers: { "Content-Type": "application/json", "apikey": key },
        body: payload,
      });
      const text = await res.text();
      setResult({
        status: res.status,
        latencyMs: Math.round(performance.now() - startRef.current),
        body: text,
      });
    } catch (e) {
      setError(e instanceof Error ? e.message : String(e));
    } finally {
      setBusy(false);
    }
  }, [slug, key, payload]);

  const curlCommand = `curl -X POST "$CAP_PORTAL/api/gateway/${slug}/predict" \\\n  -H "apikey: $CAP_API_KEY" \\\n  -H "Content-Type: application/json" \\\n  -d '${payload.replace(/\n/g, "")}'`;

  interface OverlayBox {
    label: string;
    x: number;
    y: number;
    w: number;
    h: number;
    confidence: number;
  }

  // 请求体 image_b64 → 画框底图；响应 boxes（归一化坐标）→ 百分比定位叠加
  const previewUrl = useMemo(() => {
    try {
      const b64 = JSON.parse(payload).image_b64;
      return typeof b64 === "string" && b64.length > 64
        ? `data:image/png;base64,${b64}`
        : null;
    } catch {
      return null;
    }
  }, [payload]);

  // 叠加框两种契约形态通用:boxes[](检测框)与 fields[](要素抽取,x/y/w/h 内联)
  const resultBoxes = useMemo<OverlayBox[]>(() => {
    if (!result || result.status >= 400) return [];
    try {
      const parsed = JSON.parse(result.body) as {
        boxes?: OverlayBox[];
        fields?: { name: string; x: number; y: number; w: number; h: number; confidence: number }[];
      };
      if (Array.isArray(parsed.boxes)) return parsed.boxes;
      if (Array.isArray(parsed.fields)) {
        return parsed.fields.map((f) => ({
          label: f.name, x: f.x, y: f.y, w: f.w, h: f.h, confidence: f.confidence,
        }));
      }
      return [];
    } catch {
      return [];
    }
  }, [result]);

  return (
    <div>
      <h1 className="text-2xl font-semibold">在线试用</h1>
      <p className="mt-1 text-sm text-fog-600">
        通过网关调用能力 —— 与生产路径一致（key-auth 鉴权 + 限流 + 计量）
      </p>

      <div className="mt-6 grid grid-cols-1 gap-6 lg:grid-cols-2">
        <div className="space-y-4 rounded-xl border border-rule bg-card p-5">
          <label className="block text-sm">
            <span className="text-fog-600">能力</span>
            <select
              value={slug}
              onChange={(e) => setSlug(e.target.value)}
              className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 text-sm"
            >
              {capabilities.map((c) => (
                <option key={c.slug} value={c.slug}>
                  {c.display_name}（{c.slug}）
                </option>
              ))}
              {capabilities.length === 0 && <option value="">（无可用能力）</option>}
            </select>
          </label>
          <label className="block text-sm">
            <span className="text-fog-600">API Key（在工作台创建）</span>
            <input
              value={key}
              onChange={(e) => setKey(e.target.value)}
              placeholder="cap_..."
              className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
            />
            <span className="mt-1 block text-xs text-fog-400">
              仅存于本标签页 sessionStorage，关闭即清除
            </span>
          </label>
          {capabilities.find((c) => c.slug === slug)?.category !== "llm" && (
          <div>
            <span className="text-sm text-fog-600">上传图片（自动填入 image_b64）</span>
            <div
              role="button"
              tabIndex={0}
              onClick={() => fileRef.current?.click()}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") fileRef.current?.click();
              }}
              onDragOver={(e) => e.preventDefault()}
              onDrop={(e) => {
                e.preventDefault();
                const f = e.dataTransfer.files?.[0];
                if (f) readFile(f);
              }}
              className="mt-1 flex cursor-pointer items-center justify-center rounded border border-dashed border-rule-strong px-3 py-4 text-xs text-fog-400 transition-colors hover:border-fog-400 hover:text-ink"
            >
              拖拽图片到此处，或点击选择文件
              <input
                ref={fileRef}
                type="file"
                accept="image/*"
                className="hidden"
                onChange={(e) => {
                  const f = e.target.files?.[0];
                  if (f) readFile(f);
                  e.target.value = ""; // 允许重复选择同一文件
                }}
              />
            </div>
          </div>
          )}
          <label className="block text-sm">
            <span className="text-fog-600">请求体（JSON）</span>
            <textarea
              value={payload}
              onChange={(e) => setPayload(e.target.value)}
              rows={6}
              className="mt-1 w-full rounded border border-rule-strong bg-card px-2 py-1.5 font-mono text-xs"
            />
          </label>
          {previewUrl && (
            <div>
              <span className="text-sm text-fog-600">图片预览（画框底图）</span>
              {/* eslint-disable-next-line @next/next/no-img-element */}
              <img
                src={previewUrl}
                alt="请求图片预览"
                className="mt-1 max-h-40 rounded border border-rule"
              />
            </div>
          )}
          <button
            onClick={() => (capabilities.find((c) => c.slug === slug)?.interaction === "stream" ? invokeStream() : invoke())}
            disabled={busy || !slug || !key}
            className="rounded bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            {busy ? "调用中…" : "调用"}
          </button>
          <p className="text-xs text-fog-400">
            请求经 portal 的 Next.js rewrite 转发到网关（/api/&lt;slug&gt;/predict，key-auth +
            限流 + 计量全链路生效）
          </p>
        </div>

        <div className="rounded-xl border border-rule bg-card p-5">
          <div className="flex items-center justify-between">
            <p className="text-sm text-fog-600">响应</p>
            {result && (
              <div className="flex items-center gap-3 text-xs">
                <span
                  className={
                    result.status < 400 ? "text-emerald-700" : "text-rose-700"
                  }
                >
                  HTTP {result.status}
                </span>
                <span className="text-fog-600 tabular-nums">{result.latencyMs} ms</span>
                <button
                  onClick={() => navigator.clipboard.writeText(curlCommand)}
                  className="rounded border border-rule-strong px-2 py-1 text-fog-600 hover:bg-brand-50"
                >
                  复制 curl
                </button>
              </div>
            )}
          </div>
          {resultBoxes.length > 0 && previewUrl && (
            <div className="mt-3">
              <p className="mb-1 text-xs text-fog-600">
                要素/识别框叠加 · {resultBoxes.length} 个（归一化坐标 → 百分比定位）
              </p>
              <div className="relative inline-block max-w-full">
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img
                  src={previewUrl}
                  alt="识别结果叠加"
                  className="max-h-72 rounded border border-rule"
                />
                {resultBoxes.map((b, i) => (
                  <div
                    key={i}
                    className="absolute border-2 border-emerald-400"
                    style={{
                      left: `${b.x * 100}%`,
                      top: `${b.y * 100}%`,
                      width: `${b.w * 100}%`,
                      height: `${b.h * 100}%`,
                    }}
                  >
                    <span className="absolute -top-5 left-0 whitespace-nowrap rounded bg-emerald-400 px-1 text-[10px] font-medium text-slate-900">
                      {b.label} {Math.round(b.confidence * 100)}%
                    </span>
                  </div>
                ))}
              </div>
            </div>
          )}
          <pre className="mt-2 min-h-48 overflow-x-auto rounded bg-slate-950 p-3 font-mono text-xs text-slate-300">
            {error || (streamText ? streamText + (result ? "\n[流式完成]" : "\n[接收中…]") : result?.body || "（等待调用）")}
          </pre>
        </div>
      </div>
    </div>
  );
}

export default function PlaygroundPage() {
  return (
    <Suspense fallback={<p className="text-sm text-fog-400">加载中…</p>}>
      <PlaygroundInner />
    </Suspense>
  );
}
