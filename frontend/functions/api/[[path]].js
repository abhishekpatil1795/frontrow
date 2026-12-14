const forwardedHeaders = [
  "accept", "authorization", "content-type", "cookie", "hx-request",
  "idempotency-key", "if-none-match", "last-event-id"
];

export async function onRequest({ request, env }) {
  let backend;
  try {
    backend = new URL(env.CLOUD_RUN_ORIGIN);
  } catch {
    return new Response("The booking API is not configured.", { status: 503 });
  }
  if (backend.protocol !== "https:" || !backend.hostname.endsWith(".run.app") ||
      backend.username || backend.password || backend.port) {
    return new Response("Invalid booking API origin.", { status: 503 });
  }
  const source = new URL(request.url);
  const path = source.pathname.slice(4);
  if (!path.startsWith("/") || path.startsWith("//") || path.startsWith("/webhooks/")) {
    return new Response("Not found", { status: 404 });
  }
  // Set pathname separately so a user-controlled path cannot select a host.
  backend.pathname = path;
  backend.search = source.search;
  const headers = new Headers();
  for (const key of forwardedHeaders) {
    if (request.headers.has(key)) headers.set(key, request.headers.get(key));
  }
  const address = request.headers.get("CF-Connecting-IP");
  if (address && env.FRONTROW_PROXY_SECRET) {
    headers.set("X-Frontrow-Client-IP", address);
    headers.set("X-Frontrow-Proxy-Key", env.FRONTROW_PROXY_SECRET);
  }
  const method = request.method;
  const upstream = await fetch(backend, {
    method, headers, redirect: "manual",
    body: method === "GET" || method === "HEAD" ? undefined : request.body,
  });
  return new Response(upstream.body, {
    status: upstream.status, statusText: upstream.statusText, headers: upstream.headers,
  });
}
