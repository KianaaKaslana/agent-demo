// mcp-image 0.20.1 sends fixed model IDs. Some OpenAI-compatible relays
// expose the same models under different IDs.
const aliases = new Map(
  [
    ["gpt-image-2.6-flare", process.env.IMAGE_MODEL_FLARE?.trim()],
    ["gpt-image-2.6-sunburst", process.env.IMAGE_MODEL_SUNBURST?.trim()],
  ].filter(([, alias]) => alias),
);

if (aliases.size) {
  const fetchImage = globalThis.fetch;
  const base = (process.env.OPENAI_BASE_URL || "https://api.openai.com/v1").replace(/\/+$/, "");
  const endpoints = new Set([base + "/images/generations", base + "/images/edits"]);

  globalThis.fetch = function fetchWithImageAliases(url, init) {
    if (!endpoints.has(String(url)) || init?.method?.toUpperCase() !== "POST") {
      return fetchImage(url, init);
    }

    let body = init.body;
    if (body instanceof FormData) {
      const alias = aliases.get(body.get("model"));
      if (alias) body.set("model", alias);
    } else if (typeof body === "string") {
      const payload = JSON.parse(body);
      const alias = aliases.get(payload.model);
      if (alias) body = JSON.stringify({ ...payload, model: alias });
    }
    return fetchImage(url, { ...init, body });
  };
}
