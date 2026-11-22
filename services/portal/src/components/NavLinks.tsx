"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const NAV = [
  { href: "/catalog", label: "能力目录" },
  { href: "/playground", label: "在线试用" },
  { href: "/workbench", label: "工作台" },
  { href: "/subscriptions", label: "订阅与密钥" },
  { href: "/usage", label: "用量" },
  { href: "/ops", label: "运营" },
  { href: "/admin", label: "管理" },
];

/** 顶部导航：激活 = 工作色文字 + 贴着页头条的下划线（非药丸底）。 */
export default function NavLinks() {
  const pathname = usePathname();
  return (
    <nav
      aria-label="主导航"
      className="no-scrollbar flex h-full items-center gap-0.5 self-stretch overflow-x-auto whitespace-nowrap text-sm"
    >
      {NAV.map((item) => {
        const active =
          pathname === item.href || pathname.startsWith(item.href + "/");
        return (
          <Link
            key={item.href}
            href={item.href}
            aria-current={active ? "page" : undefined}
            className={
              "flex h-full items-center border-b-2 px-3 transition " +
              (active
                ? "border-brand-600 font-medium text-brand-700"
                : "border-transparent text-fog-600 hover:text-ink")
            }
          >
            {item.label}
          </Link>
        );
      })}
    </nav>
  );
}
