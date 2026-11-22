"use client";

/** 顶栏管理员菜单（§12-③）：已登录显示账号 + 退出；未登录由 middleware 重定向，
 *  本组件仅在受保护页渲染。 */

import { CONTROL_PLANE_URL, clearSessionCookie } from "@/lib/api";

export default function UserMenu() {
  async function logout() {
    try {
      await fetch(`${CONTROL_PLANE_URL}/api/v1/auth/logout`, { method: "POST" });
    } catch {
      /* 控制面不可达也照常本地登出 */
    }
    clearSessionCookie();
    window.location.assign("/login");
  }

  return (
    <div className="flex shrink-0 items-center gap-2">
      <span className="hidden text-xs text-fog-600 lg:inline">admin</span>
      <button
        type="button"
        onClick={logout}
        className="whitespace-nowrap rounded border border-rule-strong px-2.5 py-1 text-xs text-fog-600 transition hover:bg-paper hover:text-ink"
      >
        退出
      </button>
    </div>
  );
}
