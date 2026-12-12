"""Matched Audiences: DMP segments and streaming contacts/companies. EXPERIMENTAL.

Needs the Matched Audiences ("Audiences API") product and the
``rw_dmp_segments`` scope. Built from the docs and LinkedIn's official
Postman collection ("Audiences": "6. Create a User DMP segment", "7. Stream
user data", "7. Stream company data"); not yet verified against the live API.

Adds and removes use ``X-RestLi-Method: BATCH_CREATE`` with up to 5,000
elements and ``action`` ADD or REMOVE; LinkedIn reports per-element status,
so a batch can partly succeed. Emails are SHA-256 hashed locally. Wait about
5 seconds after creating a segment before streaming members into it. A
segment serves only once at least 300 members match. Deleting segments is
deliberately not offered.

Engagement (retargeting) audiences are DMP segments whose ``sourcePlatform``
is an engagement source type (``LEAD_GEN_FORMS``, ``SINGLE_IMAGE_ADS``,
``DOCUMENT_ADS``, ``VIDEO_ADS``, ``ORGANIZATION_PAGES`` ...). Members come from
engagement rules, not streaming: each rule names a source (a campaign, or the
organization for company-page rules), a trigger such as ``VIEW_FORM`` and a
look-back window. All rules in one segment share the trigger, the window and
the kind of source URN. Source types, triggers and look-back ranges are read
live from ``/dmpEngagementSourceTypes`` and checked in the dry run. Website
visitors use a separate flow (ad page sets) that is not covered here.

Docs (LinkedIn-Version 202610):
https://learn.microsoft.com/linkedin/marketing/integrations/matched-audiences/create-and-manage-segments
https://learn.microsoft.com/linkedin/marketing/integrations/matched-audiences/create-and-manage-segment-users
https://learn.microsoft.com/linkedin/marketing/integrations/matched-audiences/create-and-manage-segment-companies
https://learn.microsoft.com/linkedin/marketing/integrations/ads/advertising-targeting/engagement-retargeting
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from linkedin_marketing import restli
from linkedin_marketing.errors import WriteRefusedError
from linkedin_marketing.hashing import hash_email
from linkedin_marketing.models import (
    DmpSegment,
    EngagementRule,
    EngagementSourceType,
    EngagementTrigger,
)
from linkedin_marketing.resources.ads import ALL_CAMPAIGN_STATUSES, Campaigns
from linkedin_marketing.resources.base import Resource, require_choice, take
from linkedin_marketing.safety import Guard, WritePlan, WriteResult
from linkedin_marketing.transport import Request, Transport

MAX_BATCH = 5000
PAGE_SIZE = 100
SEGMENT_TYPES = ("USER", "COMPANY")
ORGANIZATION_SOURCE_TYPE = "ORGANIZATION_PAGES"


def engagement_trigger_urn(source_type: str, trigger: str) -> str:
    """``urn:li:dmpEngagementTrigger:(urn:li:dmpEngagementSourceType:{type},{trigger})``."""
    return f"urn:li:dmpEngagementTrigger:(urn:li:dmpEngagementSourceType:{source_type},{trigger})"


@dataclass(frozen=True)
class AudienceUser:
    """A contact to add or remove. ``email`` may be plain (hashed here) or SHA-256 hex."""

    email: str | None = None
    first_name: str | None = None
    last_name: str | None = None
    title: str | None = None
    company: str | None = None
    country: str | None = None

    def to_api(self, action: str) -> dict:
        element: dict = {"action": action}
        if self.email:
            element["userIds"] = [{"idType": "SHA256_EMAIL", "idValue": hash_email(self.email)}]
        optional = {
            "firstName": self.first_name,
            "lastName": self.last_name,
            "title": self.title,
            "company": self.company,
            "country": self.country,
        }
        element.update({key: value for key, value in optional.items() if value})
        if "userIds" not in element and not (self.first_name and self.last_name):
            raise ValueError("Each user needs an email, or a first and last name.")
        return element


@dataclass(frozen=True)
class AudienceCompany:
    """A company to add or remove; give at least one identifying field."""

    name: str | None = None
    website_domain: str | None = None
    email_domain: str | None = None
    organization_id: int | None = None
    page_url: str | None = None
    country: str | None = None

    def to_api(self, action: str) -> dict:
        fields = {
            "companyName": self.name,
            "companyWebsiteDomain": self.website_domain,
            "companyEmailDomain": self.email_domain,
            "organizationUrn": restli.organization_urn(self.organization_id)
            if self.organization_id
            else None,
            "companyPageUrl": self.page_url,
        }
        identifiers = {key: value for key, value in fields.items() if value}
        if not identifiers:
            raise ValueError("Each company needs a name, domain, organization id or page URL.")
        element = {"action": action, **identifiers}
        if self.country:
            element["country"] = self.country
        return element


class Audiences(Resource):
    """The ``audiences`` module."""

    def __init__(self, transport: Transport, guard: Guard, campaigns: Campaigns):
        super().__init__(transport, guard)
        self._campaigns = campaigns

    def segments(self, account_id: int, limit: int | None = None) -> list[DmpSegment]:
        """``GET /dmpSegments?q=account&account={urn}`` (start/count paging)."""
        account_id = self._guard.check_account(account_id)
        request = Request(
            "GET",
            "/dmpSegments",
            (("q", "account"), ("account", restli.encode(restli.account_urn(account_id)))),
        )
        rows = self._transport.iter_offset(request, PAGE_SIZE)
        return take((DmpSegment.from_api(raw) for raw in rows), limit)

    def segment(self, segment_id: int) -> DmpSegment:
        """``GET /dmpSegments/{id}``; refused if its account is not allow-listed."""
        segment = DmpSegment.from_api(self._transport.get(f"/dmpSegments/{int(segment_id)}"))
        self._guard.check_account(restli.urn_id(segment.raw.get("account")) or 0)
        return segment

    def create_segment(
        self,
        account_id: int,
        name: str,
        segment_type: str = "USER",
        description: str = "",
        confirm: bool = False,
    ) -> WriteResult:
        """Create a streaming segment (``DIRECT_API``). Dry run by default."""
        action = "create_dmp_segment"
        account_id = self._guard.check_account(account_id)
        segment_type = require_choice(segment_type, SEGMENT_TYPES, action, "segment_type")
        body = {
            "name": name,
            "sourcePlatform": "DIRECT_API",
            "account": restli.account_urn(account_id),
            "type": segment_type,
            "destinations": [{"destination": "LINKEDIN"}],
        }
        if description:
            body["description"] = description
        plan = WritePlan(
            action=action,
            request=Request("POST", "/dmpSegments", json=body),
            target={"account_id": account_id, "name": name},
            summary={"segment_type": segment_type},
        )
        return self._guard.execute(plan, confirm)

    def add_users(
        self, segment_id: int, users: Iterable[AudienceUser], confirm: bool = False
    ) -> WriteResult:
        return self._stream(segment_id, "users", "USER", "ADD", list(users), confirm)

    def remove_users(
        self, segment_id: int, users: Iterable[AudienceUser], confirm: bool = False
    ) -> WriteResult:
        return self._stream(segment_id, "users", "USER", "REMOVE", list(users), confirm)

    def add_companies(
        self, segment_id: int, companies: Iterable[AudienceCompany], confirm: bool = False
    ) -> WriteResult:
        return self._stream(segment_id, "companies", "COMPANY", "ADD", list(companies), confirm)

    def remove_companies(
        self, segment_id: int, companies: Iterable[AudienceCompany], confirm: bool = False
    ) -> WriteResult:
        return self._stream(segment_id, "companies", "COMPANY", "REMOVE", list(companies), confirm)

    def _stream(self, segment_id, member_path, segment_type, verb, members, confirm) -> WriteResult:
        """Plan a BATCH_CREATE of ADD/REMOVE elements on a verified segment."""
        action = f"{verb.lower()}_segment_{member_path}"
        if not members or len(members) > MAX_BATCH:
            raise WriteRefusedError(
                "batch_too_large",
                action,
                f"send between 1 and {MAX_BATCH} per call",
                count=len(members),
            )
        segment = self.segment(segment_id)
        if segment.type != segment_type:
            raise WriteRefusedError(
                "invalid_input",
                action,
                f"segment {segment.id} is a {segment.type} segment, not {segment_type}",
                segment_id=segment.id,
            )
        try:
            elements = [member.to_api(verb) for member in members]
        except ValueError as exc:
            raise WriteRefusedError("invalid_input", action, str(exc)) from exc
        plan = WritePlan(
            action=action,
            request=Request(
                "POST",
                f"/dmpSegments/{segment.id}/{member_path}",
                json={"elements": elements},
                headers={"X-RestLi-Method": "BATCH_CREATE"},
            ),
            target={"segment_id": segment.id, "segment_name": segment.name},
            summary={"member_count": len(elements)},
        )
        return self._guard.execute(plan, confirm)

    def engagement_source_types(self) -> list[EngagementSourceType]:
        """Every engagement source type with its triggers and look-back range.

        ``GET /dmpEngagementSourceTypes``, then
        ``GET /dmpEngagementSourceTypes/{type}/dmpEngagementTriggers`` for each.
        """
        rows = self._transport.get("/dmpEngagementSourceTypes").get("elements", [])
        return [
            EngagementSourceType.from_api(raw, self._triggers(raw["engagementSourceType"]))
            for raw in rows
            if raw.get("engagementSourceType")
        ]

    def engagement_source_type(self, source_type: str) -> EngagementSourceType | None:
        """One engagement source type (case-insensitive), or None if LinkedIn has no such type."""
        wanted = source_type.strip().upper()
        rows = self._transport.get("/dmpEngagementSourceTypes").get("elements", [])
        raw = next((row for row in rows if row.get("engagementSourceType") == wanted), None)
        if raw is None:
            return None
        return EngagementSourceType.from_api(raw, self._triggers(wanted))

    def _triggers(self, source_type: str) -> list[EngagementTrigger]:
        path = f"/dmpEngagementSourceTypes/{source_type}/dmpEngagementTriggers"
        rows = self._transport.get(path).get("elements", [])
        return [EngagementTrigger.from_api(raw) for raw in rows]

    def create_engagement_segment(
        self,
        account_id: int,
        name: str,
        source_type: str,
        description: str = "",
        confirm: bool = False,
    ) -> WriteResult:
        """Create an empty engagement audience for one source type. Dry run by default.

        The segment's ``sourcePlatform`` is the source type, as the
        engagement-retargeting docs require. Add members with
        ``add_engagement_rules`` about 5 seconds later (LinkedIn needs the
        segment to exist first).
        """
        action = "create_engagement_segment"
        account_id = self._guard.check_account(account_id)
        source = self._active_source_type(source_type, action)
        body = {
            "name": name,
            "sourcePlatform": source.source_type,
            "account": restli.account_urn(account_id),
            "type": "USER",
            "destinations": [{"destination": "LINKEDIN"}],
        }
        if description:
            body["description"] = description
        plan = WritePlan(
            action=action,
            request=Request("POST", "/dmpSegments", json=body),
            target={"account_id": account_id, "name": name},
            summary={
                "source_type": source.source_type,
                "triggers": [item.trigger for item in source.triggers if item.is_active],
                "lookback_days": [source.min_lookback_days, source.max_lookback_days],
            },
        )
        return self._guard.execute(plan, confirm)

    def engagement_rules(self, segment_id: int) -> list[EngagementRule]:
        """``GET /dmpSegments/{id}/engagementRules`` for an allow-listed segment."""
        segment = self.segment(segment_id)
        rows = self._transport.get(f"/dmpSegments/{segment.id}/engagementRules").get("elements", [])
        return [EngagementRule.from_api(raw) for raw in rows]

    def add_engagement_rules(
        self,
        segment_id: int,
        trigger: str,
        lookback_days: int,
        campaign_ids: Iterable[int] = (),
        organization_id: int | None = None,
        confirm: bool = False,
    ) -> WriteResult:
        """Add one rule per source to an engagement audience. Dry run by default.

        The source type comes from the segment. Company-page segments
        (``ORGANIZATION_PAGES``) take ``organization_id``; every other type
        takes ``campaign_ids``, which must belong to the segment's account.
        The trigger must be ACTIVE for the type and ``lookback_days`` inside its
        range. Sent as one ``BATCH_CREATE``, so every rule shares the trigger
        and the window. LinkedIn requires that across the whole segment, so a
        trigger or window that differs from the segment's existing rules is
        refused, and sources the segment already has are skipped.
        """
        action = "add_engagement_rules"
        segment = self.segment(segment_id)
        account_id = int(restli.urn_id(segment.raw.get("account")) or 0)
        source = self._active_source_type(segment.source_platform, action, segment_id=segment.id)
        trigger_name = self._active_trigger(source, trigger, action)
        self._check_lookback(source, lookback_days, action)
        sources = self._rule_sources(
            source.source_type, account_id, list(campaign_ids), organization_id, action
        )
        sources = self._new_sources(segment, sources, trigger_name, int(lookback_days), action)
        rule_template = {
            "engagementTrigger": engagement_trigger_urn(source.source_type, trigger_name),
            "timeFrame": {"timeSpan": {"duration": int(lookback_days), "unit": "DAY"}},
        }
        elements = [{"engagementSource": urn, **rule_template} for urn in sources]
        plan = WritePlan(
            action=action,
            request=Request(
                "POST",
                f"/dmpSegments/{segment.id}/engagementRules",
                json={"elements": elements},
                headers={"X-RestLi-Method": "BATCH_CREATE"},
            ),
            target={"segment_id": segment.id, "segment_name": segment.name},
            summary={
                "source_type": source.source_type,
                "trigger": trigger_name,
                "lookback_days": int(lookback_days),
                "sources": sources,
            },
        )
        return self._guard.execute(plan, confirm)

    def _active_source_type(self, source_type: str, action: str, **context) -> EngagementSourceType:
        """The live source type, refused when LinkedIn doesn't offer it or it isn't ACTIVE."""
        source = self.engagement_source_type(source_type or "")
        if source is None or not source.is_active:
            raise WriteRefusedError(
                "invalid_input",
                action,
                f"{source_type!r} is not an active engagement source type; "
                "list them with engagement_source_types()",
                source_type=source_type,
                **context,
            )
        return source

    @staticmethod
    def _active_trigger(source: EngagementSourceType, trigger: str, action: str) -> str:
        found = source.trigger(trigger)
        if found is None or not found.is_active:
            active = [item.trigger for item in source.triggers if item.is_active]
            raise WriteRefusedError(
                "invalid_input",
                action,
                f"trigger must be one of {', '.join(active)} for {source.source_type}, "
                f"not {trigger!r}",
                field="trigger",
            )
        return found.trigger

    @staticmethod
    def _check_lookback(source: EngagementSourceType, lookback_days: int, action: str) -> None:
        if source.allows_lookback(int(lookback_days)):
            return
        raise WriteRefusedError(
            "invalid_input",
            action,
            f"lookback_days must be {source.min_lookback_days}-{source.max_lookback_days} "
            f"for {source.source_type}, not {lookback_days}",
            field="lookback_days",
            lookback_days=int(lookback_days),
        )

    def _rule_sources(
        self,
        source_type: str,
        account_id: int,
        campaign_ids: list[int],
        organization_id: int | None,
        action: str,
    ) -> list[str]:
        """The engagement-source URNs for the rules, checked against the allow-lists."""
        if source_type == ORGANIZATION_SOURCE_TYPE:
            return [self._organization_source(organization_id, campaign_ids, action)]
        return self._campaign_sources(account_id, campaign_ids, organization_id, action)

    def _organization_source(
        self, organization_id: int | None, campaign_ids: list[int], action: str
    ) -> str:
        if organization_id is None or campaign_ids:
            raise WriteRefusedError(
                "invalid_input",
                action,
                f"{ORGANIZATION_SOURCE_TYPE} rules take organization_id and no campaign_ids",
                field="organization_id",
            )
        return restli.organization_urn(self._guard.check_organization(organization_id))

    def _campaign_sources(
        self,
        account_id: int,
        campaign_ids: list[int],
        organization_id: int | None,
        action: str,
    ) -> list[str]:
        unique_ids = list(dict.fromkeys(int(campaign_id) for campaign_id in campaign_ids))
        if not unique_ids or organization_id is not None:
            raise WriteRefusedError(
                "invalid_input",
                action,
                "campaign-sourced rules take campaign_ids and no organization_id",
                field="campaign_ids",
            )
        found = {
            int(campaign.id)
            for campaign in self._campaigns.iter(account_id, ALL_CAMPAIGN_STATUSES, ids=unique_ids)
        }
        missing = [campaign_id for campaign_id in unique_ids if campaign_id not in found]
        if missing:
            raise WriteRefusedError(
                "not_in_account",
                action,
                f"campaigns {missing} are not in account {account_id}",
                account_id=account_id,
                campaign_ids=missing,
            )
        return [restli.campaign_urn(campaign_id) for campaign_id in unique_ids]

    def _new_sources(
        self,
        segment: DmpSegment,
        sources: list[str],
        trigger_name: str,
        lookback_days: int,
        action: str,
    ) -> list[str]:
        """``sources`` minus those already in the segment, refused if the rules would differ."""
        existing = self.engagement_rules(segment.id)
        differing = [
            rule
            for rule in existing
            if rule.trigger != trigger_name or rule.lookback_days != lookback_days
        ]
        if differing:
            raise WriteRefusedError(
                "conflicts_with_existing_rules",
                action,
                f"segment {segment.id} already uses trigger {differing[0].trigger} over "
                f"{differing[0].lookback_days} days; every rule in a segment must share them",
                segment_id=segment.id,
                existing_trigger=differing[0].trigger,
                existing_lookback_days=differing[0].lookback_days,
            )
        already_present = {rule.source for rule in existing}
        remaining = [urn for urn in sources if urn not in already_present]
        if not remaining:
            raise WriteRefusedError(
                "already_in_segment",
                action,
                f"segment {segment.id} already has a rule for every source given",
                segment_id=segment.id,
            )
        return remaining
