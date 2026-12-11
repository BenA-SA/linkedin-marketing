# 0002. Run `organizations` on its own app, and allow one creative write: sponsoring an existing post

- **Status:** Proposed
- **Date:** 2026-12-11
- **Deciders:** Ben Atkinson
- **Feature / area:** organizations + ads creatives (sponsoring page posts)
- **Builds on:** none — first ADR for organizations and for creative writes
- **Supersedes / Superseded by:** none

## What problem were we trying to solve?

We wanted to put a company-page post into an existing ad set from code: find
the post, then add it to the campaign as a new ad, as a repeatable "sponsor
post X into ad set Y" step.

Two things stood in the way.

1. **Finding the post needs Community Management, and LinkedIn puts that on
   its own app.** Listing a page's posts (`GET /rest/posts?q=author`) needs
   `r_organization_social`, which only the Community Management API grants.
   On an app that already has the Advertising API, Lead Sync, Conversions and
   Matched Audiences, the "Request access" button for Community Management is
   disabled: LinkedIn wants it on an app with no other product. The library
   took one credential set for every module, so the `organizations` module
   could not be used next to `ads` at all.
2. **The library refused every creative write on purpose.** Creating
   creatives was excluded because a mistake there spends money on a live
   audience.

Two bugs showed up along the way: `Creative.content_reference` was always
`None` for sponsored posts, and the `organizations` module asked for
`r_organization_admin`, a scope the Development tier does not offer, so
`linkedin-marketing-token --modules organizations` could not mint a token.

## What did we try?

### Attempt 1 — Copy the post URN from the page by hand (❌ failed in practice)

The interim workflow: open the company page in a browser, copy the post's
`urn:li:share:` id, and send the create-creative request with a hand-rolled
`client.transport.send`. It worked, but every sponsored post meant browser
work and a write that bypassed the guard: no dry run, no duplicate check, no
audit line.

### Attempt 2 — One token with every scope (❌ rejected up front)

Minting one consent that includes the Community Management scopes is not
possible on the main app, because LinkedIn will not grant the product there.
Even on one app, a consent with a different scope set revokes the app's older
tokens, so bolting page scopes onto the ads token would risk the lead sync and
Conversions API that run on it.

### Attempt 3 — A second client object per app (❌ rejected)

Callers could build two `LinkedInClient`s, one per app. That pushes the
routing onto every caller and onto the MCP server, which builds a single
client from the environment. The MCP would need two servers to show page and
ads tools together.

### Attempt 4 — Per-module credentials inside one client (✅ chosen)

`LINKEDIN_ORGANIZATIONS_CLIENT_ID` / `_CLIENT_SECRET` / `_REFRESH_TOKEN` (or
`_ACCESS_TOKEN`) are optional. When any is set,
`LinkedInClient` builds a second `TokenProvider`, `Transport` and `Guard` for
the `organizations` resource only, from `Settings.for_organizations()`. That
method swaps the credentials and nothing else, so allow-lists, read-only mode,
paging and the audit log stay shared. The guard is separate because it sends
confirmed writes through its own transport, and a page post must go out on
the page token. With none of the variables set, one app serves every module
exactly as before. Missing-credential errors name the prefixed variables.
`linkedin-marketing-token --app organizations` mints that app's token.

### Attempt 5 — Sponsoring: a narrow creative write (✅ chosen)

`ads.creatives.sponsor_post(account_id, campaign_id, post_urn)` sends
`POST /rest/adAccounts/{id}/creatives` with
`{"campaign": ..., "content": {"reference": post_urn}, "intendedStatus": ...}`.
It only references a post that is already published, so it cannot invent ad
copy, targeting or budget, and the campaign's own budget caps the spend. It
goes through the guard (dry run by default, read-only refusal, audit log) and
is refused before any write when:

- the post URN is not a `urn:li:share` or `urn:li:ugcPost`;
- the campaign is in another account;
- the campaign is not ACTIVE, PAUSED or DRAFT;
- the campaign is not Sponsored Content (`SPONSORED_UPDATES`);
- the campaign already has a live creative referencing the post. LinkedIn
  would accept the duplicate, so it is refused here.

Creating creatives with new content stays excluded.

## What did we land on, and why?

Per-module credentials (Attempt 4) plus the narrow sponsoring write
(Attempt 5), with `organizations.find_posts` to find a post by its text. The
deciding reason is that the caller and the MCP server keep one client and one
set of tools, while each request still goes out on the token LinkedIn
requires. The write is narrow enough that "add this published post to this
ad set" stays a reviewable, audited, duplicate-safe action.

Checked against the live API on 11 Dec 2026, on a Development-tier Community
Management app plus the existing ads app: `administered`, `posts`,
`find_posts`, the nested creative reference, the duplicate refusal and the
sponsor dry run all behaved as described. The confirmed create had not been
sent yet when this was written.

```mermaid
flowchart TD
    A["<b>find_posts(org, text)</b><br/>fn: resources/organizations.py · Organizations.find_posts<br/>token: LINKEDIN_ORGANIZATIONS_* app"]
    A -->|post URN| B["<b>sponsor_post(account, campaign, urn)</b><br/>fn: resources/ads.py · Creatives.sponsor_post<br/>token: LINKEDIN_CLIENT_* app"]
    B --> C{"campaign in account?<br/>ACTIVE/PAUSED/DRAFT?<br/>SPONSORED_UPDATES?<br/>post not already in it?"}
    C -->|no| R["WriteRefusedError<br/>(nothing sent)"]
    C -->|yes| D{"confirm=True and<br/>not read-only?"}
    D -->|no| E["dry run: exact request returned"]
    D -->|yes| F["POST /adAccounts/{id}/creatives<br/>audit: attempted → succeeded/failed<br/>created_id = new creative URN"]
```

## What does this cost us?

- **The library now creates ads.** A confirmed `sponsor_post` with an ACTIVE
  creative in an ACTIVE campaign starts spending that campaign's budget once
  LinkedIn approves the ad. The dry-run summary shows the campaign status and
  daily budget, and the warning says so. Callers who want no spend can pass
  `intended_status="PAUSED"`.
- **Two tokens to look after.** The page app's refresh token expires on its
  own yearly cycle, separate from the ads token. Rotating one never revokes
  the other, which is the point, but both need a reminder.
- `Post.is_sponsored` only reflects `adContext`, which marks posts created as
  ads. An organic post already running in a campaign still reads `false`, so
  the duplicate check uses the campaign's creatives, not this flag.
- `find_posts` scans recent posts client-side (LinkedIn has no text search on
  posts), so very old posts need a larger `scan`.
- Follow-up: once a confirmed `sponsor_post` has run against the live API,
  note it in the CHANGELOG. Promote `organizations` to live-tested once its
  statistics endpoints have been checked too.
