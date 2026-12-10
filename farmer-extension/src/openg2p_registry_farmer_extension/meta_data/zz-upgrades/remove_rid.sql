-- Upgrade: the RID is no longer collected (G2P-5965).
--
-- A farmer is identified by the National ID, or by the Farmer ID when there is
-- none. The forms no longer show the RID, the DCI output no longer falls back
-- to it, and the model no longer has the RID or its status. Those columns stay
-- in an install that had them (a model migration adds columns, never removes
-- them), holding values nothing shows or updates any more. This removes them,
-- with their values, from the register, its history and the intake forms.
--
-- The form layout and the search settings upsert (ON CONFLICT ... DO UPDATE),
-- so they need nothing here. Same rules as the other zz-upgrades files: it
-- sorts after every other directory, runs after the inserts and the model
-- migration, and is idempotent (on a fresh install, or on a second run, every
-- statement matches nothing).

ALTER TABLE IF EXISTS "public"."g2p_register_farmers"
  DROP COLUMN IF EXISTS rid,
  DROP COLUMN IF EXISTS rid_status;
ALTER TABLE IF EXISTS "public"."g2p_register_history_farmers"
  DROP COLUMN IF EXISTS rid,
  DROP COLUMN IF EXISTS rid_status;
ALTER TABLE IF EXISTS "public"."g2p_intake_form_farmers"
  DROP COLUMN IF EXISTS rid,
  DROP COLUMN IF EXISTS rid_status;
