"""A separate Community Management app, finding page posts, and sponsoring a post.

Covers the ``LINKEDIN_ORGANIZATIONS_*`` credentials (page calls on their own
token, every other call on the main one), ``organizations.find_posts``, the
nested ``content.standardUpdateAd.reference`` on creatives, the guarded
``ads.creatives.sponsor_post`` write, its MCP tools, and ``--app
organizations`` on the token minter.
"""

from __future__ import annotations

import json
from urllib.parse import parse_qs

import httpx
import pytest
from conftest import ACCOUNT_ID, CAMPAIGN_ID, ORG_ID, make_settings, route
from test_mcp_and_cli import call, tool_error_text, tool_names

from linkedin_marketing import LinkedInClient, Settings
from linkedin_marketing.config import TOKEN_URL
from linkedin_marketing.errors import ConfigError, WriteRefusedError
from linkedin_marketing.mcp.server import build_server
from linkedin_marketing.mint_token import _modules, _parse_args, _scopes, main
from linkedin_marketing.models import Creative
from linkedin_marketing.resources.ads import post_content_kind

POST_URN = "urn:li:share:7536171210544664576"
UGC_URN = "urn:li:ugcPost:7536131600414281729"
CAMPAIGN_PATH = f"/adAccounts/{ACCOUNT_ID}/adCampaigns/{CAMPAIGN_ID}"
CREATIVES_PATH = f"/adAccounts/{ACCOUNT_ID}/creatives"
ORG_APP = {
    "organizations_client_id": "org-client-id",
    "organizations_client_secret": "org-client-secret",
    "organizations_refresh_token": "org-refresh-token",
}


def campaign_body(**overrides) -> dict:
    body = {
        "id": CAMPAIGN_ID,
        "name": "Engagement",
        "status": "ACTIVE",
        "type": "SPONSORED_UPDATES",
        "account": f"urn:li:sponsoredAccount:{ACCOUNT_ID}",
        "dailyBudget": {"amount": "10", "currencyCode": "GBP"},
    }
    body.update(overrides)
    return body


def existing_creative(reference: str) -> dict:
    return {
        "id": "urn:li:sponsoredCreative:1664154714",
        "campaign": f"urn:li:sponsoredCampaign:{CAMPAIGN_ID}",
        "intendedStatus": "ACTIVE",
        "content": {
            "standardUpdateAd": {
                "contentAuthor": f"urn:li:organization:{ORG_ID}",
                "reference": reference,
            }
        },
    }


def mock_campaign_and_creatives(api, campaign: dict, creatives: list[dict]):
    route(api, "GET", CAMPAIGN_PATH, json=campaign)
    return route(api, "GET", CREATIVES_PATH, json={"elements": creatives, "metadata": {}})


def image_post(urn: str, content: dict | None = None) -> dict:
    """A page post as the Posts API returns it; single image unless ``content`` says otherwise."""
    return {
        "id": urn,
        "author": f"urn:li:organization:{ORG_ID}",
        "commentary": "A tip.",
        "content": content if content is not None else {"media": {"id": "urn:li:image:C4E1"}},
    }


DOCUMENT_CONTENT = {"media": {"id": "urn:li:document:D4E1", "title": "A tip"}}
MULTI_IMAGE_CONTENT = {
    "multiImage": {"images": [{"id": "urn:li:image:A"}, {"id": "urn:li:image:B"}]}
}


def token_per_app(request: httpx.Request) -> httpx.Response:
    """Hand each app its own access token, keyed on the client id it sent."""
    client_id = parse_qs(request.content.decode())["client_id"][0]
    return httpx.Response(200, json={"access_token": f"token-for-{client_id}", "expires_in": 3600})


class TestOrganizationsAppSettings:
    def test_one_app_by_default(self, settings):
        assert not settings.has_organizations_app
        assert settings.for_organizations() is settings

    def test_swaps_only_credentials(self, tmp_path):
        settings = make_settings(tmp_path, **ORG_APP)
        organizations = settings.for_organizations()
        assert organizations.client_id == "org-client-id"
        assert organizations.refresh_token == "org-refresh-token"
        assert organizations.allowed_organization_ids == settings.allowed_organization_ids
        assert organizations.read_only == settings.read_only
        assert organizations.audit_log_path == settings.audit_log_path

    def test_missing_names_the_organizations_variables(self, tmp_path):
        settings = make_settings(tmp_path, organizations_client_id="org-client-id")
        missing = settings.for_organizations().missing_credentials()
        assert missing == [
            "LINKEDIN_ORGANIZATIONS_CLIENT_SECRET",
            "LINKEDIN_ORGANIZATIONS_REFRESH_TOKEN",
        ]

    def test_from_env(self):
        settings = Settings.from_env(
            {
                "LINKEDIN_ORGANIZATIONS_CLIENT_ID": " org-client-id ",
                "LINKEDIN_ORGANIZATIONS_CLIENT_SECRET": "org-client-secret",
                "LINKEDIN_ORGANIZATIONS_REFRESH_TOKEN": "org-refresh-token",
            }
        )
        assert settings.has_organizations_app
        assert settings.organizations_client_id == "org-client-id"

    def test_secrets_stay_out_of_repr(self, tmp_path):
        text = repr(make_settings(tmp_path, **ORG_APP))
        assert "org-client-secret" not in text
        assert "org-refresh-token" not in text

    def test_unconfigured_org_app_explains_itself(self, tmp_path, api):
        settings = make_settings(tmp_path, organizations_client_id="org-client-id")
        expected = pytest.raises(ConfigError, match="LINKEDIN_ORGANIZATIONS_CLIENT_SECRET")
        with LinkedInClient(settings, httpx.Client()) as client, expected:
            client.organizations.posts(ORG_ID)


class TestTokensPerApp:
    def test_page_calls_use_the_organizations_token(self, tmp_path, api):
        api.post(TOKEN_URL).mock(side_effect=token_per_app)
        posts = route(api, "GET", "/posts", json={"elements": []})
        accounts = route(api, "GET", f"/adAccounts/{ACCOUNT_ID}", json={"id": ACCOUNT_ID})
        settings = make_settings(tmp_path, **ORG_APP)
        with LinkedInClient(settings, httpx.Client()) as client:
            client.organizations.posts(ORG_ID)
            client.ads.accounts.get(ACCOUNT_ID)
        page_auth = posts.calls.last.request.headers["Authorization"]
        ads_auth = accounts.calls.last.request.headers["Authorization"]
        assert page_auth == "Bearer token-for-org-client-id"
        assert ads_auth == "Bearer token-for-fake-client-id"

    def test_page_post_write_goes_out_on_the_organizations_token(self, tmp_path, api):
        api.post(TOKEN_URL).mock(side_effect=token_per_app)
        create = route(api, "POST", "/posts", status=201, headers={"x-restli-id": POST_URN})
        settings = make_settings(tmp_path, **ORG_APP)
        with LinkedInClient(settings, httpx.Client()) as client:
            result = client.organizations.create_post(ORG_ID, "Hello", confirm=True)
        assert result.created_id == POST_URN
        auth = create.calls.last.request.headers["Authorization"]
        assert auth == "Bearer token-for-org-client-id"


class TestFindPosts:
    def test_matches_text_ignoring_case_and_spacing(self, client, api):
        route(
            api,
            "GET",
            "/posts",
            json={
                "elements": [
                    {"id": POST_URN, "commentary": "Enterprise software is\nbroken."},
                    {"id": UGC_URN, "commentary": "Spend hours copying figures"},
                ],
                "paging": {"total": 2},
            },
        )
        found = client.organizations.find_posts(ORG_ID, "SOFTWARE is broken")
        assert [post.id for post in found] == [POST_URN]

    def test_blank_returns_newest(self, client, api):
        rows = [{"id": f"urn:li:share:{n}", "commentary": "x"} for n in range(5)]
        route(api, "GET", "/posts", json={"elements": rows, "paging": {"total": 5}})
        assert len(client.organizations.find_posts(ORG_ID, "", limit=3)) == 3


class TestCreativeReference:
    def test_reads_sponsored_post_reference(self):
        assert Creative.from_api(existing_creative(POST_URN)).content_reference == POST_URN

    def test_reads_top_level_reference(self):
        raw = {"id": "urn:li:sponsoredCreative:1", "content": {"reference": UGC_URN}}
        assert Creative.from_api(raw).content_reference == UGC_URN

    def test_no_reference(self):
        raw = {"id": "urn:li:sponsoredCreative:1", "content": {"textAd": {"headline": "Hi"}}}
        assert Creative.from_api(raw).content_reference is None


class TestSponsorPost:
    def test_dry_run_shows_exact_request(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(), [])
        create = route(api, "POST", CREATIVES_PATH, status=201)
        result = client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        assert result.dry_run is True
        assert not create.called
        assert result.request["method"] == "POST"
        assert result.request["json"] == {
            "campaign": f"urn:li:sponsoredCampaign:{CAMPAIGN_ID}",
            "content": {"reference": POST_URN},
            "intendedStatus": "ACTIVE",
        }
        assert result.summary["daily_budget"] == "10.00 GBP"
        assert "spending" in result.warning

    def test_confirmed_creates_and_audits(self, client, api, settings):
        mock_campaign_and_creatives(api, campaign_body(), [])
        create = route(
            api,
            "POST",
            CREATIVES_PATH,
            status=201,
            headers={"x-restli-id": "urn:li:sponsoredCreative:42"},
        )
        result = client.ads.creatives.sponsor_post(
            ACCOUNT_ID, CAMPAIGN_ID, UGC_URN, "PAUSED", name="Tip 3", confirm=True
        )
        assert result.result == "applied"
        assert result.created_id == "urn:li:sponsoredCreative:42"
        sent = json.loads(create.calls.last.request.content)
        assert sent["intendedStatus"] == "PAUSED"
        assert sent["name"] == "Tip 3"
        audit = [json.loads(line) for line in settings.audit_log_path.read_text().splitlines()]
        assert [row["event"] for row in audit] == [
            "linkedin.write.attempted",
            "linkedin.write.succeeded",
        ]
        assert audit[0]["post_urn"] == UGC_URN

    def test_refuses_a_post_already_in_the_campaign(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(), [existing_creative(POST_URN)])
        with pytest.raises(WriteRefusedError) as refused:
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        assert refused.value.reason == "already_sponsored"
        assert refused.value.context["creative_id"] == "1664154714"

    def test_duplicate_check_looks_only_at_this_campaign(self, client, api):
        finder = mock_campaign_and_creatives(api, campaign_body(), [])
        client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        query = finder.calls.last.request.url.query.decode()
        assert f"urn%3Ali%3AsponsoredCampaign%3A{CAMPAIGN_ID}" in query

    @pytest.mark.parametrize(
        ("campaign", "detail"),
        [
            (campaign_body(status="COMPLETED"), "status is COMPLETED"),
            (campaign_body(status="ARCHIVED"), "status is ARCHIVED"),
            (campaign_body(type="TEXT_AD"), "type is TEXT_AD"),
        ],
    )
    def test_refuses_campaigns_that_cannot_take_the_post(self, client, api, campaign, detail):
        mock_campaign_and_creatives(api, campaign, [])
        with pytest.raises(WriteRefusedError, match=detail) as refused:
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        assert refused.value.reason == "campaign_not_sponsorable"

    def test_refuses_campaign_in_another_account(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(account="urn:li:sponsoredAccount:555"), [])
        with pytest.raises(WriteRefusedError) as refused:
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        assert refused.value.reason == "not_in_account"

    @pytest.mark.parametrize(
        "bad_urn", ["7536171210544664576", "urn:li:activity:1", "urn:li:share:abc", ""]
    )
    def test_refuses_malformed_post_urn_before_any_request(self, client, api, bad_urn):
        campaign = route(api, "GET", CAMPAIGN_PATH, json=campaign_body())
        with pytest.raises(WriteRefusedError) as refused:
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, bad_urn)
        assert refused.value.reason == "invalid_input"
        assert not campaign.called

    def test_read_only_refuses_confirmed_write(self, tmp_path, api):
        mock_campaign_and_creatives(api, campaign_body(), [])
        create = route(api, "POST", CREATIVES_PATH, status=201)
        settings = make_settings(tmp_path, read_only=True)
        with (
            LinkedInClient(settings, httpx.Client()) as client,
            pytest.raises(WriteRefusedError) as refused,
        ):
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN, confirm=True)
        assert refused.value.reason == "read_only_mode"
        assert not create.called


class TestMcpTools:
    def test_registered(self, tmp_path):
        names = tool_names(build_server(make_settings(tmp_path), lambda: None))
        assert {"li_sponsor_post", "li_find_organization_posts"} <= names

    def test_sponsor_tool_dry_runs_with_post_preview(self, tmp_path, api):
        mock_campaign_and_creatives(api, campaign_body(), [])
        create = route(api, "POST", CREATIVES_PATH, status=201)
        route(
            api,
            "GET",
            "/posts/urn%3Ali%3Ashare%3A7536171210544664576",
            json={
                "id": POST_URN,
                "author": f"urn:li:organization:{ORG_ID}",
                "commentary": "Enterprise software is broken.",
            },
        )
        settings = make_settings(tmp_path)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        payload = call(
            server, "li_sponsor_post", {"campaign_id": CAMPAIGN_ID, "post_urn": POST_URN}
        )
        assert payload["dry_run"] is True
        assert payload["post"]["text_start"] == "Enterprise software is broken."
        assert not create.called

    def test_sponsor_refusal_reaches_the_model(self, tmp_path, api):
        mock_campaign_and_creatives(api, campaign_body(), [existing_creative(POST_URN)])
        route(api, "GET", "/posts/", json=image_post(POST_URN))
        settings = make_settings(tmp_path)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        text = tool_error_text(
            server, "li_sponsor_post", {"campaign_id": CAMPAIGN_ID, "post_urn": POST_URN}
        )
        assert "already creative 1664154714" in text

    def test_find_tool_returns_post_urns(self, tmp_path, api):
        route(
            api,
            "GET",
            "/posts",
            json={
                "elements": [{"id": UGC_URN, "commentary": "Spend hours copying figures"}],
                "paging": {"total": 1},
            },
        )
        settings = make_settings(tmp_path)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        payload = call(server, "li_find_organization_posts", {"contains": "copying"})
        assert UGC_URN in json.dumps(payload)


class TestMintForOrganizationsApp:
    def test_defaults_to_organizations_scopes(self):
        args = _parse_args(["--app", "organizations"])
        assert _modules(args) == "organizations"
        assert _scopes(args) == [
            "r_organization_social",
            "w_organization_social",
            "rw_organization_admin",
        ]

    def test_main_app_keeps_its_defaults(self, monkeypatch):
        monkeypatch.delenv("LINKEDIN_MODULES", raising=False)
        assert _modules(_parse_args([])) == "ads,reporting,ad_library"

    def test_needs_the_organizations_app_credentials(self, monkeypatch, capsys):
        monkeypatch.setenv("LINKEDIN_CLIENT_ID", "main-id")
        monkeypatch.setenv("LINKEDIN_CLIENT_SECRET", "main-secret")
        monkeypatch.delenv("LINKEDIN_ORGANIZATIONS_CLIENT_ID", raising=False)
        monkeypatch.delenv("LINKEDIN_ORGANIZATIONS_CLIENT_SECRET", raising=False)
        assert main(["--app", "organizations", "--no-browser", "--paste"]) == 1
        assert "LINKEDIN_ORGANIZATIONS_CLIENT_ID" in capsys.readouterr().err


class TestPostKinds:
    @pytest.mark.parametrize(
        ("content", "kind"),
        [
            (DOCUMENT_CONTENT, "document"),
            (MULTI_IMAGE_CONTENT, "multi_image"),
            ({"media": {"id": "urn:li:image:C4E1"}}, "image"),
            ({"media": {"id": "urn:li:video:C4E1"}}, "video"),
            ({"article": {"source": "https://example.com"}}, "article"),
            ({"poll": {"question": "?"}}, "poll"),
            ({}, "text"),
        ],
    )
    def test_post_content_kind(self, content, kind):
        assert post_content_kind({"content": content}) == kind


class TestSponsorByFormat:
    def test_document_campaign_nests_reference_under_document_ad(self, client, api):
        mock_campaign_and_creatives(
            api, campaign_body(format="SPONSORED_UPDATE_NATIVE_DOCUMENT"), []
        )
        result = client.ads.creatives.sponsor_post(
            ACCOUNT_ID, CAMPAIGN_ID, UGC_URN, post_kind="document"
        )
        assert result.request["json"]["content"] == {"documentAd": {"reference": UGC_URN}}
        assert result.summary["campaign_format"] == "SPONSORED_UPDATE_NATIVE_DOCUMENT"

    def test_image_campaign_keeps_plain_reference(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(format="STANDARD_UPDATE"), [])
        result = client.ads.creatives.sponsor_post(
            ACCOUNT_ID, CAMPAIGN_ID, POST_URN, post_kind="image"
        )
        assert result.request["json"]["content"] == {"reference": POST_URN}

    def test_multi_image_post_refused_before_any_write(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(format="STANDARD_UPDATE"), [])
        create = route(api, "POST", CREATIVES_PATH, status=201)
        with pytest.raises(WriteRefusedError) as refused:
            client.ads.creatives.sponsor_post(
                ACCOUNT_ID, CAMPAIGN_ID, UGC_URN, post_kind="multi_image", confirm=True
            )
        assert refused.value.reason == "post_not_sponsorable"
        assert not create.called

    @pytest.mark.parametrize(
        ("campaign_format", "post_kind"),
        [
            ("STANDARD_UPDATE", "document"),
            ("SPONSORED_UPDATE_NATIVE_DOCUMENT", "image"),
            ("SINGLE_VIDEO", "image"),
        ],
    )
    def test_format_mismatch_refused(self, client, api, campaign_format, post_kind):
        mock_campaign_and_creatives(api, campaign_body(format=campaign_format), [])
        with pytest.raises(WriteRefusedError) as refused:
            client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, UGC_URN, post_kind=post_kind)
        assert refused.value.reason == "post_format_mismatch"
        assert refused.value.context["campaign_format"] == campaign_format

    def test_unknown_kind_is_left_to_linkedin(self, client, api):
        mock_campaign_and_creatives(api, campaign_body(format="STANDARD_UPDATE"), [])
        result = client.ads.creatives.sponsor_post(ACCOUNT_ID, CAMPAIGN_ID, POST_URN)
        assert result.dry_run is True

    def test_mcp_tool_reads_the_post_and_refuses_a_document_into_an_image_campaign(
        self, tmp_path, api
    ):
        mock_campaign_and_creatives(api, campaign_body(format="STANDARD_UPDATE"), [])
        route(api, "GET", "/posts/", json=image_post(UGC_URN, DOCUMENT_CONTENT))
        settings = make_settings(tmp_path)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        text = tool_error_text(
            server, "li_sponsor_post", {"campaign_id": CAMPAIGN_ID, "post_urn": UGC_URN}
        )
        assert "takes image / article / text posts (this post is: document)" in text

    def test_mcp_tool_sends_document_shape_for_a_document_campaign(self, tmp_path, api):
        mock_campaign_and_creatives(
            api, campaign_body(format="SPONSORED_UPDATE_NATIVE_DOCUMENT"), []
        )
        route(api, "GET", "/posts/", json=image_post(UGC_URN, DOCUMENT_CONTENT))
        settings = make_settings(tmp_path)
        client = LinkedInClient(settings, httpx.Client())
        server = build_server(settings, lambda: client)
        payload = call(server, "li_sponsor_post", {"campaign_id": CAMPAIGN_ID, "post_urn": UGC_URN})
        assert payload["request"]["json"]["content"] == {"documentAd": {"reference": UGC_URN}}
        assert payload["post"]["kind"] == "document"
