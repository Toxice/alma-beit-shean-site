import json
import os
import re
from datetime import datetime
from urllib.error import URLError
from urllib.request import Request, urlopen

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from reviews.models import Review
from reviews.translate import (
    TranslationError,
    UntranslatableError,
    clip_text,
    needs_name_translation,
    needs_translation,
    translate_to_hebrew,
    transliterate_name_to_hebrew,
)

ACTOR = "tri_angle~airbnb-reviews-scraper"
# Both Alma listings; AIRBNB_LISTING_URL overrides this with comma-separated URLs.
DEFAULT_LISTING_URLS = (
    "https://www.airbnb.com/rooms/1771157482793114563",
    "https://www.airbnb.com/rooms/1799308351489748449",
)
TIMEOUT_SECONDS = 300  # Apify's cap for run-sync endpoints
MAX_TEXT = 1000
MAX_NAME = 100
# Apify bills per review returned; newest 10 a day keeps the cost flat (~$1.50/month max).
MAX_REVIEWS = 10
FALLBACK_NAME = "אורח/ת"
LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)  # Airbnb text uses <br/> for new lines


def fetch_reviews(token, listing_url):
    """Run the Apify actor and return its dataset items. Raises CommandError on any failure."""
    request = Request(
        f"https://api.apify.com/v2/acts/{ACTOR}/run-sync-get-dataset-items",
        data=json.dumps(
            {"startUrls": [{"url": listing_url}], "maxReviewsPerListing": MAX_REVIEWS, "sortBy": "most-recent"}
        ).encode(),
        headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            items = json.loads(response.read())
    except (URLError, TimeoutError, ValueError) as exc:  # ValueError covers bad JSON
        raise CommandError(f"Apify request failed: {exc}") from exc
    if not isinstance(items, list):
        raise CommandError(f"Apify returned {type(items).__name__}, expected a list")
    return items


def to_fields(item):
    """Map one Apify item to Review fields, or None if it can't be shown."""
    if not isinstance(item, dict):
        return None
    review_id = item.get("id")
    text = item.get("text")
    text = LINE_BREAK.sub("\n", text).strip() if isinstance(text, str) else ""
    if review_id in (None, "") or not text:
        return None
    try:
        created = datetime.fromisoformat(item["createdAt"])
    except (KeyError, TypeError, ValueError):
        return None
    text = clip_text(text, MAX_TEXT)
    reviewer = item.get("reviewer") if isinstance(item.get("reviewer"), dict) else {}
    name = reviewer.get("firstName")
    name = (name.strip() if isinstance(name, str) else "") or FALLBACK_NAME
    return {
        "author_name": name[:MAX_NAME],
        "text": text,
        # Airbnb hides the stay date; reviews come within 14 days of checkout, so the month is close enough.
        "stay_month": created.month,
        "stay_year": created.year,
        "source": Review.Source.AIRBNB,
        "external_id": str(review_id),
        "is_approved": False,  # imports wait for the owner to approve them in the panel
    }


class Command(BaseCommand):
    help = "Import new Airbnb reviews of the Alma listings through Apify."

    def handle(self, *args, **options):
        token = os.environ.get("APIFY_TOKEN")
        if not token:
            raise CommandError("APIFY_TOKEN is not set")
        listing_urls = [u.strip() for u in os.environ.get("AIRBNB_LISTING_URL", "").split(",") if u.strip()]

        # One broken listing must not block the others: save what worked, then fail the run so it shows up.
        # Saving skips known ids, so the next run safely retries the failed listing.
        items, errors = [], []
        for url in listing_urls or DEFAULT_LISTING_URLS:
            try:
                items += fetch_reviews(token, url)
            except CommandError as exc:
                errors.append(exc)
        known = set(Review.objects.exclude(external_id=None).values_list("external_id", flat=True))
        created = skipped = translated = held = failed = 0
        # shortcut: translating inside the transaction, fine for 10 reviews a day, move it out if MAX_REVIEWS grows
        with transaction.atomic():
            for index, item in enumerate(items):
                fields = to_fields(item)
                if fields is None:
                    self.stderr.write(f"skipped unusable item #{index}")
                    skipped += 1
                elif fields["external_id"] in known:
                    skipped += 1
                else:
                    if needs_name_translation(fields["author_name"]):
                        try:
                            fields["author_name_he"] = transliterate_name_to_hebrew(fields["author_name"])
                        except TranslationError as exc:
                            # A missing Hebrew name never blocks the review; translate_reviews fills it later.
                            self.stderr.write(f"no Hebrew name for review {fields['external_id']}: {exc}")
                    if needs_translation(fields["text"]):
                        try:
                            fields["text_he"] = clip_text(translate_to_hebrew(fields["text"]), MAX_TEXT)
                            translated += 1
                        except UntranslatableError as exc:
                            # Retrying cannot help: keep the original, hidden like every import, for the owner.
                            self.stderr.write(f"no translation for review {fields['external_id']}: {exc}")
                            held += 1
                        except TranslationError as exc:
                            # Not saved, so the next daily run sees it as new and retries.
                            self.stderr.write(f"could not translate review {fields['external_id']}: {exc}")
                            failed += 1
                            continue
                    Review.objects.create(**fields)
                    known.add(fields["external_id"])
                    created += 1
        self.stdout.write(
            f"fetched {len(items)}, created {created}, skipped {skipped}, translated {translated}, held {held}"
        )
        if errors:
            raise CommandError(f"{len(errors)} listing(s) failed: {errors[0]}")
        if failed:
            raise CommandError(f"{failed} review(s) not saved, translation failed; the next run retries")
