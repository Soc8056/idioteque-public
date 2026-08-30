import { authed, pushTo, bad, STUDY_QUEUE } from "./_outbox.js";

// What the study tab is allowed to ask for. Allowlisted at the edge for the
// same reason did.js does it: refusing a bad shape here is cheaper than
// trusting whatever drains the queue to interpret it.
//
// Note what is NOT here. Nothing that advances a mastery level, because
// nothing on this page can — a self-score reorders the queue and may demote,
// and only a real mark from a professor moves a dimension. The page cannot
// express the thing it is not allowed to do.

const ITEM = /^[0-9a-f]{12,16}$/;
const SCORE = (v) => Number.isInteger(v) && v >= 0 && v <= 4;
const ANSWER_MAX = 8000;

export default async function handler(req, res) {
  if (req.method !== "POST") return bad(res, 405, "POST only");
  if (!authed(req)) return bad(res, 401, "no");

  const { what, item, predicted, self_score, seconds, answer, minutes, cls, q } =
    req.body ?? {};

  let intent;
  if (what === "attempt") {
    if (!ITEM.test(String(item ?? "")))
      return bad(res, 400, "item must be an item id");
    if (!SCORE(self_score))
      return bad(res, 400, "self_score must be a whole number from 0 to 4");
    if (predicted != null && !SCORE(predicted))
      return bad(res, 400, "predicted must be a whole number from 0 to 4");
    const a = String(answer ?? "");
    if (a.length > ANSWER_MAX)
      return bad(res, 400, `answer is over ${ANSWER_MAX} characters`);
    intent = {
      kind: "attempt", item, self_score,
      predicted: predicted ?? null,
      seconds: Number.isFinite(seconds) ? Math.max(0, Math.round(seconds)) : null,
      answer: a || null,
    };
  } else if (what === "done") {
    const m = Number(minutes);
    if (!Number.isFinite(m) || m <= 0 || m > 600)
      return bad(res, 400, "minutes must be a positive number under 600");
    intent = { kind: "session_done", minutes: Math.round(m) };
  } else if (what === "ask") {
    const question = String(q ?? "").trim();
    if (!question) return bad(res, 400, "ask what?");
    if (!String(cls ?? "").trim()) return bad(res, 400, "ask needs a class");
    intent = {
      kind: "ask", class: String(cls).trim(), q: question,
      rid: Math.random().toString(36).slice(2, 10),
    };
  } else {
    return bad(res, 400, "what must be attempt, done, or ask");
  }

  try {
    await pushTo(STUDY_QUEUE, intent);
  } catch (e) {
    // The laptop drains this, and it may be shut. That is a normal state and
    // the queue holds. What must never happen is the page claiming a saved
    // answer that is not in the queue.
    return bad(res, 502, e.message);
  }
  return res.status(202).json({ ok: true, queued: what });
}
