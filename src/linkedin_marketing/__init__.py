"""Unofficial Python client for the official LinkedIn Marketing API.

Not affiliated with, endorsed by, or supported by LinkedIn or Microsoft.
"""

from linkedin_marketing.client import LinkedInClient
from linkedin_marketing.config import Settings
from linkedin_marketing.errors import (
    ApiError,
    AuthError,
    CampaignNotInAccountError,
    ConfigError,
    LinkedInError,
    MemberUrnNotResolvedError,
    ModuleDisabledError,
    NotAllowedError,
    RateLimitError,
    WriteRefusedError,
)
from linkedin_marketing.hashing import hash_email, hash_name
from linkedin_marketing.modules import MODULES
from linkedin_marketing.resources.audiences import AudienceCompany, AudienceUser
from linkedin_marketing.resources.conversions import ConversionEvent, ConversionRuleSpec
from linkedin_marketing.safety import WriteResult

__version__ = "0.1.0"

__all__ = [
    "MODULES",
    "ApiError",
    "AudienceCompany",
    "AudienceUser",
    "AuthError",
    "CampaignNotInAccountError",
    "ConfigError",
    "ConversionEvent",
    "ConversionRuleSpec",
    "LinkedInClient",
    "LinkedInError",
    "MemberUrnNotResolvedError",
    "ModuleDisabledError",
    "NotAllowedError",
    "RateLimitError",
    "Settings",
    "WriteRefusedError",
    "WriteResult",
    "hash_email",
    "hash_name",
]
