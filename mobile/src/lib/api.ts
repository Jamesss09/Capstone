import { fetch as expoFetch } from 'expo/fetch';
import { type File } from 'expo-file-system';

const configuredUrl = process.env.EXPO_PUBLIC_API_URL?.trim();

export const preview = process.env.EXPO_PUBLIC_SCANNER_PREVIEW === 'true';
export let API_URL = preview ? '' : (configuredUrl || 'http://10.0.2.2:8000/api').replace(/\/$/, '');

export function tunnelUrl(input: string): string {
  const match = /^(?:https:\/\/)?([a-z0-9-]+\.trycloudflare\.com)(?:\/api)?\/?$/i.exec(input.trim());
  if (!match) throw new Error('Enter the HTTPS trycloudflare.com address from your laptop.');
  return `https://${match[1].toLowerCase()}/api`;
}

export function activatePreviewServer(url: string) {
  if (!preview || authHandlers?.getAccessToken()) throw new Error('Server switching is unavailable.');
  API_URL = tunnelUrl(url);
}

export async function checkTunnel(input: string) {
  const url = tunnelUrl(input);
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 12000);
  try {
    const response = await expoFetch(`${url}/me`, {
      headers: { Accept: 'application/json' },
      credentials: 'omit',
      signal: controller.signal,
    });
    if (response.status !== 401 || response.headers.get('x-tmc-preview') !== '1' ||
        (await response.json()).message !== 'Unauthenticated.') {
      throw new Error();
    }
    return url;
  } catch {
    throw new Error('Cannot reach the scanner. Check Docker and the current tunnel address.');
  } finally {
    clearTimeout(timeout);
  }
}

type ValidationErrors = Record<string, string[] | string>;

type ErrorPayload = {
  message?: string;
  errors?: ValidationErrors;
};

type FileUploadOptions = {
  token?: string;
  fieldName: string;
  mimeType: string;
  parameters?: Record<string, string>;
};

type ApiRequestOptions = RequestInit & {
  token?: string;
};

type ApiAuthHandlers = {
  getAccessToken: () => string | null;
  needsRefreshBeforeUpload?: () => boolean;
  refreshAccessToken: () => Promise<string | null>;
  onSessionExpired: () => Promise<void> | void;
};

export type MobileTokenResponse<TUser> = {
  token: string;
  expires_at: string | null;
  refresh_token: string;
  refresh_expires_at: string;
  user: TUser;
};

let authHandlers: ApiAuthHandlers | null = null;
let refreshInFlight: Promise<string> | null = null;
let expirationInFlight: Promise<void> | null = null;

export class ApiError extends Error {
  constructor(
    message: string,
    public readonly status: number,
  ) {
    super(message);
    this.name = 'ApiError';
  }
}

function firstValidationMessage(errors?: ValidationErrors): string | null {
  if (!errors) {
    return null;
  }

  for (const value of Object.values(errors)) {
    if (Array.isArray(value) && value[0]) {
      return value[0];
    }

    if (typeof value === 'string' && value) {
      return value;
    }
  }

  return null;
}

function responseError(payload: ErrorPayload, status: number, fallback: string): ApiError {
  return new ApiError(
    firstValidationMessage(payload.errors) || payload.message || fallback,
    status,
  );
}

function currentToken(fallback?: string): string | undefined {
  if (!fallback) {
    return undefined;
  }

  return authHandlers?.getAccessToken() ?? fallback;
}

async function expireSession(): Promise<void> {
  if (!authHandlers) {
    return;
  }

  expirationInFlight ??= Promise.resolve(authHandlers.onSessionExpired()).finally(() => {
    expirationInFlight = null;
  });

  await expirationInFlight;
}

async function refreshAccessToken(): Promise<string> {
  if (!authHandlers) {
    throw new ApiError('Your session has expired. Please sign in again.', 401);
  }

  refreshInFlight ??= authHandlers
    .refreshAccessToken()
    .then((token) => {
      if (!token) {
        throw new ApiError('Your session has expired. Please sign in again.', 401);
      }

      return token;
    })
    .catch(async (error: unknown) => {
      if (error instanceof ApiError && error.status === 401) {
        await expireSession();
        throw new ApiError('Your session has expired. Please sign in again.', 401);
      }

      throw error;
    })
    .finally(() => {
      refreshInFlight = null;
    });

  return refreshInFlight;
}

export function configureApiAuth(handlers: ApiAuthHandlers): () => void {
  authHandlers = handlers;

  return () => {
    if (authHandlers === handlers) {
      authHandlers = null;
    }
  };
}

// Bound both connection time and reading the reply from a slow tunnel.
async function timedFetch(url: string, options: RequestInit, timeoutMs: number) {
  const controller = new AbortController();
  const cancel = () => controller.abort();
  if (options.signal?.aborted) cancel();
  options.signal?.addEventListener('abort', cancel);
  const timer = setTimeout(cancel, timeoutMs);
  try {
    const response = await expoFetch(url, { ...options, signal: controller.signal });
    const payload = await response.json().catch(() => null);
    if (controller.signal.aborted) throw new ApiError('Request timed out.', 0);
    return { response, payload: payload ?? {} };
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener('abort', cancel);
  }
}

async function fetchJson<T>(
  path: string,
  options: ApiRequestOptions,
  token?: string,
): Promise<{ payload: T & ErrorPayload; status: number; ok: boolean }> {
  const { token: _ignoredToken, headers, ...requestOptions } = options;
  const isMultipart =
    typeof FormData !== 'undefined' && requestOptions.body instanceof FormData;

  try {
    const { response, payload } = await timedFetch(`${API_URL}${path}`, {
      ...requestOptions,
      credentials: preview ? 'omit' : 'include',
      headers: {
        Accept: 'application/json',
        ...(isMultipart ? {} : { 'Content-Type': 'application/json' }),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
        ...headers,
      },
    }, 30000);
    return { payload, status: response.status, ok: response.ok };
  } catch (error) {
    const reason = error instanceof Error && error.message ? ` (${error.message})` : '';

    throw new ApiError(
      `Unable to reach ${path}. Check your Wi-Fi and mobile API address${reason}`,
      0,
    );
  }
}

export async function apiRequest<T>(
  path: string,
  options: ApiRequestOptions = {},
): Promise<T> {
  const bearer = currentToken(options.token);
  let response = await fetchJson<T>(path, options, bearer);

  if (response.status === 401 && bearer && authHandlers) {
    const refreshedToken = await refreshAccessToken();
    response = await fetchJson<T>(path, options, refreshedToken);

    if (response.status === 401) {
      await expireSession();
    }
  }

  if (!response.ok) {
    throw responseError(response.payload, response.status, 'The request could not be completed.');
  }

  return response.payload;
}

async function uploadFile<T>(
  path: string,
  file: File,
  options: FileUploadOptions,
  token?: string,
): Promise<{ payload: T & ErrorPayload; status: number }> {
  const formData = new FormData();

  for (const [key, value] of Object.entries(options.parameters ?? {})) {
    formData.append(key, value);
  }

  formData.append(options.fieldName, file, file.name || 'answer-sheet');

  try {
    // FileSystemUploadTask.start can be rejected by Expo Go before the
    // request reaches Laravel. Expo SDK 58 documents File as a Blob, so use
    // expo/fetch + FormData for a normal multipart request instead.
    const { response, payload } = await timedFetch(`${API_URL}${path}`, {
      method: 'POST',
      credentials: preview ? 'omit' : 'include',
      headers: {
        Accept: 'application/json',
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      },
      body: formData,
    }, 90000);
    return { payload, status: response.status };
  } catch (error) {
    const reason = error instanceof Error && error.message ? ` (${error.message})` : '';

    throw new ApiError(
      `Unable to reach ${path}. Check your Wi-Fi and mobile API address${reason}`,
      0,
    );
  }
}

export async function apiUploadFile<T>(
  path: string,
  file: File,
  options: FileUploadOptions,
): Promise<T> {
  let bearer = currentToken(options.token);
  if (bearer && authHandlers?.needsRefreshBeforeUpload?.()) {
    bearer = await refreshAccessToken();
  }
  let result = await uploadFile<T>(path, file, options, bearer);

  if (result.status === 401 && bearer && authHandlers) {
    const refreshedToken = await refreshAccessToken();
    result = await uploadFile<T>(path, file, options, refreshedToken);

    if (result.status === 401) {
      await expireSession();
    }
  }

  if (result.status < 200 || result.status >= 300) {
    throw responseError(result.payload, result.status, 'The upload could not be completed.');
  }

  return result.payload;
}
