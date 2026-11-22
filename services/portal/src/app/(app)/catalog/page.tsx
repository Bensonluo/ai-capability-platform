import { api, type CapabilitySummary } from "@/lib/api";
import CatalogGrid from "@/components/CatalogGrid";

export const dynamic = "force-dynamic";

export default async function CatalogPage() {
  let capabilities: CapabilitySummary[] = [];
  let error = "";
  try {
    capabilities = await api.get<CapabilitySummary[]>("/api/v1/catalog/capabilities");
  } catch (e) {
    error = e instanceof Error ? e.message : String(e);
  }

  return (
    <div>
      <div className="mb-6 flex items-end justify-between">
        <div>
          <h1 className="text-2xl font-semibold">能力目录</h1>
          <p className="mt-1 text-sm text-fog-600">
            平台已注册的全部原子能力 —— 稳定 HTTP 接口，按张 / 页 / 帧 / 次计量
          </p>
        </div>
      </div>

      {error && (
        <div className="rounded-lg border border-rose-200 bg-rose-50 p-4 text-sm text-rose-700">
          控制面不可达（{error}）—— 请确认 control-plane 已启动，或检查
          NEXT_PUBLIC_CONTROL_PLANE_URL
        </div>
      )}

      {!error && capabilities.length === 0 && (
        <div className="rounded-lg border border-dashed border-rule-strong p-10 text-center text-sm text-fog-600">
          还没有已注册的能力。到「管理」页注册第一个能力（如 cv-order-recognizer）。
        </div>
      )}

      <CatalogGrid capabilities={capabilities} />
    </div>
  );
}
