"""Executes the exact SQL from activities.py against a real Postgres,
in the sequence workflows.py drives, with a fake provider.

No asyncpg available in this sandbox, so statements go through psql.
The SQL itself is copied verbatim from activities.py.
"""
import os
import subprocess

# Connection comes from the environment so the same suite runs locally
# against a socket and in CI against a service container.
_DSN = os.environ.get("DATABASE_URL")
if _DSN:
    PSQL = ["psql", "-q", _DSN, "-v", "ON_ERROR_STOP=1", "-At"]
else:
    PSQL = ["psql", "-q",
            "-h", os.environ.get("PGHOST", "/tmp/pgrun"),
            "-p", os.environ.get("PGPORT", "5433"),
            "-U", os.environ.get("PGUSER", "postgres"),
            "-d", os.environ.get("PGDATABASE", "proads"),
            "-v", "ON_ERROR_STOP=1", "-At"]

import re
# psql prints a command tag ("INSERT 0 0") when a RETURNING clause yields no
# row. asyncpg returns None there, so strip tags to match real behaviour.
_TAG = re.compile(r"^(INSERT \d+ \d+|UPDATE \d+|DELETE \d+|SELECT \d+)$")


class SQLError(Exception):
    def __init__(self, msg):
        super().__init__(msg)
        self.msg = msg

    @property
    def constraint(self):
        for line in self.msg.splitlines():
            if "violates" in line or "conflicting key" in line or "constraint" in line:
                return line.strip()
        return self.msg.strip().splitlines()[0] if self.msg.strip() else ""


def q(sql: str, *args) -> list:
    """Run SQL with $1..$n substituted as quoted literals."""
    for i, a in enumerate(args, 1):
        lit = "NULL" if a is None else (
            str(a) if isinstance(a, (int, float)) else
            "'" + str(a).replace("'", "''") + "'"
        )
        sql = sql.replace(f"${i}", lit)
    p = subprocess.run(PSQL + ["-c", sql], capture_output=True, text=True)
    if p.returncode != 0:
        raise SQLError(p.stderr)
    return [r for r in p.stdout.strip().split("\n")
            if r != "" and not _TAG.match(r)]


def one(sql, *args):
    rows = q(sql, *args)
    return rows[0] if rows else None


# ---------------------------------------------------------------- activities

def hold_credits(user_id, amount, idem_key, provider, quoted):
    """activities.hold_credits — generations row, then the hold, then balance."""
    q("""INSERT INTO generations (idem_key, user_id, provider, quoted_credits)
         VALUES ($1, $2::uuid, $3, $4) ON CONFLICT (idem_key) DO NOTHING""",
      idem_key, user_id, provider, quoted)
    row = one("""INSERT INTO credit_holds (idem_key, user_id, amount)
                 VALUES ($1, $2::uuid, $3)
                 ON CONFLICT (idem_key) DO NOTHING
                 RETURNING hold_id || '|' || amount""",
              idem_key, user_id, amount)
    if row is None:
        row = one("SELECT hold_id || '|' || amount FROM credit_holds "
                  "WHERE idem_key = $1", idem_key)
        hid, amt = row.split("|")
        return int(hid), int(amt), "replayed"
    balance = one("SELECT balance FROM user_credits WHERE user_id = $1::uuid", user_id)
    held = one("""SELECT coalesce(sum(amount),0) FROM credit_holds
                  WHERE user_id = $1::uuid AND state = 'held'""", user_id)
    if balance is None or int(balance) < int(held):
        q("DELETE FROM credit_holds WHERE idem_key = $1", idem_key)
        raise SQLError("InsufficientCredits")
    hid, amt = row.split("|")
    return int(hid), int(amt), "created"


def authorize_attempt(idem_key, seq, reason, evidence=None, authorized_by=None):
    row = one("""INSERT INTO attempt_authorizations
                        (idem_key, seq, reason, evidence, authorized_by)
                 VALUES ($1, $2, $3, $4, $5)
                 ON CONFLICT (idem_key, seq) DO NOTHING RETURNING id""",
              idem_key, seq, reason, evidence, authorized_by)
    if row is not None:
        return int(row)
    return int(one("SELECT id FROM attempt_authorizations "
                   "WHERE idem_key = $1 AND seq = $2", idem_key, seq))


def record_attempt(idem_key, authorization_id, external_task_id):
    existing = one("SELECT id FROM provider_submissions "
                   "WHERE authorization_id = $1 AND billable", authorization_id)
    if existing is not None:
        return int(existing), "reused"
    rid = one("""INSERT INTO provider_submissions
                     (idem_key, authorization_id, external_task_id, state, billable)
                 VALUES ($1, $2, $3, 'SUBMITTING', true) RETURNING id""",
              idem_key, authorization_id, external_task_id)
    return int(rid), "inserted"


def mark_submitted(submission_id, provider_job_id):
    q("UPDATE provider_submissions SET provider_job_id = $2, state = 'SUBMITTED' "
      "WHERE id = $1", submission_id, provider_job_id)


def mark_rejected(submission_id):
    q("UPDATE provider_submissions SET state = 'FAILED', billable = false "
      "WHERE id = $1", submission_id)


def mark_duplicate(submission_id):
    q("UPDATE provider_submissions SET state = 'UNKNOWN', billable = false "
      "WHERE id = $1", submission_id)


def reconcile(idem_key, provider_lookup):
    known = one("""SELECT provider_job_id FROM provider_submissions
                   WHERE idem_key = $1 AND provider_job_id IS NOT NULL
                   ORDER BY id DESC LIMIT 1""", idem_key)
    if known:
        return known, "local row"
    found = provider_lookup(idem_key)
    if found:
        q("""UPDATE provider_submissions SET provider_job_id = $2, state = 'SUBMITTED'
             WHERE idem_key = $1 AND provider_job_id IS NULL""", idem_key, found)
        return found, "provider lookup"
    return None, ""


def settle_hold(hold_id, amount, idem_key):
    settled = one("""UPDATE credit_holds SET state = 'settled', settled_amount = $2
                     WHERE hold_id = $1 AND state = 'held'
                     RETURNING settled_amount""", hold_id, amount)
    if settled is None:
        settled = one("SELECT settled_amount FROM credit_holds WHERE hold_id = $1",
                      hold_id)
        if settled is None:
            raise SQLError("hold not settleable")
        return int(settled), "replayed"
    wrote = one("""INSERT INTO credit_ledger (idem_key, user_id, delta, reason)
         SELECT $1::text, user_id, -($2::int), 'generation'
           FROM credit_holds WHERE hold_id = $3::bigint
         ON CONFLICT (idem_key) DO NOTHING RETURNING id""", idem_key, amount, hold_id)
    if wrote is not None:
        q("UPDATE user_credits SET balance = balance - $2 WHERE user_id = "
          "(SELECT user_id FROM credit_holds WHERE hold_id = $1)", hold_id, amount)
    return int(settled), "settled"


def refund_hold(hold_id):
    q("UPDATE credit_holds SET state = 'released' WHERE hold_id = $1 AND state = 'held'",
      hold_id)


def escalate(idem_key):
    q("UPDATE generations SET state = 'UNKNOWN', escalated_at = now() "
      "WHERE idem_key = $1", idem_key)


PROVIDER_RESOLUTIONS = {
    "kling": ("720p", "1080p"),
    "minimax": ("720p", "1080p"),
    "seedance": ("720p", "1080p"),
}
RESOLUTION_MULTIPLIER = {"720p": 1.0, "1080p": 1.7}
BASE_CREDITS_PER_5S = 45


class QuoteRefused(Exception):
    pass


def quote_credits(provider, seconds, resolution):
    allowed = PROVIDER_RESOLUTIONS.get(provider)
    if allowed is None:
        raise QuoteRefused(f"UnknownProvider: {provider}")
    if resolution not in allowed:
        raise QuoteRefused(f"UnsupportedResolution: {resolution}")
    if seconds < 3 or seconds > 15:
        raise QuoteRefused(f"UnsupportedDuration: {seconds}")
    return max(1, round((seconds / 5) * BASE_CREDITS_PER_5S
                        * RESOLUTION_MULTIPLIER[resolution]))
