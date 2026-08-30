import { authed, push, bad } from "./_outbox.js";

// Actions the page is allowed to ask for. Anything else is refused here
// rather than being handed to the server to interpret — an allowlist at the
// edge is cheaper than trust.
const ACTIONS = new Set(["done", "drop", "park", "touch", "reopen",
                         "promote", "skip"]);
const HANDLE = /^[0-9a-f]{6}$/;

export default async function handler(req, res) {
  if (req.method !== "POST") return bad(res, 405, "POST only");
  if (!authed(req)) return bad(res, 401, "no");

  const { id, action, ts } = req.body ?? {};
  if (!HANDLE.test(String(id ?? "")))
    return bad(res, 400, "id must be a 6-character handle");
  if (!ACTIONS.has(action))
    return bad(res, 400, `action must be one of ${[...ACTIONS].join(", ")}`);

  try {
    await push({ kind: "did", id, action, ts: ts ?? new Date().toISOString() });
  } catch (e) {
    // Say so plainly. The page keeps the tick pending and retries; what it
    // must never do is show a green box for something that did not save.
    return bad(res, 502, e.message);
  }
  return res.status(202).json({ ok: true, queued: { id, action } });
}
