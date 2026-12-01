const DAY = 86400000;

/** Monday of the week that contains today (Beijing time), as YYYY-MM-DD. */
export function thisMonday(now: Date = new Date()): string {
  const today = new Intl.DateTimeFormat("sv-SE", { timeZone: "Asia/Shanghai" }).format(now);
  const d = new Date(`${today}T00:00:00Z`);
  const back = (d.getUTCDay() + 6) % 7;
  return new Date(d.getTime() - back * DAY).toISOString().slice(0, 10);
}
