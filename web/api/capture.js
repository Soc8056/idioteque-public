import { authed, push, bad } from "./_outbox.js";

const TRACKS = new Set(["commit", "idea"]);

export default async function handler(req, res) {
  if (req.method !== "POST") return bad(res, 405, "POST only");
  if (!authed(req)) return bad(res, 401, "no");

  const { body, due, track } = req.body ?? {};
  const text = String(body ?? "").trim();
  // Capture never asks a question and never fails on judgement. The only
  // thing refused here is nothing at all.
  if (!text) return bad(res, 400, "needs something to capture");
  if (text.length > 500) return bad(res, 400, "that's longer than a commitment");
  if (track && !TRACKS.has(track)) return bad(res, 400, "track is commit or idea");

  try {
    await push({
      kind: "capture", body: text, due: due ?? null,
      track: track ?? "commit", ts: new Date().toISOString(),
    });
  } catch (e) {
    return bad(res, 502, e.message);
  }
  return res.status(202).json({ ok: true, queued: text.slice(0, 60) });
}
