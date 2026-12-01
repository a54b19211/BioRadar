// Public build switch: VITE_PUBLIC=1 at build time shows only 业务全景, 数据家底, 周简报, 日历 and (公网审核) 等人核, 标注, 审核台, 改密码.
export const PUBLIC = import.meta.env.VITE_PUBLIC === "1";

// The paths a public build serves (a path and what is under it); sign-in and sign-up stay.
const PUBLIC_ROOTS = ["/brief", "/inventory", "/object", "/calendar", "/login", "/register", "/judgments", "/label", "/review", "/change-password"];

export function publicPath(path: string): boolean {
  return path === "/" || PUBLIC_ROOTS.some((r) => path === r || path.startsWith(`${r}/`));
}
