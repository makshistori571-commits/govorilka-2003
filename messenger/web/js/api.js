export class ApiError extends Error {
  constructor(status, code, message) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
  }
}

/**
 * JSON API helper. Cookies are same-origin. AbortError from fetch is passed
 * through untouched so polling can stop cleanly.
 */
export async function api(path, { method = 'GET', body, raw, headers, signal } = {}) {
  const options = {
    method,
    credentials: 'same-origin',
    signal,
    headers: { ...(headers || {}) },
  };
  if (body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  } else if (raw !== undefined) {
    options.body = raw;
  }

  const response = await fetch(path, options);
  const type = response.headers.get('content-type') || '';
  const data = type.includes('application/json') ? await response.json() : null;

  if (!response.ok || (data && data.ok === false)) {
    throw new ApiError(
      response.status,
      (data && data.error) || 'http_error',
      (data && data.message) || `Ошибка ${response.status}`,
    );
  }
  return data;
}
