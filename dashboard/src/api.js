// Use the configured API host (local Vite env or Render fallback) for all requests.
export const API = import.meta.env.VITE_API_URL || "https://smart-query-system.onrender.com";

export async function request(path, options = {}) {
  // Attach the saved session token and turn non-success API responses into readable errors.
  const token = localStorage.getItem("access_token");
  const response = await fetch(`${API}${path}`, { ...options, headers: { "Content-Type": "application/json", ...(token ? { Authorization: `Bearer ${token}` } : {}), ...options.headers } });
  if (!response.ok) throw new Error((await response.json().catch(() => ({}))).detail || "Request failed");
  return response.status === 204 ? null : response.json();
}
