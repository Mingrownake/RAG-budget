// Safe diagnostic bridge over the official OpenCode V2 @opencode/client.
//
// Authentication is handled inside @opencode/client through Service.discover()
// and Service.headers(endpoint). Credentials, authorization headers and raw API
// responses never leave this process. Only selected, non-secret fields are
// printed as one JSON object; no prompt or generation operation is exposed.
import { readFileSync } from "node:fs";
import { ClientError, OpenCode, isSessionNotFoundError } from "@opencode/client";
import { Service } from "@opencode/client/service";

const MODEL_PROVIDER_ID = "opencode-go";
const MODEL_ID = "deepseek-v4.1-flash";
const DENY_ALL_RULE = { action: "*", resource: "*", effect: "deny" };
const REQUEST_TIMEOUT_MS = 15_000;
const MAX_INPUT_BYTES = 32 * 1024;

function safeTag(error) {
  if (error && typeof error === "object") {
    if (typeof error._tag === "string" && /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(error._tag)) {
      return error._tag;
    }
    if (error instanceof ClientError || error.name === "ClientError") {
      const reason = typeof error.reason === "string" && /^[A-Za-z]{1,32}$/.test(error.reason)
        ? error.reason
        : "Unknown";
      return `ClientError:${reason}`;
    }
    if (typeof error.name === "string" && /^[A-Za-z][A-Za-z0-9_.-]{0,63}$/.test(error.name)) {
      return error.name;
    }
  }
  return "UnknownError";
}

function fail(tag) {
  return { ok: false, error: { tag } };
}

function isLoopbackEndpoint(raw) {
  try {
    const url = new URL(raw);
    const host = url.hostname.toLowerCase();
    const loopback = host === "127.0.0.1" || host === "::1" || host === "[::1]";
    return (
      (url.protocol === "http:" || url.protocol === "https:") &&
      loopback &&
      !url.username &&
      !url.password &&
      (url.pathname === "/" || url.pathname === "")
    );
  } catch {
    return false;
  }
}

function validSessionID(value) {
  return (
    typeof value === "string" &&
    value.startsWith("ses") &&
    value.length >= 4 &&
    value.length <= 256 &&
    !/[/\\?#]/.test(value) &&
    [...value].every((ch) => {
      const code = ch.charCodeAt(0);
      return code >= 33 && code <= 126;
    })
  );
}

function validLocation(value) {
  return (
    typeof value === "string" &&
    value.length > 0 &&
    value.length <= 2048 &&
    ![...value].some((ch) => ch.charCodeAt(0) < 32 || ch.charCodeAt(0) === 127)
  );
}

function selectedSession(info) {
  if (!info || typeof info !== "object") {
    return {
      session_id: null,
      parent_present: null,
      fork_present: null,
      model: null,
      location: null,
      permissions: null,
    };
  }
  const model = info.model && typeof info.model === "object"
    ? {
        id: info.model.id,
        providerID: info.model.providerID,
        ...(info.model.variant !== undefined ? { variant: info.model.variant } : {}),
      }
    : null;
  const location = info.location && typeof info.location === "object"
    ? { directory: info.location.directory }
    : null;
  return {
    session_id: typeof info.id === "string" ? info.id : null,
    parent_present: info.parentID !== undefined && info.parentID !== null && info.parentID !== "",
    fork_present: info.fork !== undefined && info.fork !== null,
    model,
    location,
    permissions: info.permissions === undefined ? null : info.permissions,
  };
}

async function withClient(operation) {
  let endpoint;
  try {
    endpoint = await Service.discover();
  } catch (error) {
    return fail(safeTag(error));
  }
  if (!endpoint) return fail("ServiceUnavailableError");
  if (!isLoopbackEndpoint(endpoint.url)) return fail("ForbiddenError");
  const client = OpenCode.make({
    baseUrl: endpoint.url,
    headers: Service.headers(endpoint),
  });
  const options = { signal: AbortSignal.timeout(REQUEST_TIMEOUT_MS) };
  try {
    return await operation(client, options);
  } catch (error) {
    return fail(safeTag(error));
  }
}

async function run(request) {
  if (!request || typeof request !== "object" || typeof request.operation !== "string") {
    return fail("InvalidRequestError");
  }
  switch (request.operation) {
    case "service_info":
      return withClient(async (client, options) => {
        const info = await client.server.info(options);
        return {
          ok: true,
          version: typeof info?.version === "string" ? info.version : null,
          pid: Number.isInteger(info?.pid) ? info.pid : null,
        };
      });
    case "model_list": {
      if (!validLocation(request.location)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        const result = await client.model.list({ location: { directory: request.location } }, options);
        const data = Array.isArray(result?.data) ? result.data : [];
        const match = data.find(
          (item) =>
            item &&
            item.providerID === MODEL_PROVIDER_ID &&
            (item.id === MODEL_ID || item.modelID === MODEL_ID),
        );
        return {
          ok: true,
          location: result?.location && typeof result.location.directory === "string"
            ? { directory: result.location.directory }
            : null,
          model_count: data.length,
          target_present: Boolean(match),
          target_type: typeof match?.type === "string" ? match.type : null,
          target_enabled: typeof match?.enabled === "boolean" ? match.enabled : null,
          target_status: typeof match?.status === "string" ? match.status : null,
        };
      });
    }
    case "create_session": {
      if (!validLocation(request.location)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        const created = await client.session.create(
          {
            model: { id: MODEL_ID, providerID: MODEL_PROVIDER_ID },
            location: { directory: request.location },
            permissions: [{ ...DENY_ALL_RULE }],
          },
          options,
        );
        return { ok: true, ...selectedSession(created) };
      });
    }
    case "get_session": {
      if (!validSessionID(request.session_id)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        const info = await client.session.get({ sessionID: request.session_id }, options);
        return { ok: true, ...selectedSession(info) };
      });
    }
    case "messages": {
      if (!validSessionID(request.session_id)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        const result = await client.message.list(
          { sessionID: request.session_id, order: "asc" },
          options,
        );
        return {
          ok: true,
          count: Array.isArray(result?.data) ? result.data.length : null,
          cursor_next_present: Boolean(result?.cursor?.next),
        };
      });
    }
    case "delete_session": {
      if (!validSessionID(request.session_id)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        await client.session.remove({ sessionID: request.session_id }, options);
        return { ok: true };
      });
    }
    case "verify_absent": {
      if (!validSessionID(request.session_id)) return fail("InvalidRequestError");
      return withClient(async (client, options) => {
        try {
          await client.session.get({ sessionID: request.session_id }, options);
          return { ok: true, absent: false };
        } catch (error) {
          if (isSessionNotFoundError(error)) return { ok: true, absent: true };
          throw error;
        }
      });
    }
    default:
      return fail("InvalidRequestError");
  }
}

async function main() {
  let request;
  try {
    const raw = readFileSync(0, "utf8");
    if (Buffer.byteLength(raw, "utf8") > MAX_INPUT_BYTES) {
      process.stdout.write(JSON.stringify(fail("InvalidRequestError")));
      return;
    }
    request = JSON.parse(raw);
  } catch {
    process.stdout.write(JSON.stringify(fail("InvalidRequestError")));
    return;
  }
  let result;
  try {
    result = await run(request);
  } catch (error) {
    result = fail(safeTag(error));
  }
  process.stdout.write(JSON.stringify(result));
}

await main();
