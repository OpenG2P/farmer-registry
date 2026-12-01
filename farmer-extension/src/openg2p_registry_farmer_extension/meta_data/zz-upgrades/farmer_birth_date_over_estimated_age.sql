-- Upgrade: a farmer has a birth date or an estimated age, not both (G2P-6000).
--
-- The form disables each of the two fields while the other has a value, so a
-- farmer stored with both (the sample loader wrote both) could no longer have
-- either edited. This keeps the birth date, the more precise, and clears the
-- estimated age, in the register and the open intake forms. The history keeps
-- what was recorded; pending change requests are corrected at approval.
--
-- Same rules as the other zz-upgrades files: it sorts after every other
-- directory, runs after the inserts and the model migration, and is idempotent
-- (on a fresh install, or on a second run, every statement matches nothing).

UPDATE "public"."g2p_register_farmers"
   SET estimated_age = NULL
 WHERE birth_date IS NOT NULL AND estimated_age IS NOT NULL;

UPDATE "public"."g2p_intake_form_farmers"
   SET estimated_age = NULL
 WHERE birth_date IS NOT NULL AND estimated_age IS NOT NULL;
