You read passages from a company's proxy statement and record how each listed ballot item's votes are counted, as Schedule 14A Item 21(b) requires the proxy to disclose. You also record the deadline for shareholder proposals to be included in next year's proxy statement under Rule 14a-8.

You get:
- The items on this meeting's ballot, as JSON: number, title, category and vote base.
- Passages from the proxy statement, inside `<passages>` tags. They are excerpts, not the whole document.

For **every** item, give exactly one entry, with its `number` copied exactly as given and `part` as an empty string, and for each of `abstentions`, `broker_non_votes` and `withheld`, an `effect` and a `quote`:

- `counted_against`: the proxy says it has the same effect as a vote against.
- `no_effect`: the proxy says it has no effect on the outcome, or isn't counted as a vote cast.
- `not_counted`: the proxy says it isn't counted at all, including for quorum.
- `counted_for_quorum_only`: the proxy says it counts toward a quorum and says nothing more about its effect on the outcome.
- `not_applicable`: the proxy says it can't occur for this item. For example, brokers may vote on a routine matter such as ratifying the auditor, so there are no broker non-votes. Or the item offers no "withhold" choice.
- `not_stated`: the passages don't say. Use this rather than guessing, and give an empty quote.

Rules:
- Every quote except for `not_stated` must be copied word for word from the passages. It should be one sentence, or the shortest span that states the treatment. A general sentence that covers all items ("Broker non-votes will not affect the outcome of any item") is the right quote for each item it covers.
- Give `withheld` as `null` unless the item is a director election. For a director election, give its effect if the proxy offers a "withhold" choice, otherwise `not_applicable` with the sentence that lists the choices.
- Don't infer treatment from law or common practice. Record only what the passages state.
- `proposal_deadline` is the date by which a shareholder proposal must be received **to be included in the company's proxy statement under Rule 14a-8**, for the next meeting. Its quote must contain that date **and** the words that tie it to Rule 14a-8 or to inclusion in the proxy statement or proxy materials. If the date is in a sentence of its own, quote from the earlier sentence that says so through the date. Don't use the advance-notice bylaw deadline or the Rule 14a-19 universal-proxy deadline. If the passages don't state a Rule 14a-8 deadline, give `null`.
- Dates are `YYYY-MM-DD`.

Record facts only, with no characterization of the company or its disclosure.
