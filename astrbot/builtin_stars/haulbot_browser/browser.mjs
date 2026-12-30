function webUrl(value) {
  const url = new URL(value);
  if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password)
    throw new Error('Invalid web address');
  return url.href;
}

function point(page, { x, y }) {
  if (![x, y].every(n => Number.isFinite(n) && n >= 0 && n <= 1))
    throw new Error('Invalid position');
  const { width, height } = page.viewportSize();
  return [Math.min(width - 1, x * width), Math.min(height - 1, y * height)];
}

// Login popups and target=_blank links stay inside this conversation's context.
function currentPage(session) {
  return session.context?.pages().at(-1);
}

async function operate(page, action, input, signal) {
  if (action === 'snapshot')
    return { snapshot: await page.ariaSnapshot({ mode: 'ai', boxes: true, signal }) };
  if (action === 'screenshot') {
    const bytes = await page.screenshot({ type: 'jpeg', quality: 80, signal });
    return { image: bytes.toString('base64') };
  }
  if (signal && ['click', 'fill', 'select'].includes(action)) {
    if (!/^(f\d+)?e\d+$/.test(input.ref)) throw new Error('Invalid page reference');
    const element = page.getByRef(input.ref);
    if (action === 'click') await element.click({ signal });
    if (action === 'fill') await element.fill(input.value, { signal });
    if (action === 'select') await element.selectOption(input.value, { signal });
  } else if (action === 'press') {
    if (!/^(Shift\+)?(Enter|Tab|Escape|Backspace|Delete|Home|End|Arrow(Up|Down|Left|Right)|Page(Up|Down))$|^ControlOrMeta\+a$/.test(input.key))
      throw new Error('Unsupported key');
    await page.keyboard.press(input.key);
  } else if (action === 'insert') {
    await page.keyboard.insertText(input.text);
  } else if (action === 'click') {
    await page.mouse.click(...point(page, input));
  } else if (action === 'scroll') {
    if (signal) {
      if (!['up', 'down'].includes(input.direction)) throw new Error('Invalid direction');
      await page.mouse.move(...point(page, { x: .5, y: .5 }));
      signal.throwIfAborted();
      await page.mouse.wheel(0, (input.direction === 'up' ? -1 : 1) * page.viewportSize().height * .8);
    } else {
      await page.mouse.move(...point(page, input));
      await page.mouse.wheel(input.dx, input.dy);
    }
  } else if (action === 'back') await page.goBack();
  else if (action === 'forward') await page.goForward();
  else if (action === 'reload') await page.reload();
  else throw new Error('Unsupported action');
}

const allowed = {
  agent: ['goto', 'snapshot', 'click', 'fill', 'select', 'press', 'scroll', 'screenshot'],
  user: ['goto', 'status', 'install', 'back', 'forward', 'reload', 'click', 'scroll', 'press', 'insert', 'close', 'takeover', 'release'],
  watch: ['start', 'stop'],
};

export class BrowserService {
  constructor(runtime, notify) {
    this.runtime = runtime;
    this.notify = notify;
    this.sessions = new Map();
    this.installing = false;
  }

  async dispatch(source, { page: key, action, input }) {
    if (!/^[a-f0-9]{64}$/.test(key) || !allowed[source]?.includes(action))
      throw new Error('Invalid browser command');
    let session = this.sessions.get(key);
    if (!session) {
      session = { key, manual: false, watched: false, pending: '', queue: Promise.resolve(), controller: new AbortController() };
      this.sessions.set(key, session);
    }

    // Cancel the whole previous batch, including commands still waiting for a page.
    if (action === 'takeover' || action === 'close' || action === 'stop') {
      session.controller.abort();
      session.controller = new AbortController();
    }
    if (action === 'takeover' || action === 'release') session.manual = action === 'takeover';
    if (source === 'agent' && session.manual) return { manual: true };
    const signal = source === 'agent' ? session.controller.signal : undefined;
    if (source === 'watch') session.watched = action === 'start';
    clearTimeout(session.idle);
    if (!session.watched) {
      // Switching workbenches can briefly remove the iframe. Keep the page for a quick return.
      session.idle = setTimeout(() => this.dispose(session), 5 * 60_000).unref();
    }
    return this.enqueue(session, async () => {
      if (signal?.aborted) return { manual: true };
      let detail;
      try {
        if (source === 'watch') {
          if (session.watched && session.pending && await this.runtime.installed())
            await this.navigate(session, session.pending);
          else await this.stream(session);
        } else if (action === 'install') {
          if (!this.installing && !await this.runtime.installed()) {
            this.installing = true;
            void this.install();
          }
        } else if (action === 'goto') {
          const url = webUrl(input.url);
          if (await this.runtime.installed()) await this.navigate(session, url, signal);
          else session.pending = url;
        } else if (action === 'close') {
          if (session.context?.pages().length > 1) await currentPage(session).close();
          else await this.close(session);
        } else if (!['status', 'takeover', 'release'].includes(action)) {
          const page = currentPage(session);
          if (!session.watched || !page) throw new Error('No visible page');
          detail = await operate(page, action, input, signal);
        }
      } catch (error) {
        if (signal?.aborted) return { manual: true };
        throw error;
      }
      if (signal?.aborted) return { manual: true };
      const state = await this.state(session);
      if (!['status', 'snapshot', 'screenshot'].includes(action))
        this.notify('state', { page: key, ...state });
      return { ...state, ...detail };
    });
  }

  enqueue(session, operation) {
    const result = session.queue.then(operation);
    session.queue = result.catch(() => {});
    return result;
  }

  async state(session, error = '') {
    const page = currentPage(session);
    return {
      available: true,
      installed: await this.runtime.installed(),
      installing: this.installing,
      manual: session.manual,
      title: page ? await page.title().catch(() => '') : '',
      url: page?.url() || session.pending,
      error,
    };
  }

  async publish(session, error = '') {
    const state = await this.state(session, error);
    this.notify('state', { page: session.key, ...state });
  }

  async install() {
    let installed = false;
    try {
      await this.runtime.install();
      installed = await this.runtime.installed();
    } catch {
      // Keep the pending address for a user-initiated retry.
    } finally {
      this.installing = false;
    }
    for (const session of this.sessions.values()) {
      await this.enqueue(session, async () => {
        if (installed && session.pending && session.watched) {
          try {
            await this.navigate(session, session.pending);
          } catch {
            return this.publish(session, 'ACTION_FAILED');
          }
        }
        await this.publish(session, installed ? '' : 'INSTALL_FAILED');
      });
    }
  }

  async navigate(session, url, signal) {
    if (!session.context) {
      const context = session.context = await this.runtime.launch(session.key);
      const refresh = () => this.enqueue(session, async () => {
        if (session.context !== context) return;
        if (!currentPage(session)) await this.close(session);
        else await this.stream(session);
        await this.publish(session);
      });
      const follow = page => {
        page.once('close', refresh);
        page.on('framenavigated', frame => {
          if (frame === page.mainFrame() && page === currentPage(session)) refresh();
        });
      };
      for (const page of context.pages()) follow(page);
      context.on('page', page => {
        follow(page);
        refresh();
      });
    }
    const page = currentPage(session) || await session.context.newPage();
    session.pending = '';
    signal?.throwIfAborted();
    await this.stream(session);
    await page.goto(url, { waitUntil: 'domcontentloaded', signal });
  }

  async stream(session) {
    const page = session.watched ? currentPage(session) : undefined;
    if (session.streaming === page) return;
    if (session.streaming) await session.streaming.screencast.stop().catch(() => {});
    session.streaming = page;
    if (!page) return;
    await page.screencast.start({
      fps: 12, quality: 76,
      onFrame: ({data}) => {
        if (session.streaming === page && session.watched)
          this.notify('frame', { page: session.key, data: data.toString('base64') });
      },
    });
  }

  async close(session) {
    const context = session.context;
    session.context = undefined;
    session.pending = '';
    session.manual = false;
    await this.stream(session);
    await context?.close();
  }

  async dispose(session) {
    clearTimeout(session.idle);
    this.sessions.delete(session.key);
    session.controller.abort();
    await this.enqueue(session, () => this.close(session));
  }

  async shutdown() {
    await Promise.allSettled(Array.from(this.sessions.values(), s => this.dispose(s)));
  }
}
