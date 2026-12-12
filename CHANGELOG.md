# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added
- Engagement (retargeting) audiences in `audiences`:
  `engagement_source_types` / `engagement_source_type` (MCP
  `li_list_engagement_sources`) read the live source types, triggers and
  look-back ranges; `create_engagement_segment` (`li_create_engagement_audience`)
  creates a DMP segment with the source type as `sourcePlatform`;
  `add_engagement_rules` (`li_add_engagement_rules`) batch-creates rules from
  campaigns (or the organization, for company pages); `engagement_rules`
  (`li_list_engagement_rules`) lists them. The dry run refuses an inactive type
  or trigger, a look-back outside the live range, campaigns from another
  account, and a trigger or window that differs from the segment's existing
  rules, and skips sources the segment already has. Website-visitor audiences
  (ad page sets) are not covered.
- `organizations` can run on its own app: `LINKEDIN_ORGANIZATIONS_CLIENT_ID`,
  `_CLIENT_SECRET`, `_REFRESH_TOKEN` (or `_ACCESS_TOKEN`) give page calls a
  separate token provider, transport and guard, because LinkedIn grants the
  Community Management API only to an app with no other product. Without them,
  one app serves every module as before.
- `linkedin-marketing-token --app organizations` mints that app's token.
- `ads.creatives.sponsor_post` (MCP `li_sponsor_post`) adds an existing page
  post (`urn:li:share` / `urn:li:ugcPost`) to a Sponsored Content campaign as a
  new ad: a dry run by default, refused for another account's campaign, an
  ended campaign, a non-Sponsored-Content campaign, or a post the campaign
  already runs. Checked live as a dry run against the real API.
- `organizations.find_posts` (MCP `li_find_organization_posts`) finds a page's
  post by words in its text among its recent posts.
- `members` module (experimental) for the self-serve **Share on LinkedIn**
  product (`w_member_social`): post on the authenticated member's own profile
  through the versioned `POST /rest/posts`, to `PUBLIC` or `CONNECTIONS`, with
  text, a link (title, description, uploaded thumbnail), one image, 2-20 images,
  or a PDF/PPT(X)/DOC(X) document; repost a post with commentary
  (`reshareContext`); delete the member's own post. Images and documents go
  through `initializeUpload` and a `PUT` to LinkedIn's `uploadUrl`, only on a
  confirmed, writable call. Files are checked first (type by extension and
  signature, document size, image count, alt-text length).
- `client.members.whoami()` finds the member's person URN from
  `LINKEDIN_MEMBER_URN`, `/v2/userinfo` (`openid profile`) or
  `/rest/adAccountUsers?q=authenticatedUser` (`r_ads`), and raises
  `MemberUrnNotResolvedError` naming each attempt when none works.
- MCP tools `li_get_member_urn`, `li_create_member_post`, `li_repost_as_member`
  and `li_delete_member_post` (38 tools with every module on).
- `linkedin-marketing-token --extra-scopes` adds scopes no module owns (for
  example `openid profile`) to the module presets.
- `Guard.require_writable` lets multi-step writes refuse read-only mode before
  their first request; `Request` can carry a binary body, an absolute base URL
  and unversioned headers.
- `WriteRefusedError` reasons `file_not_found`, `file_too_large`,
  `unsupported_file_type` and `untrusted_upload_url`.

### Changed
- The library now has one delete operation: a member deleting their own post,
  a dry run by default like every write.

### Fixed
- `sponsor_post` now sends `content.documentAd.reference` when the campaign's
  format is `SPONSORED_UPDATE_NATIVE_DOCUMENT`: LinkedIn rejects a document
  post sent as `content.reference`. Other formats keep `content.reference`.
- `sponsor_post` takes an optional `post_kind` (from the new
  `post_content_kind(raw_post)`) and refuses, in the dry run, a multi-image /
  poll / celebration post (`post_not_sponsorable`) or a post whose type the
  campaign's format doesn't take (`post_format_mismatch`). `li_sponsor_post`
  reads the post first when the `organizations` module is on and passes its
  kind, and its preview now includes `kind`. Live-checked 11 Dec 2026.
- `Creative.content_reference` reads `content.standardUpdateAd.reference` (and
  any other format's nested `reference`), where LinkedIn returns a sponsored
  post's URN; it was always `None` for those ads.
- The `organizations` module no longer asks for `r_organization_admin`, which
  the Community Management Development tier does not offer, so minting its
  token failed with `unauthorized_scope_error`.
- MCP: tool failures now reach the model with their message. The mcp SDK 2.x
  masks any exception that is not a `ToolError` as "Error executing tool
  <name>", which hid every `LinkedInError` (a 403 on `li_set_campaign_status`
  showed no reason at all). Library errors and argument `ValueError`s are now
  re-raised as `ToolError`, prefixed with the error class.
- `AuthError` keeps LinkedIn's own `message` and `serviceErrorCode`
  (`api_message`, `service_error_code`) and appends them to its text. When
  LinkedIn says the app is "not configured to access the related advertiser
  account(s)", the message explains that Development-tier apps must list the
  ad account under the Advertising API product before campaign writes work.

### Added
- Conversions: campaign association, without which LinkedIn attributes no
  conversions. `create_rule` takes `auto_association` (`ALL_CAMPAIGNS` or
  `OBJECTIVE_BASED`, sent as `?autoAssociationType=`) and `attribution_type`,
  and its dry run warns when no campaigns will be associated.
  `associate_campaigns` (`PUT /campaignConversions/(campaign:..,conversion:..)`,
  or one `BATCH_UPDATE` for several) checks every campaign belongs to the
  account, skips existing associations, and is a dry run by default.
  `campaign_conversions` reads existing associations (`q=campaigns`).
- Conversions: `create_rules` creates up to 100 rules in one `BATCH_CREATE`
  from `ConversionRuleSpec` values.
- Conversions: `rules(..., include_shared=True)` adds
  `conversionOwnershipTypes=List(OWNED,SHARED)`; `ConversionRule` gains
  `ownership_type` and `account_id`.
- Conversion events accept `lead` (a `urn:li:leadGenFormResponse:` URN, so Lead
  Gen Form leads match), `external_id`, `ip_address` (`PLAINTEXT_IP_ADDRESS`,
  IPv4 only) and `hash_names` (`hashedFirstName`/`hashedLastName`, 202609+).
  `userIds` is sent as `[]` when the member is identified only by those.
- `hash_name` helper and `CampaignNotInAccountError`.
- MCP tools `li_create_conversion_rules`, `li_list_campaign_conversions` and
  `li_associate_campaigns_to_conversion`; `li_create_conversion_rule` takes
  windows, attribution type and auto-association; `li_list_conversion_rules`
  takes `include_shared` (34 tools with every module on).

### Changed
- Conversion rules now always send `attributionType` (LinkedIn's default,
  `LAST_TOUCH_BY_CAMPAIGN`, unless you choose otherwise).
- Conversion rule input is validated against the docs before any request:
  attribution windows per rule type (180 and 365 days only for the long-cycle
  types), `MARKETING_QUALIFIED_LEAD`/`SALES_QUALIFIED_LEAD` only on
  LinkedIn-Version 202608 or later (`reason="version_too_old"`), and a non-blank
  name.

### Fixed
- Conversion rule types now match the Conversions API schema: added the
  missing types (for example `SCHEDULE`, `SUBSCRIBE`, `START_TRIAL`,
  `PHONE_CALL`) and removed the undocumented `APPLICATION_SUBMITTED` and
  `BOOKED_APPOINTMENT` (use `SUBMIT_APPLICATION` and `BOOK_APPOINTMENT`).
- `RateLimitError` no longer claims every 429 is a daily quota. It keeps what
  LinkedIn sent about the limit: `period` (parsed from the body or headers when
  present), `api_message`, `service_error_code`, the limit-related headers plus
  the `x-li-uuid` request id, and the body. The message, which is what an MCP
  client sees, is built from those values.
- The Ad Library search returns the ads already read when a 429 lands after the
  first page, with `stopped: "rate_limited"` and the limit details, instead of
  discarding them.

## [0.1.0] - 2026-10-31

### Added
- Typed Python client for the LinkedIn Marketing API (LinkedIn-Version 202610),
  organised as switchable modules: `ads`, `reporting`, `ad_library`
  (live-tested); `leads`, `conversions`, `audiences`, `organizations`, `events`
  (experimental).
- Refresh-token and access-token auth, Rest.li 2.0 encoding, cursor and offset
  paging with a page cap, one bounded `Retry-After` retry, and a typed error
  hierarchy.
- Safety layer: dry run by default, read-only mode on by default, ad account and
  organization allow-lists, a daily-budget cap, a JSONL audit log, and local
  SHA-256 hashing of emails. No delete or billing operations.
- Optional MCP server (`linkedin-marketing-mcp`, `[mcp]` extra) supporting MCP
  SDK 1.x and 2.x, with 31 tools.
- `linkedin-marketing-token` CLI with a localhost OAuth callback and per-module
  scope presets.
