// 常见国家的英文名、两位代码到中文名的对照；没有的保留原样（英文名或代码）。
const PAIRS: [string, string, string][] = [
  ["CN", "China", "中国"],
  ["US", "United States", "美国"],
  ["JP", "Japan", "日本"],
  ["KR", "South Korea", "韩国"],
  ["TW", "Taiwan", "中国台湾"],
  ["HK", "Hong Kong", "中国香港"],
  ["MO", "Macau", "中国澳门"],
  ["SG", "Singapore", "新加坡"],
  ["IN", "India", "印度"],
  ["TH", "Thailand", "泰国"],
  ["MY", "Malaysia", "马来西亚"],
  ["VN", "Vietnam", "越南"],
  ["PH", "Philippines", "菲律宾"],
  ["ID", "Indonesia", "印度尼西亚"],
  ["PK", "Pakistan", "巴基斯坦"],
  ["BD", "Bangladesh", "孟加拉国"],
  ["IL", "Israel", "以色列"],
  ["TR", "Turkey", "土耳其"],
  ["SA", "Saudi Arabia", "沙特阿拉伯"],
  ["AE", "United Arab Emirates", "阿联酋"],
  ["EG", "Egypt", "埃及"],
  ["IR", "Iran", "伊朗"],
  ["GB", "United Kingdom", "英国"],
  ["IE", "Ireland", "爱尔兰"],
  ["FR", "France", "法国"],
  ["DE", "Germany", "德国"],
  ["IT", "Italy", "意大利"],
  ["ES", "Spain", "西班牙"],
  ["PT", "Portugal", "葡萄牙"],
  ["NL", "Netherlands", "荷兰"],
  ["BE", "Belgium", "比利时"],
  ["CH", "Switzerland", "瑞士"],
  ["AT", "Austria", "奥地利"],
  ["SE", "Sweden", "瑞典"],
  ["NO", "Norway", "挪威"],
  ["DK", "Denmark", "丹麦"],
  ["FI", "Finland", "芬兰"],
  ["PL", "Poland", "波兰"],
  ["CZ", "Czech Republic", "捷克"],
  ["HU", "Hungary", "匈牙利"],
  ["RO", "Romania", "罗马尼亚"],
  ["BG", "Bulgaria", "保加利亚"],
  ["GR", "Greece", "希腊"],
  ["RU", "Russia", "俄罗斯"],
  ["UA", "Ukraine", "乌克兰"],
  ["CA", "Canada", "加拿大"],
  ["MX", "Mexico", "墨西哥"],
  ["BR", "Brazil", "巴西"],
  ["AR", "Argentina", "阿根廷"],
  ["CL", "Chile", "智利"],
  ["CO", "Colombia", "哥伦比亚"],
  ["PE", "Peru", "秘鲁"],
  ["AU", "Australia", "澳大利亚"],
  ["NZ", "New Zealand", "新西兰"],
  ["ZA", "South Africa", "南非"],
  ["KY", "Cayman Islands", "开曼群岛"],
  ["BM", "Bermuda", "百慕大"],
  ["VG", "British Virgin Islands", "英属维尔京群岛"],
  ["LU", "Luxembourg", "卢森堡"],
];
const BY_CODE = new Map(PAIRS.map(([c, , zh]) => [c, zh]));
const BY_NAME = new Map<string, string>([
  ...PAIRS.map(([, en, zh]): [string, string] => [en.toLowerCase(), zh]),
  ["korea, republic of", "韩国"],
  ["republic of korea", "韩国"],
  ["russian federation", "俄罗斯"],
  ["czechia", "捷克"],
  ["türkiye", "土耳其"],
  ["turkiye", "土耳其"],
  ["usa", "美国"],
  ["uk", "英国"],
  ["mainland china", "中国"],
]);

// 英文名或两位代码 → 中文名；没有对照就原样返回
export function countryZh(c: string): string {
  const k = (c ?? "").trim();
  return BY_CODE.get(k.toUpperCase()) ?? BY_NAME.get(k.toLowerCase()) ?? k;
}
// 带代码的写法，如 美国（US）；代码没对照就只写代码
export function countryLabel(code: string): string {
  const up = code.trim().toUpperCase();
  const zh = BY_CODE.get(up);
  return zh ? `${zh}（${up}）` : up;
}
