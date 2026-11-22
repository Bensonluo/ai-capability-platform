/** 能力状态徽章 —— 目录列表与详情页共用（口径：§3.1 状态机） */

import type { CapabilityStatus } from "@/lib/api";

export const STATUS_STYLE: Record<CapabilityStatus, string> = {
  ga: "bg-emerald-100 text-emerald-700",
  canary: "bg-amber-50 text-amber-700",
  dev: "bg-sky-50 text-sky-700",
  deprecated: "bg-slate-500/15 text-fog-600",
};

export const STATUS_LABEL: Record<CapabilityStatus, string> = {
  ga: "已上线",
  canary: "灰度中",
  dev: "开发中",
  deprecated: "已下线",
};

export function statusBadgeClass(status: CapabilityStatus): string {
  return STATUS_STYLE[status] ?? STATUS_STYLE.dev;
}

export function statusLabel(status: CapabilityStatus): string {
  return STATUS_LABEL[status] ?? status;
}
