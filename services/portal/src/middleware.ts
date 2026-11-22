import { NextRequest, NextResponse } from "next/server";

/** 全站路由保护（§12-③）：除登录页外任何页面缺 cap_session cookie → 重定向 /login。
 *  cookie 存在仅作 UI 层门禁；控制面 API 才是权威校验（每个请求验签名令牌）。 */

const COOKIE = "cap_session";

export function middleware(req: NextRequest) {
  const { pathname } = req.nextUrl;
  if (pathname === "/login") return NextResponse.next();

  const token = req.cookies.get(COOKIE)?.value;
  if (!token) {
    const url = req.nextUrl.clone();
    url.pathname = "/login";
    url.search = `?next=${encodeURIComponent(pathname)}`;
    return NextResponse.redirect(url);
  }
  return NextResponse.next();
}

export const config = {
  // 静态资源与 Next 内部路径不拦；portal 无自有 API 路由
  matcher: ["/((?!_next/static|_next/image|favicon.ico).*)"],
};
