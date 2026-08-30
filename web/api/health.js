import { authed, push, bad } from "./_outbox.js";

// Four shapes, one queue, same rule as everything else here: the page cannot
// write. It proposes a meal, a set, a weigh-in or an undo, and the box — the
// ledger's only writer — decides what that means and records it.
//
// The page already knows the calories, because the shelf lives on the page.
// This still checks them, because a queue anyone holding the token can reach
// is not a place to trust arithmetic that arrived over the wire.

export default async function handler(req, res) {
  if (req.method !== "POST") return bad(res, 405, "POST only");
  if (!authed(req)) return bad(res, 401, "no");

  const b = req.body ?? {};
  let intent;

  if (b.what === "eat") {
    const label = String(b.label ?? "").trim();
    const kcal = Number(b.kcal);
    const protein = Number(b.protein ?? 0);
    if (!label) return bad(res, 400, "a meal needs a name");
    if (!Number.isFinite(kcal) || kcal <= 0 || kcal > 5000)
      return bad(res, 400, "calories should land between 1 and 5000");
    if (!Number.isFinite(protein) || protein < 0 || protein > 300)
      return bad(res, 400, "protein should land between 0 and 300");
    intent = { kind: "eat", label: label.slice(0, 60),
               kcal: Math.round(kcal), protein: Math.round(protein) };

  } else if (b.what === "lift") {
    const ex = String(b.ex ?? "").trim();
    if (!ex) return bad(res, 400, "a lift needs an exercise");
    if (!Array.isArray(b.sets) || !b.sets.length)
      return bad(res, 400, "a lift needs at least one set");
    // A set with no reps is not a set. Weight may be zero — that is bodyweight,
    // which is most of program B.
    const sets = b.sets.slice(0, 12)
      .map((s) => ({ w: Number(s?.w ?? 0), r: Number(s?.r ?? 0) }))
      .filter((s) => Number.isFinite(s.w) && Number.isFinite(s.r)
                     && s.r > 0 && s.r <= 200 && s.w >= 0 && s.w <= 1000);
    if (!sets.length) return bad(res, 400, "no set had reps in it");
    intent = { kind: "lift", ex: ex.slice(0, 60), sets,
               program: b.program === "A" ? "A" : "B" };

  } else if (b.what === "weigh") {
    const lb = Number(b.lb);
    if (!Number.isFinite(lb) || lb < 80 || lb > 400)
      return bad(res, 400, "that weight is not a person");
    intent = { kind: "weigh", lb: Math.round(lb * 10) / 10 };

  } else if (b.what === "undo") {
    // short_id() is the last six of a uuid, so this is the whole alphabet
    const id = String(b.id ?? "").trim();
    if (!/^[0-9a-f]{6}$/.test(id)) return bad(res, 400, "undo needs an entry handle");
    intent = { kind: "body_undo", id };

  } else {
    return bad(res, 400, "what should be eat, lift, weigh or undo");
  }

  try {
    await push({ ...intent, ts: new Date().toISOString() });
  } catch (e) {
    return bad(res, 502, e.message);
  }
  return res.status(202).json({ ok: true });
}
