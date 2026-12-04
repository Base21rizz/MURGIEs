export function normalizeSli(value: number): number {
  return value <= 1 ? value * 100 : value;
}

export function formatSli(value: number): string {
  return `${normalizeSli(value).toFixed(3)}%`;
}

export function formatBstTimestamp(value: string): string {
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;

  const formatted = new Intl.DateTimeFormat('en-GB', {
    day: '2-digit',
    month: 'short',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    second: '2-digit',
    hour12: false,
    timeZone: 'Asia/Dhaka',
  }).format(date);
  return `${formatted} BST (UTC+6)`;
}

export function formatTechnicalValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return 'Not provided';
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);

  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}
