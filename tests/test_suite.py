"""End-to-end workflow runs against a real Postgres with a fake provider.

Drives the activity SQL in the order workflows.py drives it, including the
failure, replay and reconciliation paths.
"""
import sys
import uuid

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import harness as H
from fakes.provider import (
    DuplicateExternalId, EventuallyConsistentProvider, FakeProvider,
    ProviderRejected, Timeout,
)

RESULTS = []


def check(name, cond, detail=""):
    RESULTS.append((name, bool(cond), detail))
    print(f"{'PASS' if cond else 'FAIL'}  {name}" + (f"   [{detail}]" if detail else ""))


OPENING = {}
EXCLUDE_FROM_ACCOUNTING = set()


def new_user(balance=1000):
    uid = str(uuid.uuid4())
    H.q("INSERT INTO user_credits (user_id, balance) VALUES ($1::uuid, $2)", uid, balance)
    OPENING[uid] = balance
    return uid


def run_workflow(user_id, provider_obj, provider="kling", seconds=5,
                 resolution="720p", capability="query_only",
                 max_probe=2, reconcile_rounds=3):
    """Mirrors GenerateVideoWorkflow.run + _acquire_task."""
    idem = f"gen-{user_id}-{uuid.uuid4().hex[:12]}"
    quoted = H.quote_credits(provider, seconds, resolution)
    reserve = int(quoted * 1.2)

    hold_id, amount, _ = H.hold_credits(user_id, reserve, idem, provider, quoted)

    charged = 0
    unknown = False
    seq = 0
    evidence = None
    job_id = None

    try:
        while True:
            seq += 1
            auth_id = H.authorize_attempt(idem, seq, "workflow_attempt", evidence, None)
            sub_id, _ = H.record_attempt(idem, auth_id, idem)
            try:
                job_id = provider_obj.submit(idem)
                H.mark_submitted(sub_id, job_id)
                break
            except DuplicateExternalId:
                H.mark_duplicate(sub_id)
                found, _ = H.reconcile(idem, provider_obj.find_by_external_id)
                if found:
                    job_id = found
                    break
                unknown = True
                H.escalate(idem)
                raise RuntimeError("duplicate_rejected_but_not_queryable")
            except ProviderRejected:
                H.mark_rejected(sub_id)
                raise RuntimeError("ProviderRejected")
            except Timeout:
                unknown = True
                found = None
                for _ in range(reconcile_rounds):
                    found, _ = H.reconcile(idem, provider_obj.find_by_external_id)
                    if found:
                        break
                if found:
                    job_id = found
                    unknown = False
                    break
                if capability == "rejects_duplicate_id" and seq < max_probe:
                    evidence = "probe: prior submission unresolved"
                    continue
                H.escalate(idem)
                raise RuntimeError("submission_unresolved")

        charged, _ = H.settle_hold(hold_id, quoted, idem)
        return {"idem": idem, "hold_id": hold_id, "charged": charged,
                "job_id": job_id, "state": "done"}

    except RuntimeError as e:
        if charged == 0 and not unknown:
            H.refund_hold(hold_id)
        return {"idem": idem, "hold_id": hold_id, "charged": 0, "job_id": job_id,
                "state": "unknown" if unknown else "failed", "reason": str(e)}


# =========================================================================
print("\n--- 1. happy path: reserve, submit, settle, ledger")
u = new_user(1000)
p = FakeProvider("ok")
r = run_workflow(u, p)
quoted = H.quote_credits("kling", 5, "720p")
check("generations row created",
      H.one("SELECT count(*) FROM generations WHERE idem_key=$1", r["idem"]) == "1")
check("hold settled", H.one("SELECT state FROM credit_holds WHERE hold_id=$1",
                            r["hold_id"]) == "settled")
check("charged = quote, not reserve", r["charged"] == quoted,
      f"charged {r['charged']} quote {quoted} reserve {int(quoted*1.2)}")
check("one ledger row", H.one("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                              r["idem"]) == "1")
check("ledger delta negative quote",
      H.one("SELECT delta FROM credit_ledger WHERE idem_key=$1", r["idem"]) == str(-quoted))
check("balance decremented by quote",
      H.one("SELECT balance FROM user_credits WHERE user_id=$1::uuid", u) == str(1000-quoted))
check("exactly one billable submission",
      H.one("SELECT count(*) FROM provider_submissions WHERE idem_key=$1 AND billable",
            r["idem"]) == "1")
check("provider called once", p.submit_calls == 1)

print("\n--- 2. activity replay: hold_credits and settle_hold run twice")
u = new_user(1000)
idem = f"gen-{u}-replay"
h1, a1, s1 = H.hold_credits(u, 30, idem, "kling", 25)
h2, a2, s2 = H.hold_credits(u, 30, idem, "kling", 25)
check("hold replay returns same hold", h1 == h2 and s2 == "replayed", f"{s1}->{s2}")
check("only one hold row", H.one("SELECT count(*) FROM credit_holds WHERE idem_key=$1",
                                 idem) == "1")
c1, k1 = H.settle_hold(h1, 25, idem)
c2, k2 = H.settle_hold(h1, 25, idem)
check("settle replay is idempotent", c1 == c2 == 25 and k2 == "replayed")
check("ledger still one row after replay",
      H.one("SELECT count(*) FROM credit_ledger WHERE idem_key=$1", idem) == "1")

print("\n--- 3. record_attempt replay does not trip EXCLUDE")
u = new_user(1000)
idem = f"gen-{u}-rec"
H.hold_credits(u, 30, idem, "kling", 25)
auth = H.authorize_attempt(idem, 1, "workflow_attempt")
s1, k1 = H.record_attempt(idem, auth, idem)
s2, k2 = H.record_attempt(idem, auth, idem)
check("replay reuses submission row", s1 == s2 and k2 == "reused", f"{k1}->{k2}")

print("\n--- 4. INVARIANT 6: second billable submission on one authorization")
try:
    H.q("""INSERT INTO provider_submissions
               (idem_key, authorization_id, external_task_id, state, billable)
           VALUES ($1, $2, $3, 'SUBMITTING', true)""", idem, auth, idem)
    check("EXCLUDE blocks second billable insert", False, "insert succeeded")
except H.SQLError as e:
    check("EXCLUDE blocks second billable insert",
          "one_billable_per_authorization" in e.msg, e.constraint[:70])

print("\n--- 5. non-billable rows may share an authorization")
try:
    H.q("""INSERT INTO provider_submissions
               (idem_key, authorization_id, external_task_id, state, billable)
           VALUES ($1, $2, $3, 'FAILED', false)""", idem, auth, idem)
    check("non-billable insert allowed", True)
except H.SQLError as e:
    check("non-billable insert allowed", False, e.constraint[:70])

print("\n--- 6. INVARIANT 4: seq>1 with no evidence and no human is refused")
try:
    H.authorize_attempt(idem, 2, "silent_retry")
    check("CHECK blocks ungrounded attempt 2", False, "insert succeeded")
except H.SQLError as e:
    check("CHECK blocks ungrounded attempt 2",
          "later_attempts_need_grounds" in e.msg, e.constraint[:70])
a2 = H.authorize_attempt(idem, 2, "probe", evidence="prior submission unresolved")
check("attempt 2 with evidence is allowed", a2 > 0)
a3 = H.authorize_attempt(idem, 3, "manual", authorized_by="majid")
check("attempt 3 with named human is allowed", a3 > 0)

print("\n--- 7. provider timeout, task WAS accepted: reconcile recovers it")
u = new_user(1000)
p = FakeProvider("timeout")
r = run_workflow(u, p)
check("recovered without escalation", r["state"] == "done", r.get("reason", ""))
check("job id came from reconcile", bool(r["job_id"]))
check("provider submitted once only", p.submit_calls == 1)
check("charged normally", r["charged"] == H.quote_credits("kling", 5, "720p"))

print("\n--- 8. eventually-consistent listing: first lookups return nothing")
u = new_user(1000)
p = EventuallyConsistentProvider(lag=2, mode="timeout")
r = run_workflow(u, p, reconcile_rounds=4)
check("recovered after listing settled", r["state"] == "done", r.get("reason", ""))
check("no second submission", p.submit_calls == 1)

print("\n--- 9. INVARIANT 3: unresolved submission keeps credits held")
u = new_user(1000)
p = FakeProvider("lost")
p.find_by_external_id = lambda _x: None          # never discoverable
r = run_workflow(u, p, capability="query_only")
check("state is unknown", r["state"] == "unknown", r.get("reason", ""))
check("hold NOT released",
      H.one("SELECT state FROM credit_holds WHERE hold_id=$1", r["hold_id"]) == "held")
check("generation marked UNKNOWN",
      H.one("SELECT state FROM generations WHERE idem_key=$1", r["idem"]) == "UNKNOWN")
check("no ledger row", H.one("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                             r["idem"]) == "0")
check("appears in unknown_holds queue",
      H.one("SELECT count(*) FROM unknown_holds WHERE idem_key=$1", r["idem"]) == "1")
check("query_only never resubmits", p.submit_calls == 1)

print("\n--- 10. definitive rejection refunds in full")
u = new_user(1000)
p = FakeProvider("reject")
r = run_workflow(u, p)
check("state is failed", r["state"] == "failed")
check("hold released",
      H.one("SELECT state FROM credit_holds WHERE hold_id=$1", r["hold_id"]) == "released")
check("no ledger row", H.one("SELECT count(*) FROM credit_ledger WHERE idem_key=$1",
                             r["idem"]) == "0")
check("balance untouched",
      H.one("SELECT balance FROM user_credits WHERE user_id=$1::uuid", u) == "1000")
check("submission marked non-billable",
      H.one("SELECT count(*) FROM provider_submissions WHERE idem_key=$1 AND billable",
            r["idem"]) == "0")

print("\n--- 11. Kling probe: resubmit after an unresolved timeout")
u = new_user(1000)
p = FakeProvider("timeout", rejects_duplicate=True)
p.find_by_external_id = lambda _x: None          # listing never shows it
r = run_workflow(u, p, capability="rejects_duplicate_id", max_probe=2)
check("probe hit the duplicate rejection", p.submit_calls == 2, f"calls={p.submit_calls}")
check("escalated, not silently resubmitted", r["state"] == "unknown", r.get("reason", ""))
check("hold still held",
      H.one("SELECT state FROM credit_holds WHERE hold_id=$1", r["hold_id"]) == "held")
n_billable = H.one("SELECT count(*) FROM provider_submissions "
                   "WHERE idem_key=$1 AND billable", r["idem"])
check("exactly one billable submission survives the probe", n_billable == "1",
      f"count={n_billable}; seq-1 stays billable (may have been charged), "
      f"seq-2 duplicate marked non-billable")
check("the surviving billable row is seq 1",
      H.one("""SELECT aa.seq FROM provider_submissions ps
               JOIN attempt_authorizations aa ON aa.id = ps.authorization_id
               WHERE ps.idem_key=$1 AND ps.billable""", r["idem"]) == "1")

print("\n--- 12. insufficient credits")
u = new_user(10)
try:
    run_workflow(u, FakeProvider("ok"))
    check("short balance refused", False, "workflow proceeded")
except H.SQLError as e:
    check("short balance refused", "InsufficientCredits" in str(e), str(e)[:60])
check("no orphan hold left",
      H.one("SELECT count(*) FROM credit_holds WHERE user_id=$1::uuid", u) == "0")

print("\n--- 13. FK integrity")
try:
    H.q("""INSERT INTO credit_holds (idem_key, user_id, amount)
           VALUES ('no-such-generation', $1::uuid, 10)""", u)
    check("hold without generation refused", False, "insert succeeded")
except H.SQLError as e:
    check("hold without generation refused", "foreign key" in e.msg.lower(),
          e.constraint[:70])

print("\n--- 14. settled_amount cannot exceed the hold")
u = new_user(1000)
idem = f"gen-{u}-over"
h, _, _ = H.hold_credits(u, 30, idem, "kling", 25)
try:
    H.q("UPDATE credit_holds SET state='settled', settled_amount=99 WHERE hold_id=$1", h)
    check("overcharge beyond hold refused", False, "update succeeded")
except H.SQLError as e:
    check("overcharge beyond hold refused", "settled_within_hold" in e.msg,
          e.constraint[:70])

print("\n--- 15. ledger is globally unique per generation")
u = new_user(1000)
EXCLUDE_FROM_ACCOUNTING.add(u)   # ledger row inserted by hand below
idem = f"gen-{u}-led"
H.hold_credits(u, 30, idem, "kling", 25)
H.q("INSERT INTO credit_ledger (idem_key, user_id, delta, reason) "
    "VALUES ($1, $2::uuid, -25, 'generation')", idem, u)
try:
    H.q("INSERT INTO credit_ledger (idem_key, user_id, delta, reason) "
        "VALUES ($1, $2::uuid, -25, 'generation')", idem, u)
    check("duplicate ledger row refused", False, "insert succeeded")
except H.SQLError as e:
    check("duplicate ledger row refused", "credit_ledger_idem_key_key" in e.msg,
          e.constraint[:70])

print("\n--- 16. global accounting: sum(ledger) matches balance drop")
rows = H.q("""SELECT uc.user_id, uc.balance,
                     coalesce(-(SELECT sum(delta) FROM credit_ledger cl
                                WHERE cl.user_id = uc.user_id), 0) AS charged
              FROM user_credits uc""")
bad = []
for row in rows:
    uid, balance, charged = row.split("|")
    if uid in EXCLUDE_FROM_ACCOUNTING:
        continue
    dropped = OPENING[uid] - int(balance)
    if dropped != int(charged):
        bad.append((uid, OPENING[uid], balance, dropped, charged))
check(f"balance drop equals ledger total for all {len(OPENING)-len(EXCLUDE_FROM_ACCOUNTING)} users",
      not bad, str(bad[:3]))

print("\n--- 18. no held credits left on a finished generation")
stuck = H.q("""SELECT g.idem_key, g.state, h.state FROM generations g
               JOIN credit_holds h USING (idem_key)
               WHERE h.state = 'held' AND g.state NOT IN ('UNKNOWN','SUBMITTING')""")
check("every non-UNKNOWN generation released or settled its hold", not stuck,
      str(stuck[:3]))

print("\n--- 19. no billable submission without an authorization")
orphan = H.q("""SELECT ps.id FROM provider_submissions ps
                LEFT JOIN attempt_authorizations aa ON aa.id = ps.authorization_id
                WHERE aa.id IS NULL""")
check("every submission has an authorization", not orphan, str(orphan[:3]))

print("\n--- 17. no generation ever has two billable submissions")
dupes = H.q("""SELECT idem_key, count(*) FROM provider_submissions
               WHERE billable GROUP BY idem_key HAVING count(*) > 1""")
check("no double billing anywhere in the run", not dupes, str(dupes[:3]))

print("\n--- 22. every activity statement survives parameter type inference")
# psql substitutes parameters as literal text; asyncpg sends typed bind
# parameters and lets Postgres infer. PREPARE exercises the inference path,
# so this catches AmbiguousFunctionError-class defects here rather than in
# suite 4. One such bug reached a real worker run before this check existed.
STATEMENTS = {
    "hold_credits/generations": """
        INSERT INTO generations (idem_key, user_id, provider, quoted_credits)
        VALUES ($1, $2::uuid, $3, $4) ON CONFLICT (idem_key) DO NOTHING""",
    "hold_credits/hold": """
        INSERT INTO credit_holds (idem_key, user_id, amount)
        VALUES ($1, $2::uuid, $3) ON CONFLICT (idem_key) DO NOTHING
        RETURNING hold_id, amount""",
    "hold_credits/balance": """
        SELECT balance FROM user_credits WHERE user_id = $1::uuid FOR UPDATE""",
    "hold_credits/held": """
        SELECT coalesce(sum(amount), 0) FROM credit_holds
         WHERE user_id = $1::uuid AND state = 'held'""",
    "settle_hold/update": """
        UPDATE credit_holds SET state = 'settled', settled_amount = $2
         WHERE hold_id = $1 AND state = 'held' RETURNING settled_amount""",
    "settle_hold/ledger": """
        INSERT INTO credit_ledger (idem_key, user_id, delta, reason)
        SELECT $1::text, user_id, -($2::int), 'generation'
          FROM credit_holds WHERE hold_id = $3::bigint
        ON CONFLICT (idem_key) DO NOTHING RETURNING id""",
    "settle_hold/balance": """
        UPDATE user_credits SET balance = balance - $2
         WHERE user_id = (SELECT user_id FROM credit_holds WHERE hold_id = $1)""",
    "refund_hold": """
        UPDATE credit_holds SET state = 'released'
         WHERE hold_id = $1 AND state = 'held'""",
    "authorize_attempt": """
        INSERT INTO attempt_authorizations
               (idem_key, seq, reason, evidence, authorized_by)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (idem_key, seq) DO NOTHING RETURNING id""",
    "record_attempt/existing": """
        SELECT id FROM provider_submissions
         WHERE authorization_id = $1 AND billable""",
    "record_attempt/insert": """
        INSERT INTO provider_submissions
               (idem_key, authorization_id, external_task_id, state, billable)
        VALUES ($1, $2, $3, 'SUBMITTING', true) RETURNING id""",
    "submit/mark_submitted": """
        UPDATE provider_submissions
           SET provider_job_id = $2, state = 'SUBMITTED' WHERE id = $1""",
    "submit/mark_failed": """
        UPDATE provider_submissions SET state = 'FAILED', billable = false
         WHERE id = $1""",
    "reconcile/known": """
        SELECT provider_job_id FROM provider_submissions
         WHERE idem_key = $1 AND provider_job_id IS NOT NULL
         ORDER BY id DESC LIMIT 1""",
    "reconcile/update": """
        UPDATE provider_submissions
           SET provider_job_id = $2, state = 'SUBMITTED'
         WHERE idem_key = $1 AND provider_job_id IS NULL""",
    "escalate_unknown": """
        UPDATE generations SET state = 'UNKNOWN', escalated_at = now()
         WHERE idem_key = $1""",
}
# Each psql call is its own connection, so the statement dies with it and
# needs no DEALLOCATE. PREPARE alone is what exercises type inference.
for name, sql in STATEMENTS.items():
    try:
        H.q(f"PREPARE s AS {sql}")
        check(f"infers types: {name}", True)
    except H.SQLError as e:
        first = [l for l in e.msg.splitlines() if "ERROR" in l]
        check(f"infers types: {name}", False, (first[0] if first else e.msg)[:70])

print("\n--- 21. pricing: no quote for a tier the provider does not offer")
for bad in ("480p", "360p", "4k", "1080p"):
    try:
        H.quote_credits("kling", 5, bad)
        check(f"{bad} quote refused", False, "a quote was produced")
    except H.QuoteRefused as e:
        check(f"{bad} quote refused", "UnsupportedResolution" in str(e), str(e))
check("720p quote is the baseline", H.quote_credits("kling", 5, "720p") == 45)
check("1080p costs more than 720p (minimax, which offers it)",
      H.quote_credits("minimax", 5, "1080p") > H.quote_credits("minimax", 5, "720p"))
check("3s is cheaper than 5s",
      H.quote_credits("kling", 3, "720p") < H.quote_credits("kling", 5, "720p"))
for bad_dur in (0, 2, 20):
    try:
        H.quote_credits("kling", bad_dur, "720p")
        check(f"{bad_dur}s refused", False, "a quote was produced")
    except H.QuoteRefused as e:
        check(f"{bad_dur}s refused", "UnsupportedDuration" in str(e))
try:
    H.quote_credits("nosuch", 5, "720p")
    check("unknown provider refused", False, "a quote was produced")
except H.QuoteRefused as e:
    check("unknown provider refused", "UnknownProvider" in str(e))

print("\n--- 20. settle replay must not double-decrement the balance")
u = new_user(1000)
idem = f"gen-{u}-dbl"
h, _, _ = H.hold_credits(u, 30, idem, "kling", 25)
H.settle_hold(h, 25, idem)
before = H.one("SELECT balance FROM user_credits WHERE user_id=$1::uuid", u)
H.settle_hold(h, 25, idem)
H.settle_hold(h, 25, idem)
after = H.one("SELECT balance FROM user_credits WHERE user_id=$1::uuid", u)
check("balance unchanged by settle replays", before == after == "975",
      f"before={before} after={after}")
check("still exactly one ledger row",
      H.one("SELECT count(*) FROM credit_ledger WHERE idem_key=$1", idem) == "1")

print("\n" + "=" * 62)
passed = sum(1 for _, ok, _ in RESULTS if ok)
print(f"{passed}/{len(RESULTS)} checks passed")
for n, ok, d in RESULTS:
    if not ok:
        print(f"  FAILED: {n}  [{d}]")
sys.exit(0 if passed == len(RESULTS) else 1)
