-- Upgrade: soil fertility in Master Data codes (G2P-5986).
--
-- The form offers the codes of Master Data list SOIL_FERTILITY (SF_HIGH,
-- SF_MEDIUM, SF_LOW), but the register accepted only HIGH, MEDIUM and LOW, so
-- every choice was refused ("soil_fertility must be one of HIGH, LOW, MEDIUM").
-- The register now takes the Master Data codes, as the Crop Sown Registry does.
-- This converts the lands already stored (from the sample data, or saved
-- before), in the register, its history and the open intake forms, and the
-- change requests' payloads, so the form shows their value, the check accepts
-- them and a pending change request can still be approved.
--
-- Same rules as the other zz-upgrades files: it sorts after every other
-- directory, runs after the inserts and the model migration, and is idempotent
-- (on a fresh install, or on a second run, every statement matches nothing).

UPDATE "public"."g2p_register_lands"
   SET soil_fertility = 'SF_' || upper(soil_fertility)
 WHERE upper(soil_fertility) IN ('HIGH', 'MEDIUM', 'LOW');

UPDATE "public"."g2p_register_history_lands"
   SET soil_fertility = 'SF_' || upper(soil_fertility)
 WHERE upper(soil_fertility) IN ('HIGH', 'MEDIUM', 'LOW');

UPDATE "public"."g2p_intake_form_lands"
   SET soil_fertility = 'SF_' || upper(soil_fertility)
 WHERE upper(soil_fertility) IN ('HIGH', 'MEDIUM', 'LOW');

-- Change requests keep the submitted records as JSON. Only "soil_fertility"
-- values HIGH, MEDIUM or LOW change; null and SF_ codes are left as they are.
UPDATE "public"."g2p_register_change_request_payloads"
   SET change_payload = regexp_replace(change_payload::text,
         '("soil_fertility"\s*:\s*")(HIGH|MEDIUM|LOW)"', '\1SF_\2"', 'g')::json
 WHERE change_payload::text ~ '"soil_fertility"\s*:\s*"(HIGH|MEDIUM|LOW)"';
