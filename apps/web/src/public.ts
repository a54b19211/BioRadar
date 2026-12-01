// Public build switch: VITE_PUBLIC=1 at build time shows only 业务全景, 数据家底, 周简报 and 日历.
export const PUBLIC = import.meta.env.VITE_PUBLIC === "1";

// The paths a public build serves (a path and what is under it); sign-in and sign-up stay.
const PUBLIC_ROOTS = ["/brief", "/inventory", "/object", "/calendar", "/login", "/register"];

export function publicPath(path: string): boolean {
  return path === "/" || PUBLIC_ROOTS.some((r) => path === r || path.startsWith(`${r}/`));
}
