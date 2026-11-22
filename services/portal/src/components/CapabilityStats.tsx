"use client";

/** 能力详情页统计行(§12 目录增强):近 14 天调用/失败率。
 *  数据源 /usage/daily(管理面)→ 客户端带会话拉取;未登录/无数据时整行不渲染。 */

import { useEffect, useState } from "react";
import { api } from "@/lib/api";

export default function CapabilityStats({ slug }: { slug: string }) {
  const [stats, setStats] = useState<{ calls: number; errorRate: number | null } | null>(null);

  useEffect(() => {
    api
      .get<{ capability: string; call_count: number; error_count: number }[]>(
        "/api/v1/usage/daily?days=14",
      )
      .then((daily) => {
        const mine = daily.filter((r) => r.capability === slug);
        if (mine.length === 0) return;
        const calls = mine.reduce((s, r) => s + r.call_count, 0);
        const errs = mine.reduce((s, r) => s + r.error_count, 0);
        setStats({ calls, errorRate: calls > 0 ? errs / calls : 0 });
      })
      .catch(() => {}); // 管理面不可达/未登录 → 静默,整行不渲染
  }, [slug]);

  if (!stats) return null;
  return (
    <p className="mt-1 text-xs tabular-nums text-fog-600">
      近 14 天调用{" "}
      <span className="font-medium">{stats.calls.toLocaleString("zh-CN")}</span>
      {stats.errorRate !== null && (
        <>
          {" · 失败率 "}
          <span className={stats.errorRate > 0.01 ? "text-amber-700" : "text-emerald-700"}>
            {(stats.errorRate * 100).toFixed(2)}%
          </span>
        </>
      )}
    </p>
  );
}
