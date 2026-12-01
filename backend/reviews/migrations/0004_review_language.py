from django.db import migrations, models


def _detect(text):
    # Inline copy of reviews.language.detect_language: a migration must not import app code that can change.
    letters = [c for c in text if c.isalpha()]
    if not letters:
        return ""
    for code, test in (
        ("he", lambda c: "\u0590" <= c <= "\u05ff"),
        ("ru", lambda c: "\u0400" <= c <= "\u04ff"),
        ("en", lambda c: c.isascii()),
    ):
        if sum(map(test, letters)) / len(letters) >= 0.5:
            return code
    return "other"


def backfill_language(apps, schema_editor):
    Review = apps.get_model("reviews", "Review")
    for review in Review.objects.filter(language=""):
        language = _detect(review.text)
        if language:
            Review.objects.filter(pk=review.pk).update(language=language)


class Migration(migrations.Migration):

    dependencies = [
        ('reviews', '0003_review_source_external_id'),
    ]

    operations = [
        migrations.AddField(
            model_name='review',
            name='language',
            field=models.CharField(blank=True, db_default='', default='', max_length=8, verbose_name='שפת ההמלצה'),
        ),
        migrations.RunPython(backfill_language, migrations.RunPython.noop),
    ]
