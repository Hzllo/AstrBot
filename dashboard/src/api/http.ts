import axios, {
  CanceledError,
  type AxiosError,
  type AxiosInstance,
  type InternalAxiosRequestConfig,
} from 'axios';
import { ref } from 'vue';

declare module 'axios' {
  interface AxiosRequestConfig {
    authSession?: string | null;
  }
}

const AUTH_SESSION_EVENT = 'haulbot-auth-session';
const AUTH_HEADER = 'Authorization';
const LOCALE_HEADER = 'Accept-Language';

let configured = false;
let originalFetch: typeof window.fetch | null = null;

export const httpClient = axios;
export const apiV1Client = axios.create({ baseURL: '/api/v1' });
// Replacing the session also invalidates account-scoped requests already in flight.
export const authSession = ref<{ expiresAt?: string } | null>({});
const requestSessions = new WeakMap<object, unknown>();
const loginsDuringLogout = new WeakSet<object>();

// Only compare login identity here. The server verifies the signature.
function tmsClaims(token: string | null) {
  const payload = token?.split('.')[1];
  if (!payload) return;
  try {
    const claims = JSON.parse(atob(payload.replace(/-/g, '+').replace(/_/g, '/')));
    if (claims.auth_source === 'tms' && typeof claims.sid === 'string' && Number.isFinite(claims.exp))
      return { sid: claims.sid as string, exp: claims.exp as number };
  } catch {
    return;
  }
}

export function getAuthSession(): string | null {
  const token = localStorage.getItem('token');
  return tmsClaims(token)?.sid ?? token;
}

export function applyDashboardRenewal(token: string | null) {
  if (!token || !authSession.value) return;
  const current = tmsClaims(localStorage.getItem('token'));
  const renewed = tmsClaims(token);
  if (!current || !renewed || current.sid !== renewed.sid || renewed.exp <= current.exp) return;
  localStorage.setItem('token', token);
  authSession.value.expiresAt = new Date(renewed.exp * 1000).toISOString();
}

export function setAuthToken(token: string | null) {
  if (token === null) localStorage.removeItem('token');
  else localStorage.setItem('token', token);
  window.dispatchEvent(new Event(AUTH_SESSION_EVENT));
}

export function onAuthSessionChange(changed: () => void) {
  const storageChanged = (event: StorageEvent) => {
    if (
      event.storageArea === localStorage &&
      (event.key === 'token' || event.key === null)
    ) changed();
  };
  window.addEventListener('storage', storageChanged);
  window.addEventListener(AUTH_SESSION_EVENT, changed);
  return () => {
    window.removeEventListener('storage', storageChanged);
    window.removeEventListener(AUTH_SESSION_EVENT, changed);
  };
}

function staleSession(config?: InternalAxiosRequestConfig) {
  if (config?.authSession === undefined) return false;
  const current = getAuthSession();
  // A pending logout can clear the old token before the next login returns.
  if (current === null && authSession.value === null && loginsDuringLogout.has(config)) return false;
  return config.authSession !== current;
}

function getLocale(): string | null {
  return localStorage.getItem('astrbot-locale');
}

function setAxiosHeader(
  headers: InternalAxiosRequestConfig['headers'],
  key: string,
  value: string,
) {
  if (typeof headers.set === 'function') {
    headers.set(key, value);
    return;
  }
  headers[key] = value;
}

function attachAxiosHeaders(config: InternalAxiosRequestConfig) {
  requestSessions.set(config, authSession.value);
  // Dashboard credentials must not be attached to third-party requests.
  try {
    const requestUrl = new URL(axios.getUri(config), window.location.href);
    if (requestUrl.origin !== window.location.origin) return config;
    if (authSession.value === null && config.method === 'post' &&
        ['/api/auth/login', '/api/v1/auth/login'].includes(requestUrl.pathname)) {
      loginsDuringLogout.add(config);
    }
  } catch {
    return config;
  }

  const session = getAuthSession();
  if (config.authSession !== undefined && config.authSession !== session)
    throw new CanceledError('The authenticated session changed.');
  config.authSession = session;
  const token = localStorage.getItem('token');
  if (token) {
    setAxiosHeader(config.headers, AUTH_HEADER, `Bearer ${token}`);
  }

  const locale = getLocale();
  if (locale) {
    setAxiosHeader(config.headers, LOCALE_HEADER, locale);
  }

  return config;
}

function normalizeAxiosError(error: AxiosError) {
  if (staleSession(error.config))
    return Promise.reject(new CanceledError('The authenticated session changed.'));
  if (error.response?.status === 401) {
    let requestPath = '';
    try {
      const url = error.config?.url || '';
      const baseURL = error.config?.baseURL;
      const resolvedUrl =
        url && baseURL && !/^([a-z][a-z\d+\-.]*:)?\/\//i.test(url)
          ? `${baseURL.replace(/\/+$/, '')}/${url.replace(/^\/+/, '')}`
          : url;
      const requestUrl = new URL(resolvedUrl || '/', window.location.origin);
      if (requestUrl.origin === window.location.origin) {
        requestPath = requestUrl.pathname;
      }
    } catch {
      requestPath = '';
    }

    // Logout owns cleanup and must not interrupt a concurrent login challenge.
    const isAuthChallenge =
      [
        '/api/auth/login',
        '/api/auth/logout',
        '/api/auth/setup',
        '/api/auth/setup-status',
        '/api/v1/auth/login',
        '/api/v1/auth/logout',
        '/api/v1/auth/setup',
        '/api/v1/auth/setup-status',
      ].includes(requestPath) ||
      Boolean(
        (
          error.response.data as
            | { data?: { totp_required?: boolean } }
            | undefined
        )?.data?.totp_required,
      );

    if (requestPath.startsWith('/api/') && !isAuthChallenge && error.config &&
        requestSessions.get(error.config) === authSession.value) {
      authSession.value = null;
      [
        'user',
        'token',
        'change_pwd_hint',
        'md5_pwd_hint',
        'password_upgrade_required',
      ].forEach((key) => localStorage.removeItem(key));
      window.dispatchEvent(new Event(AUTH_SESSION_EVENT));

      if (!window.location.hash.startsWith('#/auth/login')) {
        window.location.hash = '/auth/login';
      }
    }
  }

  if (error.response?.status === 429) {
    const data = error.response.data as { message?: string } | undefined;
    if (data?.message) {
      return Promise.reject(data.message);
    }
  }
  return Promise.reject(error);
}

function installAxiosInterceptors(instance: AxiosInstance) {
  instance.interceptors.request.use(attachAxiosHeaders);
  instance.interceptors.response.use((response) => {
    if (staleSession(response.config))
      throw new CanceledError('The authenticated session changed.');
    if (response.config.authSession) applyDashboardRenewal(response.headers?.['x-haulbot-jwt']);
    return response;
  }, normalizeAxiosError);
}

export function fetchWithAuth(input: RequestInfo | URL, init?: RequestInit) {
  const fetchImpl = originalFetch ?? window.fetch.bind(window);
  const credentials = init?.credentials ?? (input instanceof Request ? input.credentials : undefined);
  if (credentials === 'omit') return fetchImpl(input, init);

  // The global fetch wrapper also handles public, cross-origin resources.
  try {
    const requestUrl = new URL(
      input instanceof Request ? input.url : input,
      window.location.href,
    );
    if (requestUrl.origin !== window.location.origin) {
      return fetchImpl(input, init);
    }
  } catch {
    return fetchImpl(input, init);
  }

  const token = localStorage.getItem('token');
  const locale = getLocale();

  if (!token && !locale) {
    return fetchImpl(input, init);
  }

  const requestHeaders =
    typeof input !== 'string' && 'headers' in input
      ? (input as Request).headers
      : undefined;
  const headers = new Headers(init?.headers || requestHeaders);

  if (token && !headers.has(AUTH_HEADER)) {
    headers.set(AUTH_HEADER, `Bearer ${token}`);
  }
  if (locale && !headers.has(LOCALE_HEADER)) {
    headers.set(LOCALE_HEADER, locale);
  }

  return fetchImpl(input, { ...init, headers }).then(response => {
    applyDashboardRenewal(response.headers.get('X-HaulBot-JWT'));
    return response;
  });
}

export function setupHttpClient() {
  if (configured) {
    return;
  }

  installAxiosInterceptors(axios);
  installAxiosInterceptors(apiV1Client);

  originalFetch = window.fetch.bind(window);
  window.fetch = fetchWithAuth;

  configured = true;
}
