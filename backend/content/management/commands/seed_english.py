import json

from django.core.management.base import BaseCommand
from django.db import transaction

from content.management.commands.seed_content import SEED_DIR
from content.models import FaqItem, GalleryPhoto, GalleryTab


class Command(BaseCommand):
    help = (
        "Fill blank English fields from seed/content.json by matching the Hebrew text. "
        "Never overwrites an English value. Dry run unless --apply."
    )

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true", help="write the changes (default is a dry run)")

    def handle(self, *args, apply=False, **options):
        data = json.loads((SEED_DIR / "content.json").read_text(encoding="utf-8"))
        tabs = {t["title"]: {"title_en": t.get("title_en", "")} for t in data["gallery"]}
        alts = {p["alt"]: {"alt_text_en": p.get("alt_en", "")} for t in data["gallery"] for p in t["photos"]}
        faqs = {f["q"]: {"question_en": f.get("q_en", ""), "answer_en": f.get("a_en", "")} for f in data["faq"]}
        matched = filled = 0
        unmatched = []
        with transaction.atomic():
            for rows, hebrew_field, table in (
                (GalleryTab.objects.all(), "title", tabs),
                (GalleryPhoto.objects.all(), "alt_text", alts),
                (FaqItem.objects.all(), "question", faqs),
            ):
                for row in rows:
                    hebrew = getattr(row, hebrew_field)
                    if hebrew not in table:
                        unmatched.append(f"{row._meta.verbose_name}: {hebrew}")
                        continue
                    matched += 1
                    blank = {k: v for k, v in table[hebrew].items() if v and not getattr(row, k)}
                    for field, value in blank.items():
                        setattr(row, field, value)
                    if blank:
                        filled += len(blank)
                        if apply:
                            row.save(update_fields=list(blank))
        self.stdout.write(f"{'applied' if apply else 'dry run'}: matched {matched}, filled {filled}, unmatched {len(unmatched)}")
        for line in unmatched:
            self.stdout.write(f"  unmatched {line}")
