"use client";

/** 管理员登录（§12-③）：单一 admin 账号，密码换签名会话令牌存 cap_session cookie。
 *  全站路由保护由 src/middleware.ts 兜底（cookie 缺失重定向本页）。 */

import { Suspense, useState } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { CONTROL_PLANE_URL, clearSessionCookie, writeSessionCookie } from "@/lib/api";

function LoginInner() {
  const router = useRouter();
  const searchParams = useSearchParams();
  const nextUrl = searchParams.get("next") || "/catalog";

  const [password, setPassword] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    try {
      const res = await fetch(`${CONTROL_PLANE_URL}/api/v1/auth/login`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password }),
      });
      if (!res.ok) {
        const body = (await res.json().catch(() => null)) as { detail?: string } | null;
        setError(body?.detail ?? `登录失败（HTTP ${res.status}）`);
        return;
      }
      const data = (await res.json()) as { token: string; expires_at: number };
      const maxAge = Math.max(60, data.expires_at - Math.floor(Date.now() / 1000));
      writeSessionCookie(data.token, maxAge);
      router.replace(nextUrl.startsWith("/") ? nextUrl : "/catalog");
    } catch {
      setError("控制面不可达——请确认服务已启动");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mx-auto mt-[10vh] max-w-sm">
      <div className="rounded-xl border border-rule bg-card p-8">
        <div className="flex items-center gap-2.5">
          <span aria-hidden className="h-[22px] w-[22px] rounded-[5px] bg-brand-600" />
          <span className="text-[15px] font-semibold tracking-tight">AI 原子能力平台</span>
        </div>
        <h1 className="mt-6 text-xl font-semibold">管理员登录</h1>
        <p className="mt-1 text-sm text-fog-600">
          平台治理后台（能力注册 / 租户配额 / 审计 / 运营）
        </p>
        <form onSubmit={submit} className="mt-6">
          <label className="block text-sm">
            <span className="text-fog-600">管理员密码</span>
            <input
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              autoFocus
              required
              className="mt-1 w-full rounded border border-rule-strong bg-card px-3 py-2 text-sm"
            />
          </label>
          {error && <p className="mt-3 text-sm text-rose-700">{error}</p>}
          <button
            type="submit"
            disabled={busy || !password}
            className="mt-5 w-full rounded bg-brand-600 px-4 py-2 text-sm font-medium text-white hover:bg-brand-700 disabled:opacity-50"
          >
            {busy ? "登录中…" : "登录"}
          </button>
        </form>
        <p className="mt-4 text-xs text-fog-400">
          密码由平台管理员配置（CAP_ADMIN_PASSWORD）。会话 30 天有效。
        </p>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense fallback={<p className="mt-10 text-center text-sm text-fog-400">加载中…</p>}>
      <LoginInner />
    </Suspense>
  );
}
