# Extraction sample: findings

A hand check of single-filing extractions (`obr extract --filing`) before any batch run. Each filing is compared against its cached text (`cache/text/<accession>.txt`) and the EDGAR document. The four checks only confirm that quotes are verbatim; this log records what they can't catch. Findings feed the eval set (Plan 5) and the review CLI (Plan 3, `docs/plans/2026-11-24-review-and-publication.md`).

Prompt version 1 (version 2 from 2026-11-23, marked in the table; version 3 and schema version 2 from 2026-11-24, which add `share_capital_authority`; version 4 and schema version 3 later the same day, for F23 and F24), schema version as of BR-15 Plan 2, model `claude-opus-5-5`, effort `high`. The v1 rows were deleted from the local database before the v2 re-runs; this log is their record.

## Runs

| Filing | Accession | Stage | Input tokens | Output tokens | Time | Items | Result |
|---|---|---|---|---|---|---|---|
| AAPL 2026 | `0001308179-26-000008` | checked | 104,301 | 4,652 | 34 s | 5 | Facts correct; F1 |
| XOM 2026 | `0001193125-26-147614` | checked | 288,282 | 8,683 | 75 s | 6 | Facts correct; F2–F7 |
| GOOGL 2026 | `0001308179-26-000342` | in_review | 142,235 | 17,348 | 120 s | 14 | Facts correct; sent to review only by F8; F9–F11 |
| AAPL 2026 (prompt v2) | `0001308179-26-000008` | checked | 98,106 | 6,946 | 52 s | 5 | Facts correct; F2 and F9 rules applied. See below |
| XOM 2026 (prompt v2) | `0001193125-26-147614` | checked | 282,722 | 8,764 | 68 s | 6 | Facts correct; F2, F3 fixed; F12–F14 |
| GOOGL 2026 (prompt v2) | `0001308179-26-000342` | in_review | 133,322 | 21,003 | 175 s | 14 | Facts correct; F8 fixed; sent to review by F15; F16 |
| JPM 2026 (prompt v2) | `0000019617-26-000096` | checked | 125,379 | 8,688 | 68 s | 7 | Facts correct; F17. See below |
| ACN 2026 (prompt v2) | `0001308179-25-000651` | checked | 126,776 | 5,166 | 37 s | 7 | Facts correct; F18–F20. See below |
| ACN 2026 (prompt v3) | `0001308179-25-000651` | checked | 126,941 | 5,167 | 41 s | 7 | F20 fixed; otherwise as v2. See below |
| MSFT 2025 (prompt v2) | `0001193125-25-245150` | out_of_scope | 143,630 | 10,529 | 80 s | 10 (not stored) | Correct: meeting 2025-12-05, before any index membership; F21 |

Not run: NOW `0001373715-25-000312` (possibly a special meeting **(verify)**).

## Findings

| # | Filing | Area | Severity | Finding |
|---|---|---|---|---|
| F1 | AAPL | Vote standard | Medium | Compound standard stored as one part. See below |
| F2 | XOM | Titles (neutrality) | High | Company-written headings for shareholder proposals are edited silently, with no rule. Rule set in prompt v2. See below |
| F3 | XOM | Text conversion | Medium | Page headers and footers split sentences, so quotes can't span them. Fixed (`b2c4612`). See below |
| F4 | XOM | Meeting | Low | `shares_outstanding` is null; the filing gives a count as of a date other than the record date |
| F5 | XOM | Quotes | Low | Item 1's `source_quote` doesn't name the nominees, so the 12 nominee names have no quote behind them |
| F6 | XOM | Category | Low | Item 4 (Texas redomiciliation, by merger) is `other`; no category fits a reincorporation |
| F7 | XOM | Cost | Info | 2.8× Apple's input tokens. The proxy includes the full merger agreement and Texas charter as annexes |
| F8 | GOOGL | Regex pass | High | "Proposal Number 1" isn't matched, so the regex pass found 0 candidates. The count check failed on a correct extraction, and the model got no candidate hint. Fixed, and a scan found 10 more filings with other causes; after the conversion fix, 6 remain, all with unlabeled items. See below |
| F9 | GOOGL | Texts (neutrality) | High | Two summaries state a proponent's framing in our own voice. Rule set in prompt v2. See below |
| F10 | GOOGL | Vote standard | Low | The standard is a majority of *voting power* (Class B carries 10 votes per share); `vote_base = shares_present` loses that |
| F11 | GOOGL | Co-filers | Low | Items 11 and 12 say other co-filers exist but aren't named. `co_filers` is empty, which follows the spec, but the fact that there are co-filers is lost |
| F12 | XOM v2 | Arguments (neutrality) | Medium | The two sides' claims are reported at different levels of detail. Declined: no prompt rule. See below |
| F13 | XOM v2 | Quotes | Low | `recommendation_quote` picked the board's framed sentence ("For the 17th time, the Board recommends a vote AGAINST this proposal.") when a plain one exists |
| F14 | XOM v2 | Quotes | Low | Items 2–6 share one vote-standard sentence, and the 40-word cap makes the quote start mid-sentence ("and the shareholder proposals require…"), so it doesn't name the item it covers |
| F15 | GOOGL v2 | Consistency check | Medium | Fixed: the check now needs a lead filer **or** a representative. It required a lead filer on every shareholder proposal, but item 6's filing names only the representative ("Inspire Investing, LLC, on behalf of its client"). The model correctly left `lead_filer` empty, so the check sent a correct extraction to review. v1 had listed the representative as the lead filer, which was wrong |
| F16 | GOOGL v2 | Arguments (accuracy) | Low | Item 7's proponent argument says "98% of unaffiliated Class A votes"; the filing says "Outside shareholders overwhelmingly support this proposal, with 98% backing in 2025". "Class A" is not in the filing. Arguments aren't quote-checked; review catches this |
| F17 | JPM v2 | Arguments (accuracy) | Low | Item 5's proponent argument softens two of the proponent's claims. "Instances of apparent fraud in secured lending" became "collateral irregularities in secured lending". "A former executive who was convicted of defrauding JPM" in the Frank acquisition became "an acquisition-related fraud conviction", which drops that JPM was the one defrauded. Same kind of drift as the board's softened wording in GOOGL v1. Left to review, like F16 |
| F18 | ACN v2 | Meeting | Low | `shares_outstanding` is null, but the filing states the record-date count: "660,352,923 Class A ordinary shares outstanding (which includes 44,997,383 shares held by Accenture) and 302,358 Class X ordinary shares outstanding". Treasury shares can't vote, so the voting count is 615,355,540 Class A plus 302,358 Class X, 615,657,898 in all. One integer field can't hold two classes and a treasury carve-out; null is the safe answer, but the fact is lost. Same field as F4 |
| F19 | ACN v2 | Effect | Low | Item 4 bundles a non-binding auditor ratification with a binding authorization to set the auditor's pay. `effect = advisory` describes only the first part. The summary states both. Same shape as F1: one structured field for a two-part item |
| F20 | ACN v2 | Category | Medium | Fixed in prompt v3 and schema v2: new category `share_capital_authority` (`binding`). Items 5–7 (authority to issue shares, opt-out of pre-emption rights, treasury re-allotment price range) are `other`. These are routine yearly items for every Irish-incorporated company, and many S&P 500 companies are Irish plcs **(verify the count)**, so `other` would fill with them. Needs a schema decision: a `share_capital_authority` category, or accept `other`. Related to F6 |
| F21 | MSFT 2025 v2 | Cost | Info | Scope is decided after a full extraction, so an out-of-scope filing costs as much as an in-scope one ($0.79 here). Four more queued proxies are for 2025 meetings, before the S&P 100 memberships start (2026-01-01). Their cached texts give the dates: SNDK `0001628280-25-044481` (2025-11-18), CSCO `0000858877-25-000150` (2025-12-16), PANW `0001308179-25-000624` (2025-12-09), and NOW `0001373715-25-000312` (2025-12-05). Together about $1.50 batched |
| F22 | Batch v3 | Missing items | High | Not repeatable: direct re-runs on 2026-11-24 returned all 7 GE items and all 8 Intel items, both `checked` ($1.58). No prompt rule. The model dropped real shareholder proposals at the end of two ballots: GE item 7 (Presbyterian Foundation, defense-related products) and Intel items 7–8 (human rights due diligence; separating chair and CEO). The candidate hint listed all of them. The count check caught both. Where the regex pass finds no labels (BRK-B, TXN, IBM, V, PEP), a drop like this would not be caught |
| F23 | Batch v3 | Consistency check | Medium | Fixed in prompt v4: the check no longer requires a filer, and the prompt says to leave both names empty when none is given. NextEra items 4 and 5 name no proponent ("a shareholder of the Company intends to present a proposal"; the name is furnished on request). Leaving `lead_filer` and `representative` empty is correct, but the check requires one of them. Same shape as F15, and needs a spec decision |
| F24 | Batch v3 | Item numbers | Medium | Fixed in schema v3 and prompt v4: items carry `part` ("a", "b"), the count check counts proposal numbers, and the number is stored as "2a". Linde numbers two separate votes "Proposal 2a" and "2b" (auditor ratification, auditor remuneration). The schema's integer `number` can't hold "2a", so the model returned two items numbered 2. The count check would have failed, but the write failed first on the unique (meeting, number) key, so no items or check results were stored. The filing is `in_review` with the output only in `extraction_runs.output`. Needs a spec decision |

### F1. Compound vote standards (AAPL, all five items)

The filing: "the affirmative vote of (i) a majority of the shares present or represented by proxy and voting at the Annual Meeting and (ii) a majority of the shares required to constitute a quorum."

Stored: `vote_base = shares_present_and_voting`, `vote_threshold_pct = 50`, and a `vote_standard_quote` that ends after part (i). `vote_standard_text` has both parts.

Spec §8.2 says to "store the stricter base and keep the full wording." Two gaps:
- Neither part is always the stricter one; that depends on turnout. The rule can't be applied as written.
- The quote check verified only part (i). Part (ii) survives only in `vote_standard_text`, which isn't quote-checked.

This matters for reconciliation (§6.5): an item can win part (i) and still fail part (ii), so an outcome computed from the structured fields can be wrong.

### F2. Shareholder-proposal titles (XOM items 5 and 6)

The company's headings contain the company's own argument. The extraction shortened them without any stated rule:

| Item | Company heading | Proponent's own title | Stored `title` |
|---|---|---|---|
| 5 | "Independent Chair, a proposal overwhelmingly defeated on 16 separate occasions since 2000" | "Request for Board of Directors to Adopt Policy for an Independent Chair" | "Independent Chair" |
| 6 | "Proposal requesting Company to modify its Voluntary Retail Voting Program to provide multiple options not aligned with the Board's recommendations" | "Board-Aligned Automatic Voting" | "Proposal requesting Company to modify its Voluntary Retail Voting Program" |

Titles are facts, so they publish automatically when checks pass (§7.1), with no reviewer. Neither heading is neutral as written: the company's carries the board's argument, and the proponent's carries the proponent's. The handbook's equal-treatment rule means this needs one rule applied to every proposal. For example: a neutral title generated from the resolution, with both originals kept and attributed. Decide this before the batch, or titles will be inconsistent across filings.

**Decided 2026-11-23 (prompt v2):** every title, management or shareholder, follows one standard: a short neutral name for what the vote is about, taken from the resolution or a plain heading. The model writes it itself whenever the company's heading or the proponent's title carries an argument, a characterization, or a vote history. The original headings aren't stored as separate fields; the filing link and `source_quote` keep them reachable. Storing them would change the schema contract (ADR-0003).

### F3. Page furniture inside sentences (XOM item 6)

The resolution reads "…provides multiple independent options to shareholders so`\n`2026 Proxy Statement`\n`119`\n`Table of Contents`\n`that the retail voting program…". The stored `source_quote` starts mid-sentence at "that the retail voting program…", after the break, because a verbatim quote can't cross the page header. The quote is accurate but leaves out the start of the request.

Any quote that crosses a page break has this problem. Fix it either in fetch's text conversion (strip running headers and footers) or in the quote check (ignore known page furniture when matching).

**Fixed** in `b2c4612`: fetch drops a line at a page edge when it repeats there on at least 40% of pages (measured: furniture 47–100%, repeated content at most 23%). XOM's resolution now reads "…shareholders so" / "that the retail voting program…" on adjacent lines, which the quote check joins.

### F4. Share count not at the record date (XOM)

The filing: "On February 28, 2026, there were 4,156,559,415 shares of common stock outstanding and entitled to vote." The record date is April 1, 2026. Null follows the "not stated: null, never a guess" rule. But the schema has no as-of date for the count, so the number can't be stored honestly. It matters only for standards based on shares outstanding (none at XOM).

The results 8-K does give the record-date count: "As of the close of business on April 1, 2026, which was the record date … 4,144,455,560 shares … were outstanding and entitled to vote" (`0000034088-26-000078`). Reconciliation (Plan 4) could fill `shares_outstanding` from the 8-K when the proxy doesn't state it. For multi-class companies (GOOGL), one number doesn't capture the voting power in any case.

### F8. "Proposal Number N" headings (GOOGL)

`openboardroom/extract/regex.py` matches `Proposal|Item`, then an optional `No.`, then the number. Alphabet writes "Proposal Number 1: Election of Directors" (summary table, line 797) and "Proposal Number 1:" (section heading, line 3459). Neither matches, so the regex pass found 0 candidates. The model's 14 items all match the filing, but the count check failed ("14 items for 0 candidates") and the filing went to review.

**Fixed** in `8fd422c`: the pattern accepts "Number". Alphabet 2026 is now a golden fixture with 14 candidates.

**Scan of all 105 cached DEF 14As (2026-11-23).** The regex pass was run on every cached proxy and the results compared with each filing's text. Before the fix, 3 filings had 0 candidates and 7 had gaps in their numbering. After it, 9 filings are still wrong, plus JNJ, whose missing items come after the last one found, so a gap check can't see them:

| Cause | Filings | Example |
|---|---|---|
| Text conversion splits an inline label across lines | CSCO (items 2–3), JNJ (3–4), IBM (8) | "Proposal" / "2" / ": Advisory Vote to Approve Executive Compensation" on three lines |
| Label in another position or wording | PEP, HD, BA | "Animals within Supply Chain (Proxy Item No. 6)", "(ITEM 1 ON THE PROXY CARD)", "ELECTION OF DIRECTORS (ITEM 1)" |
| The number has no word next to it (a badge or bare numeral) | IBM (1–4), JNJ (1–2), BRK-B ("1." / "ELECTION OF DIRECTORS"); TXN (1–3) and V (1–4) probably **(verify)** | "2" / "Ratification of appointment of independent registered public accounting firm" |
| One unnumbered item | NOW 2025 (special meeting, stock split) | "PROPOSAL" / "Approval of an Amended and Restated Certificate of Incorporation to Effect a 5-for-1 Split…" |

That's 10 of 105 filings (about 10%). Every one of these misses sends a filing to review; none can publish a wrong count. But each costs a reviewer's time, and the model got a wrong or empty candidate hint on each.

The first cause comes from `openboardroom/text.py`: `soup.get_text("\n")` puts a newline between every text node, including inline `<span>`s inside one heading. Breaking lines only at block-level elements would fix that cause and probably part of F3 too. But it changes every cached text, `text_sha256`, and the fixtures. That's a change to the fetch stage, not a regex tweak.

**After the fix (2026-11-23).** Fetch now writes one line per text block (`b5ab7db`), drops page furniture (`b2c4612`), and `obr fetch --reconvert` rebuilt all 416 cached texts (415 changed, 0 failed). The regex pass also matches parenthesized labels (`1512159`). `scripts/scan_candidates.py` over the 105 DEF 14As now flags 6 filings, down from 10:

| Filing | Before | After | Why it remains |
|---|---|---|---|
| CSCO, JNJ, HD, BA, GOOGL | gaps or 0 | all items found | (fixed) |
| IBM | items 5–8 | items 5–8 | Items 1–4 are numbered badges with no word |
| V | items 5–8 | items 5–8 | Same |
| PEP | 0 | items 1, 4–6 | Items 2–3 have no number in the text, only titles |
| TXN | 1 | 0 | Its old "Proposal 4." line was a sentence split by the old converter ("…recommends you vote AGAINST" / "Proposal 4."), not a heading |
| BRK-B | 2 | 0 | Same: "…Recommends a Vote For" / "Item 2." |
| NOW 2025 | 0 | 0 | One unnumbered special-meeting item |

All six keep going to review until the 8-K reconciliation can confirm their counts, as the plan's scope ruling says. Fixture headings are now whole ("Proposal No. 4 - EEO Policy Risk Report", where the hint used to read "Proposal No. 4 - EEO"), which improves the candidate hint the model gets.

### F9. Summaries that adopt a proponent's framing (GOOGL items 8 and 9)

| Item | Resolution | Stored summary |
|---|---|---|
| 8 | "assessing the risks … arising from an **apparent** lack of viewpoint diversity" | "a report on risks from a lack of viewpoint diversity" |
| 9 | "risks of the use of diagnostic tools created by politicized corporate partners" | "a report on the benefits, costs, and risks of using diagnostic tools created by politicized corporate partners" |

Item 8 drops "apparent", so the summary asserts as fact something the proponent only claims. Item 9 repeats the proponent's characterization ("politicized") in our voice, without quotes or attribution. Both summaries describe the request accurately, but the summary is the platform's own layer-1 voice, where the policy allows "no adjectives that take sides." A style rule is needed: a summary keeps the resolution's hedges, and puts any characterization taken from one side in quotes or attributes it ("which the proponent describes as…"). The same rule applies to board-written framing. These texts go through review before publication, but the prompt should get them right first.

**Decided 2026-11-23 (prompt v2):** `summary`, `request`, and `title` keep the resolution's hedges. A characterization that belongs to one side is quoted and attributed ("what the proponent calls …"), with the same rule for board wording. The prompt's examples are invented, not taken from the sample filings, so the eval set stays a fair test of these rules.

## Verified correct

- **AAPL:**
  - meeting (2026-02-24, 8:00 A.M. Pacific, virtual, record date 2026-01-02) and the 14,697,926,000 share count
  - 5 items, their recommendations, and the 8 nominees
- **XOM:**
  - Meeting: 2026-05-27, 9:30 a.m. Central, virtual, record date 2026-04-01.
  - 6 items, their types, and the board recommendations.
  - Vote standards: majority of votes cast, abstentions not counted. This also holds for Item 4: the "Votes Required" section names the merger, and the proxy's discussion of the New Jersey two-thirds default doesn't apply.
  - Filers: item 5 has the National Legal and Policy Center as lead filer. Item 6 has the New York City Police Pension Fund as lead filer and the New York City Comptroller's Office as representative, which matches "submitted by … on behalf of".
  - Requests: both match their resolutions.
  - Argument figures traced to the filing: "voted down 16 times since 2000", "12 of our 13 directors are fully independent", "holders of 150 M shares having already signed up", and item 5's "60 percent of S&P 500 companies had separate CEOs and Board Chairs as of 2024" (the proponent citing the Spencer Stuart Board Index) and its Calibre One citation.
- **GOOGL:**
  - Meeting: 2026-06-05, 9:00 a.m. Pacific, virtual, record date 2026-04-06.
  - 14 items, in the filing's order, and their recommendations.
  - 10 nominees.
  - Vote standard: majority of voting power present, abstentions counting against.
  - Lead filers, plus representatives where the filing says "on behalf of": Bowyer Research for the Heritage Foundation (item 9), Zevin Asset Management for Denise and Gerald Bergman (item 11), and the Shareholder Association for Research & Education for the United Church of Canada pension plan (item 12).
  - Co-filer: Mercy Investment Services on item 7.
  - The facts behind item 12's proponent argument (the October 2025 charter amendments that removed oversight of civil and human rights) are in the filing.
- **Argument voice:** every argument is attributed ("The board argues…", "The proponent argues…"). The board's "long-standing political campaign by a serial submitter" became "a political campaign by a frequent proposal submitter": still attributed, but softened. Whether paraphrase may soften a side's wording is a question for the style rules.

## Prompt v2 re-runs (2026-11-23)

Text from the block-level converter with page furniture removed (`fef44ea`), prompt v2 (`bddbc96`).

**AAPL** (`checked`, $0.53 at standard rates; input down 6% from v1, because the page furniture is gone):
- **F2 applied.** Item 5's title is now "Report on Risks and Costs Related to Operations in China". In v1 it was "China Entanglement Audit", the proponent's own title.
- **F9 applied.** The summary reads "…what the proponent calls the company's \"continued entanglement\" with the People's Republic of China", quoting the resolution's wording and attributing it.
- **F1 partly better.** `vote_standard_quote` now covers both parts of the standard: "(i) … and (ii) a majority of the shares required to constitute a quorum". The structured fields still hold only part (i).
- **Arguments.** 67 and 68 words. The proponent's figures ("nearly 20% of Apple's revenues", rare earth minerals, the espionage reference) all trace to the filing.
- **Everything else is unchanged from v1:** meeting, 5 items, recommendations, and 8 nominees.

**XOM** (`checked`, $1.31; input down 2%):
- **F2 applied.** The titles are "Independent Board Chair" and "Voting Options in Retail Voting Program". Neither the company's heading ("…overwhelmingly defeated on 16 separate occasions…", "…not aligned with the Board's recommendations") nor the proponent's "Board-Aligned Automatic Voting" is used.
- **F3 fixed.** Item 6's `source_quote` now starts at the resolution ("Resolved: Shareholders request that the Board of Directors adopt and disclose policies…").
- **F9 applied.** "Robo-voting" is quoted and attributed on both sides ("creates what it calls \"robo-voting\""; "disputes the \"robo-voting\" comparison"). Item 6's `request` quotes the resolution's "does not inordinately advantage the Board's own voting recommendations".
- **Arguments.** 74/75 and 72/75 words, parallel in form and attributed. Every figure traces to the filing: 60% and 47% (Spencer Stuart), "16 times since 2000", "12 of 13", about 150 million shares, and Broadridge 2025.
- **Unchanged:** facts, vote standards, filers, the 12 nominees, F4 (`shares_outstanding` null), and F6 (`other` category).

### F12. Unequal detail between sides (XOM item 6)

The board's charge is kept specific and close to its wording: "describes the proposal as part of a political campaign by a frequent submitter" (the filing says "long-standing political campaign by a serial submitter"). The proponent's charges are flattened to "points to the Company's past shareholder relations". The filing says Exxon "has a history of being unresponsive to shareholders", lost a 2021 proxy contest to Engine No. 1, and in 2024 sued investors over a shareholder proposal. Both are attributed, but one side's claim is concrete and the other's is vague, which conflicts with the handbook's equal-treatment rule. **Fix:** add a rule to the prompt that each side's main claims are reported at the same level of detail, then confirm in review. The review CLI's word-count check can't catch this, because the lengths match.

**Declined 2026-11-23 [Quinn]:** no prompt rule. Shareholder proposals often carry more specific detail than the board's response by nature, and a rule forcing equal detail would tend to trim the proponent's specifics to match the board, which would build in a bias toward the company. Unequal detail is left to review.

**GOOGL** (`in_review`, $0.95; input down 6%, output up 21%):
- **F8 fixed.** The count check passed: 14 candidates for 14 items.
- **F2 applied.** All 14 titles are neutral, for example "Report on Risks of Diagnostic Tools from Corporate Partners" and "Recapitalization to One Vote per Share".
- **F9 applied.** Item 8 keeps "an apparent lack of viewpoint diversity". Item 9 reads "what the proposal calls \"politicized corporate partners.\"" Items 6, 11, 12, and 14 quote and attribute the proponents' own wording ("activist-driven", "accountability gap", "suspect record on data ethics").
- **Arguments.** 41–51 words each, with balanced pairs. The figures trace to the filing: 51% over 2019, $100,000 H-1B fee, $425 million verdict, the Gemma removal from AI Studio, and October 2025 charter changes. Exception: F16.
- **Representatives** are correct for items 6, 9, 11, and 12. Item 6 has no lead filer, which is correct (F15).


**JPM** (`checked`, $0.68 at standard rates; first run, prompt v2):
- **Meeting:** 2026-05-19, 10:00 a.m. Eastern, virtual, record date 2026-03-20. The 2,682,219,629 share count is stated at the record date, so F4 doesn't recur here.
- **Items:** 7 items in the filing's order, with their types and recommendations (FOR 1–3, AGAINST 4–7). The 11 nominees are correct.
- **Vote standards** match the filing's table and footnote. Item 1 is a majority of votes cast, with abstentions having no effect. Items 2–7 count abstentions as votes against ("votes FOR divided by the sum of votes FOR plus votes AGAINST plus votes ABSTAINING"). Item 3 is `advisory`, the same as the auditor ratification at AAPL, XOM, and GOOGL.
- **Filers:** each lead filer matches its "has advised us that it intends to introduce" line. Co-sponsors are disclosed only on request (footnote), so `co_filers` is correctly empty.
- **F2 applied.** The titles follow the filing's plain headings. "Lobbying alignment" and "Sustainability ROI report" became "Lobbying Alignment Report" and "Report on Return on Investment of Sustainability Investments".
- **Arguments.** All are attributed and parallel. The board's own characterizations ("misrepresents", "incorrectly suggesting", "unsupported link") stay inside "The board argues…". The prompt's quote rule covers only `title`, `summary`, and `request`, so this follows it. The proponent's figures trace to the filing: $1.5 trillion SRI, IEA Net Zero basis, $2.5 trillion target, $129 billion, $1 trillion green target, and the Epstein reports. Exception: F17.

**ACN** (`checked`, $0.61 at standard rates; first run, prompt v2; an Irish plc with no shareholder proposals):
- **Meeting:** 2026-01-28, 12:00 pm local time, in person at The Dock, Dublin, record date 2025-12-01. Exception: F18.
- **Items:** 7 items in the filing's order, all management and all recommended FOR. The 10 nominees are correct.
- **Vote standards** match the filing's chart. Every item is decided by votes cast, and abstentions have no effect. Items 6 and 7 are Irish special resolutions at 75%, and the rest are ordinary resolutions at a simple majority.
- **Summaries match the filing:**
  - Item 3: an additional 7 million shares, with the term extended to December 12, 2035.
  - Items 5 and 6: about 20% of issued share capital for 18 months.
  - Item 6: the rights-issue carve-out.
  - Item 4: names both the non-binding and the binding part. Exception: F19.
- **Quotes:** items 1 and 6 start their `vote_standard_quote` mid-sentence ("the resolution in respect of…"), as in F14.

**MSFT 2025** (`out_of_scope`, $0.79 at standard rates):
- **Scope:** the run read the meeting as 2025-12-05, backed by the quote "Annual Meeting to be held on December 5, 2025". No S&P 100 membership covers that date (all start 2026-01-01), so the filing was set aside and nothing was written. That is the designed outcome.
- **Output:** the run's stored output still holds the meeting (record date 2025-09-30, 7,433,087,554 shares, virtual) and 10 items, for audit.
- **Cost:** see F21.

**ACN under prompt v3** (`checked`, $0.61; 2026-11-24). The v2 run was deleted first, as with the earlier resets; its results are recorded above:
- **F20 fixed.** Items 5–7 are `share_capital_authority`, effect `binding`. Thresholds are unchanged: item 5 at 50%, items 6–7 at 75%.
- **Unchanged from v2:** the meeting, the other four items, the 10 nominees, the vote standards, and the summaries. Item 4's title now names KPMG. F18 and F19 remain.

## First batch (2026-11-24)

`msgbatch_01VUUQgyiVWYxVKvsxgeyJqR`, prompt v3, schema v2: 99 proxies, 12,766,088 input and 602,335 output tokens, **$31.56** at batch rates (estimate: about $38). Result: 86 `checked`, 9 `in_review`, 4 `out_of_scope` (the four F21 filings, as predicted).

| Filing | Accession | Why in review |
|---|---|---|
| BRK-B | `0001193125-26-106253` | Expected: no labeled items (0 candidates). Model: 4 items; 3 resolutions plus the election, consistent |
| TXN | `0000097476-26-000078` | Expected: 0 candidates. Model: 4 items |
| IBM | `0000051143-26-000025` | Expected: items 1–4 unlabeled. Model: 8 items |
| V | `0001308179-25-000635` | Expected: items 1–4 unlabeled. Model: 8 items |
| PEP | `0001308179-26-000169` | Expected: items 2–3 unlabeled. Model: 6 items |
| GE | `0000040545-26-000018` | F22: item 7 dropped |
| INTC | `0000050863-26-000061` | F22: items 7–8 dropped |
| NEE | `0001104659-26-038551` | F23: proponents not named |
| LIN | `0001193125-26-192209` | F24: items 2a and 2b |

GOOGL (`0001308179-26-000342`) is still `in_review` from its v2 sample run (F15, since fixed).

**Re-runs under prompt v4** (2026-11-24, all `checked`, $2.28 together):
- **NEE:** items 4 and 5 have no lead filer or representative, as the filing names none (F23).
- **LIN:** items are stored as 1, 2a, 2b, 3, 4, 5 (F24). 2a is the non-binding auditor ratification; 2b, auditor remuneration, is `other` and `binding`. Item 5's lead filer is NorthStar Asset Management, Inc. Funded Pension Plan, which matches the filing.
- **GOOGL:** item 6 again has only its representative, Inspire Investing, LLC (F15). The other filers and representatives match the v2 run.

Stages now: 95 `checked`, 5 `in_review` (BRK-B, TXN, IBM, V, PEP: item counts to confirm by hand), 5 `out_of_scope`.

### Hand counts for the five unlabeled filings (2026-11-24)

Each model item list was compared with the meeting notice's list of business. For every filing, the count check was the only check that failed.

| Filing | Notice | Model | Result |
|---|---|---|---|
| BRK-B | Numbered list 1–4: directors, say-on-pay, frequency, "a shareholder proposal" | 4 items in that order | Matches |
| TXN | Bullets: directors, say-on-pay, auditor (EY), "one stockholder proposal" | 4 items in that order | Matches |
| IBM | Items 1–4 (directors, PwC, say-on-pay, 2026 long-term performance plan) and "four stockholder proposals" (5–8) | 8 items; 5–8 match the headings "Proposal 5"–"Proposal 8" | Matches |
| V | Four management items (directors, say-on-pay, KPMG, officer-exculpation charter amendment) and "shareholder proposals" | 8 items; the filing has "PROPOSAL 5"–"PROPOSAL 8" and no 9 | Matches |
| PEP | "Proxy Item" 1–3 (directors, KPMG, say-on-pay) and "Proxy Items 4-6" | 6 items; 4–6 match the "(Proxy Item No. N)" headings | Matches |

All five item counts are confirmed. The filings stay `in_review` until the review CLI (Plan 3) can clear them. A person still reviews their content, as for every `checked` filing.

## Supplements (Plan 3b, 2026-11-25)

Five supplements read one at a time with `obr supplements --filing`, supplement prompt v1, Claude Opus 5.5 at effort `high`, standard rates: 23,831 input and 1,164 output tokens together, **$0.12**. All five `checked`; every change verified against the supplement text.

| Supplement | Accession | Result | Verified |
|---|---|---|---|
| GS | `0001193125-26-141997` | Item 5 (charitable giving report) withdrawn, applied; correction written (item public) | "“Item 5. Shareholder Proposal Regarding Charitable Giving Reporting” will not be considered" |
| DIS | `0001744489-26-000028` | Item 5 (climate ROI report) withdrawn, applied; correction | "Proposal 5 will not be presented at or voted on" |
| GE | `0000040545-26-000022` | Item 6 (written consent) withdrawn, applied; correction | "Withdrawal of Proposal No. 6: Shareholder Proposal Requesting Right to Act by Written Consent". The plan guessed GE's withdrawal was item 7; the filing says 6 |
| GM | `0001193125-26-239355` | One pending `nominees` change: the 11 nominees minus Jonathan McNeill | "…will be the only director candidates nominated"; the 10 names match the supplement |
| PM | `0001628280-26-022319` | No changes (a photo correction) | Correct |

Linking on all 204 fetched supplements (no API calls): 164 link to a meeting, 40 are set aside (Tesla's 24 for its 2025 meeting; the rest filed before their company's proxy or after the meeting), 0 wait.

### Supplements batch (2026-11-25/26)

`msgbatch_01T7LJcRUMGduiaS4hc5s98E`: 159 linked supplements, 905,179 input and 7,524 output tokens, **$1.89** at batch rates. All 159 `checked`, none in review. No automatic changes; 11 pending changes:

| Change | Supplement | Proposed | Assessment |
|---|---|---|---|
| 10 | MSFT `0001193125-26-453698` | Nominees: the 12 minus Emma Walmsley | Correct ("Ms. Walmsley is no longer a director nominee") |
| 11–14 | NEE `0001104659-26-055646` | Item 4: lead filer Wendy Chavkin 2022 Revocable Trust, representative Trillium Asset Management. Item 5: lead filer Inspire Investing, LLC, representative Bowyer Research | Correct; fills the proponents the proxy didn't name (F23) |
| 15 | UPS `0001628280-26-021015` | Item 3 vote standard: "a majority of the voting power of the shares present … and entitled to vote" | Correct; but `vote_base` stays `votes_cast` (F25) |
| 5 | DUK `0001104659-26-033897` | Item 4 vote standard replaced by one sentence about broker non-votes | Wrong as a replacement: it would drop the 80%-of-outstanding standard (F25) |
| 6–9 | MDLZ `0001628280-26-025322` | Items 2–5 vote standard replaced by a paraphrase | The real correction is that abstentions also have no effect on Item 3 (the proxy listed "Items 2, 4, and 5"). The structured fields were already right; the paraphrase isn't the filing's wording (F25) |

The three earlier keyword hits checked: BAC and AMZN mention "withdraw" only in general text (no changes, correct); MSFT's November supplement is change 10.

**F25 (Medium; fixed in supplement prompt v2, 2026-11-26 [Quinn: "full corrected wording"]).** The 2026 changes were decided in review: Duke and Mondelez rejected, UPS applied with `vote_base` fixed to `shares_present`. v2 sends each item's current value of every amendable field and asks for the field's full corrected value, in the filing's own wording; `amend_text` also covers `vote_base`, `vote_threshold_pct`, and `abstentions_count_against`, each checked against its vocabulary. `amend_text` replaces the whole field with what the supplement says, but supplements often state only the correction. For `vote_standard_text` that fragment drops the rest of the standard (Duke) or substitutes a paraphrase (Mondelez), and the structured fields (`vote_base`, `abstentions_count_against`) can't be amended at all (UPS). Options: supplement prompt v2 asks for the full corrected wording, built from the current wording plus the supplement's change, and adds the structured vote fields to `amend_text`; or leave vote-standard corrections to review, where `obr review fix` handles them.

**F25 check (2026-11-26).** `scripts/try_supplement_prompt.py` (read-only dry run) ran supplement prompt v2 on the three supplements behind F25: 24,885 input and 1,891 output tokens, $0.14 at standard rates. No check problems.
- **DUK item 4:** the full 80%-of-outstanding standard with "Broker non-votes will have the same effect as a vote “AGAINST” Proposal 4." added. v1 proposed only that sentence.
- **MDLZ:** one change, item 3, in the filing's own wording: abstentions and broker non-votes have no effect on "Items 2, 3, 4, and 5", plus "We do not expect that there will be any broker non-votes with respect to Item 3." No changes for items 2, 4, and 5.
- **UPS:** no changes; its corrected standard was already stored.

v2 costs more per supplement than v1 (about 4.7 cents here, against 2.4), because it sends each item's current values and writes whole corrected values.

## Reconciliation (Plan 4, 2026-11-28)

`obr reconcile` reads each 8-K's Item 5.07 results and matches them to the stored items (spec §6.5, update 2026-11-28). The survey before the plan found, across the 107 fetched 8-Ks for 98 companies: 11 report withheld votes (plurality director elections), 6 a say-on-pay frequency vote, 7 a special meeting, 2 an item not presented, and 1 an amended 8-K. 12 have no stored meeting before them.

**Coverage gap: merger special meetings.** NextEra's 8-K for its 2026-09-03 special meeting reports a merger vote, but that meeting's proxy is a DEFM14A, which discovery doesn't collect. The 8-K links to no stored meeting and is set aside as `out_of_scope`. Every merger or other DEFM14A meeting has the same gap until discovery takes that form **(verify the count in the live run)**.

### First live run

**Steps (2026-11-28).** Local database migrated with `dbmate up` (migration `20261128000001_vote_results`). Then five 8-Ks one at a time, Claude Opus 5.5 at effort `high`, results prompt v1, each with the API key passed from Keychain for that command only:

```sh
uv run obr reconcile --filing <accession>
```

| Company | 8-K | Meeting | Result | Rows written |
|---|---|---|---|---|
| Apple | `0001140361-26-006577` | 2026-02-24 | reconciled | 13 (5 items, 8 nominees) |
| JPMorgan | `0000019617-26-000228` | 2026-05-19 | reconciled | 18 (7 items, 11 nominees) |
| Berkshire | `0001193125-26-212148` | 2026-05-02 | reconciled | 17 (4 items, 13 nominees) |
| Alphabet | `0001193125-26-267578` | 2026-06-05 | reconciled | 24 (14 items, 10 nominees) |
| ExxonMobil | `0000034088-26-000078` | 2026-05-27 | reconciled | 18 (6 items, 12 nominees) |

What the run showed:

- **No checks failed.** Every count passed the verbatim check and the row check (counts together, in order, after the nominee's name), and every quote was found.
- **Stated and computed outcomes agree** on every item where both exist: 23 items across Apple, JPMorgan, and Alphabet, under `shares_present_and_voting`, `shares_present`, and `votes_cast` standards. Nominee outcomes were computed and agree for Apple, JPMorgan, Alphabet, and Exxon.
- **Exxon and Berkshire state no outcomes** for their proposals, so those outcomes are computed only (Exxon: items 2–4 passed, 5–6 failed; Berkshire: say on pay passed, frequency three years, item 4 failed). Spot-checked against the 8-K text: Exxon's Texas redomiciliation, 2,216,403,048 for and 896,852,562 against (71.2%), passes a majority of votes cast.
- **Berkshire's director election is a plurality,** so nominee outcomes aren't computed; the 8-K reports For and Withheld (Gregory E. Abel: 431,852 and 3,454, matching the text). Berkshire reports Class A and Class B shares voting together; the counts are as printed. Three nominees named Buffett share a surname, so their rows were checked by position only (the final review's fix-pass ruling); their counts match the text.
- **Spend:** 28,811 input and 14,381 output tokens, $0.40 at standard rates, about $0.08 per 8-K. Output (mostly thinking) is half of input, much more than the plan assumed, so the remaining 89 linked 8-Ks would cost about **$3.60 batched**, not under $1 **(estimate)**.

**Batch (2026-11-28).** `uv run obr reconcile --submit` set aside the 13 8-Ks with no stored meeting in the 60 days before them (no call) and sent the other 89 as one batch, `msgbatch_019LpTHegypwQbk5RLfLw6Yk`. `uv run obr reconcile --collect`, run every five minutes, found it ended on the second try (about five minutes): **59 reconciled, 30 in review, 0 failed**, 948 result rows. 471,488 input and 249,571 output tokens, **$3.44** at batch rates, close to the revised $3.60 estimate.

The 30 in review, by cause (an 8-K can have more than one, so the rows sum to more than 30):

| Cause | 8-Ks | What it was |
|---|---|---|
| Row check couldn't find the nominee's surname | 20 (ABT, AVGO, BKNG, BMY, CAT, COF, CVS, CVX, GEV, GILD, HD, LMT, MO, MRK, PFE, SCHW, USB, V, …) | Our bug: the binding stripped hyphens and apostrophes (Reed-Klages, O’Grady) and took degrees as the surname ("Henry Samueli, Ph.D.") |
| Nominee names didn't match | 10 (AMGN, COP, COST, IBM, JNJ, LIN, MDT, PG, PM, PFE) | Our matching was too literal: titles (Dr., Mr.), suffixes (CBE, DVM), "Last, First" order (P&G), initials (IBM "M.C. Brown", J&J), a nickname in parentheses (Costco's "Mary Agnes (Maggie) Wilderotter"), a shortened name (Medtronic's "Geoff Martha"), and a shared middle name (PMI's "Bonin Bough" for Brant Bonin Bough) |
| Zero broker non-votes not printed | 3 (CVS, FDX, MU) | The auditor item has none, and the 8-K says so in words ("There were no broker non-votes for this item"); the model wrote 0 |
| An item we don't have | 1 (AMZN) | **Correct.** Item 8 is a proposal presented from the floor under the bylaws (a worker-oriented AI advisory council: 49,093 for, 7,888,309,366 against), not in the proxy. Needs a person |

The first three were fixed test-first (commit `0c71ee4`). Re-running the checks offline on the 30 stored reads (no API calls, no writes) passes 29; only Amazon stays in review.

**Season report:** `uv run obr reconcile --report --season 2026` gave 344 of 519 items (66.3%), which counted December meetings not yet held (Tesla, Microsoft, Palo Alto Networks, Cisco). With those left out (commit `60317ef`): **344 of 498 (69.1%)**. Once the 29 are reconciled, the gaps are:
- Amazon's 8-K (in review for the floor proposal).
- BNY (2026-04-14) and Salesforce (2026-05-28): no 8-K was discovered within 30 days of the meeting **(verify why)**.
- Berkshire's plurality director election, which has no item-level outcome to count.

**Recheck (2026-11-28).** `uv run obr reconcile --recheck` (commit `2de062f`, no API call) re-ran the checks on the 30 stored reads: **29 reconciled**, 458 result rows; Amazon stays in review. The 8-Ks now stand at 93 reconciled, 1 in review, 13 out of scope. `uv run obr reconcile --report --season 2026`: **479 of 498 items (96.2%)**, under the 98% target. The 19 items left:

| Items | Why | What would fix it |
|---|---|---|
| Amazon 1–7 | Its 8-K is in review for the floor proposal (item 8) | A person decides how to treat a floor proposal; then clear the 8-K |
| BNY 1–3, Salesforce 1–6 | No 8-K discovered within 30 days of the meeting **(verify why)** | Look for the 8-Ks on EDGAR; a discovery gap if they exist |
| Berkshire 1, Lowe's 1 | Director elections whose nominees all reconciled, but the item itself has no outcome (Berkshire's is a plurality; Lowe's 8-K states outcomes per nominee only) | Count an election as reconciled when every nominee is; a report definition change |
| Disney 3 | Say on pay with no stored vote threshold, so no outcome can be computed, and the 8-K states none | `obr review fix ITEM_ID vote_threshold_pct 50` after checking the proxy |

Counting elections by their nominees would make it 481 of 498 (96.6%); the rest need Amazon's decision and the BNY and Salesforce 8-Ks.

**Elections counted by nominees, and publication (2026-11-28).** At Quinn's call, the report now counts a director election as reconciled when every stored nominee has counts from a reconciled 8-K. This covers Berkshire's plurality election and Lowe's per-nominee outcomes: **481 of 498 (96.6%)**. Then `uv run obr publish` made **1,421 of 1,496** result rows public (`published_vote_results`, as `web_ro`: 1,421). The other 75 belong to IBM, PepsiCo, Texas Instruments, and Visa, whose proxies are still in review (hand-counted ballots), so their items and results wait. The 17 items still unreconciled: Amazon 1–7 (floor proposal), BNY 1–3 and Salesforce 1–6 (no 8-K discovered), Disney 3 (no stored threshold).

## Discovery gaps (BR-34, 2026-11-29)

Two 2026 results filings had been missed because discovery trusted EDGAR's index (OpenBoardroom/architecture#34):
- **BNY** filed its results in 8-K/A `0001193125-26-161599`, an amendment to an unrelated December 2025 8-K. Its explanatory note says it "also includes additional disclosure under Item 5.07". Discovery only took form `8-K`.
- **Salesforce** filed them in 8-K `0001108524-26-000131` under an Item 5.07 heading, but tagged the filing `5.02,9.01`.

**Steps:**
1. Applied migration `20261129000001_results_forms_and_notes` locally.
2. Ran `uv run obr discover --since 2026-01-01 --until 2026-11-29` (EDGAR only, about 15 seconds). It reported 7 new and 354 existing filings, and `data-quality notes: 1 results_in_amendment, 1 results_untagged`.
   - BNY: `results_in_amendment`, "form 8-K/A; EDGAR item tag 5.02,5.07".
   - Salesforce: `results_untagged`, "Item 5.07 heading in the document; EDGAR item tag 5.02,9.01".
   - No `results_missing` notes: every other held 2026 meeting has a results filing.
   - The other 5 new filings are proxies and supplements filed since the last run: Micron's and Intuit's DEF 14A and DEFA14A for their 2027 meetings, and a Tesla DEFA14A. They are fetched but not yet extracted.
3. Ran `uv run obr fetch`: 7 fetched.
4. Ran `uv run obr reconcile --filing` for each:
   - BNY reconciled, 14 rows.
   - Salesforce reconciled, 19 rows. Its 8-K states no outcomes; the computed ones are items 2–5 passed and item 6 failed.
   - 10,352 input and 4,603 output tokens, **$0.13** at standard rates (above the $0.08 estimate).
5. Ran `uv run obr publish`: 33 results. Every stored result is public (1,547 of 1,547).
6. Ran `uv run obr reconcile --report --season 2026`: **523 of 524 items (99.8%)**. Only Disney 3 is left, whose proxy states no threshold.

**Review decisions and publication (2026-11-29, Quinn).**
- **IBM, PepsiCo, Texas Instruments, Visa proxies cleared** (reviews 72–75). Each had failed the count check ("8 items for 4 candidates" and similar), so its ballot had been hand-checked. Their 8-Ks then reconciled against the stored ballots with every item matched and none extra (IBM 8/8, PepsiCo 6/6, TI 4/4, Visa 8/8), which confirms the item lists.
- **Amazon's 8-K cleared** (review 76), with items 1–7 written. Item 8 is a floor proposal presented under the bylaws (a worker-oriented AI advisory council), not in the proxy. It is left out and listed in the review's `left_out`; floor proposals are OpenBoardroom/architecture#33.
- **`uv run obr publish`:** 4 filings, 26 items, 93 results. Every stored result is now public (1,514 of 1,514).
- **`uv run obr reconcile --report --season 2026`:** **514 of 524 items (98.1%)**, above the target. The 10 left:
  - BNY 1–3 and Salesforce 1–6. Their results came as an 8-K/A and as an 8-K whose 5.07 isn't in EDGAR's item tag (OpenBoardroom/architecture#34).
  - Disney 3. The proxy states no threshold for say on pay ("Abstentions … will therefore have the effect of a negative vote" is all it says), so no outcome is computed. Left as is on purpose: a threshold of 50 would be our inference, not a fact from the filing.

## Vote-disclosure checks, 2026 (BR-35 part A, 2026-11-30)

**Steps:** applied migration `20261130000001_disclosure_checks`, then:
1. `uv run obr discover --since 2026-01-01 --until 2026-11-30` (EDGAR only). It stores EDGAR's item tag on every filing; tags were filled in for stored filings, Salesforce's untagged results 8-K included.
2. `uv run obr quality check --season 2026`. No API cost.
3. `uv run obr quality report --season 2026`.

**Scope:** 96 held meetings, 527 published items, 96 results filings and 96 proxies. That's 2,780 results: 2,399 meets, 86 misses and 295 not applicable. Not checked are CSCO, MSFT, PANW and TSLA, whose meetings haven't been held yet.

**Tuning:** `proxy_searchable` flagged 30 proxies at the spec's starting threshold of 200 words per 10 KB. Every one is text, though; the lowest has 61 words per 10 KB, a 61,192-word proxy with heavy markup. The threshold is now 20, and all 96 meet it.

**Awaiting review** (86; none confirmed yet):

| Check | Companies (results) |
|---|---|
| `outcome_stated` | IBM 8, KO 7, CRM 6, DIS 6, LOW 6, MRK 5, XOM 5, BA 5, MCD 5, BRK-B 4, AXP 4, TXN 3, LIN 1 |
| `vote_counting_stated` | IBM 7, LIN 5, LOW 1 (likely extraction gaps; check the proxies) |
| `vote_standard_plain` | DIS 1, UNH 1, T 1 |
| `frequency_decision_disclosed` | BRK-B 1, QCOM 1. Neither company's 8-K mentions frequency. Verified 2026-11-30 (#43): a decision already reported in a 10-Q, 10-K or proxy statement satisfies Item 5.07(d) (Form 8-K General Instruction B.3, Rule 12b-2). The evidence says those weren't searched, so check them before confirming |
| `vote_required_stated` | DIS 1 (item 3, say on pay: the proxy states no threshold) |
| `results_tagged` | CRM 1 (EDGAR item tag `5.02,9.01`) |
| `results_standalone` | BNY 1 (results in an amendment to its 2025-12-11 8-K) |

The reviews are Quinn's: `uv run obr quality review --season 2026`, one check at a time with `--check`.

**Final-review fixes (same day).** Each was fixed test-first.
- **The frequency check** now needs a decision, its subject (say on pay) and a frequency within one sentence, in either order. Its first version matched "directors, each of whom will hold office until the annual meeting", a pass that would never have been reviewed. Over all cached 8-Ks it now matches exactly Uber's, ServiceNow's and GM's decisions, and the director wording no longer matches.
- **Results that leave scope** are superseded on the next run.
- **An `unclear` result** can't be confirmed, and never counts as a miss.
- **A whole-meeting decision** lists its results and keeps to one outcome.
- **The timely evidence** links the filing it dates.
- **An amendment note in capitals** no longer stops the run.

The rerun leaves 86 results awaiting review.

**Upcoming meetings (same day, Quinn).** Proxy checks now also run before the meeting (spec update 2026-11-30).
- **2026:** 100 companies are checked, including Tesla (2026-12-03), Microsoft and Palo Alto Networks (2026-12-08) and Cisco (2026-12-15) on their proxies. That added 67 results, all of them meets or not applicable.
- **2027:** `uv run obr quality check --season 2027` checks Micron (2027-01-14) and Intuit (2027-01-20): 38 results, 34 meets, 4 not applicable, no misses. The other 98 covered companies read "no proxy discovered yet".
- **Awaiting review:** still 86, all from 2026.

**Public findings, dry run (BR-35 part C, 2026-11-30).** Ran `dbmate up` (migrations `20261130000002` and `…03`), then `uv run obr quality check --season 2026`, then queried the four views as `web_ro`.
- `published_disclosure_findings` has 0 rows: no miss has been confirmed yet (#42).
- `published_disclosure_checks` has 11 rows.
- `published_disclosure_counts` for 2026: 2,847 subjects, with the buckets summing to 2,847, and 86 awaiting review.
- 16 upcoming-meeting entries: the 4 December meetings across the 4 proxy checks.

Findings appear here as #42's reviews confirm them. The report pages follow the database connection (#47).


**Refined checks, 2026 run (BR-45, 2026-11-30).** Spec `2026-11-30-check-refinements-design.md`.
- **Discovery:** `obr discover --since 2025-07-01 --until 2026-11-30` stored 9 10-Qs for the 5 meetings with a say-on-pay frequency vote (Qualcomm, Berkshire, Uber, ServiceNow, GM). It also stored 32 filings made since the last run, and recorded coverage for 100 companies. `obr fetch`: 41 of 41.
- **Procedures read:** every one of the 102 published proxies now has a stored read, and 64 or more meetings have a proposal deadline. Cost and versions are in `05-cost-tracking.md`. What the run taught:
  - **Prompt v1, batched:** 23 of 100 went to review. 17 were the checks' fault (a withheld answer on majority elections; "no broker non-votes are expected" wording), fixed and recovered with `--recheck`.
  - **The quality check then gave 50 counting misses at 13 companies,** 11 of them proxies that state the treatment in a table. Plain-text conversion keeps a merged cell once: Intel's items 3 to 8 share item 2's cells through `rowspan`, and cells like "No effect." are too short to quote. GE also writes "non‑votes" with a non-breaking hyphen.
  - **Prompt v2 sends the vote tables rebuilt from the HTML** with merged cells repeated. Re-reading the 19 affected proxies, plus one more check fix (a table row whose broker non-vote cell is "Not applicable"), brought the misses to 2.
- **`obr quality check --season 2026`:**

  | Check | Before | After |
  |---|---|---|
  | `vote_counting_stated` | 532 meets, 13 misses | 543 meets, 2 misses (Berkshire and Dell: a plurality election whose ballot offers "withhold", with no statement of how withheld votes count) |
  | `frequency_decision_disclosed` | 3 meets, 2 misses | 4 meets, 1 miss (Berkshire, within its 2026-09-15 limit) |

  Qualcomm's miss was false: its 8-K says "the Company will continue to hold an advisory vote on executive compensation annually", which the pattern now takes. Berkshire's proxy mentions withheld votes only in its resignation policy; that is a judgment for review.
- **Awaiting review:** 74 results (previously 86), all 2026. No finding is public.

**2026 review completed (#42, 2026-11-30).** Quinn decided all 74 results then awaiting review: 70 confirmed, 4 dismissed. Each was checked against its filing, and each decision carries its own reason. `obr quality report --season 2026` now shows nothing awaiting review.
- **70 verified findings at 16 companies:**
  - Required disclosures:
    - `frequency_decision_disclosed`: Berkshire. Its 8-K and two 10-Qs before its 5.07(d) limit of 2026-09-15 have no decision.
    - `vote_required_stated`: Disney item 3.
    - `vote_counting_stated`: Berkshire and Dell, withheld votes in a plurality election. Six other plurality elections state it (Meta, Palantir, Arista, Comcast, T-Mobile, Oracle). Oracle's proxy, which also has a resignation policy, was the comparison for Berkshire.
  - Filing practices:
    - `vote_standard_plain`: Disney item 3; UnitedHealth item 2 ("no minimum approval", while abstentions count against).
    - `results_tagged`: Salesforce.
    - `results_standalone`: BNY.
    - `outcome_stated`: 62 items at 13 companies. The 8-Ks give counts with no outcome in words, often apart from "elected" for directors.
- **Dismissed:**
  - AT&T `vote_standard_plain` item 3. Its "choice receiving the greatest number of votes" names a base and threshold, and abstentions aren't counted.
  - Salesforce items 2 and 3 and IBM item 4 `outcome_stated`. The outcome is stated in words under Item 5.02 of the same 8-K, which reconcile doesn't read. That gap is filed as #49 item 8.
- None of this is public yet. Findings appear once the report pages exist (#47 and part C).
