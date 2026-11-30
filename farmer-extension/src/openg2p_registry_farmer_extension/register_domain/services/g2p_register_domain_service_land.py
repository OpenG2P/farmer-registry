import logging
from datetime import date
from decimal import Decimal, InvalidOperation

from openg2p_registry_core.services import G2PRegisterDomainService


from .domain_validation_utils import (
    as_float,
    as_int,
    duplicate_key,
    fallback_record_name,
    validate_enum_values,
    validation_error,
)

# land_size is Numeric(12, 2). The form sends a whole number as 1, while a
# saved row comes back as 1.00. Compare them on the same scale.
_LAND_SIZE_QUANTUM = Decimal("0.01")

_logger = logging.getLogger("g2p-register-domain-service")



def _canonical_land_size(value) -> str:
    """One text form for 1, 1.0, and '1.00'. Non-numeric text is left as entered."""
    if value is None or str(value).strip() == "":
        return ""
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, ValueError):
        return str(value).strip()
    return format(number.quantize(_LAND_SIZE_QUANTUM), "f")


def _enum_fields() -> dict:
    # Imported lazily: ..models imports these services at module level, so a
    # top-level import here would be circular whenever services load first.
    from ..models.enums import CurrentLandUseEnum, FarmingTypeEnum, LandOwnershipTypeEnum, LandSizeUnitEnum, SoilFertilityEnum

    return {"land_ownership_type": LandOwnershipTypeEnum, "unit": LandSizeUnitEnum, "soil_fertility": SoilFertilityEnum, "current_land_use": CurrentLandUseEnum, "farming_type": FarmingTypeEnum}


class G2PRegisterDomainServiceLand(G2PRegisterDomainService):
    async def validate_domain_attributes(self, records: list[dict]):
        for record in records:
            validate_enum_values(record, _enum_fields())
            self._validate_land_size(record)
            self._validate_year_of_acquisition(record)
        self._validate_no_duplicate_land(records)

    def _validate_no_duplicate_land(self, records: list[dict]) -> None:
        seen: set[tuple] = set()
        fields = ("land_ownership_type", "land_size", "unit", "current_land_use")
        for record in records:
            normalized = duplicate_key(self._land_identity(record), fields)
            if normalized is None:
                continue
            if normalized in seen:
                validation_error(
                    "Duplicate land entries are not allowed for the same ownership, size, unit, and current use"
                )
            seen.add(normalized)

    @staticmethod
    def _land_identity(record: dict) -> dict:
        """Copy used only for duplicate comparison. The submitted row is unchanged."""
        identity = dict(record)
        identity["land_size"] = _canonical_land_size(record.get("land_size"))
        return identity

    def _validate_land_size(self, record: dict) -> None:
        land_size = as_float(record.get("land_size"))
        if land_size is not None and land_size <= 0:
            validation_error("land_size must be greater than zero when provided")

    def _validate_year_of_acquisition(self, record: dict) -> None:
        year = as_int(record.get("year_of_acquisition"))
        if year is not None and year > date.today().year:
            validation_error("year_of_acquisition must not be in the future")

    def construct_search_text(self, payload: dict, extra: list[str] = None) -> str:
        _logger.info("Constructing search text for land")

        keys = [
            "land_ownership_type",
            "land_size",
            "unit",
            "current_land_use",
            "farming_type",
            "means_of_acquisition",
            "latitude",
            "longitude",
            "altitude",
            "plus_code",
            "address_line_1",
            "address_line_2",
            "postal_code",
            "country_code",
            "shape_type",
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
        _logger.info("Constructing record name for land")

        keys = ["land_size", "unit", "current_land_use"]
        record_name = []
        if extra:
            record_name.extend(str(item).strip() for item in extra if str(item).strip())
        record_name.extend(
            str(payload.get(key) or "").strip()
            for key in keys
            if str(payload.get(key) or "").strip()
        )

        return " ".join(record_name).strip() or fallback_record_name(payload, "Land")
