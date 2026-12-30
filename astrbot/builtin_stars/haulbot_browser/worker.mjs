import { spawn } from 'node:child_process';
import { constants } from 'node:fs';
import { access, mkdir } from 'node:fs/promises';
import path from 'node:path';
import { createInterface } from 'node:readline';
import { fileURLToPath } from 'node:url';
import { BrowserService } from './browser.mjs';

const write = value => process.stdout.write(JSON.stringify(value) + '\n');
let service;
let closing = false;

const exists = async file => {
  try { await access(file, constants.X_OK); return true; } catch { return false; }
};

async function configure(params) {
  if (service) return {};
  if (!params || typeof params.root !== 'string' || !params.root) throw new Error('Invalid browser root');
  const root = path.resolve(params.root);
  const browserRoot = path.join(root, 'profiles');
  await mkdir(browserRoot, { recursive: true });
  const { chromium } = await import('playwright');
  const cli = fileURLToPath(new URL('playwright-cli.js', import.meta.resolve('@playwright/cli/package.json')));
  const executablePath = chromium.executablePath();
  const runtime = {
    installed: () => exists(executablePath),
    install: () => new Promise((resolve, reject) => {
      const child = spawn(process.execPath, [cli, 'install-browser', 'chromium', '--no-shell'], {
        cwd: root,
        // Reuse Playwright's versioned cache without deleting other applications' browsers.
        env: { ...process.env, NO_UPDATE_NOTIFIER: '1', PLAYWRIGHT_SKIP_BROWSER_GC: '1' },
        stdio: 'ignore',
        windowsHide: true,
      });
      child.once('error', reject);
      child.once('close', code => code === 0 ? resolve() : reject(new Error('Chromium install failed')));
    }),
    launch: key => chromium.launchPersistentContext(path.join(browserRoot, key), {
      headless: true,
      executablePath,
      viewport: { width: 1280, height: 800 },
    }),
  };
  service = new BrowserService(runtime, (event, data) => write({ event, data }));
  return {};
}

async function dispatch(method, params = {}) {
  if (method === 'configure') return configure(params);
  if (method === 'shutdown') {
    closing = true;
    await service?.shutdown();
    service = undefined;
    return {};
  }
  if (!service) throw new Error('Browser worker is not configured');
  return service.dispatch(method, params);
}

const input = createInterface({ input: process.stdin, crlfDelay: Infinity });
input.on('line', async line => {
  let request;
  try {
    if (line.length > 4 * 1024 * 1024) throw new Error('Protocol line is too large');
    request = JSON.parse(line);
    if (!request || typeof request.id !== 'string' || typeof request.method !== 'string')
      throw new Error('A request id and method are required');
    if (closing) return;
    write({ id: request.id, ok: true, result: await dispatch(request.method, request.params || {}) });
    if (request.method === 'shutdown') {
      input.close();
      process.stdin.destroy();
    }
  } catch {
    write({ id: request?.id ?? null, ok: false, error: { message: 'Browser worker request failed' } });
  }
});
const finish = async () => {
  if (closing) return;
  closing = true;
  await service?.shutdown();
  input.close();
};
input.once('close', finish);
process.once('SIGTERM', finish);
process.once('SIGINT', finish);

