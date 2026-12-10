"""A farmer has a birth date or an estimated age, not both (G2P-6000).

The form disables each field while the other has a value, so a farmer saved
with both could not have either edited.
"""

import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from openg2p_registry_farmer_extension.register_domain.services import g2p_register_domain_service_farmer as svc
from openg2p_registry_farmer_extension.register_domain.services.g2p_register_domain_service_farmer import (
    G2PRegisterDomainServiceFarmer,
)


class BirthDateOrEstimatedAgeTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.service = G2PRegisterDomainServiceFarmer()

    async def test_both_keeps_the_birth_date(self):
        record = {"birth_date": "1980-05-17", "estimated_age": 45}
        await self.service.validate_domain_attributes([record])
        self.assertEqual(record["birth_date"], "1980-05-17")
        self.assertIsNone(record["estimated_age"])

    async def test_age_alone_is_kept(self):
        record = {"birth_date": None, "estimated_age": 45}
        await self.service.validate_domain_attributes([record])
        self.assertEqual(record["estimated_age"], 45)

    async def test_birth_date_alone_is_kept(self):
        record = {"birth_date": "1980-05-17", "estimated_age": None}
        await self.service.validate_domain_attributes([record])
        self.assertEqual(record["birth_date"], "1980-05-17")
        self.assertIsNone(record["estimated_age"])

    async def test_neither_is_accepted(self):
        # Neither is mandatory (G2P-5951): a change request that does not touch
        # them, or a farmer whose age is unknown, saves without either.
        record = {"birth_date": None, "estimated_age": None}
        await self.service.validate_domain_attributes([record])
        self.assertIsNone(record["birth_date"])
        self.assertIsNone(record["estimated_age"])

    async def test_an_unreadable_birth_date_does_not_drop_the_age(self):
        record = {"birth_date": "not a date", "estimated_age": 45}
        await self.service.validate_domain_attributes([record])
        self.assertEqual(record["estimated_age"], 45)

    async def test_update_changing_only_the_age_is_untouched(self):
        record = {"edit_action": "UPDATE", "estimated_age": 50}
        await self.service.validate_domain_attributes([record])
        self.assertEqual(record["estimated_age"], 50)

    async def test_ingested_row_keeps_the_birth_date(self):
        row = SimpleNamespace(birth_date="1980-05-17", estimated_age=45)
        with patch.object(svc, "recompute_household_for_ingested_row", AsyncMock()) as recompute:
            await self.service.post_ingest("farmer", row, session=None)
        self.assertIsNone(row.estimated_age)
        recompute.assert_awaited_once()

    async def test_ingested_row_with_age_only_is_untouched(self):
        row = SimpleNamespace(birth_date=None, estimated_age=45)
        with patch.object(svc, "recompute_household_for_ingested_row", AsyncMock()):
            await self.service.post_ingest("farmer", row, session=None)
        self.assertEqual(row.estimated_age, 45)


if __name__ == "__main__":
    unittest.main()
