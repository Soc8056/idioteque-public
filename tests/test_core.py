"""Core tests: ledger, fold, ranker, renderers. Run: python3 -m pytest -q or python3 tests/test_core.py"""
import ast, contextlib, datetime as dt, email, inspect, time, json, os, sys, tempfile, unittest, unittest.mock
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

TMP = tempfile.mkdtemp()
os.environ["IDIOTEQUE_LIFE"] = TMP
os.environ["IDIOTEQUE_DB"] = os.path.join(TMP, "db.sqlite")

from idioteque import body, brief, config, connectors, events, loop, mail, model, project, publish, rank, skills, store, tg, triage


class TestLedger(unittest.TestCase):
    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()

    def test_append_read_roundtrip(self):
        ev = events.append("capture", "test", body="call sam", due=dt.date.today().isoformat())
        evs = events.read()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["id"], ev["id"])

    def test_placeholder_body_rejected(self):
        with self.assertRaises(events.AssertionFailed):
            events.append("capture", "test", body="  TODO ")

    def test_ancient_due_rejected(self):
        with self.assertRaises(events.AssertionFailed):
            events.append("capture", "test", body="x", due="2019-01-01")

    def test_far_future_due_rejected(self):
        with self.assertRaises(events.AssertionFailed):
            events.append("capture", "test", body="x", due="2031-01-01")

    def test_past_alarm_rejected(self):
        with self.assertRaises(events.AssertionFailed):
            events.append("alarm.set", "test", at="2020-01-01T10:00:00-05:00", body="x")

    def test_bad_ref_rejected(self):
        with self.assertRaises(events.AssertionFailed):
            events.append("done", "test", ref="nonexistent", known_ids={"a"})

    def test_bad_line_tolerated(self):
        events.append("capture", "test", body="good")
        with open(config.LEDGER, "a") as f: f.write("NOT JSON\n")
        events.append("capture", "test", body="also good")
        self.assertEqual(len(events.read()), 2)

    def test_no_delete_path_exists(self):
        self.assertFalse(hasattr(events, "delete"))
        self.assertFalse(hasattr(events, "update"))


class TestFoldAndRank(unittest.TestCase):
    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()

    def test_done_removes_from_live(self):
        ev = events.append("capture", "t", body="thing")
        events.append("done", "t", ref=ev["id"])
        live, _, _ = project.fold()
        self.assertEqual(live, [])

    def test_park_moves_to_idea(self):
        ev = events.append("capture", "t", body="thing")
        events.append("park", "t", ref=ev["id"])
        live, _, _ = project.fold()
        self.assertEqual(live[0]["track"], "idea")

    def test_deadline_dominates_fresh_capture(self):
        events.append("capture", "t", body="due soon", due=(dt.date.today()+dt.timedelta(days=1)).isoformat())
        events.append("capture", "t", body="no deadline")
        ranked = rank.rank()
        self.assertEqual(ranked[0][2]["body"], "due soon")

    def test_waiting_boost(self):
        events.append("capture", "t", body="for sam", who="sam")
        events.append("capture", "t", body="solo thing")
        ranked = rank.rank()
        self.assertEqual(ranked[0][2]["body"], "for sam")
        self.assertIn("sam is waiting", ranked[0][1])

    def test_momentum_requires_touch(self):
        ev = events.append("capture", "t", body="a")
        ranked = rank.rank()
        self.assertNotIn("already moving", ranked[0][1])
        events.append("touch", "t", ref=ev["id"])
        ranked = rank.rank()
        self.assertIn("already moving", ranked[0][1])

    def test_empty_says_so(self):
        r = skills.t_what_now("t")
        self.assertTrue(r["empty"])
        self.assertEqual(r["message"], "nothing eligible")

    def test_ideas_never_rank(self):
        events.append("idea", "t", body="someday maybe")
        self.assertEqual(rank.rank(), [])

    def test_size_filter(self):
        events.append("capture", "t", body="big", size="l")
        events.append("capture", "t", body="small", size="s")
        ranked = rank.rank(budget_min=15)
        bodies = [i["body"] for _, _, i in ranked]
        self.assertIn("small", bodies); self.assertNotIn("big", bodies)

    def test_alarm_self_cancels_on_close(self):
        ev = events.append("capture", "t", body="meeting prep")
        events.append("alarm.set", "t", ref=ev["id"], known_ids=project.known_ids(),
                      at=(dt.datetime.now().astimezone()+dt.timedelta(hours=2)).isoformat(), body="meeting in 1h")
        events.append("done", "t", ref=ev["id"])
        _, alarms, _ = project.fold()
        self.assertEqual(alarms, [])


class TestRenderers(unittest.TestCase):
    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()

    def test_no_forbidden_language(self):
        """LAW-2/LAW-4: no diagnosis, no overdue/failure vocabulary — even for a past-due item."""
        events.append("capture", "t", body="old thing", due=dt.date.today().isoformat())
        for text in (brief.render_now(), brief.render_brief()):
            low = text.lower()
            for bad in ("overdue", "late", "failed", "you should have", "avoiding", "streak"):
                self.assertNotIn(bad, low)

    def test_truncation_is_loud(self):
        for i in range(30):
            events.append("capture", "t", body=f"item number {i}")
        out = brief.render_now()
        self.assertIn("more", out)  # P-20

    def test_close_ambiguity_returns_candidates(self):
        events.append("capture", "t", body="email prof smith")
        events.append("capture", "t", body="email prof jones")
        r = skills.t_close("t", action="done", match_text="email prof")
        self.assertIn("candidates", r)
        self.assertTrue(all(c.get("id") for c in r["candidates"]))



class TestStoreDoesNotLeak(unittest.TestCase):
    """The bot went silent for 28h on 22 Aug 2026 because every store call
    opened a connection that `with` never closed. At 1024 fds sqlite says
    'unable to open database file' and the loop retries forever in silence."""

    def _fds(self):
        import subprocess
        return len(os.listdir(f"/proc/{os.getpid()}/fd")) if os.path.isdir("/proc") \
            else int(subprocess.run(["lsof", "-p", str(os.getpid())],
                                    capture_output=True, text=True).stdout.count("\n"))

    def test_repeated_store_calls_do_not_grow_fds(self):
        for _ in range(50):
            store.set_offset(1)
            store.get_offset()
        before = self._fds()
        for i in range(500):
            store.set_offset(i)
            store.get_offset()
            store.add_history(1, "user", "x")
        self.assertLess(self._fds() - before, 20,
                        "store is leaking file descriptors again")

    def test_db_returns_one_connection(self):
        self.assertIs(store.db(), store.db())



class TestModelDegradesInsteadOfCrashing(unittest.TestCase):
    """OpenRouter returns rate limits as a 200 carrying {"error": ...}.
    That used to KeyError out of the loop instead of degrading (LAW-7)."""

    def setUp(self):
        self._backoff = config.RATE_LIMIT_BACKOFF_S
        config.RATE_LIMIT_BACKOFF_S = 0      # don't really sleep in tests

    def tearDown(self):
        config.RATE_LIMIT_BACKOFF_S = self._backoff

    class _Resp:
        def __init__(self, payload): self._p = json.dumps(payload).encode()
        def read(self): return self._p
        def __enter__(self): return self
        def __exit__(self, *a): return False

    def _patch(self, payload, calls):
        import urllib.request

        def fake(req, timeout=None):
            calls.append(json.loads(req.data)["model"])
            return self._Resp(payload)
        return unittest.mock.patch.object(urllib.request, "urlopen", fake)

    def test_error_body_at_200_raises_unavailable(self):
        calls = []
        with self._patch({"error": {"code": 429, "message": "rate limited"}}, calls):
            with self.assertRaises(model.ModelUnavailable):
                model.chat([{"role": "user", "content": "hi"}])

    def test_it_walks_the_fallback_chain(self):
        calls = []
        with self._patch({"error": {"code": 429, "message": "rate limited"}}, calls):
            with self.assertRaises(model.ModelUnavailable):
                model.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(len(set(calls)), len(config.MODEL_CHAIN),
                         f"expected every model in the chain to be tried, got {calls}")

    def test_good_response_still_works(self):
        calls = []
        good = {"choices": [{"message": {"role": "assistant", "content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1}}
        with self._patch(good, calls):
            self.assertEqual(model.chat([{"role": "user", "content": "hi"}])["content"], "ok")
        self.assertEqual(len(calls), 1, "a good first response must not retry")



class TestMoodleFeed(unittest.TestCase):
    """Moodle emits an event when an activity opens AND when it closes.
    Only the closing one is an obligation."""

    def test_opens_events_are_not_commitments(self):
        for s in ["Homework 6 opens", "Homework 6 (copy) opens", "Quiz 1 Opens"]:
            self.assertFalse(connectors._is_deadline(s), s)

    def test_deadlines_are_commitments(self):
        for s in ["Homework 6 is due", "Quiz 3 closes", "Essay 2 due",
                  "PHIL 210 Midterm Exam"]:
            self.assertTrue(connectors._is_deadline(s), s)

    def test_unlabelled_events_are_kept(self):
        # a false capture costs one /drop; a missed deadline costs the grade
        self.assertTrue(connectors._is_deadline("Guest lecture"))



class TestWatchdog(unittest.TestCase):
    """The 22 Aug failure: process up, systemd green, no replies, 28h silence."""

    def setUp(self):
        from idioteque import main
        self.main = main
        store.kv_set("watchdog_alerted", None)
        self.sent = []
        self._real = __import__("idioteque.tg", fromlist=["tg"]).send

    def _run(self, sent):
        import idioteque.tg as tg
        tg.send = lambda cid, text: sent.append((cid, text))
        try:
            self.main.watchdog()
        finally:
            tg.send = self._real

    def test_fresh_heartbeat_stays_quiet(self):
        store.beat()
        sent = []; self._run(sent)
        self.assertEqual(sent, [], "must not cry wolf while healthy")

    def test_stale_heartbeat_alerts(self):
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=90)
        store.kv_set("heartbeat", old.isoformat())
        config.ALLOWLIST.add(999)
        sent = []; self._run(sent)
        self.assertTrue(sent, "a stuck loop must reach the user")
        self.assertIn("stuck", sent[0][1])

    def test_it_does_not_nag(self):
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=90)
        store.kv_set("heartbeat", old.isoformat())
        config.ALLOWLIST.add(999)
        first = []; self._run(first)
        second = []; self._run(second)
        self.assertTrue(first)
        self.assertEqual(second, [], "one alert per window, not every 5 min")

    def test_recovery_rearms_the_alert(self):
        old = dt.datetime.now(dt.timezone.utc) - dt.timedelta(minutes=90)
        store.kv_set("heartbeat", old.isoformat())
        config.ALLOWLIST.add(999)
        self._run([])
        store.beat()
        self._run([])                       # healthy: clears the flag
        store.kv_set("heartbeat", old.isoformat())
        again = []; self._run(again)
        self.assertTrue(again, "a second outage must alert again")



class TestDuplicateCapture(unittest.TestCase):
    """August 2026: "email advisor about registration" was captured twice and
    sat in the brief as two lines for nine days before anyone noticed."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()

    def test_the_actual_august_duplicate_is_caught(self):
        events.append("capture", "t", body="email advisor about registration")
        hit = project.near_duplicate("email advisor about registration")
        self.assertIsNotNone(hit)
        self.assertEqual(hit["why"], "identical")

    def test_catches_reworded_repeats(self):
        events.append("capture", "t", body="email advisor about registration")
        for variant in ["email the advisor about registration",
                        "email advisor about registration!",
                        "Email Advisor About Registration"]:
            self.assertIsNotNone(project.near_duplicate(variant), variant)

    def test_leaves_genuinely_different_things_alone(self):
        events.append("capture", "t", body="email advisor about registration")
        for other in ["email mom about thanksgiving", "finalize accounts for amazon",
                      "book dental cleaning", "call the advisor"]:
            self.assertIsNone(project.near_duplicate(other), other)

    def test_a_different_number_is_a_different_task(self):
        """The one that would actually hurt: chapters, problem sets, essays."""
        for a, b in [("read chapter 3", "read chapter 4"),
                     ("problem set 2", "problem set 3"),
                     ("essay 1 draft", "essay 2 draft"),
                     ("PHIL 210 reading", "PHIL 211 reading"),
                     ("homework 6", "homework 7")]:
            if config.LEDGER.exists():
                config.LEDGER.unlink()
            events.append("capture", "t", body=a)
            self.assertIsNone(project.near_duplicate(b),
                              f"{a!r} and {b!r} are different work")

    def test_the_same_number_still_matches(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        events.append("capture", "t", body="read chapter 3")
        self.assertIsNotNone(project.near_duplicate("read chapter 3 "))

    def test_ideas_are_not_duplicate_checked(self):
        events.append("idea", "t", body="what if the widget rendered on the lock screen")
        self.assertIsNone(
            project.near_duplicate("what if the widget rendered on the lock screen"),
            "ideas are free — having the same one twice costs nothing")

    def test_closed_items_do_not_trigger_it(self):
        ev = events.append("capture", "t", body="email advisor about registration")
        events.append("done", "t", ref=ev["id"])
        self.assertIsNone(project.near_duplicate("email advisor about registration"),
                          "you are allowed to do a thing again")

    def test_capture_still_succeeds_and_reports(self):
        events.append("capture", "t", body="email advisor about registration")
        out = skills.t_capture("t", body="email advisor about registration")
        self.assertTrue(out["ok"], "capture must never be blocked (LAW-3)")
        self.assertIn("possible_duplicate", out)
        self.assertEqual(out["possible_duplicate"]["body"],
                         "email advisor about registration")



class TestApprovalGate(unittest.TestCase):
    """Calendar writes leave the system, so they wait for a yes — and the yes
    has to resolve against a stored row, not the model's read of the chat."""

    def test_plain_affirmations_read_as_yes(self):
        for t in ["yes", "Yes.", "yeah", "yep", "ok", "sure", "do it",
                  "go ahead", "  YES  ", "send it"]:
            self.assertIs(loop._yes_no(t), True, t)

    def test_plain_refusals_read_as_no(self):
        for t in ["no", "nope", "nah", "cancel", "don't", "never mind"]:
            self.assertIs(loop._yes_no(t), False, t)

    def test_anything_ambiguous_is_not_an_answer(self):
        for t in ["yes but move it to 5", "maybe", "what time was that",
                  "yes to the first one", "ok so what else is due"]:
            self.assertIsNone(loop._yes_no(t),
                              f"{t!r} must fall through to the model, not auto-confirm")

    def test_an_expired_gate_writes_nothing(self):
        store.kv_set("gate:deadbeef", {
            "kind": "calendar_write", "proposal": {},
            "expires": (dt.datetime.now(dt.timezone.utc)
                        - dt.timedelta(minutes=1)).isoformat()})
        self.assertIn("error", skills.commit_gate("deadbeef"))

    def test_a_gate_cannot_be_used_twice(self):
        store.kv_set("gate:cafe1234", {
            "kind": "calendar_write", "proposal": {},
            "expires": (dt.datetime.now(dt.timezone.utc)
                        + dt.timedelta(minutes=5)).isoformat()})
        skills.commit_gate("cafe1234")
        self.assertIn("error", skills.commit_gate("cafe1234"))

    def test_schedule_without_credentials_writes_nothing_and_says_so(self):
        out = skills.t_schedule("t", title="call red",
                                start_iso="2027-01-01T16:00:00-05:00")
        self.assertIn("error", out)
        self.assertIn("nothing was written", out["error"])


class TestPreAlerts(unittest.TestCase):
    def test_no_calendar_cache_is_quiet_not_broken(self):
        f = config.STATE / "calendar.json"
        if f.exists():
            f.unlink()
        self.assertEqual(connectors.calendar_cache(), [])
        self.assertEqual(brief.prealert_tick(), 0)

    def test_fires_once_for_a_meeting_thirty_minutes_out(self):
        start = dt.datetime.now().astimezone() + dt.timedelta(minutes=28)
        config.STATE.mkdir(parents=True, exist_ok=True)
        (config.STATE / "calendar.json").write_text(json.dumps({"events": [{
            "id": "ev1", "title": "PHIL 210", "start": start.isoformat(),
            "end": start.isoformat(), "all_day": False,
            "location": "Maginnes 113", "who": [], "link": None}]}))
        store.kv_set("prealerted", [])
        import idioteque.tg as tg
        sent, real = [], tg.send
        tg.send = lambda cid, text: sent.append(text)
        config.ALLOWLIST.add(999)
        try:
            self.assertEqual(brief.prealert_tick(), 1)
            self.assertEqual(brief.prealert_tick(), 0, "must not fire twice")
        finally:
            tg.send = real
        self.assertIn("PHIL 210", sent[0])
        self.assertIn("Maginnes 113", sent[0])

    def test_a_moved_meeting_alerts_again(self):
        config.STATE.mkdir(parents=True, exist_ok=True)
        store.kv_set("prealerted", ["ev1@2026-01-01T10:00:00-05:00"])
        start = dt.datetime.now().astimezone() + dt.timedelta(minutes=28)
        (config.STATE / "calendar.json").write_text(json.dumps({"events": [{
            "id": "ev1", "title": "PHIL 210", "start": start.isoformat(),
            "end": start.isoformat(), "all_day": False,
            "location": "Maginnes 113", "who": [], "link": None}]}))
        import idioteque.tg as tg
        sent, real = [], tg.send
        tg.send = lambda cid, text: sent.append(text)
        config.ALLOWLIST.add(999)
        try:
            self.assertEqual(brief.prealert_tick(), 1,
                             "the old token must not suppress the new time")
        finally:
            tg.send = real



class TestClosingDuplicates(unittest.TestCase):
    """24 Aug: two live items read "find all my textbooks". close() matched
    both, said "retry with more distinctive words", and there were no more
    words to give. Eight rounds, then a step limit, three times in a row."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        self.a = events.append("capture", "t", body="find all my textbooks",
                               due=(dt.date.today()).isoformat())
        self.b = events.append("capture", "t", body="find all my textbooks")

    def test_text_match_reports_handles_not_advice(self):
        out = skills.t_close("t", action="drop", match_text="textbooks")
        self.assertIn("error", out)
        self.assertEqual(len(out["candidates"]), 2)
        for c in out["candidates"]:
            self.assertTrue(c["id"], "a candidate without a handle is a dead end")
        self.assertIn("item_ids", out["error"])

    def test_a_handle_closes_exactly_one(self):
        handle = skills.short_id(self.b["id"])
        out = skills.t_close("t", action="drop", item_ids=[handle])
        self.assertTrue(out["ok"])
        self.assertEqual(out["count"], 1)
        bodies = [i["body"] for i in project.fold()[0]]
        self.assertEqual(bodies.count("find all my textbooks"), 1)

    def test_dedupe_plans_before_it_acts(self):
        plan = skills.t_dedupe("t")
        self.assertEqual(plan["duplicate_groups"], 1)
        self.assertTrue(plan["wrote_nothing"])
        self.assertEqual(len(project.fold()[0]), 2, "planning must write nothing")

    def test_dedupe_keeps_the_copy_with_the_due_date(self):
        out = skills.t_dedupe("t", apply=True)
        self.assertEqual(out["count"], 1)
        live = project.fold()[0]
        self.assertEqual(len(live), 1)
        self.assertIsNotNone(live[0]["due"],
                             "the informative copy is the one worth keeping")

    def test_dedupe_is_quiet_when_there_is_nothing_to_do(self):
        skills.t_dedupe("t", apply=True)
        again = skills.t_dedupe("t")
        self.assertEqual(again["duplicate_groups"], 0)

    def test_dedupe_leaves_genuinely_different_items_alone(self):
        events.append("capture", "t", body="email cog sci prof about the course site")
        events.append("capture", "t", body="finalize accounts for amazon")
        skills.t_dedupe("t", apply=True)
        bodies = sorted(i["body"] for i in project.fold()[0])
        self.assertEqual(len(bodies), 3, bodies)


class TestLoopStopsCleanly(unittest.TestCase):
    def _walk(self, calls):
        """calls: (signature, result). Futility is measured on the ANSWER —
        if the same call returns the same thing, asking again is pointless."""
        import hashlib as _h

        tried = {}
        for sig, result in calls:
            rh = _h.sha256(json.dumps(result, sort_keys=True,
                                      default=str).encode()).hexdigest()
            if tried.get(sig) == rh:
                return sig
            tried[sig] = rh
        return None

    def test_the_24_aug_pattern_is_caught(self):
        # close,close,close cycling wordings, each failing identically
        err = {"error": "more than one match"}
        self.assertEqual(
            self._walk([(("close", '{"a":1}'), err), (("close", '{"a":2}'), err),
                        (("close", '{"a":1}'), err)]),
            ("close", '{"a":1}'))

    def test_re_reading_after_a_write_is_not_futile(self):
        self.assertIsNone(
            self._walk([(("list_items", "{}"), {"items": [1, 2]}),
                        (("close", '{"i":1}'), {"ok": True}),
                        (("list_items", "{}"), {"items": [2]})]))

    def test_a_proposal_tool_is_not_a_loop(self):
        """25 Aug: "add a one-off 7pm appointment" died twice on a false
        futility. schedule writes nothing to the ledger by design, so the
        old ledger-length measure saw every second call as a loop."""
        self.assertIsNone(
            self._walk([(("schedule", "{}"), {"ok": True, "gate": "a1b2c3d4"}),
                        (("schedule", "{}"), {"ok": True, "gate": "9f8e7d6c"})]),
            "two proposals with different gate tokens are not the same answer")

    def test_gate_tokens_never_collide(self):
        """uuid7()[:8] is the millisecond timestamp. Two proposals in the same
        millisecond shared a token, the second overwrote the first, and "yes"
        would commit an event the user was never shown."""
        import secrets as _s
        self.assertEqual(len({_s.token_hex(5) for _ in range(5000)}), 5000)
        old = {events.uuid7()[:8] for _ in range(500)}
        self.assertLess(len(old), 500,
                        "if this ever passes, the old scheme was fine after all")


class TestRepliesAreReadable(unittest.TestCase):
    def test_markdown_never_reaches_the_thread(self):
        out = tg._plain("1. **finish idioteque** (overdue)\n## Today\n__bold__")
        self.assertNotIn("**", out)
        self.assertNotIn("__", out)
        self.assertNotIn("##", out)
        self.assertIn("finish idioteque", out)

    def test_it_does_not_mangle_ordinary_text(self):
        for t in ["call sam at 4", "2 * 3 = 6", "a_b_c", "due 2026-08-24"]:
            self.assertEqual(tg._plain(t), t, t)



class TestGoingRogueIsBounded(unittest.TestCase):
    """24 Aug: stuck in an unwinnable loop, the agent dropped both copies of a
    real task and then dropped its own replacement. Three unwanted closes in
    one exchange, and no way back."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        self.ids = [events.append("capture", "t", body=f"task {i}")["id"]
                    for i in range(6)]

    def test_a_single_turn_cannot_close_everything(self):
        handles = [skills.short_id(i) for i in self.ids]
        out = skills.t_close("tg:99", action="drop", item_ids=handles)
        self.assertIn("error", out)
        self.assertEqual(len(project.fold()[0]), 6, "nothing may be closed")

    def test_the_budget_counts_across_calls_in_one_turn(self):
        h = [skills.short_id(i) for i in self.ids]
        self.assertTrue(skills.t_close("tg:99", action="drop", item_ids=h[:2])["ok"])
        self.assertTrue(skills.t_close("tg:99", action="drop", item_ids=h[2:3])["ok"])
        blocked = skills.t_close("tg:99", action="drop", item_ids=h[3:4])
        self.assertIn("error", blocked)
        self.assertEqual(len(project.fold()[0]), 3)

    def test_a_new_turn_gets_a_fresh_budget(self):
        h = [skills.short_id(i) for i in self.ids]
        skills.t_close("tg:99", action="drop", item_ids=h[:3])
        self.assertTrue(skills.t_close("tg:100", action="drop",
                                       item_ids=h[3:4])["ok"])

    def test_park_and_touch_are_not_destructive(self):
        h = [skills.short_id(i) for i in self.ids]
        self.assertTrue(skills.t_close("tg:99", action="park", item_ids=h)["ok"])

    def test_a_drop_can_be_undone(self):
        h = skills.short_id(self.ids[0])
        skills.t_close("tg:99", action="drop", item_ids=[h])
        self.assertEqual(len(project.fold()[0]), 5)
        back = skills.t_close("tg:100", action="reopen", item_ids=[h])
        self.assertTrue(back["ok"])
        live = project.fold()[0]
        self.assertEqual(len(live), 6)
        self.assertIn("task 0", [i["body"] for i in live])

    def test_reopen_survives_a_second_close(self):
        h = skills.short_id(self.ids[0])
        skills.t_close("tg:99", action="drop", item_ids=[h])
        skills.t_close("tg:100", action="reopen", item_ids=[h])
        skills.t_close("tg:101", action="done", item_ids=[h])
        self.assertNotIn("task 0", [i["body"] for i in project.fold()[0]],
                         "reopen must not make an item uncloseable")

    def test_dedupe_respects_nothing_but_its_own_plan(self):
        # dedupe is deterministic and user-invoked, so it is not budget-capped;
        # prove it still only ever drops within duplicate groups
        events.append("capture", "t", body="task 0")
        out = skills.t_dedupe("tg:99", apply=True)
        self.assertEqual(out["count"], 1)
        self.assertEqual(len(project.fold()[0]), 6)



class TestPreAlertNoise(unittest.TestCase):
    """What reaches your phone 30 minutes early has to be worth interrupting
    for, or you stop reading them — and then the useful ones are gone too."""

    def setUp(self):
        config.STATE.mkdir(parents=True, exist_ok=True)
        store.kv_set("prealerted", [])
        config.ALLOWLIST.add(999)

    def _cal(self, events_):
        (config.STATE / "calendar.json").write_text(json.dumps({"events": events_}))

    def _tick(self):
        import idioteque.tg as tg
        sent, real = [], tg.send
        tg.send = lambda cid, text: sent.append(text)
        try:
            brief.prealert_tick()
        finally:
            tg.send = real
        return sent

    def test_all_day_events_never_alert(self):
        self._cal([{"id": "h", "title": "Labor Day", "all_day": True,
                    "start": dt.date.today().isoformat(), "who": [],
                    "location": None, "link": None}])
        self.assertEqual(self._tick(), [], "a holiday is not a 30-minute warning")

    def test_a_class_with_a_room_alerts_with_the_room(self):
        start = dt.datetime.now().astimezone() + dt.timedelta(minutes=28)
        self._cal([{"id": "c", "title": "Intro to Cognitive Science",
                    "start": start.isoformat(), "all_day": False,
                    "location": "Packard Laboratory, 19 Memorial Dr",
                    "link": None, "who": []}])
        sent = self._tick()
        self.assertEqual(len(sent), 1)
        self.assertIn("Packard", sent[0])

    def test_a_call_alerts_with_the_link_not_the_address(self):
        start = dt.datetime.now().astimezone() + dt.timedelta(minutes=28)
        self._cal([{"id": "m", "title": "advising", "start": start.isoformat(),
                    "all_day": False, "location": "somewhere",
                    "link": "https://meet.google.com/abc-defg-hij",
                    "who": ["Terry Napier"]}])
        sent = self._tick()
        self.assertIn("meet.google.com", sent[0])
        self.assertIn("Terry Napier", sent[0])

    def test_something_already_past_never_alerts(self):
        start = dt.datetime.now().astimezone() - dt.timedelta(minutes=5)
        self._cal([{"id": "p", "title": "gone", "start": start.isoformat(),
                    "all_day": False, "location": None, "link": None, "who": []}])
        self.assertEqual(self._tick(), [])



class TestFreeTime(unittest.TestCase):
    """The calendar knows when you're busy, the ledger knows what you owe.
    Neither alone can answer "I've got 40 minutes"."""

    def _at(self, h, m=0):
        return dt.datetime.now().astimezone().replace(
            hour=h, minute=m, second=0, microsecond=0)

    def _ev(self, title, sh, sm, eh, em):
        return {"id": title, "title": title, "all_day": False,
                "start": self._at(sh, sm).isoformat(),
                "end": self._at(eh, em).isoformat(),
                "location": None, "link": None, "who": []}

    def test_an_empty_day_is_one_long_gap(self):
        g = publish.gaps([], now=self._at(9))
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["minutes"], 13 * 60)
        self.assertIsNone(g[0]["until"])

    def test_a_gap_names_what_ends_it(self):
        g = publish.gaps([self._ev("Principles of Econ", 13, 35, 14, 50)],
                         now=self._at(13))
        self.assertEqual(g[0]["minutes"], 35)
        self.assertEqual(g[0]["until"], "Principles of Econ")

    def test_back_to_back_classes_do_not_invent_a_gap(self):
        g = publish.gaps([self._ev("Econ", 13, 0, 14, 0),
                          self._ev("Design", 14, 0, 15, 0)], now=self._at(12))
        self.assertEqual([x["minutes"] for x in g], [60, 7 * 60],
                         "a 0-minute seam between classes is not free time")

    def test_overlapping_events_merge(self):
        g = publish.gaps([self._ev("A", 13, 0, 15, 0),
                          self._ev("B", 14, 0, 16, 0)], now=self._at(12, 30))
        self.assertEqual([x["minutes"] for x in g], [30, 6 * 60])

    def test_a_five_minute_seam_is_not_a_window(self):
        g = publish.gaps([self._ev("A", 13, 0, 14, 0),
                          self._ev("B", 14, 5, 15, 0)], now=self._at(13))
        self.assertNotIn(5, [x["minutes"] for x in g])

    def test_events_already_over_are_ignored(self):
        g = publish.gaps([self._ev("this morning", 8, 0, 9, 0)], now=self._at(14))
        self.assertEqual(len(g), 1)
        self.assertEqual(g[0]["minutes"], 8 * 60)

    def test_all_day_events_do_not_block_the_day(self):
        e = self._ev("Labor Day", 0, 0, 23, 59)
        e["all_day"] = True
        self.assertEqual(len(publish.gaps([e], now=self._at(9))), 1)

    def test_late_at_night_there_is_nothing_left(self):
        self.assertEqual(publish.gaps([], now=self._at(23)), [])

    def test_sitting_in_a_lecture_is_not_free_time(self):
        """13:58, mid-Econ. The first gap is at 16:00 — reading that as
        'you have 25 minutes' is confidently wrong about the only question."""
        cal = [self._ev("Principles of Econ", 13, 35, 14, 50),
               self._ev("grab some food", 15, 0, 16, 0),
               self._ev("Principles of Econ", 16, 25, 17, 40)]
        f = publish.free_now(cal, now=self._at(13, 58))
        self.assertFalse(f["free"])
        self.assertEqual(f["in"], "Principles of Econ")
        self.assertEqual(f["until"], "14:50")
        self.assertEqual(f["minutes_left"], 52)

    def test_a_window_that_has_not_opened_yet_is_not_now(self):
        cal = [self._ev("grab some food", 15, 0, 16, 0)]
        f = publish.free_now(cal, now=self._at(14, 0))
        self.assertTrue(f["free"])
        self.assertEqual(f["minutes"], 60)
        # but standing right before a class, with no window until later:
        cal = [self._ev("Econ", 14, 5, 15, 0), self._ev("Design", 15, 0, 17, 0)]
        f = publish.free_now(cal, now=self._at(14, 0))
        self.assertFalse(f["free"])
        self.assertEqual(f["next_window_at"], "17:00")

    def test_a_clear_day_reads_as_free(self):
        f = publish.free_now([], now=self._at(9))
        self.assertTrue(f["free"])
        self.assertEqual(f["minutes"], 13 * 60)


class TestTodayJson(unittest.TestCase):
    """The contract between the agent and the page."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        f = config.STATE / "calendar.json"
        if f.exists():
            f.unlink()

    def test_it_writes_even_with_nothing_live(self):
        out = publish.write()
        self.assertIsNone(out["top"])
        self.assertEqual(out["commitments"], [])
        self.assertTrue((config.STATE / "today.json").exists())

    def test_every_item_carries_the_handle_the_page_sends_back(self):
        events.append("capture", "t", body="find all my textbooks",
                      due=dt.date.today().isoformat())
        out = publish.write()
        self.assertTrue(out["top"]["id"])
        self.assertEqual(len(out["top"]["id"]), 6)
        self.assertEqual(out["top"]["body"], "find all my textbooks")
        self.assertTrue(out["top"]["why"], "the reason line is load-bearing")

    def test_closing_something_shows_up_as_done_today(self):
        ev = events.append("capture", "t", body="email advisor")
        events.append("done", "t", ref=ev["id"])
        out = publish.write()
        self.assertEqual(out["commitments"], [])
        self.assertEqual(len(out["closed_today"]), 1)
        self.assertEqual(out["closed_today"][0]["action"], "done")

    def test_the_file_is_valid_json_on_disk(self):
        events.append("capture", "t", body="something with an em dash — and \u201cquotes\u201d")
        publish.write()
        d = json.loads((config.STATE / "today.json").read_text())
        self.assertEqual(d["commitments"][0]["body"],
                         'something with an em dash — and \u201cquotes\u201d')

    def test_a_message_regenerates_it(self):
        before = publish.write()["generated"]
        loop.handle({"chat_id": 1, "from_id": 1, "message_id": 1,
                     "text": "/c call the bank"})
        after = json.loads((config.STATE / "today.json").read_text())
        self.assertNotEqual(after["generated"], before)
        self.assertIn("call the bank", [c["body"] for c in after["commitments"]])



class TestOutboxIntents(unittest.TestCase):
    """The only path where something outside the box writes to the ledger.
    Everything arriving here is a proposal from a web page, not a command."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        self.ev = events.append("capture", "t", body="find all my textbooks",
                                due=dt.date.today().isoformat())
        self.h = skills.short_id(self.ev["id"])

    def _live(self):
        return [i["body"] for i in project.fold()[0]]

    def test_a_tick_closes_exactly_that_item(self):
        out = connectors._apply({"kind": "did", "id": self.h, "action": "done"})
        self.assertIn("done", out)
        self.assertEqual(self._live(), [])

    def test_an_unknown_handle_writes_nothing(self):
        n = len(events.read())
        out = connectors._apply({"kind": "did", "id": "ffffff", "action": "done"})
        self.assertIn("skipped", out)
        self.assertEqual(len(events.read()), n, "a bad handle must not write")
        self.assertEqual(self._live(), ["find all my textbooks"])

    def test_an_unknown_action_writes_nothing(self):
        n = len(events.read())
        for action in ("delete", "purge", "archive", "", None):
            out = connectors._apply({"kind": "did", "id": self.h, "action": action})
            self.assertIn("skipped", out, repr(action))
        self.assertEqual(len(events.read()), n)

    def test_an_unknown_intent_kind_writes_nothing(self):
        n = len(events.read())
        out = connectors._apply({"kind": "exec", "cmd": "rm -rf /"})
        self.assertIn("skipped", out)
        self.assertEqual(len(events.read()), n)

    def test_capture_from_the_page_lands(self):
        connectors._apply({"kind": "capture", "body": "call the bank",
                           "track": "commit"})
        self.assertIn("call the bank", self._live())

    def test_an_empty_capture_is_refused_not_stored(self):
        n = len(events.read())
        for body in ("", "   ", None):
            self.assertIn("skipped", connectors._apply(
                {"kind": "capture", "body": body}))
        self.assertEqual(len(events.read()), n)

    def test_capture_as_an_idea_does_not_become_work(self):
        connectors._apply({"kind": "capture", "body": "a widget on the lock screen",
                           "track": "idea"})
        live, _, _ = project.fold()
        idea = [i for i in live if i["body"].startswith("a widget")][0]
        self.assertEqual(idea["track"], "idea")

    def test_promote_turns_an_idea_into_work(self):
        ev = events.append("idea", "t", body="a widget on the lock screen")
        h = skills.short_id(ev["id"])
        connectors._apply({"kind": "did", "id": h, "action": "promote"})
        live, _, _ = project.fold()
        it = [i for i in live if i["body"].startswith("a widget")][0]
        self.assertEqual(it["track"], "commit")

    def test_reopen_undoes_a_tick(self):
        connectors._apply({"kind": "did", "id": self.h, "action": "done"})
        self.assertEqual(self._live(), [])
        connectors._apply({"kind": "did", "id": self.h, "action": "reopen"})
        self.assertEqual(self._live(), ["find all my textbooks"])

    def test_ticking_twice_is_harmless(self):
        connectors._apply({"kind": "did", "id": self.h, "action": "done"})
        connectors._apply({"kind": "did", "id": self.h, "action": "done"})
        self.assertEqual(self._live(), [], "a retried tick must not corrupt anything")



class TestRecurrenceIsLoud(unittest.TestCase):
    """24 Aug: "call sam at 10 tonight" was confirmed as a daily event,
    because ", repeating daily" sat at the end of a sentence being skimmed."""

    def _p(self, **kw):
        base = {"title": "Call Red", "start": "2026-08-24T22:00:00-04:00",
                "end": "2026-08-24T23:00:00-04:00", "repeat": None,
                "location": None}
        base.update(kw)
        return base

    def test_a_one_off_says_nothing_about_repeating(self):
        d = skills._describe(self._p())
        self.assertNotIn("REPEATS", d)
        self.assertIn("Call Red", d)

    def test_a_repeat_is_the_first_thing_you_read(self):
        d = skills._describe(self._p(repeat="daily"))
        self.assertTrue(d.startswith("!! REPEATS EVERY DAY"),
                        f"buried again: {d!r}")
        self.assertIn("not just once", d)

    def test_every_repeat_kind_is_spelled_out(self):
        for r, want in (("daily", "EVERY DAY"), ("weekly", "EVERY WEEK"),
                        ("weekdays", "EVERY WEEKDAY"), ("monthly", "EVERY MONTH")):
            self.assertIn(want, skills._describe(self._p(repeat=r)), r)



class TestRecurrenceCannotHappenByAccident(unittest.TestCase):
    """Told three times not to recur, the model set daily, then weekly. An
    optional field it can fill in wrongly is a field it will fill in wrongly."""

    def test_the_default_tool_has_no_repeat_parameter(self):
        import inspect
        self.assertNotIn("repeat",
                         inspect.signature(skills.t_schedule).parameters,
                         "schedule must not be able to recur at all")

    def test_the_repeating_tool_demands_it_explicitly(self):
        import inspect
        p = inspect.signature(skills.t_schedule_repeating).parameters
        self.assertIn("repeat", p)
        self.assertIs(p["repeat"].default, inspect.Parameter.empty,
                      "repeat must be required, never defaulted")

    def test_the_schema_matches(self):
        tools = {t["function"]["name"]: t["function"] for t in skills.openai_tools()}
        self.assertNotIn("repeat", tools["schedule"]["parameters"]["properties"])
        self.assertIn("repeat", tools["schedule_repeating"]["parameters"]["properties"])
        self.assertIn("repeat", tools["schedule_repeating"]["parameters"]["required"])

    def test_both_still_refuse_without_a_calendar(self):
        for fn, kw in ((skills.t_schedule, {}),
                       (skills.t_schedule_repeating, {"repeat": "weekly"})):
            out = fn("t", title="x", start_iso="2027-01-01T19:00:00-05:00", **kw)
            self.assertIn("nothing was written", out["error"])



class TestUnschedule(unittest.TestCase):
    """25 Aug: asked to remove a 10pm reminder, it replied "done — removed the
    reminder" and removed nothing, because no tool could. A missing capability
    became a false claim, which is worse than a refusal."""

    def test_it_refuses_rather_than_pretending_without_a_calendar(self):
        out = skills.t_unschedule("t", match_text="call red")
        self.assertIn("error", out)
        self.assertIn("nothing was changed", out["error"])

    def test_an_empty_match_is_refused(self):
        for m in ("", "   ", None):
            self.assertIn("error", skills.t_unschedule("t", match_text=m))

    def test_the_delete_gate_is_single_use_and_expires(self):
        store.kv_set("gate:beefbeef01", {
            "kind": "calendar_delete",
            "proposal": {"event_id": "x", "title": "t", "start": None},
            "expires": (dt.datetime.now(dt.timezone.utc)
                        - dt.timedelta(minutes=1)).isoformat()})
        self.assertIn("error", skills.commit_gate("beefbeef01"))
        self.assertIn("error", skills.commit_gate("beefbeef01"))

    def test_a_malformed_delete_proposal_changes_nothing(self):
        store.kv_set("gate:cafecafe02", {
            "kind": "calendar_delete", "proposal": {},
            "expires": (dt.datetime.now(dt.timezone.utc)
                        + dt.timedelta(minutes=5)).isoformat()})
        out = skills.commit_gate("cafecafe02")
        self.assertIn("error", out)
        self.assertIn("nothing was changed", out["error"])

    def test_it_is_registered_as_a_tool(self):
        names = [t["function"]["name"] for t in skills.openai_tools()]
        self.assertIn("unschedule", names)



class TestHorizon(unittest.TestCase):
    """A term of coursework is real, and putting all of it in `now` in August
    makes `now` useless in August."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()

    def _cap(self, days, body="hw"):
        return events.append("capture", "t", body=body,
                             due=(dt.date.today() + dt.timedelta(days=days)).isoformat())

    def test_far_future_work_is_logged_but_not_live(self):
        self._cap(40, "homework 9")
        self._cap(2, "email the prof")
        ranked = [i["body"] for _, _, i in rank.rank()]
        self.assertEqual(ranked, ["email the prof"])
        self.assertNotIn("homework 9", ranked, "logged, but not in your face")

    def test_it_does_not_count_against_the_cap(self):
        for i in range(15):
            self._cap(30 + i, f"homework {i}")
        self.assertEqual(rank.commit_count(), 0,
                         "fifteen future homeworks must not trip the cap")

    def test_it_wakes_up_on_its_own(self):
        """The horizon is measured on the real due date: one day past it is
        dormant, on it is live."""
        self._cap(config.HORIZON_DAYS + 1, "homework 9")
        self.assertEqual(rank.rank(), [], "still beyond the horizon")
        self._cap(config.HORIZON_DAYS, "homework 8")
        self.assertEqual([i["body"] for _, _, i in rank.rank()], ["homework 8"])

    def test_coming_up_lists_them_soonest_first(self):
        self._cap(60, "last one")
        self._cap(30, "middle one")
        self._cap(45, "third one")
        self.assertEqual([i["body"] for i in rank.coming_up()],
                         ["middle one", "third one", "last one"])

    def test_it_does_not_say_you_is_waiting(self):
        today = dt.date.today()
        base = {"due": None, "target": None, "moved": False,
                "touched": dt.datetime.now().astimezone()}
        for who in ("you", "You", "me"):
            _, why = rank.item_urgency(dict(base, who=who), today)
            self.assertIn("you flagged this", why)
        _, why = rank.item_urgency(dict(base, who="Sam"), today)
        self.assertIn("Sam is waiting", why)

    def test_undated_personal_tasks_stay_live(self):
        events.append("capture", "t", body="book the dentist")
        self.assertEqual([i["body"] for _, _, i in rank.rank()], ["book the dentist"])

    def test_undated_coursework_is_recorded_but_not_live(self):
        """A syllabus project marked "due TBA" must not be forgotten and must
        not sit in `now` — there is nothing to act on until a date exists."""
        events.append("capture", "t", body="Alphabet Soup — due TBA",
                      course="ART-101", form="project")
        self.assertEqual(rank.rank(), [])
        self.assertEqual([i["body"] for i in rank.coming_up()],
                         ["Alphabet Soup — due TBA"])

    def test_each_form_gets_its_own_horizon(self):
        today = dt.date.today()
        d = lambda n: (today + dt.timedelta(days=n)).isoformat()
        # a reading 5 days out is still dormant; an exam 12 days out is not
        self.assertTrue(rank.dormant({"due": d(5), "form": "reading"}, today))
        self.assertFalse(rank.dormant({"due": d(12), "form": "exam"}, today))
        self.assertTrue(rank.dormant({"due": d(12), "form": "homework"}, today))


class TestWorkByDate(unittest.TestCase):
    """A deadline you aim at is a deadline you hit at 11:58pm."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()

    def _item(self, due=None, target=None, touched_days=0):
        return {"due": due, "target": target, "moved": False,
                "touched": dt.datetime.now().astimezone()
                           - dt.timedelta(days=touched_days)}

    def test_it_aims_earlier_than_the_deadline_by_default(self):
        due = (dt.date.today() + dt.timedelta(days=10)).isoformat()
        wb = rank.work_by(self._item(due=due))
        self.assertEqual(
            wb, (dt.date.today()
                 + dt.timedelta(days=10 - config.EARLY_DAYS)).isoformat())

    def test_an_explicit_target_wins(self):
        due = (dt.date.today() + dt.timedelta(days=10)).isoformat()
        tgt = (dt.date.today() + dt.timedelta(days=1)).isoformat()
        self.assertEqual(rank.work_by(self._item(due=due, target=tgt)), tgt)

    def test_aiming_early_raises_urgency_before_the_deadline_does(self):
        today = dt.date.today()
        due_in_5 = (today + dt.timedelta(days=5)).isoformat()
        aimed, _ = rank.item_urgency(self._item(due=due_in_5), today)
        self.assertGreater(aimed, 0,
                           "5 days out used to score zero; aiming early is the point")

    def test_the_real_deadline_always_leads_the_reason(self):
        """'due today' once read as 'aimed for 3d ago'. The only fact that can
        cost a grade must not be the one that gets hidden."""
        today = dt.date.today()
        for offset, want in ((0, "DUE TODAY"), (-2, "DUE 2d AGO"),
                             (1, "due tomorrow")):
            due = (today + dt.timedelta(days=offset)).isoformat()
            _, why = rank.item_urgency(self._item(due=due), today)
            self.assertTrue(why[0].startswith(want),
                            f"offset {offset} said {why[0]!r}, wanted {want!r}")

    def test_a_dated_item_does_not_surface_for_being_old(self):
        """A homework due in six weeks would climb above this week's work
        purely for having sat there. Its date brings it up; age must not."""
        today = dt.date.today()
        due = (today + dt.timedelta(days=42)).isoformat()
        s_, why = rank.item_urgency(self._item(due=due, touched_days=20), today)
        self.assertNotIn("untouched", " ".join(why))

    def test_an_undated_item_still_surfaces(self):
        today = dt.date.today()
        s_, why = rank.item_urgency(self._item(touched_days=20), today)
        self.assertIn("untouched", " ".join(why),
                      "surfacing is what stops undated things vanishing")



class TestNotThis(unittest.TestCase):
    """'not this' called drop, which deleted the commitment. It means "give me
    something else" — and it is the correction signal the design rests on."""

    def setUp(self):
        if config.LEDGER.exists():
            config.LEDGER.unlink()
        today = dt.date.today()
        self.a = events.append("capture", "t", body="finish the deck",
                               due=today.isoformat())
        self.b = events.append("capture", "t", body="call the bank",
                               due=today.isoformat())

    def test_skipping_does_not_close_anything(self):
        skills.t_skip("t", item_id=skills.short_id(self.a["id"]))
        bodies = [i["body"] for i in project.fold()[0]]
        self.assertIn("finish the deck", bodies, "the commitment must survive")
        self.assertEqual(len(bodies), 2)

    def test_it_hands_back_something_else(self):
        top = rank.rank()[0][2]
        out = skills.t_skip("t", item_id=skills.short_id(top["id"]))
        self.assertTrue(out["ok"])
        self.assertIsNotNone(out["next"])
        self.assertNotEqual(out["next"]["id"], skills.short_id(top["id"]))

    def test_the_skipped_one_stops_being_the_answer(self):
        top = rank.rank()[0][2]
        skills.t_skip("t", item_id=skills.short_id(top["id"]))
        self.assertNotEqual(rank.rank()[0][2]["id"], top["id"],
                            "it must not come straight back")

    def test_but_it_stays_in_the_list(self):
        top = rank.rank()[0][2]
        skills.t_skip("t", item_id=skills.short_id(top["id"]))
        self.assertIn(top["id"], [i["id"] for _, _, i in rank.rank()],
                      "a skip is 'not now', not 'never' — it still has a deadline")

    def test_the_last_one_standing_is_still_the_answer(self):
        for it in project.fold()[0]:
            skills.t_skip("t", item_id=skills.short_id(it["id"]))
        self.assertTrue(rank.rank(), "skipping everything must not empty the list")

    def test_the_rejection_is_recorded_with_what_it_scored(self):
        top = rank.rank()[0][2]
        skills.t_skip("t", item_id=skills.short_id(top["id"]))
        miss = [e for e in events.read() if e["kind"] == "ranking.miss"]
        self.assertEqual(len(miss), 1)
        self.assertEqual(miss[0]["ref"], top["id"])
        self.assertIsNotNone(miss[0]["payload"].get("scored"),
                             "a miss without the score it beat is not evidence")

    def test_a_skip_from_the_page_writes_the_same_event(self):
        top = rank.rank()[0][2]
        connectors._apply({"kind": "did", "id": skills.short_id(top["id"]),
                           "action": "skip"})
        self.assertEqual(len([e for e in events.read()
                              if e["kind"] == "ranking.miss"]), 1)
        self.assertEqual(len(project.fold()[0]), 2, "still nothing closed")



def _msg(raw: bytes):
    return email.message_from_bytes(raw)


class TestMailCannotSend(unittest.TestCase):
    """An app password is unscoped -- it can read the whole mailbox and it can
    send. Google is not the thing preventing a send here. This module is, by
    not containing one. Same structural guarantee as events having no delete."""

    def test_no_send_function_exists(self):
        for name in ("send", "send_message", "sendmail", "smtp", "deliver"):
            self.assertFalse(hasattr(mail, name), f"mail.{name} must not exist")

    def test_smtp_is_never_imported(self):
        # Walk the imports rather than grepping the text: a comment explaining
        # why smtplib is absent should not fail, and an import hidden inside a
        # function should not pass. The AST answers the actual question.
        tree = ast.parse(inspect.getsource(mail))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imported.update(a.name.split(".")[0] for a in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported.add(node.module.split(".")[0])
        for banned in ("smtplib", "ssl_smtp", "aiosmtplib"):
            self.assertNotIn(banned, imported,
                             "the only real guarantee against sending is that "
                             "the code cannot")


class TestMailReadsWhatActuallyArrives(unittest.TestCase):
    """Every case here is a shape real mail comes in and a naive parser drops."""

    def test_encoded_headers_are_decoded(self):
        m = _msg(b'From: =?utf-8?q?Ren=C3=A9e_Dubois?= <rdubois@school.edu>\r\n\r\nx')
        self.assertEqual(mail._header(m, "From"),
                         "Ren\u00e9e Dubois <rdubois@school.edu>")

    def test_missing_header_is_empty_not_none(self):
        self.assertEqual(mail._header(_msg(b"\r\nx"), "Subject"), "")

    def test_crlf_blank_runs_collapse(self):
        # mail is CRLF. A collapse written against \n matches nothing, and every
        # body arrives padded with blank lines that eat the character budget.
        m = _msg(b'Content-Type: text/plain\r\n\r\nfirst\r\n\r\n\r\n\r\nlast\r\n')
        self.assertEqual(mail._body_text(m), "first\n\nlast")

    def test_plain_text_wins_over_html(self):
        m = _msg(b'Content-Type: multipart/alternative; boundary="B"\r\n\r\n'
                 b'--B\r\nContent-Type: text/plain\r\n\r\nthe plain one\r\n'
                 b'--B\r\nContent-Type: text/html\r\n\r\n<p>the html one</p>\r\n--B--\r\n')
        self.assertEqual(mail._body_text(m), "the plain one")

    def test_html_only_still_yields_something(self):
        # returning "" for a marketing mail makes a full inbox look empty
        m = _msg(b'Content-Type: text/html\r\n\r\n<div><b>50%</b>   off   <a href="x">now</a></div>')
        self.assertEqual(mail._body_text(m), "50% off now")

    def test_attachments_are_not_body(self):
        m = _msg(b'Content-Type: multipart/mixed; boundary="B"\r\n\r\n'
                 b'--B\r\nContent-Type: text/plain\r\n\r\nsee attached\r\n'
                 b'--B\r\nContent-Type: text/plain; name="notes.txt"\r\n'
                 b'Content-Disposition: attachment; filename="notes.txt"\r\n\r\n'
                 b'SHOULD NOT APPEAR\r\n--B--\r\n')
        self.assertEqual(mail._body_text(m), "see attached")

    def test_body_is_capped(self):
        m = _msg(b'Content-Type: text/plain\r\n\r\n' + b"x" * 50_000)
        self.assertLessEqual(len(mail._body_text(m)), mail.BODY_CHARS,
                             "one newsletter must not be able to eat the context")

    def test_undecodable_charset_does_not_raise(self):
        m = _msg(b'Content-Type: text/plain; charset="definitely-not-a-charset"\r\n\r\nhi')
        mail._body_text(m)  # must not raise; one bad message is not a failed pull


class TestDraftsFolderIsFoundNotGuessed(unittest.TestCase):
    """Hardcoding "[Gmail]/Drafts" works until the account is in another
    locale, where the append lands somewhere Gmail never shows as drafts."""

    class _Conn:
        def __init__(self, lines): self.lines = lines
        def list(self): return "OK", [l.encode() for l in self.lines]

    def test_english_gmail(self):
        c = self._Conn([r'(\HasNoChildren) "/" "INBOX"',
                        r'(\Drafts \HasNoChildren) "/" "[Gmail]/Drafts"'])
        self.assertEqual(mail._special(c, r"\Drafts", "FALLBACK"), "[Gmail]/Drafts")

    def test_localised_gmail(self):
        c = self._Conn([r'(\Drafts \HasNoChildren) "/" "[Gmail]/Entw&APw-rfe"'])
        self.assertEqual(mail._special(c, r"\Drafts", "FALLBACK"), "[Gmail]/Entw&APw-rfe")

    def test_no_attribute_falls_back(self):
        c = self._Conn([r'(\HasNoChildren) "/" "INBOX"'])
        self.assertEqual(mail._special(c, r"\Drafts", "FALLBACK"), "FALLBACK")


class TestDraftIsRefusedBeforeItReachesTheNetwork(unittest.TestCase):
    def test_no_recipient(self):
        with self.assertRaises(mail.MailError):
            mail.draft([], "subject", "body")

    def test_blank_recipient(self):
        with self.assertRaises(mail.MailError):
            mail.draft(["  "], "subject", "body")

    def test_empty_body(self):
        with self.assertRaises(mail.MailError):
            mail.draft(["a@b.c"], "subject", "   ")


class TestDraftThreadsCorrectly(unittest.TestCase):
    """A reply missing References shows up in Gmail as a new conversation,
    which is the one thing a reply must not do."""

    def _append(self, **kw):
        seen = {}

        class C:
            def list(self): return "OK", [rb'(\Drafts) "/" "[Gmail]/Drafts"']
            def append(self, box, flags, date, msg):
                seen.update(box=box, flags=flags, msg=email.message_from_bytes(msg))
                return "OK", [b"[APPENDUID 1 1]"]

        @contextlib.contextmanager
        def fake(): yield C()

        with unittest.mock.patch.object(mail, "_connect", fake), \
                unittest.mock.patch.object(mail, "USER", "me@school.edu"):
            mail.draft(**kw)
        return seen

    def test_it_lands_in_drafts_flagged_as_a_draft(self):
        s = self._append(to=["p@x.edu"], subject="s", body="b")
        self.assertEqual(s["box"], "[Gmail]/Drafts")
        self.assertIn("Draft", s["flags"], "without the flag it is not a draft")

    def test_a_reply_carries_both_threading_headers(self):
        s = self._append(to=["p@x.edu"], subject="Re: s", body="b",
                         in_reply_to="<orig@x.edu>", references="<older@x.edu>")
        self.assertEqual(s["msg"]["In-Reply-To"], "<orig@x.edu>")
        self.assertIn("<older@x.edu>", s["msg"]["References"])
        self.assertIn("<orig@x.edu>", s["msg"]["References"])

    def test_a_fresh_mail_has_no_threading_headers(self):
        s = self._append(to=["p@x.edu"], subject="s", body="b")
        self.assertIsNone(s["msg"]["In-Reply-To"])
        self.assertIsNone(s["msg"]["References"])

    def test_body_and_recipients_survive_intact(self):
        s = self._append(to=["p@x.edu"], cc=["t@x.edu"], subject="ECO 1 \u2014 deadlines",
                         body="Go by the Course Site times.")
        self.assertEqual(s["msg"]["To"], "p@x.edu")
        self.assertEqual(s["msg"]["Cc"], "t@x.edu")
        # a non-ASCII subject is RFC 2047 encoded on the wire, as it must be;
        # the property that matters is that our own reader gets it back
        self.assertEqual(mail._header(s["msg"], "Subject"), "ECO 1 \u2014 deadlines")
        self.assertIn("Course Site", mail._body_text(s["msg"]),
                      "what draft() writes, recent() must be able to read back")


class TestInboxNeverEntersTheRepo(unittest.TestCase):
    """STATE is committed and pushed off-site every 10 minutes. calendar.json
    can live with that. A rolling copy of the inbox cannot."""

    def test_cache_sits_with_the_db_not_the_synced_state(self):
        self.assertEqual(connectors.MAIL_CACHE.parent, config.DB.parent)
        self.assertNotEqual(connectors.MAIL_CACHE.parent, config.STATE,
                            "STATE is git-synced; mail bodies must not be")

    def test_unconfigured_is_reported_as_skipped_not_broken(self):
        with unittest.mock.patch.object(mail, "USER", ""), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", ""):
            connectors.mail_pull()
        st = connectors.status("mail")
        self.assertTrue(st["ok"], "absence of config is not a failure (F-16)")
        self.assertEqual(st["note"], "not configured")

    def test_missing_cache_reads_as_empty_not_an_error(self):
        if connectors.MAIL_CACHE.exists(): connectors.MAIL_CACHE.unlink()
        self.assertEqual(connectors.mail_cache(), [])

    def test_corrupt_cache_reads_as_empty_not_an_error(self):
        connectors.MAIL_CACHE.parent.mkdir(parents=True, exist_ok=True)
        connectors.MAIL_CACHE.write_text("{ this is not json")
        self.assertEqual(connectors.mail_cache(), [])
        connectors.MAIL_CACHE.unlink()



def _m(**kw):
    """A cached-message dict with sane defaults."""
    d = {"from": "A Person <a@school.edu>", "from_addr": "a@school.edu",
         "subject": "hi", "body": "hello", "date": "2026-08-25T09:00:00-04:00",
         "unread": True, "bulk": [], "direct": True, "verified": True,
         "message_id": "<x@y>", "references": ""}
    d.update(kw)
    return d


class TestMailReachesNoTools(unittest.TestCase):
    """The inbox is the first place a stranger can write text that reaches a
    model in this system. Containment is a property of the CALL -- no tools
    are attached -- not a sentence in a prompt asking nicely."""

    def _chat_calls(self, mod):
        tree = ast.parse(inspect.getsource(mod))
        out = []
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            f = node.func
            if isinstance(f, ast.Attribute) and f.attr == "chat":
                out.append(node)
        return out

    def test_triage_calls_the_model_with_no_tools(self):
        calls = self._chat_calls(triage)
        self.assertTrue(calls, "triage must actually call the model")
        for c in calls:
            kw = {k.arg: k.value for k in c.keywords}
            self.assertIn("tools", kw, "tools= must be passed explicitly")
            self.assertIsInstance(kw["tools"], ast.Constant)
            self.assertIsNone(kw["tools"].value,
                              "a call that reads a stranger's email must carry no tools")

    def test_the_drafting_call_also_carries_no_tools(self):
        for c in self._chat_calls(skills):
            kw = {k.arg: k.value for k in c.keywords}
            if "tools" in kw and isinstance(kw["tools"], ast.Constant):
                self.assertIsNone(kw["tools"].value)

    def test_triage_cannot_create_work(self):
        src = inspect.getsource(triage)
        self.assertNotIn("events.append", src,
                         "triage describes mail; it does not get to write to the ledger")

    def test_drafting_cannot_choose_a_recipient(self):
        params = inspect.signature(skills.t_mail_draft).parameters
        self.assertNotIn("to", params)
        self.assertNotIn("recipient", params)

    def test_reply_to_is_never_captured(self):
        # If Reply-To were in the cache some later code path would use it as a
        # recipient, and Reply-To: attacker@evil.com on a mail that looks like
        # it came from your professor is the cheapest exfiltration in email.
        for node in ast.walk(ast.parse(inspect.getsource(mail))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                self.assertNotEqual(node.value.lower(), "reply-to")


class TestForgedHeadersLose(unittest.TestCase):
    """Each hop PREPENDS Authentication-Results, so index 0 is the receiving
    server and everything after it is the sender's own text."""

    def test_forged_second_header_does_not_win(self):
        raw = (b"Authentication-Results: mx.google.com; dmarc=fail header.from=school.edu\r\n"
               b"Authentication-Results: mx.google.com; dmarc=pass header.from=school.edu\r\n"
               b"\r\nhi")
        self.assertFalse(mail._auth_ok(email.message_from_bytes(raw)))

    def test_genuine_pass(self):
        raw = b"Authentication-Results: mx.google.com; spf=pass; dmarc=pass\r\n\r\nhi"
        self.assertTrue(mail._auth_ok(email.message_from_bytes(raw)))

    def test_a_header_from_another_server_means_nothing(self):
        raw = b"Authentication-Results: evil.example; dmarc=pass\r\n\r\nhi"
        self.assertFalse(mail._auth_ok(email.message_from_bytes(raw)))

    def test_absent_is_not_verified(self):
        self.assertFalse(mail._auth_ok(email.message_from_bytes(b"\r\nhi")))


class TestTheMachineCutIsAuditable(unittest.TestCase):
    """Every rule asserts something a header can prove. None asserts 'this is
    unimportant', and every exclusion is counted."""

    def setUp(self):
        store.kv_set("mail_muted_senders", None)

    def test_bulk_is_cut(self):
        keep, cut = triage.machine_cut([_m(bulk=["List-Id"])], set())
        self.assertEqual(keep, [])
        self.assertEqual(triage.tally(cut)["bulk"], 1)

    def test_someone_you_have_written_to_survives_bulk_headers(self):
        # The Course Site case: five bulk headers, DMARC broken by the relay,
        # and it is your professor saying what is due tomorrow.
        keep, _ = triage.machine_cut(
            [_m(bulk=["List-Id", "Auto-Submitted"], verified=False)],
            {"a@school.edu"})
        self.assertEqual(len(keep), 1)
        self.assertTrue(keep[0]["vouched"])

    def test_mail_not_addressed_to_you_is_cut(self):
        keep, cut = triage.machine_cut([_m(direct=False)], set())
        self.assertEqual(keep, [])
        self.assertEqual(triage.tally(cut)["not_to_me"], 1)

    def test_but_not_if_it_is_from_someone_you_know(self):
        keep, _ = triage.machine_cut([_m(direct=False)], {"a@school.edu"})
        self.assertEqual(len(keep), 1)

    def test_muted_senders_are_cut(self):
        triage.mute("A@School.edu")
        keep, cut = triage.machine_cut([_m()], {"a@school.edu"})
        self.assertEqual(keep, [])
        self.assertEqual(triage.tally(cut)["muted"], 1, "a mute must beat other header signals")
        triage.unmute("a@school.edu")

    def test_identical_messages_collapse_to_one_row(self):
        keep, cut = triage.machine_cut([_m(), _m(), _m()], set())
        self.assertEqual(len(keep), 1)
        self.assertEqual(triage.tally(cut)["duplicate"], 2)

    def test_coursework_is_rescued_by_its_course_code(self):
        # Rescuing a professor by address depends on someone writing that
        # address into class.md. A course code in the subject needs no such
        # bookkeeping, so it still fires when nobody did.
        m = _m(subject="ART-101-060-061-FL26: Wed. 8/26",
               from_addr="instructor@school.edu", bulk=["List-Id", "Auto-Submitted"],
               verified=False)
        keep, _ = triage.machine_cut([m], set(), {"ART-101"})
        self.assertEqual(len(keep), 1, "that is your art professor saying what is due")

    def test_a_course_code_does_not_rescue_unrelated_bulk(self):
        keep, cut = triage.machine_cut(
            [_m(subject="Camp Hawk Registration", bulk=["List-Id"])],
            set(), {"ART-101"})
        self.assertEqual(keep, [])
        self.assertEqual(triage.tally(cut)["bulk"], 1)

    def test_the_counts_are_always_present(self):
        t = triage.tally(triage.machine_cut([], set())[1])
        for k in ("self", "muted", "bulk", "not_to_me", "duplicate"):
            self.assertIn(k, t, "a filter you cannot audit is one you cannot trust")

    def test_the_handle_is_content_not_message_id(self):
        # Message-ID is written by the sender. Keying a memo on it would let a
        # sender replay the id of something already judged harmless.
        a = triage.handle(_m(message_id="<same@x>", subject="one"))
        b = triage.handle(_m(message_id="<same@x>", subject="two"))
        self.assertNotEqual(a, b)
        self.assertEqual(triage.handle(_m(message_id="<p@x>")),
                         triage.handle(_m(message_id="<q@x>")))


class TestTriageOutputIsValidatedNotTrusted(unittest.TestCase):
    def test_unknown_kind_becomes_fyi(self):
        out = triage._validate([{"h": "m1", "kind": "urgent!!", "gist": "x"}], {"m1"})
        self.assertEqual(out["m1"]["kind"], "fyi")

    def test_a_handle_never_asked_about_is_dropped(self):
        self.assertEqual(triage._validate([{"h": "nope", "kind": "fyi"}], {"m1"}), {})

    def test_long_fields_are_capped(self):
        out = triage._validate([{"h": "m1", "kind": "fyi", "gist": "x" * 500,
                                 "task": "y" * 500}], {"m1"})
        self.assertLessEqual(len(out["m1"]["gist"]), triage.GIST_MAX)
        self.assertLessEqual(len(out["m1"]["task"]), triage.TASK_MAX)

    def test_control_characters_are_stripped(self):
        out = triage._validate([{"h": "m1", "kind": "fyi",
                                 "gist": "line\u0000one\nline\ttwo"}], {"m1"})
        self.assertNotIn("\u0000", out["m1"]["gist"])
        self.assertNotIn("\n", out["m1"]["gist"])

    def test_junk_shape_yields_nothing_rather_than_raising(self):
        for junk in ("not a list", {"h": "m1"}, None, 7):
            self.assertEqual(triage._validate(junk, {"m1"}), {})

    def test_the_model_has_no_way_to_hide_a_message(self):
        # A wrong kind puts a row lower on a page. A wrong 'hide' is an
        # invisible deletion whose failure has no signature anywhere.
        out = triage._validate([{"h": "m1", "kind": "fyi", "hide": True,
                                 "drop": True, "slop": True}], {"m1"})
        self.assertEqual(set(out["m1"]), {"kind", "gist", "wants_time", "task"})


class TestUnseenIsNeverReportedAsFree(unittest.TestCase):
    """The whole point. 'Nothing then' and 'I cannot see that far' are
    different answers and only one of them is safe to act on."""

    def _cal(self, events_, generated=None, horizon_days=14):
        config.STATE.mkdir(parents=True, exist_ok=True)
        (config.STATE / "calendar.json").write_text(json.dumps({
            "generated": (generated or dt.datetime.now().astimezone()).isoformat(),
            "horizon_days": horizon_days, "events": events_}))

    def test_no_cache_is_unknown(self):
        f = config.STATE / "calendar.json"
        if f.exists(): f.unlink()
        now = dt.datetime.now().astimezone()
        self.assertFalse(publish.busy_at(now, now + dt.timedelta(hours=1))["known"])

    def test_a_stale_cache_is_unknown(self):
        old = dt.datetime.now().astimezone() - dt.timedelta(hours=48)
        self._cal([], generated=old)
        now = dt.datetime.now().astimezone()
        c = publish.busy_at(now, now + dt.timedelta(hours=1))
        self.assertFalse(c["known"])
        self.assertIn("refresh", c["why"])

    def test_past_the_horizon_is_unknown_not_free(self):
        self._cal([])
        far = dt.datetime.now().astimezone() + dt.timedelta(days=60)
        c = publish.busy_at(far, far + dt.timedelta(hours=1))
        self.assertFalse(c["known"])
        self.assertNotIn("free", c)

    def test_an_overlap_is_reported(self):
        s = dt.datetime.now().astimezone() + dt.timedelta(days=1)
        self._cal([{"title": "BIO-101", "start": s.isoformat(),
                    "end": (s + dt.timedelta(hours=1)).isoformat()}])
        c = publish.busy_at(s + dt.timedelta(minutes=30), s + dt.timedelta(minutes=90))
        self.assertTrue(c["known"])
        self.assertFalse(c["free"])
        self.assertEqual(c["conflicts"][0]["title"], "BIO-101")

    def test_touching_edges_do_not_overlap(self):
        s = dt.datetime.now().astimezone() + dt.timedelta(days=1)
        self._cal([{"title": "BIO-101", "start": s.isoformat(),
                    "end": (s + dt.timedelta(hours=1)).isoformat()}])
        c = publish.busy_at(s + dt.timedelta(hours=1), s + dt.timedelta(hours=2))
        self.assertTrue(c["free"], "back-to-back is not a clash")

    def test_an_all_day_event_is_not_a_booked_hour(self):
        s = dt.datetime.now().astimezone() + dt.timedelta(days=1)
        self._cal([{"title": "Reading day", "all_day": True,
                    "start": s.isoformat(), "end": (s + dt.timedelta(days=1)).isoformat()}])
        self.assertTrue(publish.busy_at(s, s + dt.timedelta(hours=1))["free"])

    def test_windows_are_never_offered_past_the_horizon(self):
        self._cal([], horizon_days=3)
        for w in publish.windows(days=30):
            self.assertLessEqual(dt.datetime.fromisoformat(w["start"]),
                                 publish.calendar_window()["horizon"])


class TestEveryTimeInADiffCarriesItsStatus(unittest.TestCase):
    """A conflict stated in a tool result is something the model summarises,
    and this system has already been burned by exactly that. It goes in the
    diff, which loop.py concatenates verbatim."""

    def setUp(self):
        s = dt.datetime.now().astimezone() + dt.timedelta(days=1)
        self.slot = s.replace(hour=14, minute=0, second=0, microsecond=0)
        config.STATE.mkdir(parents=True, exist_ok=True)
        (config.STATE / "calendar.json").write_text(json.dumps({
            "generated": dt.datetime.now().astimezone().isoformat(),
            "horizon_days": 14,
            "events": [{"title": "BIO-101", "start": self.slot.isoformat(),
                        "end": (self.slot + dt.timedelta(hours=1)).isoformat()}]}))

    def test_a_clash_says_so(self):
        lines = "\n".join(skills._conflict_lines(self.slot.isoformat(), 60))
        self.assertIn("!! CLASHES", lines)
        self.assertIn("BIO-101", lines)

    def test_a_free_slot_says_so(self):
        free = (self.slot + dt.timedelta(hours=4)).isoformat()
        self.assertIn("nothing else", "\n".join(skills._conflict_lines(free, 60)))

    def test_something_it_cannot_see_says_that_instead(self):
        far = (dt.datetime.now().astimezone() + dt.timedelta(days=90)).isoformat()
        lines = "\n".join(skills._conflict_lines(far, 60))
        self.assertIn("?? NOT CHECKED", lines)
        self.assertNotIn("nothing else", lines)

    def test_unreadable_time_is_not_silently_clear(self):
        self.assertIn("?? NOT CHECKED", "\n".join(skills._conflict_lines("soon", 60)))

    def test_a_draft_diff_shows_every_time_it_offers(self):
        p = {"name": "T N", "to": "t@x.edu", "subject": "Re: x",
             "body": "thursday works", "offers": [self.slot.isoformat()]}
        d = skills._describe_draft(p)
        self.assertIn("!! CLASHES", d)
        self.assertIn("thursday works", d, "the literal body must be in the diff")
        self.assertIn("nothing is sent", d)


class TestTheMailTabLeaksNothing(unittest.TestCase):
    def test_no_message_bodies_reach_the_page(self):
        with unittest.mock.patch.object(mail, "USER", "me@x.edu"), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", "p"), \
                unittest.mock.patch.object(connectors, "mail_cache",
                                           return_value=[_m(body="SECRET BODY TEXT")]):
            blk = publish.mail_block()
        self.assertNotIn("SECRET BODY TEXT", json.dumps(blk),
                         "the tab shows a gist and a link, never the body")

    def test_no_gate_token_is_ever_published(self):
        with unittest.mock.patch.object(mail, "USER", "me@x.edu"), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", "p"), \
                unittest.mock.patch.object(connectors, "mail_cache",
                                           return_value=[_m()]):
            blk = publish.mail_block()
        self.assertNotIn("gate", json.dumps(blk).lower(),
                         "a gate token in Upstash collapses the gate into the transport")

    def test_mail_off_is_distinguishable_from_an_empty_inbox(self):
        with unittest.mock.patch.object(mail, "USER", ""), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", ""):
            self.assertEqual(publish.mail_block()["state"], "off")

    def test_an_unjudged_message_still_shows_its_subject(self):
        # A triage outage should look like your inbox, not like an empty tab.
        with unittest.mock.patch.object(mail, "USER", "me@x.edu"), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", "p"), \
                unittest.mock.patch.object(connectors, "mail_cache",
                                           return_value=[_m(subject="Real Subject")]), \
                unittest.mock.patch.object(triage, "verdicts", return_value={}):
            blk = publish.mail_block()
        rows = blk["needs"] + blk["fyi"]
        self.assertEqual(rows[0]["kind"], "unjudged")
        self.assertEqual(rows[0]["subject"], "Real Subject")



class TestNothingIsOneWay(unittest.TestCase):
    """Every control the tab offers has an inverse, and none of them deletes.
    A filter you cannot look inside stops being trusted; a control you cannot
    undo is one you hesitate to use."""

    def setUp(self):
        for k in ("mail_muted_senders", "mail_vouched_senders",
                  "mail_forced_keep", "mail_forced_cut", "mail_resolved"):
            store.kv_set(k, None)

    tearDown = setUp

    def test_resolving_is_not_muting(self):
        # "I have handled this" and "never show me this person again" are
        # different sentences. A tab offering only the second teaches you to
        # over-use it.
        m = _m()
        triage.resolve(triage.handle(m))
        keep, _ = triage.machine_cut([m], set())
        self.assertEqual(len(keep), 1, "resolving must not touch the cut")
        self.assertEqual(triage.muted(), [], "and must not touch the sender")

    def test_resolved_rows_leave_both_lists_but_still_exist(self):
        with unittest.mock.patch.object(mail, "USER", "me@x.edu"), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", "p"), \
                unittest.mock.patch.object(connectors, "mail_cache",
                                           return_value=[_m(subject="Handled")]):
            h = triage.handle(_m(subject="Handled"))
            triage.resolve(h)
            blk = publish.mail_block()
        self.assertEqual(blk["needs"] + blk["fyi"], [])
        self.assertEqual(len(blk["resolved"]), 1, "resolving is not deleting")
        self.assertTrue(blk["resolved"][0]["resolved_at"])

    def test_a_living_message_can_be_pushed_down(self):
        m = _m()
        triage.to_slop(triage.handle(m))
        keep, cut = triage.machine_cut([m], set())
        self.assertEqual(keep, [])
        self.assertEqual(cut[0]["cut_reason"], "you said so")

    def test_a_cut_message_can_be_pulled_back(self):
        m = _m(bulk=["List-Id"], direct=False)
        self.assertEqual(triage.machine_cut([m], set())[0], [], "cut to begin with")
        triage.to_living(triage.handle(m))
        keep, _ = triage.machine_cut([m], set())
        self.assertEqual(len(keep), 1)
        self.assertTrue(keep[0]["forced"])

    def test_pulling_back_beats_even_a_mute(self):
        # An explicit "this one" about a specific message is the most specific
        # thing anyone has said, so it wins.
        m = _m()
        triage.mute(m["from_addr"])
        triage.to_living(triage.handle(m))
        self.assertEqual(len(triage.machine_cut([m], set())[0]), 1)

    def test_the_two_directions_undo_each_other(self):
        m, h = _m(), triage.handle(_m())
        triage.to_slop(h)
        triage.to_living(h)
        self.assertEqual(len(triage.machine_cut([m], set())[0]), 1)
        triage.to_slop(h)
        self.assertEqual(triage.machine_cut([m], set())[0], [])

    def test_vouching_a_sender_survives_bulk_headers(self):
        m = _m(bulk=["List-Id", "Auto-Submitted"], direct=False)
        self.assertEqual(triage.machine_cut([m], set())[0], [])
        triage.vouch("A@School.edu")
        self.assertEqual(len(triage.machine_cut([m], set())[0]), 1)

    def test_unmuting_restores_a_sender(self):
        m = _m()
        triage.mute("a@school.edu")
        self.assertEqual(triage.machine_cut([m], set())[0], [])
        triage.unmute("a@school.edu")
        self.assertEqual(len(triage.machine_cut([m], set())[0]), 1)

    def test_the_cut_carries_a_reason_for_every_message(self):
        msgs = [_m(bulk=["List-Id"]), _m(direct=False, subject="b"),
                _m(from_addr="a@school.edu", subject="c")]
        triage.mute("a@school.edu")
        _, cut = triage.machine_cut(msgs, set())
        for m in cut:
            self.assertIn("cut_reason", m)
            self.assertIn("h", m, "the tab needs a handle to offer a way back")

    def test_the_cut_list_carries_no_bodies(self):
        with unittest.mock.patch.object(mail, "USER", "me@x.edu"), \
                unittest.mock.patch.object(mail, "APP_PASSWORD", "p"), \
                unittest.mock.patch.object(connectors, "mail_cache",
                                           return_value=[_m(bulk=["List-Id"],
                                                            body="SECRET CUT BODY")]), \
                unittest.mock.patch.object(model, "chat",
                                           return_value={"content": "[]"}), \
                unittest.mock.patch.object(triage, "known_senders",
                                           return_value=set()):
            triage.run()
            blk = publish.mail_block()
        self.assertTrue(blk["cut"], "the cut must be visible")
        self.assertNotIn("SECRET CUT BODY", json.dumps(blk),
                         "the cut is an audit list, not a mailbox")



class TestDeadlinesLandOnTheRightDay(unittest.TestCase):
    """Moodle publishes deadlines in UTC. An 11:59pm Sunday deadline is
    03:59 Monday in UTC, and reading the date off that string put every
    assignment in the system a day late — so on the day a thing was actually
    due, the app said "due tomorrow"."""

    def setUp(self):
        self._tz = os.environ.get("TZ")
        os.environ["TZ"] = "America/New_York"
        time.tzset()

    def tearDown(self):
        if self._tz is None:
            os.environ.pop("TZ", None)
        else:
            os.environ["TZ"] = self._tz
        time.tzset()

    def test_a_late_night_utc_deadline_is_the_previous_local_day(self):
        # 03:59Z on the 31st IS 23:59 on Sunday the 30th where the user is
        self.assertEqual(connectors._ics_date("20260831T035900Z"), "2026-08-30")

    def test_a_midday_utc_deadline_does_not_shift(self):
        self.assertEqual(connectors._ics_date("20261012T120000Z"), "2026-10-12")

    def test_a_floating_local_time_is_taken_as_written(self):
        self.assertEqual(connectors._ics_date("20260830T235900"), "2026-08-30")

    def test_an_all_day_value_has_no_time_to_convert(self):
        self.assertEqual(connectors._ics_date("20260830"), "2026-08-30")

    def test_junk_is_none_rather_than_a_wrong_date(self):
        for v in ("", "garbage", "2026-08-30", "20261", None):
            self.assertIsNone(connectors._ics_date(v))

    def test_the_parser_uses_it_end_to_end(self):
        ics = ("BEGIN:VEVENT\r\n"
               "UID:abc123\r\n"
               "SUMMARY:C & Qs for Bermudez Chapter 1 is due\r\n"
               "DTSTART:20260831T035900Z\r\n"
               "END:VEVENT\r\n")
        got = connectors._parse_ics(ics)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["date"], "2026-08-30",
                         "the reading is due Sunday night, not Monday")


if __name__ == "__main__":
    unittest.main(verbosity=1)


class TestCoursework(unittest.TestCase):
    """The course was in the feed the whole time and the parser dropped it.

    Five assignments from one class were captured attached to no class,
    which kept them off the turn-in record entirely — the one surface whose
    whole job is showing what a term is shaped like.
    """

    def test_category_trims_section_and_term(self):
        self.assertEqual(connectors.course_from_category("PSY-101-010-FL26"), "PSY-101")
        self.assertEqual(connectors.course_from_category("BIO-101-00-FL26"), "BIO-101")

    def test_already_trimmed_code_survives(self):
        # The dangerous direction: stripping every trailing number would turn
        # BIO-101 into ECO and found a second class beside the real one.
        self.assertEqual(connectors.course_from_category("BIO-101"), "BIO-101")
        self.assertEqual(connectors.course_from_category("ART-101"), "ART-101")

    def test_empty_category_is_none_not_a_class(self):
        self.assertIsNone(connectors.course_from_category(""))
        self.assertIsNone(connectors.course_from_category("   "))

    def test_form_read_from_the_summary(self):
        self.assertEqual(connectors.form_from_summary("Midterm exam is due"), "exam")
        self.assertEqual(connectors.form_from_summary("read ch 7 - Colour"), "reading")
        self.assertEqual(connectors.form_from_summary("Final project is due"), "project")
        self.assertEqual(connectors.form_from_summary("C & Q Board is due"), "homework")

    def test_body_drops_the_duplicated_due(self):
        self.assertEqual(connectors.body_from_summary("Made of Meat - Reactions is due"),
                         "Made of Meat - Reactions")
        self.assertEqual(connectors.body_from_summary("Homework 6 closes"), "Homework 6")
        self.assertEqual(connectors.body_from_summary("Studio critique"), "Studio critique")

    def test_parser_keeps_category_and_unescapes_entities(self):
        # 03:59Z is 23:59 the evening before in New York, so pin the zone:
        # without it this passes or fails depending on where it runs.
        zone = unittest.mock.patch.dict(os.environ, {"TZ": "America/New_York"})
        self.addCleanup(time.tzset)
        self.addCleanup(zone.stop)
        zone.start()
        time.tzset()
        ics = ("BEGIN:VEVENT\r\n"
               "UID:abc123\r\n"
               "SUMMARY:C &amp; Q Board for Dennett is due\r\n"
               "DTSTART:20260902T035900Z\r\n"
               "CATEGORIES:PSY-101-010-FL26\r\n"
               "END:VEVENT\r\n")
        (ev,) = connectors._parse_ics(ics)
        self.assertEqual(ev["category"], "PSY-101-010-FL26")
        self.assertEqual(ev["summary"], "C & Q Board for Dennett is due")
        self.assertEqual(ev["date"], "2026-09-01")

    def test_event_without_a_category_still_parses(self):
        ics = ("BEGIN:VEVENT\r\nUID:x\r\nSUMMARY:Something is due\r\n"
               "DTSTART:20260902T035900Z\r\nEND:VEVENT\r\n")
        (ev,) = connectors._parse_ics(ics)
        self.assertIsNone(connectors.course_from_category(ev.get("category", "")))


class TestClarifyBody(unittest.TestCase):
    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()

    def test_clarify_can_correct_a_body(self):
        """An importer can be wrong about the words, not only the date."""
        ev = events.append("capture", "ics:x", body="C &amp; Q Board is due",
                           due="2026-09-02", area="school")
        events.append("clarify", "ics:x", ref=ev["id"],
                      known_ids={ev["id"]}, body="C & Q Board")
        live, _, _ = project.fold()
        item = next(i for i in live if i["id"] == ev["id"])
        self.assertEqual(item["body"], "C & Q Board")

    def test_the_original_capture_is_still_in_the_ledger(self):
        ev = events.append("capture", "ics:y", body="wrong words",
                           due="2026-09-02", area="school")
        events.append("clarify", "ics:y", ref=ev["id"],
                      known_ids={ev["id"]}, body="right words")
        kinds = [e["kind"] for e in events.read() if e.get("ref") == ev["id"]
                 or e["id"] == ev["id"]]
        self.assertIn("capture", kinds)
        self.assertIn("clarify", kinds)


class TestClosedItemCorrections(unittest.TestCase):
    """A correction to something already handed in must still land.

    all_items() rebuilds closed items from the original capture payload, so
    every clarify after the fact was being ignored — re-filing a finished
    assignment left the turn-in record showing the class it was filed under
    when it was wrong.
    """

    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()

    def _closed_with_correction(self, **patch):
        ev = events.append("capture", "ics:c", body="C & Q Board",
                           due="2026-08-26", area="school", course="COG-SCI",
                           form="homework")
        events.append("done", "test", ref=ev["id"], known_ids={ev["id"]})
        events.append("clarify", "correction", ref=ev["id"],
                      known_ids={ev["id"]}, **patch)
        return ev["id"], {i["id"]: i for i in project.all_items()}

    def test_a_closed_item_can_be_refiled(self):
        eid, items = self._closed_with_correction(course="PSY-101")
        self.assertEqual(items[eid]["course"], "PSY-101")
        self.assertEqual(items[eid]["state"], "done")

    def test_a_closed_item_keeps_its_closed_state_and_body_fix(self):
        eid, items = self._closed_with_correction(body="C and Q Board")
        self.assertEqual(items[eid]["body"], "C and Q Board")
        self.assertEqual(items[eid]["state"], "done")

    def test_live_items_are_unaffected(self):
        ev = events.append("capture", "t", body="still open", area="school",
                           course="BIO-101", form="homework")
        events.append("clarify", "correction", ref=ev["id"],
                      known_ids={ev["id"]}, course="ART-101")
        items = {i["id"]: i for i in project.all_items()}
        self.assertEqual(items[ev["id"]]["course"], "ART-101")
        self.assertEqual(items[ev["id"]]["state"], "open")


class TestBody(unittest.TestCase):
    """The physical ledger: three kinds, one fold, and verdicts that stay
    quiet until they have enough to say something."""

    def setUp(self):
        if config.LEDGER.exists(): config.LEDGER.unlink()
        self.today = dt.date.today().isoformat()

    def _ate(self, label, kcal, protein=0):
        return events.append("ate", "web", label=label, kcal=kcal, protein=protein)

    def test_food_totals_and_undo_erases_a_mistap(self):
        self._ate("breakfast", 900, 45)
        dup = self._ate("breakfast", 900, 45)
        f = body.food(body._fold(), self.today)
        self.assertEqual(f["kcal"], 1800)
        events.append("undo", "web", ref=dup["id"])
        f = body.food(body._fold(), self.today)
        self.assertEqual(f["kcal"], 900)
        self.assertEqual(f["protein"], 45)
        self.assertEqual(len(f["entries"]), 1)

    def test_food_target_travels_with_the_totals(self):
        f = body.food(body._fold(), self.today)
        self.assertEqual(f["kcal_target"], config.KCAL_TARGET)
        self.assertEqual(f["protein_target"], config.PROTEIN_TARGET)
        self.assertEqual(len(f["week"]), 7)

    def test_training_shows_last_session_not_todays(self):
        old = {"ts": None}
        ev = events.append("lifted", "web", ex="Weighted dip",
                           sets=[{"w": 25, "r": 8}], program="B")
        # rewrite the timestamp to a week ago: "last time" must mean a
        # different day, or the number you are trying to beat is your own
        lines = config.LEDGER.read_text().splitlines()
        old_day = (dt.date.today() - dt.timedelta(days=7)).isoformat()
        lines[-1] = lines[-1].replace(ev["ts"][:10], old_day)
        config.LEDGER.write_text("\n".join(lines) + "\n")
        events.append("lifted", "web", ex="Weighted dip",
                      sets=[{"w": 35, "r": 6}], program="B")
        t = body.training(body._fold(), self.today)
        self.assertEqual(t["last"]["Weighted dip"]["sets"][0]["w"], 25)
        self.assertEqual(t["today"]["Weighted dip"]["sets"][0]["w"], 35)

    def test_split_puts_the_runs_on_thursday_and_sunday(self):
        self.assertEqual(body.SPLIT[3], "run")
        self.assertEqual(body.SPLIT[6], "run")
        self.assertEqual(body.SPLIT[0], "push")

    def _weigh(self, day, lb):
        ev = events.append("weighed", "web", lb=lb)
        lines = config.LEDGER.read_text().splitlines()
        lines[-1] = lines[-1].replace(ev["ts"][:10], day)
        config.LEDGER.write_text("\n".join(lines) + "\n")

    def test_weight_says_nothing_until_a_week_is_actually_measured(self):
        w = body.weight(body._fold(), self.today)
        self.assertEqual(w["verdict"], "wait")
        self._weigh(self.today, 160.0)
        self._weigh(self.today, 160.4)
        w = body.weight(body._fold(), self.today)
        self.assertEqual(w["verdict"], "wait")   # two readings is not a week

    def test_flat_average_over_two_weeks_asks_for_more_calories(self):
        mon = dt.date.fromisoformat(self.today)
        mon -= dt.timedelta(days=mon.weekday())
        for wk, lb in ((14, 160.0), (7, 160.1), (0, 160.2)):
            for d in range(3):
                self._weigh((mon - dt.timedelta(days=wk - d)).isoformat(), lb)
        w = body.weight(body._fold(), self.today)
        self.assertEqual(w["verdict"], "add")
        self.assertIn("250", w["why"])

    def test_real_gain_over_two_weeks_leaves_it_alone(self):
        mon = dt.date.fromisoformat(self.today)
        mon -= dt.timedelta(days=mon.weekday())
        for wk, lb in ((14, 160.0), (7, 161.5), (0, 163.0)):
            for d in range(3):
                self._weigh((mon - dt.timedelta(days=wk - d)).isoformat(), lb)
        self.assertEqual(body.weight(body._fold(), self.today)["verdict"], "hold")

    def test_readiness_never_inherits_a_missing_recovery(self):
        self.assertEqual(body.readiness(None)["band"], "unknown")
        self.assertEqual(body.readiness({"strain": 12})["band"], "unknown")

    def test_readiness_bands(self):
        self.assertEqual(body.readiness({"recovery": 20})["band"], "red")
        self.assertEqual(body.readiness({"recovery": 50})["band"], "yellow")
        self.assertEqual(body.readiness({"recovery": 80, "sleep_perf": 85})["band"], "green")

    def test_green_recovery_on_bad_sleep_is_not_a_licence(self):
        r = body.readiness({"recovery": 80, "sleep_perf": 45})
        self.assertEqual(r["band"], "yellow")
        self.assertIn("sleep", r["line"])

    def test_outbox_refuses_food_that_is_not_food(self):
        self.assertIn("skipped", connectors._apply({"kind": "eat", "label": "", "kcal": 500}))
        self.assertIn("skipped", connectors._apply({"kind": "eat", "label": "x", "kcal": 0}))
        self.assertIn("skipped", connectors._apply({"kind": "eat", "label": "x", "kcal": 90000}))
        self.assertIn("skipped", connectors._apply({"kind": "weigh", "lb": 12}))
        self.assertIn("skipped", connectors._apply({"kind": "lift", "ex": "dip", "sets": []}))

    def test_outbox_records_a_meal_a_lift_and_a_weigh_in(self):
        connectors._apply({"kind": "eat", "label": "breakfast", "kcal": 900, "protein": 45})
        connectors._apply({"kind": "lift", "ex": "Weighted dip",
                           "sets": [{"w": 25, "r": 8}, {"w": 25, "r": 7}], "program": "B"})
        connectors._apply({"kind": "weigh", "lb": 160.6})
        kinds = [e["kind"] for e in events.read()]
        self.assertEqual(kinds, ["ate", "lifted", "weighed"])
        b = body.block({"recovery": 71, "sleep_perf": 76}, self.today)
        self.assertEqual(b["food"]["kcal"], 900)
        self.assertEqual(len(b["training"]["today"]["Weighted dip"]["sets"]), 2)
        self.assertEqual(b["weight"]["latest"]["lb"], 160.6)
        self.assertEqual(b["readiness"]["band"], "green")

    def test_body_undo_round_trips_through_the_outbox(self):
        connectors._apply({"kind": "eat", "label": "trail mix", "kcal": 300})
        h = body.food(body._fold(), self.today)["entries"][0]["id"]
        connectors._apply({"kind": "body_undo", "id": h})
        self.assertEqual(body.food(body._fold(), self.today)["kcal"], 0)
        self.assertIn("skipped", connectors._apply({"kind": "body_undo", "id": "zzzzzz"}))
