import assert from 'node:assert/strict';
import test from 'node:test';

import { describeCron } from '../src/utils/cronText.mjs';

const zh = {
  'cron.daily': '每天 {time}', 'cron.weekly': '每{day} {time}', 'cron.weekdays': '工作日 {time}',
  'cron.monthly': '每月 {day} 日 {time}', 'cron.hourly': '每小时', 'cron.everyHours': '每 {n} 小时',
  'cron.everyMinutes': '每 {n} 分钟', 'cron.days.0': '周日', 'cron.days.1': '周一', 'cron.days.5': '周五',
};
const t = (key, params = {}) => zh[key].replace(/\{(\w+)\}/g, (_, name) => String(params[name]));

test('common cron shapes read as plain words', () => {
  assert.equal(describeCron('0 9 * * *', t), '每天 09:00');
  assert.equal(describeCron('30 18 * * *', t), '每天 18:30');
  assert.equal(describeCron('0 */12 * * *', t), '每 12 小时');
  assert.equal(describeCron('0 * * * *', t), '每小时');
  assert.equal(describeCron('*/15 * * * *', t), '每 15 分钟');
  assert.equal(describeCron('0 9 * * 1', t), '每周一 09:00');
  assert.equal(describeCron('0 9 * * 7', t), '每周日 09:00');
  assert.equal(describeCron('0 9 * * 1-5', t), '工作日 09:00');
  assert.equal(describeCron('5 8 1 * *', t), '每月 1 日 08:05');
});

test('other expressions are left for verbatim display', () => {
  for (const cron of ['0 9 * 1 *', '0 9,18 * * *', '0 9 * * 1,3', '61 9 * * *', '0 9 1 * 1', '@daily', '', '0 0 9 * * *', '5-10 * * * *'])
    assert.equal(describeCron(cron, t), null, cron);
});
