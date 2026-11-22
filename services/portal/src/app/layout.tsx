import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI 原子能力平台",
  description: "公司 AI 能力门户 —— 能力目录 · 密钥 · 用量 · 管理",
};

/** 根布局：只承载 html/body —— 门户框架在 (app)/layout.tsx，登录页独立无 header。 */
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="zh-CN">
      <body className="min-h-screen">{children}</body>
    </html>
  );
}
