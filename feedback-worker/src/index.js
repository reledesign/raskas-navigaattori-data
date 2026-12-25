const SCHEMA_VERSION = 1;
const MAX_BODY_BYTES = 2048;
const RATE_LIMIT_WINDOW_MS = 60 * 60 * 1000;
const RATE_LIMIT_MAX = 30;

const ITEM_ID_RE = /^(?:osm_[a-z]+_[0-9]+|tievelho:[A-Za-z0-9._:-]{1,180})$/;
const INSTALL_ID_RE =
  /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

const CORS_HEADERS = {
  'Access-Control-Allow-Origin': '*',
  'Access-Control-Allow-Methods': 'GET, POST, OPTIONS',
  'Access-Control-Allow-Headers': 'Content-Type',
};

function jsonResponse(body, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: {
      'Content-Type': 'application/json; charset=utf-8',
      'Cache-Control': 'no-store',
      ...CORS_HEADERS,
    },
  });
}

async function hashInstallId(installId) {
  const data = new TextEncoder().encode(installId.toLowerCase());
  const digest = await crypto.subtle.digest('SHA-256', data);
  return Array.from(new Uint8Array(digest))
    .map((byte) => byte.toString(16).padStart(2, '0'))
    .join('');
}

async function handleVote(request, env) {
  let rawBody;
  try {
    rawBody = await request.text();
  } catch {
    return jsonResponse({ ok: false, error: 'invalid_body' }, 400);
  }
  if (new TextEncoder().encode(rawBody).length > MAX_BODY_BYTES) {
    return jsonResponse({ ok: false, error: 'payload_too_large' }, 413);
  }

  let body;
  try {
    body = JSON.parse(rawBody);
  } catch {
    return jsonResponse({ ok: false, error: 'invalid_json' }, 400);
  }
  if (!body || typeof body !== 'object' || Array.isArray(body)) {
    return jsonResponse({ ok: false, error: 'invalid_json' }, 400);
  }

  const itemId = typeof body.itemId === 'string' ? body.itemId.trim() : '';
  const vote = body.vote;
  const installId =
    typeof body.installId === 'string' ? body.installId.trim() : '';

  if (!ITEM_ID_RE.test(itemId)) {
    return jsonResponse({ ok: false, error: 'invalid_item_id' }, 400);
  }
  if (vote !== 'yes' && vote !== 'no') {
    return jsonResponse({ ok: false, error: 'invalid_vote' }, 400);
  }
  if (!INSTALL_ID_RE.test(installId)) {
    return jsonResponse({ ok: false, error: 'invalid_install_id' }, 400);
  }

  const installHash = await hashInstallId(installId);
  const now = new Date();
  const nowIso = now.toISOString();
  const windowStart = Math.floor(now.getTime() / RATE_LIMIT_WINDOW_MS);

  await env.DB.prepare(
    `INSERT INTO rate_limits (install_hash, window_start, count, updated_at)
     VALUES (?, ?, 1, ?)
     ON CONFLICT(install_hash, window_start)
     DO UPDATE SET count = count + 1, updated_at = excluded.updated_at`,
  )
    .bind(installHash, windowStart, nowIso)
    .run();

  const limitRow = await env.DB.prepare(
    `SELECT count FROM rate_limits
     WHERE install_hash = ? AND window_start = ?`,
  )
    .bind(installHash, windowStart)
    .first();
  if (Number(limitRow?.count ?? 0) > RATE_LIMIT_MAX) {
    return jsonResponse({ ok: false, error: 'rate_limited' }, 429);
  }

  await env.DB.prepare(
    `INSERT INTO votes (item_id, install_hash, vote, created_at, updated_at)
     VALUES (?, ?, ?, ?, ?)
     ON CONFLICT(item_id, install_hash)
     DO UPDATE SET vote = excluded.vote, updated_at = excluded.updated_at`,
  )
    .bind(itemId, installHash, vote, nowIso, nowIso)
    .run();

  const counts = await env.DB.prepare(
    `SELECT
       COALESCE(SUM(CASE WHEN vote = 'yes' THEN 1 ELSE 0 END), 0) AS yes,
       COALESCE(SUM(CASE WHEN vote = 'no' THEN 1 ELSE 0 END), 0) AS no
     FROM votes
     WHERE item_id = ?`,
  )
    .bind(itemId)
    .first();

  return jsonResponse({
    ok: true,
    yes: Number(counts?.yes ?? 0),
    no: Number(counts?.no ?? 0),
    myVote: vote,
  });
}

async function handleSummary(env) {
  const rows = await env.DB.prepare(
    `SELECT
       item_id,
       SUM(CASE WHEN vote = 'yes' THEN 1 ELSE 0 END) AS yes,
       SUM(CASE WHEN vote = 'no' THEN 1 ELSE 0 END) AS no
     FROM votes
     GROUP BY item_id
     ORDER BY item_id`,
  ).all();

  const items = (rows.results ?? [])
    .map((row) => ({
      id: row.item_id,
      yes: Number(row.yes ?? 0),
      no: Number(row.no ?? 0),
    }))
    .filter((row) => row.yes + row.no > 0);

  const cutoffWindow = Math.floor(
    (Date.now() - 24 * RATE_LIMIT_WINDOW_MS) / RATE_LIMIT_WINDOW_MS,
  );
  await env.DB.prepare('DELETE FROM rate_limits WHERE window_start < ?')
    .bind(cutoffWindow)
    .run();

  return jsonResponse({
    schemaVersion: SCHEMA_VERSION,
    generatedAt: new Date().toISOString(),
    items,
  });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (request.method === 'OPTIONS') {
      return new Response(null, { status: 204, headers: CORS_HEADERS });
    }

    try {
      if (url.pathname === '/v1/votes' && request.method === 'POST') {
        return await handleVote(request, env);
      }
      if (url.pathname === '/v1/votes/summary' && request.method === 'GET') {
        return await handleSummary(env);
      }
      if (url.pathname === '/health' && request.method === 'GET') {
        return jsonResponse({ ok: true });
      }
      return jsonResponse({ ok: false, error: 'not_found' }, 404);
    } catch (error) {
      console.error('feedback worker error', error);
      return jsonResponse({ ok: false, error: 'internal_error' }, 500);
    }
  },
};
