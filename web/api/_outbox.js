// Shared by the two write endpoints.
//
// The page never touches the ledger. It drops an intent in a queue and the
// server — the single writer — decides what that means and records it. That
// is the whole reason this file is three lines of Redis and not an API.

const URL_ = process.env.UPSTASH_REDIS_REST_URL;
const TOKEN = process.env.UPSTASH_REDIS_REST_TOKEN;
const SECRET = process.env.IDIOTEQUE_WRITE_KEY;
const QUEUE = "idioteque:outbox";

export function authed(req) {
  const given = req.headers["x-idioteque-key"];
  return Boolean(SECRET) && given === SECRET;
}

export async function pushTo(queue, intent) {
  if (!URL_ || !TOKEN) throw new Error("outbox not configured");
  const body = encodeURIComponent(JSON.stringify(intent));
  const r = await fetch(`${URL_}/lpush/${queue}/${body}`, {
    method: "POST",
    headers: { Authorization: `Bearer ${TOKEN}` },
  });
  if (!r.ok) throw new Error(`outbox rejected it (${r.status})`);
  return r.json();
}

export async function push(intent) {
  return pushTo(QUEUE, intent);
}

// Study answers go to their own queue and are drained by the laptop, not by
// the box. Same reason the box is the ledger's only writer: mastery.jsonl has
// exactly one writer too, and it is the machine that holds the corpus.
export const STUDY_QUEUE = "ultralearn:answers";

export function bad(res, code, msg) {
  return res.status(code).json({ ok: false, error: msg });
}
