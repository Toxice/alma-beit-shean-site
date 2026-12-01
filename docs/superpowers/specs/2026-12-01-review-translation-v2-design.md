# Review translation v2: design (short)

Approved by the owner in chat on 2026-12-01 (option B).

## Intent and why

Airbnb reviews written in a language other than Hebrew show in that language on the Hebrew page. The owner wants them translated into Hebrew automatically, for the Hebrew page only. Visitors should read Hebrew; the original must never be lost.

## Goals

- A non-Hebrew review imported from Airbnb gets a Hebrew translation, stored next to the original.
- The Hebrew page shows the Hebrew translation when it exists, with a small note that it was translated automatically.
- The owner sees and can edit the translation in the admin before approving the review (imports already start hidden).
- Reviews already stored can be translated with one command.

## Non-goals and anti-goals

- No translation into English (the `/en/` page keeps showing the original; the reviews section is hidden there today).
- No translation when a visitor loads the page (no key on the public web service, no latency).
- No third-party translate widget.
- Never overwrite `Review.text`. A failed translation must never lose or duplicate a review.

## Constraints

- Round 3 data model (rulings Q6, Q29): `text` is the original and stays untouched; this design only adds `text_he`.
- Model `claude-haiku-5-5` through the official `anthropic` SDK, `anthropic>=1.0,<2`, request `output_config={"effort": "low"}`, `max_tokens=2000`, no thinking, no sampling parameters, no prefill. Review text travels as user content, never inside the system prompt.
- `ANTHROPIC_API_KEY` is set only on the Railway `airbnb-import` cron service, through the secret box. It is never printed, logged or put in chat.
- Anthropic is a data processor (ruling Q30): the privacy page must list it before the key is set on Railway.
- Backend first, additive migration. Frontend second; it ignores a missing `text_he`, so order is safe.
- Nothing is pushed or deployed, and `translate_reviews --apply` is never run on live data, without the owner's word.
- Migration number: `reviews/0005` (the Booking plan's migration moves to `0006`).

## Approaches considered

- A. Finish the old branch: translate at import and overwrite `text`. Least work, but loses the original and breaks the data rule.
- **B. Translate at import, keep both texts (`text` + `text_he`). Chosen.** Reversible, editable, one cheap call per new review, reuses the old branch's module.
- C. Translate on page view and cache. Adds latency, puts the key on the web service, can translate twice. Rejected.

## Design

1. `Review.text_he`: blank by default, max 1000 characters, editable in the admin.
2. `reviews/translate.py` (from the old branch): `needs_translation(text)` reuses `reviews.language.detect_language`; `translate_to_hebrew(text)` calls Haiku; errors `TranslationError` (retry later) and `UntranslatableError` (retry will not help).
3. Import: a non-Hebrew review is saved with the original in `text` and the translation in `text_he`. Temporary failure: not saved, next daily run retries, run exits non-zero. Untranslatable: saved without `text_he`, hidden as all imports.
4. `translate_reviews` command: fills a blank `text_he` for stored reviews; dry run unless `--apply`; never overwrites an existing `text_he`.
5. API: each review also carries `text_he`.
6. Admin and manage panel show the translation next to the original.
7. `reviews.js`: on the Hebrew page, show `text_he` when present (with the note "תורגם אוטומטית"), else `text`.

## My calls (owner can correct)

- The visible note "תורגם אוטומטית" is shown on translated cards (honest, one line to remove).
- The English-language reviews are translated too (anything that is not Hebrew).
- `translate_reviews --apply` also fills already approved reviews, so they change on the page at once; the dry run lists them first.

## Left to the builder

Exact admin layout, CSS of the note (reuse `.review-source` style), wording of log lines.
