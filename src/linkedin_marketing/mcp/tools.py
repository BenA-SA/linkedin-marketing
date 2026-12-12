"""MCP tool definitions: thin wrappers that call the library and return dicts.

No API logic lives here. Each ``register_*`` function adds one module's
tools; ``server.build_server`` calls only those for enabled modules. Write
tools pass ``confirm`` straight through to the library, whose safety layer
does the dry run, read-only refusal, allow-lists, caps and audit log.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Literal

from linkedin_marketing.client import LinkedInClient
from linkedin_marketing.errors import LinkedInError
from linkedin_marketing.modules import MODULES
from linkedin_marketing.resources.ads import post_content_kind
from linkedin_marketing.resources.audiences import AudienceCompany, AudienceUser
from linkedin_marketing.resources.conversions import ConversionEvent, ConversionRuleSpec

ClientFactory = Callable[[], LinkedInClient]
DEFAULT_LOOKBACK_DAYS = 30
WRITE_NOTE = (
    " DRY RUN unless confirm=True: the dry run returns the exact request. Only pass "
    "confirm=True after the user has approved that exact change. Confirmed writes "
    "need LINKEDIN_READ_ONLY=false and are appended to the local audit log."
)


def _experimental(module: str) -> str:
    return (
        "[EXPERIMENTAL: built from docs, not live-tested] " if MODULES[module].experimental else ""
    )


def _date(value: str | None, default: date | None = None) -> date | None:
    return date.fromisoformat(value) if value else default


def _start(value: str | None) -> date:
    return _date(value, date.today() - timedelta(days=DEFAULT_LOOKBACK_DAYS))  # type: ignore[return-value]


def _account(client: LinkedInClient, account_id: int | None) -> int:
    """The given account, or the first allow-listed one."""
    if account_id is not None:
        return int(account_id)
    allowed = client.settings.allowed_ad_account_ids
    if not allowed:
        raise ValueError("Pass account_id (no LINKEDIN_ALLOWED_AD_ACCOUNT_IDS default is set).")
    return allowed[0]


def _organization(client: LinkedInClient, organization_id: int | None) -> int:
    if organization_id is not None:
        return int(organization_id)
    allowed = client.settings.allowed_organization_ids
    if not allowed:
        raise ValueError(
            "Pass organization_id (no LINKEDIN_ALLOWED_ORGANIZATION_IDS default is set)."
        )
    return allowed[0]


def _post_preview(client: LinkedInClient, post_urn: str) -> dict | None:
    """The post's author, date, opening text and kind, when the organizations module can read it.

    Best effort: a missing module or a failed lookup leaves the preview out, and
    then ``sponsor_post`` skips its post-kind check and LinkedIn decides.
    """
    if "organizations" not in client.settings.modules:
        return None
    try:
        post = client.organizations.post(post_urn)
    except LinkedInError:
        return None
    return {
        "author": post.author,
        "published_at": post.published_at or post.created_at,
        "text_start": post.commentary[:200],
        "kind": post_content_kind(post.raw),
    }


def _dicts(items) -> list[dict]:
    return [item.to_dict() for item in items]


def _tool_error_class() -> type[Exception]:
    try:
        from mcp.server.mcpserver.exceptions import ToolError
    except ImportError:
        from mcp.server.fastmcp.exceptions import ToolError
    return ToolError


def _surfacing_errors(fn):
    """Wrap ``fn`` so anticipated failures reach the model with their message.

    The mcp SDK 2.x treats any exception other than ``ToolError`` as a crash and
    tells the client only "Error executing tool <name>", which hid LinkedIn's
    403 explanation. ``LinkedInError`` (whose message carries LinkedIn's own
    words and never a credential) and the ``ValueError`` raised for bad
    arguments are re-raised as ``ToolError``; genuine bugs still crash.
    """
    tool_error = _tool_error_class()

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except (LinkedInError, ValueError) as exc:
            raise tool_error(f"{type(exc).__name__}: {exc}") from exc

    return wrapper


def _add(server, fn, *, write: bool = False, description: str = "") -> None:
    """Register ``fn`` with read/write annotations understood by MCP clients."""
    from mcp.types import ToolAnnotations

    annotations = ToolAnnotations(readOnlyHint=not write, destructiveHint=write, openWorldHint=True)
    server.add_tool(
        _surfacing_errors(fn),
        name=fn.__name__,
        description=description or fn.__doc__,
        annotations=annotations,
    )


def register_ads(server, get_client: ClientFactory) -> None:
    """Account structure, targeting/forecasting, and the three guarded writes."""
    _register_ads_structure(server, get_client)
    _register_ads_planning(server, get_client)
    _register_ads_writes(server, get_client)


def _register_ads_structure(server, get_client: ClientFactory) -> None:
    def li_list_ad_accounts(limit: int = 50) -> list[dict]:
        """List ad accounts the token can access (only allow-listed ones if a list is set)."""
        return _dicts(get_client().ads.accounts.list(limit=limit))

    def li_list_account_users(account_id: int | None = None) -> list[dict]:
        """List members and their roles on an ad account."""
        client = get_client()
        return _dicts(client.ads.accounts.users(_account(client, account_id)))

    def li_list_campaign_groups(
        account_id: int | None = None, statuses: list[str] | None = None
    ) -> list[dict]:
        """List campaign groups (default statuses ACTIVE, PAUSED, DRAFT)."""
        client = get_client()
        groups = client.ads.campaign_groups.list(
            _account(client, account_id), **_statuses(statuses)
        )
        return _dicts(groups)

    def li_list_campaigns(
        account_id: int | None = None,
        statuses: list[str] | None = None,
        campaign_group_id: int | None = None,
    ) -> list[dict]:
        """List campaigns (ad sets) with budgets, schedule and a targeting summary."""
        client = get_client()
        campaigns = client.ads.campaigns.list(
            _account(client, account_id), campaign_group_id=campaign_group_id, **_statuses(statuses)
        )
        return _dicts(campaigns)

    def li_list_creatives(
        account_id: int | None = None,
        campaign_ids: list[int] | None = None,
        statuses: list[str] | None = None,
    ) -> list[dict]:
        """List creatives (ads), optionally only those in the given campaigns."""
        client = get_client()
        creatives = client.ads.creatives.list(
            _account(client, account_id), campaign_ids or [], **_statuses(statuses)
        )
        return _dicts(creatives)

    for fn in (
        li_list_ad_accounts,
        li_list_account_users,
        li_list_campaign_groups,
        li_list_campaigns,
        li_list_creatives,
    ):
        _add(server, fn)


def _register_ads_planning(server, get_client: ClientFactory) -> None:
    def li_search_targeting(facet: str, query: str) -> list[dict]:
        """Find targeting URNs by text, e.g. facet='titles', query='finance director'."""
        return _dicts(get_client().ads.targeting.typeahead(facet, query))

    def li_list_targeting_facets() -> list[dict]:
        """List every targeting facet and its available finders."""
        return get_client().ads.targeting.facets()

    def li_audience_count(targeting_criteria: dict) -> dict:
        """Approximate audience size for LinkedIn targetingCriteria JSON (0 if under 300)."""
        return get_client().ads.targeting.audience_count(targeting_criteria)

    def li_preview_creative(creative_id: int, account_id: int | None = None) -> list[dict]:
        """Rendered preview HTML (iframe, valid ~3 hours) for an existing creative."""
        client = get_client()
        return client.ads.previews.creative(_account(client, account_id), creative_id)

    def li_budget_pricing(
        targeting_criteria: dict,
        currency: str,
        bid_type: Literal["CPM", "CPC", "CPV"] = "CPM",
        account_id: int | None = None,
    ) -> dict:
        """Suggested bid and budget limits for a would-be Sponsored Content campaign."""
        client = get_client()
        return client.ads.forecasting.budget_pricing(
            _account(client, account_id), targeting_criteria, currency, bid_type
        )

    for fn in (
        li_search_targeting,
        li_list_targeting_facets,
        li_audience_count,
        li_preview_creative,
        li_budget_pricing,
    ):
        _add(server, fn)


def _register_ads_writes(server, get_client: ClientFactory) -> None:
    def li_set_campaign_status(
        campaign_id: int,
        status: Literal["ACTIVE", "PAUSED"],
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        return client.ads.campaigns.set_status(
            _account(client, account_id), campaign_id, status, confirm
        ).to_dict()

    def li_set_campaign_group_status(
        campaign_group_id: int,
        status: Literal["ACTIVE", "PAUSED"],
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        groups = client.ads.campaign_groups
        return groups.set_status(
            _account(client, account_id), campaign_group_id, status, confirm
        ).to_dict()

    def li_set_campaign_daily_budget(
        campaign_id: int, daily_budget: str, confirm: bool = False, account_id: int | None = None
    ) -> dict:
        client = get_client()
        campaigns = client.ads.campaigns
        return campaigns.set_daily_budget(
            _account(client, account_id), campaign_id, daily_budget, confirm
        ).to_dict()

    def li_sponsor_post(
        campaign_id: int,
        post_urn: str,
        intended_status: Literal["ACTIVE", "PAUSED"] = "ACTIVE",
        name: str | None = None,
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        preview = _post_preview(client, post_urn)
        result = client.ads.creatives.sponsor_post(
            _account(client, account_id),
            campaign_id,
            post_urn,
            intended_status,
            name,
            confirm,
            post_kind=preview["kind"] if preview else None,
        ).to_dict()
        return {**result, "post": preview} if preview else result

    _add(
        server,
        li_set_campaign_status,
        write=True,
        description="Pause or resume one campaign (ACTIVE <-> PAUSED only)." + WRITE_NOTE,
    )
    _add(
        server,
        li_sponsor_post,
        write=True,
        description="Sponsor an existing page post: add it to a Sponsored Content campaign "
        "(ad set) as a new ad. post_urn is the post's urn:li:share or urn:li:ugcPost (find "
        "it with li_find_organization_posts). Each campaign takes one post type: single "
        "image/article posts need a STANDARD_UPDATE campaign, PDF documents a "
        "SPONSORED_UPDATE_NATIVE_DOCUMENT one, videos SINGLE_VIDEO; multi-image posts can't "
        "be sponsored. With the organizations module on, a mismatch is refused in the dry "
        "run. Also refused when the post already runs in that campaign or the campaign has "
        "ended. An ACTIVE ad in an ACTIVE campaign can spend "
        "the campaign's budget once LinkedIn approves it." + WRITE_NOTE,
    )
    _add(
        server,
        li_set_campaign_group_status,
        write=True,
        description="Pause or resume one campaign group (ACTIVE <-> PAUSED only)." + WRITE_NOTE,
    )
    _add(
        server,
        li_set_campaign_daily_budget,
        write=True,
        description="Change one campaign's daily budget (e.g. '30.00', campaign currency), "
        "capped by LINKEDIN_MAX_DAILY_BUDGET." + WRITE_NOTE,
    )


def _statuses(statuses: list[str] | None) -> dict:
    return {"statuses": statuses} if statuses else {}


def register_reporting(server, get_client: ClientFactory) -> None:
    def li_ad_analytics(
        start_date: str | None = None,
        end_date: str | None = None,
        pivot: str = "CAMPAIGN",
        time_granularity: Literal["ALL", "DAILY", "MONTHLY", "YEARLY"] = "ALL",
        metrics: list[str] | None = None,
        campaign_ids: list[int] | None = None,
        campaign_group_ids: list[int] | None = None,
        account_id: int | None = None,
    ) -> dict:
        """Spend, impressions, clicks, leads with CTR/CPC/CPM/CPL per pivot value.

        Dates are ISO (YYYY-MM-DD, UTC, inclusive); default the last 30 days.
        pivot: CAMPAIGN, CREATIVE, CAMPAIGN_GROUP, ACCOUNT, CONVERSION, or a
        MEMBER_* demographic pivot. Use ALL for totals (daily rows carry privacy
        noise). metrics are adAnalytics field names (max 20).
        """
        client = get_client()
        report = client.reporting.analytics(
            _account(client, account_id),
            _start(start_date),
            _date(end_date),
            pivot,
            time_granularity,
            metrics,
            campaign_ids or [],
            campaign_group_ids or [],
        )
        return report.to_dict()

    def li_ad_demographics(
        pivot: str = "MEMBER_JOB_FUNCTION",
        start_date: str | None = None,
        end_date: str | None = None,
        campaign_ids: list[int] | None = None,
        account_id: int | None = None,
    ) -> dict:
        """Who saw and clicked, by MEMBER_JOB_FUNCTION, MEMBER_SENIORITY, MEMBER_INDUSTRY,
        MEMBER_COMPANY_SIZE, MEMBER_COUNTRY_V2, MEMBER_JOB_TITLE or MEMBER_COMPANY,
        with readable names. Values are approximate; under-3 counts are dropped."""
        client = get_client()
        report = client.reporting.demographics(
            _account(client, account_id),
            _start(start_date),
            pivot,
            _date(end_date),
            campaign_ids=campaign_ids or [],
        )
        return report.to_dict()

    _add(server, li_ad_analytics)
    _add(server, li_ad_demographics)


def register_ad_library(server, get_client: ClientFactory) -> None:
    def li_search_ad_library(
        keyword: str | None = None,
        advertiser: str | None = None,
        payer: str | None = None,
        countries: list[str] | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        limit: int = 25,
        start: int = 0,
    ) -> dict:
        """Search LinkedIn's public Ad Library (any advertiser). Needs keyword, advertiser
        or payer. countries are ISO-2 codes (e.g. GB). Returns ad URL, advertiser, payer,
        format and targeting; resume with start=next_start. LinkedIn's quota is small and
        unpublished: if it is hit mid-search the ads read so far come back with
        stopped="rate_limited" and rate_limit (period, message, headers, body as LinkedIn
        sent them); a 429 on the first page is an error carrying the same details."""
        page = get_client().ad_library.search(
            keyword,
            advertiser,
            payer,
            countries or [],
            _date(start_date),
            _date(end_date),
            limit,
            start,
        )
        return page.to_dict()

    _add(server, li_search_ad_library)


def register_leads(server, get_client: ClientFactory) -> None:
    note = _experimental("leads")

    def li_list_lead_forms(
        account_id: int | None = None, organization_id: int | None = None
    ) -> list[dict]:
        client = get_client()
        if organization_id is None:
            account_id = _account(client, account_id)
        return _dicts(client.leads.forms(account_id, organization_id))

    def li_list_leads(
        account_id: int | None = None,
        organization_id: int | None = None,
        lead_type: Literal["SPONSORED", "COMPANY", "EVENT", "ORGANIZATION_PRODUCT"] = "SPONSORED",
        form_id: int | None = None,
        submitted_after: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        client = get_client()
        if organization_id is None:
            account_id = _account(client, account_id)
        after = datetime.fromisoformat(submitted_after) if submitted_after else None
        leads = client.leads.responses(
            account_id, organization_id, lead_type, form_id, submitted_after=after, limit=limit
        )
        return _dicts(leads)

    _add(
        server,
        li_list_lead_forms,
        description=note + "List lead gen forms owned by an ad account or page.",
    )
    _add(
        server,
        li_list_leads,
        description=note + "List lead form responses (leads) with answers "
        "keyed by field. Contains personal data: handle accordingly.",
    )


def register_conversions(server, get_client: ClientFactory) -> None:
    """Rules, campaign associations and events: the Conversions API's three steps."""
    _register_conversion_rules(server, get_client)
    _register_campaign_conversions(server, get_client)
    _register_conversion_events(server, get_client)


AutoAssociation = Literal["ALL_CAMPAIGNS", "OBJECTIVE_BASED"] | None
AttributionType = Literal["LAST_TOUCH_BY_CAMPAIGN", "LAST_TOUCH_BY_CONVERSION"]
_RULE_FIELDS = (
    "rule_type: e.g. LEAD, QUALIFIED_LEAD, PURCHASE, SIGN_UP. post_click_window_days: 1, 7, 28, "
    "30 or 90; view_through_window_days: 1, 7, 30 or 90; 180 or 365 also for LEAD, "
    "QUALIFIED_LEAD, MARKETING_QUALIFIED_LEAD, SALES_QUALIFIED_LEAD, PURCHASE, ADD_TO_CART, "
    "SUBMIT_APPLICATION. auto_association: ALL_CAMPAIGNS (up to 200 campaigns), "
    "OBJECTIVE_BASED (campaigns whose objective fits the type) or null (none: then call "
    "li_associate_campaigns_to_conversion, or no conversions are attributed)."
)


def _register_conversion_rules(server, get_client: ClientFactory) -> None:
    note = _experimental("conversions")

    def li_list_conversion_rules(
        account_id: int | None = None, include_shared: bool = False
    ) -> list[dict]:
        client = get_client()
        return _dicts(client.conversions.rules(_account(client, account_id), include_shared))

    def li_create_conversion_rule(
        name: str,
        rule_type: str = "LEAD",
        post_click_window_days: int = 30,
        view_through_window_days: int = 7,
        attribution_type: AttributionType = "LAST_TOUCH_BY_CAMPAIGN",
        auto_association: AutoAssociation = None,
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        result = client.conversions.create_rule(
            _account(client, account_id),
            name,
            rule_type,
            post_click_window_days,
            view_through_window_days,
            confirm,
            attribution_type=attribution_type,
            auto_association=auto_association,
        )
        return result.to_dict()

    def li_create_conversion_rules(
        rules: list[dict],
        auto_association: AutoAssociation = None,
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        specs = [ConversionRuleSpec(**rule) for rule in rules]
        result = client.conversions.create_rules(
            _account(client, account_id), specs, confirm, auto_association=auto_association
        )
        return result.to_dict()

    _add(
        server,
        li_list_conversion_rules,
        description=note + "List conversion rules on an ad account (include_shared adds rules "
        "shared across the Business Manager).",
    )
    _add(
        server,
        li_create_conversion_rule,
        write=True,
        description=note + "Create a CONVERSIONS_API conversion rule. " + _RULE_FIELDS + WRITE_NOTE,
    )
    _add(
        server,
        li_create_conversion_rules,
        write=True,
        description=note
        + "Create up to 100 CONVERSIONS_API rules in one batch. Each rule: name, rule_type, "
        "post_click_window_days, view_through_window_days, attribution_type. "
        + _RULE_FIELDS
        + WRITE_NOTE,
    )


def _register_campaign_conversions(server, get_client: ClientFactory) -> None:
    note = _experimental("conversions")

    def li_list_campaign_conversions(
        campaign_ids: list[int], rule_id: int | None = None, account_id: int | None = None
    ) -> list[dict]:
        client = get_client()
        rows = client.conversions.campaign_conversions(
            _account(client, account_id), campaign_ids, rule_id
        )
        return _dicts(rows)

    def li_associate_campaigns_to_conversion(
        rule_id: int, campaign_ids: list[int], confirm: bool = False, account_id: int | None = None
    ) -> dict:
        client = get_client()
        result = client.conversions.associate_campaigns(
            _account(client, account_id), rule_id, campaign_ids, confirm
        )
        return result.to_dict()

    _add(
        server,
        li_list_campaign_conversions,
        description=note + "Which conversion rules each campaign is associated with "
        "(optionally only rule_id). Campaigns must be in the ad account.",
    )
    _add(
        server,
        li_associate_campaigns_to_conversion,
        write=True,
        description=note
        + "Associate campaigns (up to 50, all in the ad account) with a conversion rule, so "
        "conversions are attributed to them. Already-associated campaigns are skipped."
        + WRITE_NOTE,
    )


def _register_conversion_events(server, get_client: ClientFactory) -> None:
    note = _experimental("conversions")

    def li_send_conversion_events(
        rule_id: int, events: list[dict], confirm: bool = False, account_id: int | None = None
    ) -> dict:
        client = get_client()
        parsed = [
            ConversionEvent(
                **{**event, "happened_at": datetime.fromisoformat(event["happened_at"])}
            )
            for event in events
        ]
        result = client.conversions.send_events(
            _account(client, account_id), rule_id, parsed, confirm
        )
        return result.to_dict()

    _add(
        server,
        li_send_conversion_events,
        write=True,
        description=note
        + "Send server-side conversion events to a rule. Each event: happened_at (ISO, past "
        "90 days) plus at least one of email (hashed locally), li_fat_id, ip_address (IPv4), "
        "lead (urn:li:leadGenFormResponse:..., matches a Lead Gen Form submitter), external_id, "
        "or first_name+last_name (hash_names=true sends them SHA-256 hashed); optional value, "
        "currency, event_id (dedup), company, title, country_code." + WRITE_NOTE,
    )


def register_audiences(server, get_client: ClientFactory) -> None:
    note = _experimental("audiences")

    def li_list_audiences(account_id: int | None = None) -> list[dict]:
        client = get_client()
        return _dicts(client.audiences.segments(_account(client, account_id)))

    def li_create_audience(
        name: str,
        segment_type: Literal["USER", "COMPANY"] = "USER",
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        result = client.audiences.create_segment(
            _account(client, account_id), name, segment_type, confirm=confirm
        )
        return result.to_dict()

    def li_update_audience_contacts(
        segment_id: int,
        action: Literal["ADD", "REMOVE"],
        contacts: list[dict],
        confirm: bool = False,
    ) -> dict:
        audiences = get_client().audiences
        users = [AudienceUser(**contact) for contact in contacts]
        method = audiences.add_users if action == "ADD" else audiences.remove_users
        return method(segment_id, users, confirm).to_dict()

    def li_update_audience_companies(
        segment_id: int,
        action: Literal["ADD", "REMOVE"],
        companies: list[dict],
        confirm: bool = False,
    ) -> dict:
        audiences = get_client().audiences
        rows = [AudienceCompany(**company) for company in companies]
        method = audiences.add_companies if action == "ADD" else audiences.remove_companies
        return method(segment_id, rows, confirm).to_dict()

    def li_list_engagement_sources() -> list[dict]:
        return _dicts(get_client().audiences.engagement_source_types())

    def li_create_engagement_audience(
        name: str,
        source_type: str,
        description: str = "",
        confirm: bool = False,
        account_id: int | None = None,
    ) -> dict:
        client = get_client()
        result = client.audiences.create_engagement_segment(
            _account(client, account_id), name, source_type, description, confirm=confirm
        )
        return result.to_dict()

    def li_add_engagement_rules(
        segment_id: int,
        trigger: str,
        lookback_days: int,
        campaign_ids: list[int] | None = None,
        organization_id: int | None = None,
        confirm: bool = False,
    ) -> dict:
        result = get_client().audiences.add_engagement_rules(
            segment_id,
            trigger,
            lookback_days,
            campaign_ids=campaign_ids or [],
            organization_id=organization_id,
            confirm=confirm,
        )
        return result.to_dict()

    def li_list_engagement_rules(segment_id: int) -> list[dict]:
        return _dicts(get_client().audiences.engagement_rules(segment_id))

    _add(
        server,
        li_list_audiences,
        description=note + "List Matched Audiences (DMP segments) with match status.",
    )
    _add(
        server,
        li_create_audience,
        write=True,
        description=note + "Create a streaming Matched Audience segment." + WRITE_NOTE,
    )
    _add(
        server,
        li_update_audience_contacts,
        write=True,
        description=note
        + "Add or remove contacts (email hashed locally, or first_name+last_name; optional "
        "title, company, country)." + WRITE_NOTE,
    )
    _add(
        server,
        li_update_audience_companies,
        write=True,
        description=note
        + "Add or remove companies (name, website_domain, email_domain, organization_id or "
        "page_url; optional country)." + WRITE_NOTE,
    )
    _add(
        server,
        li_list_engagement_sources,
        description=note
        + "Engagement (retargeting) source types LinkedIn offers now, each with its triggers "
        "and look-back range in days.",
    )
    _add(
        server,
        li_create_engagement_audience,
        write=True,
        description=note
        + "Create an empty engagement (retargeting) audience for one source_type, e.g. "
        "LEAD_GEN_FORMS, SINGLE_IMAGE_ADS, DOCUMENT_ADS, VIDEO_ADS, ORGANIZATION_PAGES. The new "
        "segment id comes back as created_id; wait ~5 seconds, then li_add_engagement_rules."
        + WRITE_NOTE,
    )
    _add(
        server,
        li_add_engagement_rules,
        write=True,
        description=note
        + "Add rules to an engagement audience: one trigger (e.g. VIEW_FORM, LEAD_FORM_SUBMIT, "
        "ENGAGEMENT, CLICK) and look-back window for every source. campaign_ids for ad sources, "
        "organization_id for ORGANIZATION_PAGES. Checked against the live triggers and ranges."
        + WRITE_NOTE,
    )
    _add(
        server,
        li_list_engagement_rules,
        description=note + "The rules of an engagement audience (source, trigger, look-back).",
    )


def register_organizations(server, get_client: ClientFactory) -> None:
    note = _experimental("organizations")

    def li_list_my_organizations() -> list[dict]:
        return get_client().organizations.administered()

    def li_list_organization_posts(
        organization_id: int | None = None, limit: int = 20
    ) -> list[dict]:
        client = get_client()
        return _dicts(client.organizations.posts(_organization(client, organization_id), limit))

    def li_find_organization_posts(
        contains: str = "", organization_id: int | None = None, scan: int = 50, limit: int = 10
    ) -> list[dict]:
        client = get_client()
        posts = client.organizations.find_posts(
            _organization(client, organization_id), contains, scan, limit
        )
        return [_post_row(post) for post in posts]

    def li_post_engagement(post_urns: list[str]) -> dict:
        return get_client().organizations.social_metadata(post_urns)

    def li_organization_statistics(
        kind: Literal["followers", "page", "shares"] = "followers",
        organization_id: int | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        granularity: Literal["DAY", "WEEK", "MONTH"] = "DAY",
    ) -> dict:
        client = get_client()
        orgs = client.organizations
        org_id = _organization(client, organization_id)
        method = {
            "followers": orgs.follower_statistics,
            "page": orgs.page_statistics,
            "shares": orgs.share_statistics,
        }[kind]
        elements = method(org_id, _date(start_date), _date(end_date), granularity)
        return {"follower_count": orgs.follower_count(org_id), "elements": elements}

    def li_create_organization_post(
        text: str,
        link_url: str | None = None,
        link_title: str | None = None,
        confirm: bool = False,
        organization_id: int | None = None,
    ) -> dict:
        client = get_client()
        result = client.organizations.create_post(
            _organization(client, organization_id), text, link_url, link_title, confirm=confirm
        )
        return result.to_dict()

    _add(server, li_list_my_organizations, description=note + "Pages the member administers.")
    _add(server, li_list_organization_posts, description=note + "Recent posts by a page.")
    _add(
        server,
        li_find_organization_posts,
        description=note
        + "Find a page's post by words in its text (case-insensitive) among the `scan` most "
        "recent posts; blank `contains` lists the newest. Returns each post's URN (what "
        "li_sponsor_post needs), date and opening text. is_sponsored is only true for posts "
        "created as ads; an organic post already running in a campaign still shows false, "
        "so check li_list_creatives (content_reference) for that.",
    )
    _add(
        server, li_post_engagement, description=note + "Reaction and comment counts for post URNs."
    )
    _add(
        server,
        li_organization_statistics,
        description=note
        + "Follower, page-view or share statistics (lifetime, or per period with start_date).",
    )
    _add(
        server,
        li_create_organization_post,
        write=True,
        description=note + "Publish a PUBLIC post as the page (text, optional link)." + WRITE_NOTE,
    )


def _post_row(post) -> dict:
    return {
        "post_urn": post.id,
        "published_at": post.published_at or post.created_at,
        "text_start": post.commentary[:200],
        "lifecycle_state": post.lifecycle_state,
        "is_sponsored": post.is_sponsored,
    }


def register_events(server, get_client: ClientFactory) -> None:
    note = _experimental("events")

    def li_list_events(
        organization_id: int | None = None,
        lifecycle_state: Literal["UPCOMING", "ONGOING", "PAST"] = "UPCOMING",
    ) -> list[dict]:
        client = get_client()
        return _dicts(
            client.events.by_organizer(_organization(client, organization_id), lifecycle_state)
        )

    _add(server, li_list_events, description=note + "LinkedIn Events organised by a page.")


def register_members(server, get_client: ClientFactory) -> None:
    """Share on LinkedIn: the authenticated member's own posts."""
    note = _experimental("members")
    files_note = (
        " Image and document arguments are local file paths on the machine running "
        "this server; they are uploaded only on a confirmed call. LinkedIn cannot "
        "schedule posts: a confirmed post goes live at once."
    )

    def li_get_member_urn() -> dict:
        return get_client().members.whoami()

    def li_create_member_post(
        text: str,
        visibility: Literal["PUBLIC", "CONNECTIONS"] = "PUBLIC",
        link_url: str | None = None,
        link_title: str | None = None,
        link_description: str | None = None,
        link_thumbnail_path: str | None = None,
        image_paths: list[str] | None = None,
        image_alt_texts: list[str] | None = None,
        document_path: str | None = None,
        document_title: str | None = None,
        escape: bool = True,
        confirm: bool = False,
    ) -> dict:
        result = get_client().members.create_post(
            text,
            visibility,
            link_url=link_url,
            link_title=link_title,
            link_description=link_description,
            link_thumbnail=link_thumbnail_path,
            images=image_paths or [],
            image_alt_texts=image_alt_texts or [],
            document=document_path,
            document_title=document_title,
            escape=escape,
            confirm=confirm,
        )
        return result.to_dict()

    def li_repost_as_member(
        post_urn: str,
        text: str,
        visibility: Literal["PUBLIC", "CONNECTIONS"] = "PUBLIC",
        escape: bool = True,
        confirm: bool = False,
    ) -> dict:
        result = get_client().members.repost(post_urn, text, visibility, escape, confirm)
        return result.to_dict()

    def li_delete_member_post(post_urn: str, confirm: bool = False) -> dict:
        return get_client().members.delete_post(post_urn, confirm).to_dict()

    _add(
        server,
        li_get_member_urn,
        description=note + "The authenticated member's urn:li:person URN and where it came from.",
    )
    _add(
        server,
        li_create_member_post,
        write=True,
        description=note
        + "Publish a post on the member's own profile (not a page): text, plus at most one "
        "of a link (title, description, thumbnail image), one image, 2-20 images, or a "
        "document (PDF/PPT(X)/DOC(X), shown as a carousel). escape=True posts reserved "
        "characters such as # and @ literally." + files_note + WRITE_NOTE,
    )
    _add(
        server,
        li_repost_as_member,
        write=True,
        description=note
        + "Repost a post (e.g. a page's urn:li:share or urn:li:ugcPost) to the member's "
        "profile with their commentary." + WRITE_NOTE,
    )
    _add(
        server,
        li_delete_member_post,
        write=True,
        description=note
        + "PERMANENTLY delete one of the member's own posts by URN. Cannot be undone."
        + WRITE_NOTE,
    )


REGISTRARS = {
    "ads": register_ads,
    "reporting": register_reporting,
    "ad_library": register_ad_library,
    "leads": register_leads,
    "conversions": register_conversions,
    "audiences": register_audiences,
    "organizations": register_organizations,
    "events": register_events,
    "members": register_members,
}
