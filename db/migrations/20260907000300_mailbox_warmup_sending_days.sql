/*
  # Warm-up counts sending days, not calendar days

  The original ramp read `CURRENT_DATE - warmup_started_at::date`, so a mailbox connected
  and then left alone for two weeks arrived at its full cap having sent nothing at all.
  That is the opposite of what a warm-up is for: reputation is built by a slowly rising
  volume of delivered mail, and elapsed time on its own builds none of it.

  `warmup_days_sent` counts the days this mailbox actually claimed a send on. Only the
  first claim of a day advances it, so an idle week costs the ramp nothing and resumes it
  where it stopped rather than skipping ahead.

  Today's position on the ramp is `warmup_days_sent`, plus one when today has not sent yet
  (today is about to become the next sending day). That keeps the allowance steady across
  a day instead of doubling the moment the first message goes out.

  `mailbox_daily_allowance` exists so the ramp is written once. Both callers below need
  the same ceiling, and the previous copies of it had already begun to drift apart in
  wording.
*/

ALTER TABLE mailboxes ADD COLUMN IF NOT EXISTS warmup_days_sent integer NOT NULL DEFAULT 0;

-- Carry existing mailboxes across at the position the calendar ramp had them at, so
-- nobody's ramp restarts at day one. Days *completed*, matching the old formula's
-- `(CURRENT_DATE - start) + 1` once today's +1 is added back by the allowance.
-- Re-runnable: a mailbox that has since sent has a non-zero counter and is left alone.
UPDATE mailboxes
   SET warmup_days_sent = GREATEST(0, CURRENT_DATE - warmup_started_at::date)
 WHERE warmup_started_at IS NOT NULL
   AND warmup_days_sent = 0;

-- The increment is now user-supplied, so it gets the same guard the cap has.
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_constraint WHERE conname = 'mailboxes_warmup_daily_increment_check'
  ) THEN
    ALTER TABLE mailboxes ADD CONSTRAINT mailboxes_warmup_daily_increment_check
      CHECK (warmup_daily_increment BETWEEN 1 AND 500);
  END IF;
END $$;

/*
  Today's ceiling for one mailbox: the full cap, or the warm-up ramp while one is running.

  GREATEST(1, …) so that turning warm-up back on mid-day floors the mailbox at one day's
  increment rather than at zero, which would read as a broken mailbox rather than a slowed
  one.
*/
CREATE OR REPLACE FUNCTION mailbox_daily_allowance(m mailboxes)
RETURNS integer
LANGUAGE sql
STABLE
AS $$
  SELECT CASE
           WHEN m.status <> 'active' THEN 0
           WHEN m.warmup_started_at IS NULL THEN m.daily_cap
           ELSE LEAST(
                  m.daily_cap,
                  GREATEST(
                    1,
                    m.warmup_days_sent
                      + CASE WHEN m.sends_today_on IS DISTINCT FROM CURRENT_DATE
                             THEN 1 ELSE 0 END
                  ) * m.warmup_daily_increment
                )
         END;
$$;

/*
  How many sends a mailbox has left today.

  Resets the counter when the stored date is not today, so no cron job is needed.
*/
CREATE OR REPLACE FUNCTION mailbox_remaining_today(mailbox uuid)
RETURNS integer
LANGUAGE plpgsql
AS $$
DECLARE
  row_data mailboxes%ROWTYPE;
  allowed  integer;
BEGIN
  SELECT * INTO row_data FROM mailboxes WHERE id = mailbox;
  IF NOT FOUND THEN
    RETURN 0;
  END IF;

  allowed := mailbox_daily_allowance(row_data);

  IF row_data.sends_today_on IS DISTINCT FROM CURRENT_DATE THEN
    RETURN allowed;
  END IF;

  RETURN GREATEST(0, allowed - row_data.sends_today);
END;
$$;

/*
  Claim one send slot, or return false when the mailbox is out of budget for today.

  The guard is in the UPDATE's WHERE clause for the same reason credit debits are: two
  workers sending concurrently must not both pass a check-then-increment.
*/
CREATE OR REPLACE FUNCTION mailbox_claim_send(mailbox uuid)
RETURNS boolean
LANGUAGE plpgsql
AS $$
DECLARE
  allowed integer;
  claimed integer;
BEGIN
  -- Today's ceiling, resolved once. Comparing against `allowed` is what makes the UPDATE's
  -- WHERE a real guard; comparing against remaining-plus-current would always be true.
  SELECT mailbox_daily_allowance(m) INTO allowed FROM mailboxes m WHERE m.id = mailbox;

  IF allowed IS NULL OR allowed <= 0 THEN
    RETURN false;
  END IF;

  UPDATE mailboxes
  SET sends_today = CASE
        WHEN sends_today_on IS DISTINCT FROM CURRENT_DATE THEN 1
        ELSE sends_today + 1
      END,
      sends_today_on = CURRENT_DATE,
      -- The first claim of a day is what makes it a sending day. Read before the SET above
      -- lands, so this sees the previous sends_today_on, not CURRENT_DATE.
      warmup_days_sent = warmup_days_sent + CASE
        WHEN warmup_started_at IS NOT NULL
         AND sends_today_on IS DISTINCT FROM CURRENT_DATE THEN 1
        ELSE 0
      END
  WHERE id = mailbox
    AND status = 'active'
    AND (sends_today_on IS DISTINCT FROM CURRENT_DATE OR sends_today < allowed);

  GET DIAGNOSTICS claimed = ROW_COUNT;
  RETURN claimed > 0;
END;
$$;
