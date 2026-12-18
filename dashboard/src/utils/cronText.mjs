const NUMBER = /^\d+$/;

function inRange(value, min, max) {
  return NUMBER.test(value) && Number(value) >= min && Number(value) <= max;
}

/**
 * Describe a common five-field cron expression in plain words.
 *
 * @param {string} cron Expression such as "0 9 * * 1".
 * @param {(key: string, params?: Record<string, string | number>) => string} t
 *   Translator for the `cron.*` keys.
 * @returns {string | null} The description, or null when the expression is
 *   not one of the common shapes (show it verbatim instead).
 */
export function describeCron(cron, t) {
  const fields = String(cron || '').trim().split(/\s+/);
  if (fields.length !== 5) return null;
  const [minute, hour, day, month, weekday] = fields;
  if (month !== '*') return null;
  const time = inRange(minute, 0, 59) && inRange(hour, 0, 23)
    ? `${hour.padStart(2, '0')}:${minute.padStart(2, '0')}`
    : '';
  const every = (field) => /^\*\/(\d+)$/.exec(field)?.[1];
  if (day === '*' && weekday === '*') {
    if (time) return t('cron.daily', { time });
    if (every(minute) && hour === '*') return t('cron.everyMinutes', { n: Number(every(minute)) });
    if (minute === '0' && hour === '*') return t('cron.hourly');
    if (minute === '0' && every(hour)) return t('cron.everyHours', { n: Number(every(hour)) });
    return null;
  }
  if (!time) return null;
  if (day === '*') {
    if (weekday === '1-5') return t('cron.weekdays', { time });
    if (inRange(weekday, 0, 7)) return t('cron.weekly', { day: t(`cron.days.${Number(weekday) % 7}`), time });
    return null;
  }
  if (weekday === '*' && inRange(day, 1, 31)) return t('cron.monthly', { day: Number(day), time });
  return null;
}
