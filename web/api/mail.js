import { authed, push, bad } from "./_outbox.js";

// The mail tab's three asks. Everything here is refused at the edge rather
// than handed to the server to interpret, same as did.js.
//
// Note what is NOT here: nothing that sends, and nothing that names a
// recipient. "draft" carries a message handle and what the user wants to say;
// who it goes to is read off that message's From header, on the box. The page
// cannot address an email, and a queue entry cannot approve one — the server
// texts you the draft and the yes happens in Telegram.

const MAIL_HANDLE = /^m[0-9a-f]{6}$/;      // triage.handle(); distinct from ledger handles
const ADDR = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const SAY_MAX = 1000;
const TASK_MAX = 120;

// Everything the tab can ask for about one sender or one message. All of it
// is reversible and none of it deletes anything: resolve hides a row,
// slop/living move one message between the two piles, mute/vouch are standing
// rules about a sender. The inverse of each is in the same list on purpose --
// a control you cannot undo is one you hesitate to use.
const BY_ADDR = new Set(["mute", "unmute", "vouch", "unvouch"]);
const BY_HANDLE = new Set(["resolve", "unresolve", "slop", "living"]);

export default async function handler(req, res) {
  if (req.method !== "POST") return bad(res, 405, "POST only");
  if (!authed(req)) return bad(res, 401, "no");

  const { what, h, say, addr, body } = req.body ?? {};

  let intent;
  if (what === "draft") {
    if (!MAIL_HANDLE.test(String(h ?? "")))
      return bad(res, 400, "h must be a mail handle like m4c9e1b");
    const s = String(say ?? "").trim();
    if (!s) return bad(res, 400, "say what you want to tell them");
    if (s.length > SAY_MAX) return bad(res, 400, `say is over ${SAY_MAX} characters`);
    intent = { kind: "mail_draft_request", h, say: s };
  } else if (BY_ADDR.has(what)) {
    if (!ADDR.test(String(addr ?? "")))
      return bad(res, 400, `${what} needs an email address`);
    intent = { kind: "mail_" + what, addr: String(addr).toLowerCase() };
  } else if (BY_HANDLE.has(what)) {
    if (!MAIL_HANDLE.test(String(h ?? "")))
      return bad(res, 400, "h must be a mail handle like m4c9e1b");
    intent = { kind: "mail_" + what, h };
  } else if (what === "task") {
    if (!MAIL_HANDLE.test(String(h ?? "")))
      return bad(res, 400, "h must be a mail handle like m4c9e1b");
    const b = String(body ?? "").trim();
    if (!b) return bad(res, 400, "a task needs a body");
    if (b.length > TASK_MAX) return bad(res, 400, `task is over ${TASK_MAX} characters`);
    // from_mail is provenance: fold() carries source onto the item, so the
    // task can be traced back to the email it came from with no new schema.
    intent = { kind: "capture", body: b, from_mail: h };
  } else {
    return bad(res, 400, "what must be draft, task, or one of " +
      [...BY_ADDR, ...BY_HANDLE].join(", "));
  }

  try {
    await push(intent);
  } catch (e) {
    return bad(res, 502, e.message);
  }
  return res.status(202).json({ ok: true, queued: what });
}
