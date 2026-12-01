// One public, synthetic query before building a package or sending corpus text.
import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";

const embedding = new URL(process.env.ZVEC_GREP_ENDPOINT);
const key = process.env.ZVEC_GREP_API_KEY?.trim();
assert.ok(
  key &&
    !/[\r\n]/.test(key) &&
    embedding.protocol === "https:" &&
    !embedding.username &&
    !embedding.password &&
    !embedding.search &&
    !embedding.hash,
);
const model = "qwen3.7-text-rerank";
const query = "What color is the sky?";
const documents = ["The daytime sky is blue.", "A chair is furniture."];
const base = embedding.pathname
  .replace(/\/(?:embeddings|reranks)\/?$/, "")
  .replace(/\/$/, "");
assert.ok(base.endsWith("/v1"), "expected a Qwen v1 endpoint");
const target = new URL(embedding);
target.pathname =
  base.replace(/\/compatible-mode\/v1$/, "/compatible-api/v1") + "/reranks";

function probe(label, url, body, valid) {
  assert.equal(url.origin, embedding.origin);
  // curl uses the runner's HTTPS proxy settings, as the Rust client does.
  // Pass the secret via stdin, and keep redirects disabled.
  const response = spawnSync(
    "curl",
    [
      "--disable",
      "--silent",
      "--connect-timeout",
      "12",
      "--max-time",
      "30",
      "--proto",
      "=https",
      "--header",
      "@-",
      "--header",
      "Content-Type: application/json",
      "--data-binary",
      JSON.stringify(body),
      "--write-out",
      "%{http_code}",
      url.href,
    ],
    { input: `Authorization: Bearer ${key}\n`, encoding: "utf8" },
  );
  if (response.status !== 0) {
    console.log(
      `${label}: transport failed, curl exit ${response.status ?? "unknown"}`,
    );
    return false;
  }
  const status = Number(response.stdout.slice(-3));
  let result;
  try {
    result = JSON.parse(response.stdout.slice(0, -3));
  } catch {
    result = {};
  }
  const ok = status >= 200 && status < 300 && valid(result);
  // Provider messages can echo input, authentication details or workspace IDs.
  const code = result?.error?.code ?? result?.code;
  const known = [
    "InvalidApiKey",
    "invalid_api_key",
    "InvalidApiKeyOrToken",
    "AccessDenied",
    "Unauthorized",
    "ModelNotFound",
    "model_not_found",
    "model_not_supported",
    "InvalidParameter",
    "invalid_request_error",
    "AllocationQuota.FreeTierOnly",
    "Arrearage",
    "Throttling",
    "insufficient_quota",
  ];
  console.log(
    `${label}: HTTP ${status}, validated=${ok}${known.includes(code) ? ", provider code=" + code : ""}`,
  );
  return ok;
}

const checkRanks = (results) =>
  Array.isArray(results) &&
  results.length === 2 &&
  new Set(results.map((r) => r.index)).size === 2 &&
  results.every(
    (r) => [0, 1].includes(r.index) && Number.isFinite(r.relevance_score),
  );
if (
  !probe("Compatible rerank", target, { model, query, documents }, (r) =>
    checkRanks(r?.results),
  )
) {
  if (base.endsWith("/compatible-mode/v1")) {
    const native = new URL(embedding);
    native.pathname = base.replace(
      /\/compatible-mode\/v1$/,
      "/api/v1/services/rerank/text-rerank/text-rerank",
    );
    probe(
      "Native rerank",
      native,
      { model, input: { query, documents } },
      (r) => checkRanks(r?.output?.results),
    );
  }
  if (/\/embeddings\/?$/.test(embedding.pathname)) {
    probe(
      "Configured embedding control",
      embedding,
      { model: "qwen3.7-text-embedding", input: ["hello"] },
      (r) =>
        Array.isArray(r?.data?.[0]?.embedding) &&
        r.data[0].embedding.length > 0,
    );
  }
  process.exitCode = 1;
}
