const API = (
  import.meta.env.VITE_API_BASE ||
  "http://127.0.0.1:8000"
).replace(/\/+$/, "");

export const API_BASE = API;

export function isNetworkError(err) {
  if (!err) return false;
  if (err instanceof TypeError) return true;
  const msg = String(err.message || err).toLowerCase();
  return (
    msg.includes("failed to fetch") ||
    msg.includes("networkerror") ||
    msg.includes("load failed") ||
    msg.includes("network request failed")
  );
}

export const LANGUAGE_LOCALES = {
  English: "en-IN",
  Hindi: "hi-IN",
  Kannada: "kn-IN",
  Telugu: "te-IN",
};

export async function req(path, options = {}) {
  const res = await fetch(API + path, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data.detail || "Request failed");
  }
  return data;
}
