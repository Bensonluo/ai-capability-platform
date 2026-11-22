import Link from "next/link";
import NavLinks from "@/components/NavLinks";
import UserMenu from "@/components/UserMenu";
import WorkspaceSwitcher from "@/components/WorkspaceSwitcher";

/** 门户框架布局：header（桌面单行 / 移动端两行）+ 内容区。
 *  /login 在 route group 外，只继承根布局（登录页不带门户框架）。 */
export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <>
      <header className="sticky top-0 z-20 border-b border-rule bg-card">
        {/* 桌面（md+）：单行 —— logo · 导航 · 工作区切换器 */}
        <div className="hidden md:block">
          <div className="mx-auto flex h-14 max-w-6xl items-center gap-7 px-6">
            <Link
              href="/"
              className="flex shrink-0 items-center gap-2.5 text-[15px] font-semibold tracking-tight"
            >
              <span aria-hidden className="h-[22px] w-[22px] rounded-[5px] bg-brand-600" />
              AI 原子能力平台
            </Link>
            <NavLinks />
            <div className="ml-auto flex items-center gap-4">
              <WorkspaceSwitcher />
              <UserMenu />
            </div>
          </div>
        </div>
        {/* 移动端（<md）：两行 —— 第一行 logo+切换器，第二行导航整行横滑 */}
        <div className="md:hidden">
          <div className="flex h-14 items-center justify-between px-4">
            <Link
              href="/"
              className="flex shrink-0 items-center gap-2.5 text-[15px] font-semibold tracking-tight"
            >
              <span aria-hidden className="h-[22px] w-[22px] rounded-[5px] bg-brand-600" />
              AI 原子能力平台
            </Link>
            <div className="flex items-center gap-3">
              <WorkspaceSwitcher />
              <UserMenu />
            </div>
          </div>
          <div className="h-11">
            <div className="mx-auto h-full max-w-6xl px-2">
              <NavLinks />
            </div>
          </div>
        </div>
      </header>
      <main className="mx-auto max-w-6xl px-6 py-8">{children}</main>
    </>
  );
}
