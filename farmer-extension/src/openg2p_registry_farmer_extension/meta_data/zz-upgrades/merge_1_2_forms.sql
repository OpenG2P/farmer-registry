-- Upgrade: the Farmer and Household forms of the 1.2 merge.
--
-- The 1.2 branch rebuilt the forms: new section IDs (national ID, household
-- registration status, disability as its own register, farming and non-farming
-- household members, socio-economy on its own tab) and no separate household
-- intake form (a household is created from the Farmer intake). The files under
-- register-metadata/ now carry those rows. On a fresh install that is all it
-- takes; on an install that already holds the earlier metadata the inserts and
-- upserts only add or overwrite rows, so the earlier forms would stay beside the
-- new ones. This file removes the earlier rows the merge replaced.
--
-- Same rules as the other zz-upgrades files: it sorts after every other
-- directory, runs after the inserts and the model migration, and is idempotent
-- (on a fresh install, or on a second run, every statement matches nothing).
-- It removes form metadata only, never data.

-- 1. Intake form: the separate Household intake (form, tab, tab sections) and
--    the intake tab sections the new Farmer intake no longer has.
DELETE FROM "public"."g2p_intake_form_ui_tab_sections"
 WHERE tab_section_id IN ('46392474-53a0-4737-ab8e-c942efc73153',
                          'bb3542b4-2f6b-443e-b9b5-65ce0b0a6eb8',
                          'd6873c11-1f86-45f5-9fef-9ad6c8c22303',
                          'hh_tab_section_1', 'hh_tab_section_2', 'hh_tab_section_3',
                          'tab_section_9');

DELETE FROM "public"."g2p_intake_form_ui_tabs"
 WHERE tab_id = '9055ab43-c85d-4833-bd00-ca657bb72651';

DELETE FROM "public"."g2p_intake_form_definitions"
 WHERE form_id = '9055ab43-c85d-4833-bd00-ca657bb72650';

-- 2. Register tabs: the tab sections that pointed at the earlier sections.
DELETE FROM "public"."g2p_register_ui_tab_sections"
 WHERE tab_section_id IN ('9a1573a0-6507-47b6-a717-a007435d2c76',
                          'c3d4e5f6-a7b8-4901-c234-567890abcdef',
                          'f6ee19da-f32c-4a7b-8f5d-01f7af3edd92');

-- 3. The earlier sections, now replaced by the 1.2 sections.
DELETE FROM "public"."g2p_register_sections"
 WHERE section_id IN ('01425f4e-720e-4a4e-a0db-73f371ae2a07',
                      '2b73b4c3-b3f0-48cc-bba7-2b522b62e785',
                      '43c0b48b-3af1-41a4-8399-48e7ab718e80',
                      '58bc5e1c-1c5c-4bb5-aa5f-849755520112',
                      'bc882922-9008-4902-8f4f-98db0fa8f9ad',
                      'cd6b6b51-1a12-413f-a20a-a70fa83e0ca1',
                      'farmer_farm_farm_details_section_01',
                      'farmer_farm_input_farm_input_details_section_01',
                      'farmer_farmer_location_section_03',
                      'farmer_farmer_personal_identification_section_01',
                      'farmer_farmer_socio_economic_and_health_section_04',
                      'farmer_household_household_information_section_01',
                      'farmer_household_household_member_section_02',
                      'farmer_household_location_section_03',
                      'farmer_household_lookup_section_01',
                      'farmer_livestock_livestock_details_section_01',
                      'farmer_membership_membership_details_01',
                      'household_farmer_location_section_03',
                      'household_farmer_personal_identification_section_01',
                      'household_farmer_socio_economic_and_health_section_04',
                      'household_household_household_information_section_01',
                      'household_household_household_member_section_02',
                      'household_household_location_section_03');
