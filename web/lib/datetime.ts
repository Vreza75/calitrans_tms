// The Dispatch Board uses one operational timezone on every workstation.
export const DISPATCH_TIME_ZONE = "America/Chicago";

const formatter = new Intl.DateTimeFormat("en-CA", {
  timeZone: DISPATCH_TIME_ZONE, year: "numeric", month: "2-digit", day: "2-digit",
  hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23", timeZoneName: "shortOffset",
});

function localParts(instant: Date) {
  const { year, month, day, hour, minute, second, timeZoneName } = Object.fromEntries(
    formatter.formatToParts(instant).map(({ type, value }) => [type, value]),
  );
  return { wallTime: year + "-" + month + "-" + day + "T" + hour + ":" + minute + ":" + second,
    offset: timeZoneName };
}

export function plannedTimeChoices(value: string): { iso: string; offset: string }[] {
  if (!/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(value)) return [];
  const wallTime = value + ":00";
  const utc = Date.parse(wallTime + "Z");
  if (!Number.isFinite(utc)) return [];

  // Sample each side of the local date to obtain the Chicago offsets
  // on both sides of a transition. Round-trip each candidate through Intl.
  const day = 86_400_000;
  const offsets = new Set([-day, day].map((delta) => {
    const sample = utc + delta;
    return Date.parse(localParts(new Date(sample)).wallTime + "Z") - sample;
  }));
  return Array.from(offsets, (offset) => new Date(utc - offset))
    .sort((a, b) => a.getTime() - b.getTime())
    .flatMap((instant) => {
      const local = localParts(instant);
      return local.wallTime === wallTime ? [{ iso: instant.toISOString(), offset: local.offset }] : [];
    });
}

export function formatPlannedTime(iso: string | null | undefined): string {
  const instant = new Date(iso ?? "");
  if (!Number.isFinite(instant.getTime())) return "";
  const local = localParts(instant);
  return local.wallTime.replace("T", " ") + " " + local.offset;
}
