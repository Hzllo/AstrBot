import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const source = readFileSync(new URL("../src/components/chat/Chat.vue", import.meta.url), "utf8");
const style = source.slice(source.indexOf("<style scoped>"));

function rule(selector) {
  const match = style.match(new RegExp(`(?:^|\\n)${selector.replace(/[.]/g, "\\.")}\\s*\\{([^}]*)\\}`));
  assert.ok(match, `missing rule ${selector}`);
  return match[1];
}

test("bot names and their sessions render with separate level classes", () => {
  const header = source.match(/<div class="([^"]*)">\s*<button[^>]*class="session-section-toggle"[^>]*\n[^>]*collapsedBots/)?.[1];
  assert.equal(header, "bot-header");
  const row = source.match(/v-for="item in botSidebarItems\(bot\)"[\s\S]*?class="([^"]*)"/)?.[1];
  assert.equal(row, "session-item bot-session-item");
  assert.doesNotMatch(row, /bot-header|sidebar-section-header/);
});

test("a bot's sessions sit one step below the bot name and win over the base title rule", () => {
  assert.match(rule(".bot-header"), /font-size:\s*14px;[\s\S]*font-weight:\s*600;/);
  const session = rule(".bot-session-item .session-title");
  assert.match(session, /font-size:\s*13px;/);
  assert.match(session, /font-weight:\s*400;/);
  assert.match(session, /color:\s*rgba\(var\(--v-theme-on-surface\),\s*0\.7\);/);
  assert.match(rule(".bot-session-item.active .session-title"), /font-weight:\s*500;/);
  // Sessions sit 12px further in than the bot name, joined by a guide line.
  assert.match(rule(".bot-session-item"), /padding-left:\s*46px;/);
  assert.match(rule(".bot-session-item::before"), /background:\s*rgba\(var\(--v-theme-on-surface\),\s*0\.16\);/);
  assert.match(rule(".bot-session-item.active::before"), /width:\s*2px;[\s\S]*background:\s*rgb\(var\(--v-theme-primary\)\);/);
  // The generic title rule has lower specificity, so it cannot undo the step down;
  // no other rule may target session titles more specifically.
  assert.match(rule(".session-title"), /font-size:\s*14px;/);
  const titleSelectors = [...style.matchAll(/(?:^|\n)([^{}\n]*\.session-title[^{}\n]*)\{/g)].map((m) => m[1].trim());
  assert.deepEqual(titleSelectors.sort(), [
    ".bot-session-item .session-title",
    ".bot-session-item.active .session-title",
    ".session-title",
  ].sort());
});
