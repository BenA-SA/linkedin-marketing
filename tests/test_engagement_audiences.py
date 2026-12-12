"""Request shaping for engagement (retargeting) audiences in the ``audiences`` module.

Source types and triggers mirror the live ``/dmpEngagementSourceTypes`` answer
read on 12 Dec 2026 (LinkedIn-Version 202610).
"""

from __future__ import annotations

import json

import pytest
from conftest import ACCOUNT_ID, ORG_ID, OTHER_ACCOUNT_ID, route

from linkedin_marketing.errors import NotAllowedError, WriteRefusedError
from linkedin_marketing.resources.audiences import engagement_trigger_urn

ACCOUNT_URN = f"urn:li:sponsoredAccount:{ACCOUNT_ID}"
SEGMENT_ID = 77
FORM_CAMPAIGN_ID = 444444444
DOCUMENT_CAMPAIGN_ID = 555555555

SOURCE_TYPES = {
    "LEAD_GEN_FORMS": ("ACTIVE", 7, 365, {"VIEW_FORM": "ACTIVE", "LEAD_FORM_SUBMIT": "ACTIVE"}),
    "DOCUMENT_ADS": (
        "ACTIVE",
        7,
        365,
        {"ENGAGEMENT": "ACTIVE", "CLICK": "ACTIVE", "DOWNLOAD_CLICK": "ACTIVE"},
    ),
    "SINGLE_IMAGE_ADS": (
        "ACTIVE",
        7,
        365,
        {"ENGAGEMENT": "ACTIVE", "CLICK": "ACTIVE", "SOCIAL_ACTION": "DEPRECATED"},
    ),
    "ORGANIZATION_PAGES": ("ACTIVE", 7, 365, {"VIEW": "ACTIVE", "CTA_CLICK": "ACTIVE"}),
}


def source_type_element(name: str) -> dict:
    status, minimum, maximum, _triggers = SOURCE_TYPES[name]
    return {
        "engagementSourceType": name,
        "engagementSourceTypeStatus": status,
        "engagementSourceTypeDescription": {"localized": {"en_US": name.title()}},
        "minLookBack": {"duration": minimum, "unit": "DAY"},
        "maxLookBack": {"duration": maximum, "unit": "DAY"},
    }


def mock_source_types(api) -> None:
    """Trigger routes first: the list route's prefix also matches the trigger paths."""
    for name, (_status, _minimum, _maximum, triggers) in SOURCE_TYPES.items():
        elements = [
            {
                "engagementTrigger": trigger,
                "engagementTriggerStatus": trigger_status,
                "engagementTriggerDescription": {"localized": {"en_US": f"{trigger} people"}},
            }
            for trigger, trigger_status in triggers.items()
        ]
        route(
            api,
            "GET",
            f"/dmpEngagementSourceTypes/{name}/dmpEngagementTriggers",
            json={"elements": elements},
        )
    route(
        api,
        "GET",
        "/dmpEngagementSourceTypes",
        json={"elements": [source_type_element(name) for name in SOURCE_TYPES]},
    )


def rule_element(source: str, trigger: str = "VIEW_FORM", lookback_days: int = 90) -> dict:
    return {
        "id": 9,
        "dmpSegmentId": SEGMENT_ID,
        "engagementSource": source,
        "engagementTrigger": engagement_trigger_urn("LEAD_GEN_FORMS", trigger),
        "timeFrame": {"timeSpan": {"duration": lookback_days, "unit": "DAY"}},
    }


def mock_segment(api, source_platform="LEAD_GEN_FORMS", account=ACCOUNT_ID, rules=()):
    """The segment and its rules; the rules route first, as the segment's prefix covers it."""
    route(
        api,
        "GET",
        f"/dmpSegments/{SEGMENT_ID}/engagementRules",
        json={"elements": list(rules)},
    )
    return route(
        api,
        "GET",
        f"/dmpSegments/{SEGMENT_ID}",
        json={
            "id": SEGMENT_ID,
            "name": "Form openers",
            "type": "USER",
            "sourcePlatform": source_platform,
            "account": f"urn:li:sponsoredAccount:{account}",
            "destinations": [{"destination": "LINKEDIN", "status": "BUILDING"}],
        },
    )


def mock_campaigns(api, *campaign_ids):
    return route(
        api,
        "GET",
        f"/adAccounts/{ACCOUNT_ID}/adCampaigns",
        json={
            "elements": [
                {"id": campaign_id, "status": "ACTIVE", "account": ACCOUNT_URN}
                for campaign_id in campaign_ids
            ]
        },
    )


class TestEngagementSourceTypes:
    def test_lists_types_with_triggers_and_lookback(self, client, api):
        mock_source_types(api)
        source_types = {
            item.source_type: item for item in client.audiences.engagement_source_types()
        }
        lead_forms = source_types["LEAD_GEN_FORMS"]
        assert (lead_forms.min_lookback_days, lead_forms.max_lookback_days) == (7, 365)
        assert [trigger.trigger for trigger in lead_forms.triggers] == [
            "VIEW_FORM",
            "LEAD_FORM_SUBMIT",
        ]
        image_dict = source_types["SINGLE_IMAGE_ADS"].to_dict()
        assert image_dict["triggers"][2] == {
            "trigger": "SOCIAL_ACTION",
            "status": "DEPRECATED",
            "description": "SOCIAL_ACTION people",
        }

    def test_trigger_urn(self):
        assert engagement_trigger_urn("LEAD_GEN_FORMS", "VIEW_FORM") == (
            "urn:li:dmpEngagementTrigger:(urn:li:dmpEngagementSourceType:LEAD_GEN_FORMS,VIEW_FORM)"
        )


class TestCreateEngagementSegment:
    def test_body_uses_source_type_as_source_platform(self, client, api):
        mock_source_types(api)
        result = client.audiences.create_engagement_segment(
            ACCOUNT_ID, "Form openers", "lead_gen_forms", description="Opened, not submitted"
        )
        assert result.dry_run
        assert result.request["method"] == "POST"
        assert result.request["url"] == "https://api.linkedin.com/rest/dmpSegments"
        assert result.request["json"] == {
            "name": "Form openers",
            "sourcePlatform": "LEAD_GEN_FORMS",
            "account": ACCOUNT_URN,
            "type": "USER",
            "destinations": [{"destination": "LINKEDIN"}],
            "description": "Opened, not submitted",
        }
        assert result.summary["triggers"] == ["VIEW_FORM", "LEAD_FORM_SUBMIT"]

    def test_unknown_source_type_refused(self, client, api):
        mock_source_types(api)
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.create_engagement_segment(ACCOUNT_ID, "Visitors", "WEBSITE_VISITS")
        assert refused.value.reason == "invalid_input"

    def test_account_outside_allow_list_refused(self, client, api):
        mock_source_types(api)
        with pytest.raises(NotAllowedError):
            client.audiences.create_engagement_segment(OTHER_ACCOUNT_ID, "x", "LEAD_GEN_FORMS")


class TestAddEngagementRules:
    def test_batch_body_for_campaign_sources(self, client, api):
        mock_source_types(api)
        mock_segment(api)
        mock_campaigns(api, FORM_CAMPAIGN_ID)
        post = route(
            api,
            "POST",
            f"/dmpSegments/{SEGMENT_ID}/engagementRules",
            json={"elements": [{"status": 201, "id": 9}]},
        )
        result = client.audiences.add_engagement_rules(
            SEGMENT_ID,
            "view_form",
            90,
            campaign_ids=[FORM_CAMPAIGN_ID, FORM_CAMPAIGN_ID],
            confirm=True,
        )
        sent = post.calls[0].request
        assert sent.headers["X-RestLi-Method"] == "BATCH_CREATE"
        assert json.loads(sent.content) == {
            "elements": [
                {
                    "engagementSource": f"urn:li:sponsoredCampaign:{FORM_CAMPAIGN_ID}",
                    "engagementTrigger": engagement_trigger_urn("LEAD_GEN_FORMS", "VIEW_FORM"),
                    "timeFrame": {"timeSpan": {"duration": 90, "unit": "DAY"}},
                }
            ]
        }
        assert result.summary["sources"] == [f"urn:li:sponsoredCampaign:{FORM_CAMPAIGN_ID}"]

    def test_organization_source_for_company_pages(self, client, api):
        mock_source_types(api)
        mock_segment(api, source_platform="ORGANIZATION_PAGES")
        result = client.audiences.add_engagement_rules(
            SEGMENT_ID, "VIEW", 180, organization_id=ORG_ID
        )
        assert result.request["json"]["elements"][0]["engagementSource"] == (
            f"urn:li:organization:{ORG_ID}"
        )

    def test_campaign_from_another_account_refused(self, client, api):
        mock_source_types(api)
        mock_segment(api, source_platform="DOCUMENT_ADS")
        mock_campaigns(api, DOCUMENT_CAMPAIGN_ID)
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID, "ENGAGEMENT", 90, campaign_ids=[DOCUMENT_CAMPAIGN_ID, 999]
            )
        assert refused.value.reason == "not_in_account"
        assert refused.value.context["campaign_ids"] == [999]

    @pytest.mark.parametrize(
        ("trigger", "lookback_days", "field"),
        [
            ("SOCIAL_ACTION", 90, "trigger"),
            ("LEAD_FORM_SUBMIT", 90, "trigger"),
            ("ENGAGEMENT", 3, "lookback_days"),
            ("ENGAGEMENT", 400, "lookback_days"),
        ],
    )
    def test_trigger_and_lookback_checked_against_live_values(
        self, client, api, trigger, lookback_days, field
    ):
        mock_source_types(api)
        mock_segment(api, source_platform="SINGLE_IMAGE_ADS")
        mock_campaigns(api, FORM_CAMPAIGN_ID)
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID, trigger, lookback_days, campaign_ids=[FORM_CAMPAIGN_ID]
            )
        assert refused.value.context["field"] == field

    @pytest.mark.parametrize(
        ("source_platform", "campaign_ids", "organization_id"),
        [
            ("ORGANIZATION_PAGES", [FORM_CAMPAIGN_ID], ORG_ID),
            ("ORGANIZATION_PAGES", [], None),
            ("LEAD_GEN_FORMS", [], None),
            ("LEAD_GEN_FORMS", [FORM_CAMPAIGN_ID], ORG_ID),
        ],
    )
    def test_source_kind_must_match_segment(
        self, client, api, source_platform, campaign_ids, organization_id
    ):
        mock_source_types(api)
        mock_segment(api, source_platform=source_platform)
        trigger = "VIEW" if source_platform == "ORGANIZATION_PAGES" else "VIEW_FORM"
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID,
                trigger,
                90,
                campaign_ids=campaign_ids,
                organization_id=organization_id,
            )
        assert refused.value.reason == "invalid_input"

    def test_streaming_segment_refused(self, client, api):
        mock_source_types(api)
        mock_segment(api, source_platform="DIRECT_API")
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID, "VIEW_FORM", 90, campaign_ids=[FORM_CAMPAIGN_ID]
            )
        assert refused.value.context["segment_id"] == SEGMENT_ID

    def test_foreign_segment_refused(self, client, api):
        mock_segment(api, account=OTHER_ACCOUNT_ID)
        with pytest.raises(NotAllowedError):
            client.audiences.add_engagement_rules(
                SEGMENT_ID, "VIEW_FORM", 90, campaign_ids=[FORM_CAMPAIGN_ID]
            )


class TestRulesAgainstExistingRules:
    FORM_SOURCE = f"urn:li:sponsoredCampaign:{FORM_CAMPAIGN_ID}"
    OTHER_SOURCE = "urn:li:sponsoredCampaign:666666666"

    @pytest.mark.parametrize(
        ("trigger", "lookback_days"), [("VIEW_FORM", 30), ("LEAD_FORM_SUBMIT", 90)]
    )
    def test_different_trigger_or_window_refused(self, client, api, trigger, lookback_days):
        mock_source_types(api)
        mock_segment(api, rules=[rule_element(self.OTHER_SOURCE)])
        mock_campaigns(api, FORM_CAMPAIGN_ID)
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID, trigger, lookback_days, campaign_ids=[FORM_CAMPAIGN_ID]
            )
        assert refused.value.reason == "conflicts_with_existing_rules"
        assert refused.value.context["existing_trigger"] == "VIEW_FORM"

    def test_existing_sources_skipped(self, client, api):
        mock_source_types(api)
        mock_segment(api, rules=[rule_element(self.FORM_SOURCE)])
        mock_campaigns(api, FORM_CAMPAIGN_ID, 666666666)
        result = client.audiences.add_engagement_rules(
            SEGMENT_ID, "VIEW_FORM", 90, campaign_ids=[FORM_CAMPAIGN_ID, 666666666]
        )
        assert result.summary["sources"] == [self.OTHER_SOURCE]

    def test_nothing_new_refused(self, client, api):
        mock_source_types(api)
        mock_segment(api, rules=[rule_element(self.FORM_SOURCE)])
        mock_campaigns(api, FORM_CAMPAIGN_ID)
        with pytest.raises(WriteRefusedError) as refused:
            client.audiences.add_engagement_rules(
                SEGMENT_ID, "VIEW_FORM", 90, campaign_ids=[FORM_CAMPAIGN_ID]
            )
        assert refused.value.reason == "already_in_segment"


class TestEngagementRules:
    def test_rules_flattened(self, client, api):
        mock_segment(api, rules=[rule_element(f"urn:li:sponsoredCampaign:{FORM_CAMPAIGN_ID}")])
        rules = client.audiences.engagement_rules(SEGMENT_ID)
        assert rules[0].to_dict() == {
            "id": 9,
            "segment_id": SEGMENT_ID,
            "source": f"urn:li:sponsoredCampaign:{FORM_CAMPAIGN_ID}",
            "trigger": "VIEW_FORM",
            "lookback_days": 90,
        }
