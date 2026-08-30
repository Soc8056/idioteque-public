import { authed, bad } from "./_outbox.js";

// Reading state used to be a plain fetch of today.json from this repo. That
// meant the server committed here every time the state changed — roughly
// every minute — and every commit is a Vercel deployment. The free tier
// allows a hundred a day. So state travels through the same queue the
// writes do, and this repo now changes only when the code does.

const URL_ = process.env.UPSTASH_REDIS_REST_URL;
const TOKEN = process.env.UPSTASH_REDIS_REST_TOKEN;
const KEYS = { today: "idioteque:today", calendar: "idioteque:calendar",
               study: "ultralearn:study" };

async function read(key) {
  const r = await fetch(`${URL_}/get/${encodeURIComponent(key)}`, {
    headers: { Authorization: `Bearer ${TOKEN}` },
    cache: "no-store",
  });
  if (!r.ok) throw new Error(`queue said ${r.status}`);
  const { result } = await r.json();
  // null means the publisher has not written for 15 minutes and the key
  // expired. Say nothing rather than serving yesterday as though it's now.
  return result ? JSON.parse(result) : null;
}

export default async function handler(req, res) {
  if (!authed(req)) return bad(res, 401, "no");
  if (!URL_ || !TOKEN) return bad(res, 503, "queue not configured");

  const which = String(req.query?.which ?? "all");
  try {
    const out = {};
    if (which === "all" || which === "today") out.today = await read(KEYS.today);
    if (which === "all" || which === "calendar") out.calendar = await read(KEYS.calendar);
    // Written by the laptop, not the box, so it goes missing whenever the
    // laptop has not run. null here means exactly that and the page says so
    // — it must never be rendered as "nothing to study".
    if (which === "all" || which === "study") out.study = await read(KEYS.study);
    res.setHeader("Cache-Control", "no-store");
    return res.status(200).json(out);
  } catch (e) {
    return bad(res, 502, e.message);
  }
}
