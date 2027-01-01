/** Global timezone-aware date/time formatters shared across all CellHub pages. */

function dayKeyInTz(d: Date, timeZone: string): string {
  return new Intl.DateTimeFormat('en-CA', {
    timeZone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
  }).format(d);
}

export function formatDateTime(iso: string | null | undefined, timeZone: string): string {
  if (!iso) return '--';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(d);
  } catch {
    return iso;
  }
}

export function formatShortTime(iso: string | null | undefined, timeZone: string): string {
  if (!iso) return '';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    if (dayKeyInTz(d, timeZone) === dayKeyInTz(new Date(), timeZone)) {
      return new Intl.DateTimeFormat('zh-CN', {
        timeZone,
        hour: '2-digit',
        minute: '2-digit',
        hour12: false,
      }).format(d);
    }
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      month: '2-digit',
      day: '2-digit',
    }).format(d);
  } catch {
    return iso;
  }
}

export function formatDeliveryTime(
  smsIso: string | null | undefined,
  receivedIso: string | null | undefined,
  timeZone: string,
): string {
  if (!receivedIso) return '';
  try {
    const rec = new Date(receivedIso);
    if (Number.isNaN(rec.getTime())) return receivedIso;
    if (smsIso) {
      const sent = new Date(smsIso);
      if (!Number.isNaN(sent.getTime()) && dayKeyInTz(rec, timeZone) === dayKeyInTz(sent, timeZone)) {
        return new Intl.DateTimeFormat('zh-CN', {
          timeZone,
          hour: '2-digit',
          minute: '2-digit',
          second: '2-digit',
          hour12: false,
        }).format(rec);
      }
    }
    return formatDateTime(receivedIso, timeZone);
  } catch {
    return receivedIso;
  }
}

export function formatCallTime(iso: string | null | undefined, timeZone: string): string {
  if (!iso) return '--';
  try {
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
    }).format(d);
  } catch {
    return iso;
  }
}

export function formatNowClock(timeZone: string): string {
  try {
    return new Intl.DateTimeFormat('zh-CN', {
      timeZone,
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
      hour12: false,
    }).format(new Date());
  } catch {
    return new Date().toLocaleTimeString('zh-CN', { hour12: false });
  }
}
