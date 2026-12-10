"""Farmer-registry override of the platform intake data service.

Registered by the extension Initializer BEFORE the core initializer so that
G2PIntakeFormDataService.get_component() (an isinstance lookup over the component
registry, first match wins) resolves to this subclass.

A Not registered farmer has no household section on the form. Saving that
status creates the household intake row the member section links to. Finalize
fills the household totals from the farmer and the non-farming members.
"""
import logging
from datetime import datetime

from openg2p_registry_core.models.enum import RecordStatusEnum
from openg2p_registry_core.services.g2p_intake_form_link_service import (
    G2PIntakeFormLinkService,
)
from openg2p_registry_core.services.intake_form_data_service import G2PIntakeFormDataService
from sqlalchemy import select

from .disability_status_sync import sync_intake_farmers_disabled
from .utils.household_roster import recompute_intake_household_roster

_logger = logging.getLogger("g2p-register-domain-service")

FARMER_REGISTER_MNEMONIC = "Farmer"
STATUS_NOT_REGISTERED = "NOT_REGISTERED"
STATUS_ALREADY_REGISTERED = "ALREADY_REGISTERED"
STATUS_NOT_REQUIRED = "NOT_REQUIRED"
_STATUSES_WITHOUT_FORM_HOUSEHOLD = {STATUS_ALREADY_REGISTERED, STATUS_NOT_REQUIRED}


def _active_payload_records(section_payload) -> list[dict]:
    return [
        record
        for record in (section_payload or [])
        if isinstance(record, dict) and record.get("edit_action") != "DELETE"
    ]


def _payload_leaves_form_household(records: list[dict]) -> bool:
    """True when this save moves the farmer off Not registered.

    A payload that still contains Not registered keeps the household that
    status needs. Any other status in the same payload does not override that.
    """
    statuses = [
        str(record.get("household_registration_status") or "").strip()
        for record in records
    ]
    statuses = [status for status in statuses if status]
    if not statuses or STATUS_NOT_REGISTERED in statuses:
        return False
    return any(status in _STATUSES_WITHOUT_FORM_HOUSEHOLD for status in statuses)


def _records_entering_not_registered(records: list[dict]) -> list[dict]:
    return [
        record
        for record in records
        if str(record.get("household_registration_status") or "").strip() == STATUS_NOT_REGISTERED
    ]


def _drop_external_household_link_keys(records: list[dict], household_ids: set[str]) -> bool:
    """Drop a link that is not a household created on this submission.

    A blank value is dropped too. The platform treats a present key with no
    value as "keep the link already stored".
    """
    dropped = False
    for record in records:
        if "link_internal_record_id" not in record:
            continue
        link = str(record.get("link_internal_record_id") or "").strip()
        if link not in household_ids:
            record.pop("link_internal_record_id")
            dropped = True
    return dropped


def _records_with_status(records: list[dict], status: str) -> list[dict]:
    return [
        record
        for record in records
        if str(record.get("household_registration_status") or "").strip() == status
    ]


def _drop_every_household_link_key(records: list[dict]) -> bool:
    """Not required allows no household link, including one already selected."""
    dropped = False
    for record in records:
        if "link_internal_record_id" in record:
            record.pop("link_internal_record_id")
            dropped = True
    return dropped


def _clear_not_required_farmer_links(farmers, records: list[dict]) -> bool:
    """Null every stored link for a farmer moving to Not required."""
    not_required = _records_with_status(records, STATUS_NOT_REQUIRED)
    if not not_required:
        return False
    targeted = {
        str(record.get("internal_record_id"))
        for record in not_required
        if record.get("internal_record_id")
    }
    changed = False
    for farmer in farmers:
        if targeted and str(farmer.internal_record_id) not in targeted:
            continue
        if farmer.link_internal_record_id:
            farmer.link_internal_record_id = None
            changed = True
    return _drop_every_household_link_key(not_required) or changed


def _drop_auto_household_link_keys(records: list[dict], household_ids: set[str]) -> None:
    """Remove a link that points at the household this form created.

    The key has to go, not just the value. The platform treats a present key
    as an explicit selection and will try to resolve the old id.
    """
    if not household_ids:
        return
    for record in records:
        if "link_internal_record_id" not in record:
            continue
        link = str(record.get("link_internal_record_id") or "").strip()
        if link in household_ids:
            record.pop("link_internal_record_id")


async def _attach_unlinked_members(session, submission_id: str, household_id: str) -> None:
    """Point member rows that lost their household back at the one this form owns."""
    from ..models.household_member import G2PIntakeFormHouseholdMember

    members = (
        await session.execute(
            select(G2PIntakeFormHouseholdMember).where(
                G2PIntakeFormHouseholdMember.submission_id == str(submission_id),
                G2PIntakeFormHouseholdMember.link_internal_record_id.is_(None),
            )
        )
    ).scalars().all()
    for member in members:
        member.link_internal_record_id = household_id


class G2PFarmerIntakeFormDataService(G2PIntakeFormDataService):
    async def save_intake_form_submission_with_session(self, *args, **kwargs):
        session = kwargs.get("session") or (args[7] if len(args) > 7 else None)
        await self._clear_auto_household_link(session, args, kwargs)
        submission = await super().save_intake_form_submission_with_session(*args, **kwargs)
        await self._sync_auto_household(submission, session)
        await self._sync_farmer_disabled(submission, session)
        return submission

    async def _clear_auto_household_link(self, session, args, kwargs) -> None:
        """Remove the household this form created before a status that forbids it is saved.

        Nulling the farmer link is not enough. The platform then sees that one
        household on the submission and links the farmer to it again, and the
        domain check rejects Registered and Not required. The row has to be
        gone before that resolution. A payload that still carries the old id
        is the lookup widget resubmitting it, not a new selection.
        """
        if session is None:
            return
        submission_id = kwargs.get("submission_id", args[0] if args else None)
        register_id = kwargs.get("register_id", args[5] if len(args) > 5 else None)
        section_payload = kwargs.get("section_payload", args[2] if len(args) > 2 else None)
        if not submission_id or not register_id:
            return

        register_definition = await self._get_register_definition(register_id, session)
        if getattr(register_definition, "register_mnemonic", None) != FARMER_REGISTER_MNEMONIC:
            return

        records = _active_payload_records(section_payload)
        if not _payload_leaves_form_household(records):
            await self._release_external_household_link(session, submission_id, records)
            return

        from ..models.farmer import G2PIntakeFormFarmer
        from ..models.household import G2PIntakeFormHousehold

        submission_id = str(submission_id)
        households = (
            await session.execute(
                select(G2PIntakeFormHousehold).where(
                    G2PIntakeFormHousehold.submission_id == submission_id
                )
            )
        ).scalars().all()
        household_ids = {
            row.internal_record_id for row in households if row.internal_record_id
        }
        if not household_ids:
            farmers = (
                await session.execute(
                    select(G2PIntakeFormFarmer).where(
                        G2PIntakeFormFarmer.submission_id == submission_id
                    )
                )
            ).scalars().all()
            if _clear_not_required_farmer_links(farmers, records):
                await session.flush()
            return

        farmers = (
            await session.execute(
                select(G2PIntakeFormFarmer).where(
                    G2PIntakeFormFarmer.submission_id == submission_id
                )
            )
        ).scalars().all()
        targeted = {
            str(record.get("internal_record_id"))
            for record in records
            if record.get("internal_record_id")
        }
        if targeted and any(
            str(farmer.internal_record_id) not in targeted
            and str(farmer.household_registration_status or "") == STATUS_NOT_REGISTERED
            for farmer in farmers
        ):
            return

        for farmer in farmers:
            if farmer.link_internal_record_id in household_ids:
                farmer.link_internal_record_id = None
        _clear_not_required_farmer_links(farmers, records)
        for row in households:
            await session.delete(row)
        await session.flush()
        link_service = G2PIntakeFormLinkService.get_component()
        if link_service is not None:
            await link_service.null_child_links_for_deleted_parents(
                submission_id, household_ids, session
            )
        _drop_auto_household_link_keys(records, household_ids)

    async def _release_external_household_link(self, session, submission_id, records: list[dict]) -> None:
        """Drop a Registered household link before Not registered is saved.

        The platform keeps a link the payload omits. Not registered must use a
        household created on this form, so the previous live or in-flight link
        is rejected. Clearing it here lets the following sync create that row
        and point the farmer at it. A link that already points at this
        submission's household is left alone.
        """
        entering = _records_entering_not_registered(records)
        if not entering:
            return

        from ..models.farmer import G2PIntakeFormFarmer
        from ..models.household import G2PIntakeFormHousehold

        submission_id = str(submission_id)
        households = (
            await session.execute(
                select(G2PIntakeFormHousehold).where(
                    G2PIntakeFormHousehold.submission_id == submission_id
                )
            )
        ).scalars().all()
        household_ids = {
            row.internal_record_id for row in households if row.internal_record_id
        }
        farmers = (
            await session.execute(
                select(G2PIntakeFormFarmer).where(
                    G2PIntakeFormFarmer.submission_id == submission_id
                )
            )
        ).scalars().all()
        targeted = {
            str(record.get("internal_record_id"))
            for record in entering
            if record.get("internal_record_id")
        }
        changed = False
        for farmer in farmers:
            if targeted and str(farmer.internal_record_id) not in targeted:
                continue
            link = str(farmer.link_internal_record_id or "").strip()
            if link and link not in household_ids:
                farmer.link_internal_record_id = None
                changed = True
        if _drop_external_household_link_keys(entering, household_ids) or changed:
            await session.flush()

    async def _sync_auto_household(self, submission, session) -> None:
        """Create the household intake row a Not registered farmer has no section for.

        Household members on the farmer form are children of Household. The
        platform will not store them until a household row exists on this
        submission. Already registered and Not required do not collect that
        row, and a Household-register submission already has its own.
        """
        if submission is None or session is None:
            return
        register_definition = await self._get_register_definition(submission.register_id, session)
        if getattr(register_definition, "register_mnemonic", None) != FARMER_REGISTER_MNEMONIC:
            return

        from ..models.farmer import G2PIntakeFormFarmer
        from ..models.household import G2PIntakeFormHousehold

        submission_id = str(submission.submission_id)
        farmers = (
            await session.execute(
                select(G2PIntakeFormFarmer).where(
                    G2PIntakeFormFarmer.submission_id == submission_id
                )
            )
        ).scalars().all()
        households = (
            await session.execute(
                select(G2PIntakeFormHousehold).where(
                    G2PIntakeFormHousehold.submission_id == submission_id
                )
            )
        ).scalars().all()

        needs_household = any(
            str(farmer.household_registration_status or "") == STATUS_NOT_REGISTERED
            for farmer in farmers
        )
        if not needs_household:
            if households:
                deleted_ids = {row.internal_record_id for row in households if row.internal_record_id}
                for row in households:
                    await session.delete(row)
                await session.flush()
                if deleted_ids:
                    await G2PIntakeFormLinkService.get_component().null_child_links_for_deleted_parents(
                        submission_id, deleted_ids, session
                    )
            return

        household = households[0] if households else None
        if household is None:
            record_data = self._build_intake_row_data(
                {},
                G2PIntakeFormHousehold,
                submission,
                submission.created_by,
            )
            if record_data.get("last_approved_at") is None:
                record_data["last_approved_at"] = record_data.get("created_at") or datetime.now()
            record_data["record_status"] = RecordStatusEnum.ACTIVE.value
            household = G2PIntakeFormHousehold(**record_data)
            session.add(household)
            await session.flush()
            _logger.info(
                "Created intake household %s for not-registered farmer submission %s",
                household.internal_record_id,
                submission_id,
            )

        for farmer in farmers:
            if str(farmer.household_registration_status or "") != STATUS_NOT_REGISTERED:
                continue
            farmer.link_internal_record_id = household.internal_record_id
        await _attach_unlinked_members(session, submission_id, household.internal_record_id)
        await session.flush()

    async def _sync_farmer_disabled(self, submission, session) -> None:
        """Set disabled from the disability table on a Farmer intake submission."""
        if submission is None or session is None:
            return
        register_definition = await self._get_register_definition(submission.register_id, session)
        if getattr(register_definition, "register_mnemonic", None) != FARMER_REGISTER_MNEMONIC:
            return
        await sync_intake_farmers_disabled(session, str(submission.submission_id))

    async def finalize_submission_with_session(self, submission_id: str, session, *args, **kwargs):
        await self._assign_household_head_for_new_household(submission_id, session)
        await recompute_intake_household_roster(session, submission_id)
        submission = await self._get_submission_or_error(submission_id, session)
        await self._sync_farmer_disabled(submission, session)
        return await super().finalize_submission_with_session(submission_id, session, *args, **kwargs)

    async def _assign_household_head_for_new_household(self, submission_id: str, session) -> None:
        from sqlalchemy import select

        from ..models.farmer import G2PIntakeFormFarmer
        from ..models.household import G2PIntakeFormHousehold

        farmers = (
            await session.execute(
                select(G2PIntakeFormFarmer).where(
                    G2PIntakeFormFarmer.submission_id == str(submission_id)
                )
            )
        ).scalars().all()

        for farmer in farmers:
            if str(farmer.household_registration_status or "") != "NOT_REGISTERED":
                continue
            household = (
                await session.execute(
                    select(G2PIntakeFormHousehold).where(
                        G2PIntakeFormHousehold.submission_id == str(submission_id)
                    )
                )
            ).scalars().first()
            if household is None:
                continue

            farmer.is_head = True
            farmer.relationship_to_the_head = None
            farmer.link_internal_record_id = household.internal_record_id
            household.household_head = " ".join(
                part for part in (farmer.first_name, farmer.last_name) if part
            ).strip() or None