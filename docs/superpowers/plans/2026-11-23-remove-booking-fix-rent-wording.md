# Remove Booking.com link and fix "להשכיר" wording Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans. Steps use checkbox (`- [ ]`) syntax.

**Goal:** Remove the Booking.com link from the page end and change "להשכיר" to "לשכור" in the "מתאים למשפחות וזוגות" feature card.

**Architecture:** Static site served from `site/` (wrangler `assets.directory`). Two text edits in `site/index.html`; `check-copy.js` currently REQUIRES the Booking link, so its assertion flips first (TDD).

**Tech Stack:** Static HTML/CSS, Node check scripts, local `python -m http.server`.

**Spec:** User request 2026-11-23 (this conversation). Problem seen in Chrome at http://127.0.0.1:8791/: feature card text "ניתן להשכיר את כל המתחם לקבוצות ומשפחות גדולות." and CTA line "אפשר להזמין גם דרך Booking.com." (`site/index.html` lines 63 and 232).

## Global Constraints

- Only `site/index.html` and `check-copy.js` change. `public/` and `design-backup-2026-09-29/` stay untouched (not served).
- New card text is exactly: `ניתן לשכור את כל המתחם לקבוצות ומשפחות גדולות.`
- Do not push. User approves locally first.

## Review Focus

- Other Booking.com mentions in served files (`site/*.js`, `sitemap.xml`, JSON-LD `sameAs`): none expected; grep must return nothing.
- The empty `<p class="cta-alt">` must not remain (no blank gap).
- Unused `.cta-alt` CSS rules in `site/styles.css:243-245`: dead code once the line goes; remove them.

---

### Task 1: Remove Booking link and fix wording

**Files:**
- Modify: `check-copy.js:19-22`
- Modify: `site/index.html:63`, `site/index.html:232`
- Modify: `site/styles.css:243-245`

- [ ] **Step 1: Flip the check (failing test).** Replace the four lines at `check-copy.js:19-22` (the `bk`, `bkLinks`, and two `if` lines) with: if `html` matches `/booking\.com/i`, push `"index.html: Booking.com link must be removed"`; if `html` includes `ניתן להשכיר`, push `"index.html: use לשכור, not להשכיר"`.
- [ ] **Step 2: Run** `node check-copy.js`. Expected: FAIL with both new messages.
- [ ] **Step 3: Edit `site/index.html`.** Line 63: `להשכיר` to `לשכור`. Line 232: delete the whole `<p class="cta-alt">…</p>` line. Delete `.cta-alt` rules at `site/styles.css:243-245`.
- [ ] **Step 4: Run** `node check-copy.js && node check-links.js`. Expected: `OK: copy checks pass.` and links check passes. Run `grep -rni "booking" site` . Expected: no output.
- [ ] **Step 5: Verify in Chrome** at http://127.0.0.1:8791/ (feature card reads "לשכור"; CTA band has no Booking line). Then STOP and show the user. Commit and push only after approval.
