import logging

from openg2p_registry_core.models import G2PRegisterChangeRequest
from openg2p_registry_core.services import G2PRegisterDomainService
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified


from .domain_validation_utils import (
    as_bool,
    as_int,
    fallback_record_name,
    is_blank,
    parse_date,
    validate_enum_values,
    validation_error,
)
from .utils.household_roster import (
    CHANGED_PERSON_KIND_FARMER,
    calculate_age,
    recompute_household_for_ingested_row,
    recompute_households_for_change_request,
)

_logger = logging.getLogger("g2p-register-domain-service")


_AGE_FIELDS = ("birth_date", "estimated_age")

def _enum_fields() -> dict:
    # Imported lazily: ..models imports these services at module level, so a
    # top-level import here would be circular whenever services load first.
    from ..models.enums import (
        EducationalLevelEnum,
        HouseholdRegistrationStatusEnum,
        RidStatusEnum,
        SourceOfIncomeEnum,
    )

    return {
        "source_of_income": SourceOfIncomeEnum,
        "education_level": EducationalLevelEnum,
        "household_registration_status": HouseholdRegistrationStatusEnum,
        "rid_status": RidStatusEnum,
    }


class G2PRegisterDomainServiceFarmer(G2PRegisterDomainService):
    async def validate_domain_attributes(self, records: list[dict]):
        for record in records:
            validate_enum_values(record, _enum_fields())
            self._validate_birth_date_or_estimated_age(record)
            self._keep_birth_date_over_estimated_age(record)
            self._validate_main_crops(record)
            if record.get("edit_action") != "DELETE":
                self._apply_national_id_choice(record)

    async def validate_intake_parent_link(self, record: dict, link_internal_record_id: str | None, session: AsyncSession) -> None:
        submission_id = await self._submission_id_for_record(record, session)
        status = await self._household_registration_status(record, submission_id, session)
        if status is None:
            return
        created_here = await self._household_created_in_submission(
            submission_id, link_internal_record_id, session
        )
        if status == "ALREADY_REGISTERED" and link_internal_record_id and created_here:
            validation_error(
                "Select a registered or in-flight household, not one entered in this form"
            )
        if status == "NOT_REGISTERED" and link_internal_record_id and not created_here:
            validation_error("Enter the household in this form instead of selecting an existing one")
        if status == "NOT_REQUIRED" and link_internal_record_id:
            validation_error("A household link is not allowed when household registration is not required")

    async def validate_intake_submission(self, submission, session: AsyncSession) -> None:
        submission_id = getattr(submission, "submission_id", None)
        if not submission_id:
            return
        from ..models.farmer import G2PIntakeFormFarmer
        from ..models.household import G2PRegisterHousehold

        farmers = (
            await session.execute(
                select(G2PIntakeFormFarmer).where(
                    G2PIntakeFormFarmer.submission_id == str(submission_id)
                )
            )
        ).scalars().all()
        if not farmers:
            return

        for farmer in farmers:
            self._require_birth_date_or_estimated_age(farmer.birth_date, farmer.estimated_age)
            status = str(farmer.household_registration_status or "").strip() or None
            link_id = str(farmer.link_internal_record_id or "").strip() or None
            if status is None:
                continue

            created_here = await self._household_created_in_submission(
                submission_id, link_id, session
            )
            if status == "ALREADY_REGISTERED":
                if not link_id:
                    validation_error(
                        "A registered household must be linked when household_registration_status is ALREADY_REGISTERED"
                    )
                if created_here:
                    validation_error(
                        "Select a registered or in-flight household, not one entered in this form"
                    )
                live_household = await session.get(G2PRegisterHousehold, link_id)
                if live_household is None:
                    validation_error(
                        f"Linked household '{link_id}' is not present in the live household register"
                    )
            elif status == "NOT_REGISTERED":
                if not link_id or not created_here:
                    validation_error(
                        "Household details must be entered in this form when household_registration_status is NOT_REGISTERED"
                    )
            elif status == "NOT_REQUIRED":
                if link_id:
                    validation_error(
                        "A household link is not allowed when household registration is not required"
                    )

    async def _submission_id_for_record(self, record: dict, session: AsyncSession) -> str | None:
        if record.get("submission_id"):
            return str(record["submission_id"])
        internal_record_id = record.get("internal_record_id")
        if not internal_record_id:
            return None
        from ..models.farmer import G2PIntakeFormFarmer

        found = (
            await session.execute(
                select(G2PIntakeFormFarmer.submission_id).where(
                    G2PIntakeFormFarmer.internal_record_id == str(internal_record_id)
                ).limit(1)
            )
        ).scalar_one_or_none()
        return str(found) if found else None

    async def _household_registration_status(self, record: dict, submission_id: str | None, session: AsyncSession) -> str | None:
        raw = record.get("household_registration_status")
        if raw not in (None, ""):
            return str(raw)
        if not submission_id:
            return None
        from ..models.farmer import G2PIntakeFormFarmer

        rows = (
            await session.execute(
                select(G2PIntakeFormFarmer.household_registration_status).where(
                    G2PIntakeFormFarmer.submission_id == submission_id,
                    G2PIntakeFormFarmer.household_registration_status.is_not(None),
                ).limit(1)
            )
        ).scalar_one_or_none()
        return str(rows) if rows else None

    async def _household_created_in_submission(self, submission_id, link_internal_record_id, session: AsyncSession) -> bool:
        if not submission_id or not link_internal_record_id:
            return False
        from ..models.household import G2PIntakeFormHousehold

        found = (
            await session.execute(
                select(G2PIntakeFormHousehold.internal_record_id).where(
                    G2PIntakeFormHousehold.submission_id == str(submission_id),
                    G2PIntakeFormHousehold.internal_record_id == str(link_internal_record_id),
                ).limit(1)
            )
        ).scalar_one_or_none()
        return found is not None


    def _validate_birth_date_or_estimated_age(self, record: dict) -> None:
        # Farmer sections that do not collect DOB/age send neither key, and an
        # UPDATE change request only carries the keys it changes.
        present = [field for field in _AGE_FIELDS if field in record]
        if not present:
            return
        if record.get("edit_action") == "UPDATE" and len(present) < len(_AGE_FIELDS):
            return
        self._require_birth_date_or_estimated_age(record.get("birth_date"), record.get("estimated_age"))

    @staticmethod
    def _keep_birth_date_over_estimated_age(record: dict) -> bool:
        """A farmer has a birth date or an estimated age, not both (G2P-6000).

        The form disables each field while the other has a value, so a farmer
        saved with both could no longer have either edited. A save that carries
        both (an API client, an import) keeps the birth date, the more precise.
        Returns True when the row changed.
        """
        if parse_date(record.get("birth_date")) is None or is_blank(record.get("estimated_age")):
            return False
        record["estimated_age"] = None
        return True

    @staticmethod
    def _require_birth_date_or_estimated_age(birth_date, estimated_age) -> None:
        if parse_date(birth_date) is None and as_int(estimated_age) is None:
            validation_error("Either birth_date or estimated_age must be entered")

    def _validate_main_crops(self, record: dict) -> None:
        # Shape only. Whether each code is on Master Data's CROP_COMMODITY list
        # is checked by the platform's attribute validator, which reads the
        # binding from the widget's data source and handles list values.
        main_crops = record.get("main_crops")
        if main_crops is None:
            return
        if not isinstance(main_crops, list):
            validation_error("main_crops must be a list of crop codes")
        codes = [str(code).strip() for code in main_crops if code is not None and str(code).strip()]
        if len(codes) != len(main_crops):
            validation_error("main_crops must not contain empty values")
        if len(set(codes)) != len(codes):
            validation_error("main_crops must not repeat a crop")

    def construct_search_text(self, payload: dict, extra: list[str] = None) -> str:
        _logger.info("Constructing search text for farmer")

        keys = [
            "functional_record_id",
            "first_name",
            "last_name",
            "foundational_id",
            "middle_name",
            "given_name",
            "gender",
            "birth_date",
            "marital_status",
            "occupation",
            "education_level",
            "language_spoken",
            "source_of_income",
            "national_id_masked",
            "rid",
            "latitude",
            "longitude",
            "altitude",
            "plus_code",
            "address_line_1",
            "address_line_2",
            "postal_code",
            "country_code",
        ]
        search_text = []
        if extra:
            search_text.extend(
                str(value).strip() for value in extra if str(value).strip()
            )
        search_text.extend(
            str(payload.get(key) or "").strip()
            for key in keys
            if str(payload.get(key) or "").strip()
        )

        return " ".join(search_text).strip()

    def construct_record_name(self, payload: dict, extra: list[str] = None) -> str:
        _logger.info("Constructing record name for farmer")

        keys = ["first_name", "last_name"]
        record_name = []
        if extra:
            record_name.extend(str(item).strip() for item in extra if str(item).strip())
        record_name.extend(
            str(payload.get(key) or "").strip()
            for key in keys
            if str(payload.get(key) or "").strip()
        )

        return " ".join(record_name).strip() or fallback_record_name(payload, "Farmer")

    @staticmethod
    def _apply_national_id_choice(record: dict) -> bool:
        """Drop the identifier the yes/no answer hides. Returns True when the row changed."""
        if "has_national_id" not in record:
            return False
        from ..models.enums import RidStatusEnum

        changed = False
        if as_bool(record.get("has_national_id")) is True:
            if record.get("rid") is not None:
                record["rid"] = None
                changed = True
            if record.get("rid_status") is not None:
                record["rid_status"] = None
                changed = True
            return changed
        if record.get("foundational_id") is not None:
            record["foundational_id"] = None
            changed = True
        if not is_blank(record.get("rid")) and is_blank(record.get("rid_status")):
            record["rid_status"] = RidStatusEnum.PENDING.value
            changed = True
        return changed

    async def _normalise_payload_before_approve(
        self, change_request: G2PRegisterChangeRequest, session: AsyncSession
    ) -> None:
        """The national ID choice and birth date over estimated age, on the stored payload."""
        from openg2p_registry_core.models import G2PRegisterChangeRequestPayload

        payload_obj = await session.get(
            G2PRegisterChangeRequestPayload, change_request.change_request_id
        )
        if not payload_obj or not payload_obj.change_payload:
            return
        cleared = False
        for record in payload_obj.change_payload:
            if record.get("edit_action") in {"DELETE", "NO_CHANGE"}:
                continue
            if self._apply_national_id_choice(record):
                cleared = True
            if self._keep_birth_date_over_estimated_age(record):
                cleared = True
        if cleared:
            flag_modified(payload_obj, "change_payload")

    async def pre_approve(self, change_request: G2PRegisterChangeRequest, session: AsyncSession):
        from ..models.farmer import G2PRegisterFarmer

        await self._normalise_payload_before_approve(change_request, session)
        await recompute_households_for_change_request(
            session,
            change_request,
            model=G2PRegisterFarmer,
            changed_person_kind=CHANGED_PERSON_KIND_FARMER,
        )

    async def post_ingest(self, register_id: str, register_row, session: AsyncSession):
        # Ingested rows skip the change request: keep the birth date over the age here too.
        if getattr(register_row, "birth_date", None) is not None and getattr(register_row, "estimated_age", None) is not None:
            register_row.estimated_age = None
        await recompute_household_for_ingested_row(session, register_row)
