export class ApiError extends Error {
  constructor(status, message) {
    super(message);
    this.status = status;
  }
}

// Every admin call carries the custom header the server requires (browsers never add it cross-site).
export async function api(path, { method = "GET", body, team } = {}) {
  const headers = { "X-Tomato-Admin": "1" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  if (team) headers["X-Tomato-Team"] = team;
  const response = await fetch(path, {
    method,
    headers,
    credentials: "same-origin",
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    if (response.status === 401 && !path.endsWith("/login")) window.dispatchEvent(new Event("admin:signed-out"));
    throw new ApiError(response.status, errorText(data, response.status));
  }
  return data;
}

function errorText(data, status) {
  if (typeof data.detail === "string") return data.detail;
  const first = Array.isArray(data.detail) ? data.detail[0] : null;
  if (first?.msg) return `${first.loc?.slice(-1)[0] ?? "input"}: ${first.msg.replace(/^Value error, /, "")}`;
  return `Request failed (${status})`;
}

export const query = params =>
  new URLSearchParams(Object.entries(params).filter(([, value]) => value !== undefined && value !== null && value !== "")).toString();
