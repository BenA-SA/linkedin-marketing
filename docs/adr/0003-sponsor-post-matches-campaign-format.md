# 0003. `sponsor_post` shapes the creative by campaign format and checks the post type in the dry run

- **Status:** Proposed
- **Date:** 2026-12-11
- **Deciders:** Ben Atkinson
- **Feature / area:** organizations + ads creatives (sponsoring page posts)
- **Builds on:** ADR-0002
- **Supersedes / Superseded by:** none

## What problem were we trying to solve?

The first real uses of `sponsor_post` (11 Dec 2026) failed three ways, each one only
on the confirmed call, after a clean dry run:

1. A **multi-image** page post: `UNSUPPORTED_CREATIVE_CONTENT_TYPE`. LinkedIn can't
   sponsor or boost multi-image posts at all.
2. A **document** post into a single-image campaign: `/Creative/type cannot be set to
   SPONSORED_UPDATE_NATIVE_DOCUMENT if /Campaign/format is set to STANDARD_UPDATE`.
   Each campaign is locked to one format.
3. Reading LinkedIn's Document Ads docs showed a third problem: a document creative
   references its post as `content.documentAd.reference`, not `content.reference`. So
   even in a document campaign, ADR-0002's request shape would be refused.

## What did we try?

### Attempt 1 — Leave it to LinkedIn's errors (❌ failed in practice)

The confirmed call does fail cleanly and nothing is spent. But the dry run is meant
to show what will happen: approving a "clean" dry run and then getting an error
wastes the approval and hides the real problem until the last step.

### Attempt 2 — Always send `documentAd` for `urn:li:ugcPost` (❌ rejected up front)

The URN type says nothing about the content: image and multi-image posts are
`ugcPost` too.

### Attempt 3 — Shape by campaign format; check the post type when known (✅ chosen)

- The campaign (already fetched for the account and status checks) carries `format`.
  `SPONSORED_UPDATE_NATIVE_DOCUMENT` gets `{"documentAd": {"reference": …}}`; every
  other format keeps `{"reference": …}`.
- `post_content_kind(raw_post)` names a post's content: document / multi_image /
  image / video / article / carousel / poll / celebration / text. A single `media`
  entry is told apart by its URN prefix.
- `sponsor_post(…, post_kind=…)` refuses multi-image, poll and celebration posts
  (`post_not_sponsorable`), and a kind the campaign's format doesn't take
  (`post_format_mismatch`), before any write. Unknown kinds or formats pass through to
  LinkedIn, so no valid combination is blocked by an incomplete table.
- `li_sponsor_post` reads the post first when `organizations` is on (the post read
  needs the page app's token, ADR-0002) and passes its kind, so MCP users get the
  check without doing anything.

## What did we land on, and why?

Attempt 3. Getting the format right makes document posts sponsorable at all. The
kind check turns today's three confirm-time failures into dry-run refusals that say
what to do instead. Live-checked on 11 Dec 2026: the Mermaid document into the
image campaign and the pinned image post into the new document campaign were both
refused as `post_format_mismatch`, and the Mermaid document already in the document
campaign as `already_sponsored`.

## What does this cost us?

- The kind check needs the post read, i.e. the `organizations` module and its app.
  Without it, the library still sends the right shape for the campaign's format but
  can't catch a mismatch before LinkedIn does.
- `CAMPAIGN_FORMAT_POST_KINDS` is our reading of LinkedIn's rules (image/article/text →
  `STANDARD_UPDATE`, document → native document, video → `SINGLE_VIDEO`, carousel →
  `CAROUSEL`). If LinkedIn widens a format, a valid post could be refused until the
  table is updated. The refusal message names the campaign format so it's easy to
  spot.
