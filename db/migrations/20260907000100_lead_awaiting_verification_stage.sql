-- enroll_sequence now holds a lead short of a verified address instead of enrolling it,
-- so leads need a stage for that -- distinct from "rejected", which the funnel already
-- uses for a filter/gate dropping a lead for good. A held lead can still enrol once
-- verified or once the campaign's allow_unverified toggle is turned on.
ALTER TABLE leads DROP CONSTRAINT leads_stage_check;
ALTER TABLE leads ADD CONSTRAINT leads_stage_check
    CHECK (stage IN ('discovered', 'researching', 'awaiting_review', 'approved',
                      'rejected', 'awaiting_verification', 'enrolled', 'contacted',
                      'replied', 'closed'));
