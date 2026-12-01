from django.core.management.base import BaseCommand, CommandError

from reviews.models import Review
from reviews.translate import (
    TranslationError,
    clip_text,
    needs_name_translation,
    needs_translation,
    translate_to_hebrew,
    transliterate_name_to_hebrew,
)


class Command(BaseCommand):
    help = (
        "Fill text_he and author_name_he for stored reviews that are not in Hebrew. "
        "Dry run unless --apply. Never changes text or author_name, never overwrites a filled field."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Save the translations (default: list only).")

    def handle(self, *args, **options):
        reviews = list(Review.objects.all())
        texts = [r for r in reviews if not r.text_he and needs_translation(r.text)]
        names = [r for r in reviews if not r.author_name_he and needs_name_translation(r.author_name)]
        if not options["apply"]:
            for review in texts:
                self.stdout.write(f"#{review.pk} {review.author_name}: {review.text[:60]}")
            self.stdout.write(f"would translate {len(texts)}, names {len(names)}")
            return
        done_texts = done_names = failed = 0
        for review in texts:
            try:
                review.text_he = clip_text(translate_to_hebrew(review.text))
            except TranslationError as exc:
                self.stderr.write(f"could not translate review #{review.pk}: {exc}")
                failed += 1
                continue
            review.save(update_fields=["text_he"])
            done_texts += 1
        for review in names:
            try:
                review.author_name_he = transliterate_name_to_hebrew(review.author_name)
            except TranslationError as exc:
                self.stderr.write(f"could not write the name of review #{review.pk} in Hebrew: {exc}")
                failed += 1
                continue
            review.save(update_fields=["author_name_he"])
            done_names += 1
        self.stdout.write(f"translated {done_texts}, names {done_names}")
        if failed:
            raise CommandError(f"{failed} item(s) not translated")
