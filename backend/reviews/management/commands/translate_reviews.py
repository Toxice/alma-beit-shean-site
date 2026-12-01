from django.core.management.base import BaseCommand, CommandError

from reviews.models import Review
from reviews.translate import TranslationError, clip_text, needs_translation, translate_to_hebrew


class Command(BaseCommand):
    help = "Fill text_he for stored reviews that are not in Hebrew. Dry run unless --apply. Never changes text."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="Save the translations (default: list only).")

    def handle(self, *args, **options):
        todo = [r for r in Review.objects.filter(text_he="") if needs_translation(r.text)]
        if not options["apply"]:
            for review in todo:
                self.stdout.write(f"#{review.pk} {review.author_name}: {review.text[:60]}")
            self.stdout.write(f"would translate {len(todo)}")
            return
        translated = failed = 0
        for review in todo:
            try:
                review.text_he = clip_text(translate_to_hebrew(review.text))
            except TranslationError as exc:
                self.stderr.write(f"could not translate review #{review.pk}: {exc}")
                failed += 1
                continue
            review.save(update_fields=["text_he"])
            translated += 1
        self.stdout.write(f"translated {translated}")
        if failed:
            raise CommandError(f"{failed} review(s) not translated")
