from enum import StrEnum

class DisabilityTypeEnum(StrEnum):
    VISION = "VISION"
    HEARING = "HEARING"
    MOBILITY = "MOBILITY"
    COGNITION = "COGNITION"
    SELF_CARE = "SELF_CARE"
    COMMUNICATION = "COMMUNICATION"


class DisabilitySeverityEnum(StrEnum):
    NO_DIFFICULTY = "NO_DIFFICULTY"
    SOME_DIFFICULTY = "SOME_DIFFICULTY"
    A_LOT_OF_DIFFICULTY = "A_LOT_OF_DIFFICULTY"
    CANNOT_DO_AT_ALL = "CANNOT_DO_AT_ALL"


class LanguageSpokenEnum(StrEnum):
    ENGLISH = "ENGLISH"
    HINDI = "HINDI"
    SPANISH = "SPANISH"
    FRENCH = "FRENCH"


class SourceOfIncomeEnum(StrEnum):
    # Master Data's SOURCE_OF_INCOME codes (agriculture domain), SOI_-prefixed.
    SOI_CROP_PRODUCTION = "SOI_CROP_PRODUCTION"
    SOI_LIVESTOCK_PRODUCTION = "SOI_LIVESTOCK_PRODUCTION"
    SOI_GOVERNMENT_NGO_SUPPORT = "SOI_GOVERNMENT_NGO_SUPPORT"
    SOI_OTHERS = "SOI_OTHERS"


class LandOwnershipTypeEnum(StrEnum):
    OWNER = "OWNER"
    TENANT = "TENANT"
    CROP_SHARE = "CROP_SHARE"


class LandSizeUnitEnum(StrEnum):
    HECTARE = "HECTARE"
    ACRE = "ACRE"
    SQUARE_METER = "SQUARE_METER"
    SQUARE_KM = "SQUARE_KM"
    SQUARE_FOOT = "SQUARE_FOOT"
    SQUARE_YARD = "SQUARE_YARD"


class SoilFertilityEnum(StrEnum):
    # The codes of Master Data list SOIL_FERTILITY, which the form offers and the
    # Crop Sown Registry uses too (G2P-5986: HIGH/MEDIUM/LOW refused every choice).
    HIGH = "SF_HIGH"
    MEDIUM = "SF_MEDIUM"
    LOW = "SF_LOW"


class CurrentLandUseEnum(StrEnum):
    AGRICULTURAL = "AGRICULTURAL"
    RESIDENTIAL = "RESIDENTIAL"
    GRAZING = "GRAZING"
    FOREST = "FOREST"


class FarmingTypeEnum(StrEnum):
    CROP = "CROP"
    LIVESTOCK = "LIVESTOCK"
    MIXED = "MIXED"
    AQUACULTURE = "AQUACULTURE"
    AGROFORESTRY = "AGROFORESTRY"


class LivestockSystemEnum(StrEnum):
    NOMADIC_PASTORAL = "NOMADIC_PASTORAL"
    SEMI_NOMADIC = "SEMI_NOMADIC"
    SEDENTARY_PASTORAL = "SEDENTARY_PASTORAL"
    MIXED = "MIXED"
    INDUSTRIAL = "INDUSTRIAL"

# HouseholdRegistrationInputEnum
class HouseholdRegistrationStatusEnum(StrEnum):
    ALREADY_REGISTERED = "ALREADY_REGISTERED"
    NOT_REGISTERED = "NOT_REGISTERED"
    NOT_REQUIRED = "NOT_REQUIRED"


class FarmerClusterRoleEnum(StrEnum):
    LEAD = "LEAD"
    DEPUTY = "DEPUTY"
    SECRETARY = "SECRETARY"
    ACCOUNTANT = "ACCOUNTANT"
    MEMBER = "MEMBER"

class EducationalLevelEnum(StrEnum):
    # Includes Master Data's EDUCATION_LEVEL codes (NON_FORMAL, NEVER_ATTEND,
    # PRIMARY, SECONDARY, TERTIARY), which the dropdown reads.
    ILLITERATE = "ILLITERATE"
    CAN_READ_AND_WRITE = "CAN_READ_AND_WRITE"
    NON_FORMAL = "NON_FORMAL"
    NEVER_ATTEND = "NEVER_ATTEND"
    BASIC = "BASIC"
    PRIMARY = "PRIMARY"
    INTERMEDIARY = "INTERMEDIARY"
    SECONDARY = "SECONDARY"
    TERTIARY = "TERTIARY"
    HIGHER_EDUCATION = "HIGHER_EDUCATION"


class RidStatusEnum(StrEnum):
    PENDING = "PENDING"
    SUCCESS_PROCESSED = "SUCCESS_PROCESSED"
    FAIL_FAILED = "FAIL_FAILED"
    FAIL_REJECTED = "FAIL_REJECTED"
    FAIL_PROCESSED_NO_DATA = "FAIL_PROCESSED_NO_DATA"


class RelationshipToTheHeadEnum(StrEnum):
    """Relationship of a household member to the household head.

    Mirrors the master-data code list RELATIONSHIP_TO_HEAD, which is what the
    members table offers in the intake form; SELF marks the head.
    """

    SELF = "SELF"
    SPOUSE = "SPOUSE"
    CHILD = "CHILD"
    PARENT = "PARENT"
    SIBLING = "SIBLING"
    OTHER_RELATIVE = "OTHER_RELATIVE"
    NON_RELATIVE = "NON_RELATIVE"
