import shutil
import tempfile
from io import BytesIO
from pathlib import Path

from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from content.images import MAX_BYTES, to_web_jpeg, validate_upload
from content.models import FaqItem, GalleryPhoto, GalleryTab

TEMP_MEDIA = tempfile.mkdtemp()


def tearDownModule():
    shutil.rmtree(TEMP_MEDIA, ignore_errors=True)


def image_upload(size=(2400, 1200), fmt="JPEG", mode="RGB", color=(200, 100, 50), name="photo.jpg", exif=None):
    buf = BytesIO()
    kwargs = {"exif": exif} if exif is not None else {}
    Image.new(mode, size, color).save(buf, fmt, **kwargs)
    return SimpleUploadedFile(name, buf.getvalue(), content_type=f"image/{fmt.lower()}")


def make_photo(tab=None, **overrides):
    tab = tab or GalleryTab.objects.create(title="חדרי שינה")
    fields = dict(tab=tab, alt_text="חדר שינה זוגי", image=image_upload())
    fields.update(overrides)
    photo = GalleryPhoto(**fields)
    photo.save()
    return photo


def media_path(name):
    return Path(TEMP_MEDIA) / name


class ImagePipelineTests(TestCase):
    def test_large_photo_shrunk_to_1600_longest_side(self):
        content, width, height = to_web_jpeg(image_upload(size=(4000, 2000)))
        self.assertEqual((width, height), (1600, 800))
        with Image.open(content) as img:
            self.assertEqual(img.format, "JPEG")
            self.assertEqual(img.size, (1600, 800))

    def test_small_photo_not_upscaled(self):
        _, width, height = to_web_jpeg(image_upload(size=(800, 600)))
        self.assertEqual((width, height), (800, 600))

    def test_exif_rotation_applied(self):
        exif = Image.Exif()
        exif[0x0112] = 6  # "rotate 90° clockwise to view" - how phones store portrait shots
        _, width, height = to_web_jpeg(image_upload(size=(400, 200), exif=exif))
        self.assertEqual((width, height), (200, 400))

    def test_transparent_png_gets_white_background(self):
        upload = image_upload(size=(100, 100), fmt="PNG", mode="RGBA", color=(0, 0, 0, 0), name="logo.png")
        content, _, _ = to_web_jpeg(upload)
        with Image.open(content) as img:
            r, g, b = img.getpixel((50, 50))
        self.assertGreater(min(r, g, b), 240)

    def test_oversized_file_rejected(self):
        upload = SimpleUploadedFile("big.jpg", b"\xff" * (MAX_BYTES + 1), content_type="image/jpeg")
        with self.assertRaisesMessage(ValidationError, "15MB"):
            validate_upload(upload)

    def test_non_image_rejected_with_hebrew_message(self):
        heic_like = SimpleUploadedFile("IMG_0001.HEIC", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
        with self.assertRaisesMessage(ValidationError, "JPG או PNG"):
            validate_upload(heic_like)

    def test_valid_image_passes_and_file_is_rewound(self):
        upload = image_upload()
        validate_upload(upload)
        self.assertEqual(upload.tell(), 0)


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class GalleryPhotoTests(TestCase):
    def test_save_stores_web_jpeg_with_unique_name_and_size(self):
        photo = make_photo(image=image_upload(size=(3200, 1600)))
        self.assertRegex(photo.image.name, r"^gallery/[0-9a-f]{32}\.jpg$")
        self.assertEqual((photo.width, photo.height), (1600, 800))
        self.assertTrue(media_path(photo.image.name).exists())

    def test_alt_text_only_edit_keeps_same_file(self):
        photo = make_photo()
        name = photo.image.name
        photo.alt_text = "תיאור חדש"
        photo.save()
        photo.refresh_from_db()
        self.assertEqual(photo.image.name, name)
        self.assertTrue(media_path(name).exists())

    def test_replacing_image_deletes_old_file(self):
        photo = make_photo()
        old = photo.image.name
        photo.image = image_upload(color=(10, 200, 10))
        with self.captureOnCommitCallbacks(execute=True):
            photo.save()
        self.assertNotEqual(photo.image.name, old)
        self.assertFalse(media_path(old).exists())
        self.assertTrue(media_path(photo.image.name).exists())

    def test_deleting_photo_deletes_file(self):
        photo = make_photo()
        name = photo.image.name
        with self.captureOnCommitCallbacks(execute=True):
            photo.delete()
        self.assertFalse(media_path(name).exists())

    def test_deleting_tab_deletes_its_photo_files(self):
        tab = GalleryTab.objects.create(title="בחוץ")
        names = [make_photo(tab=tab).image.name for _ in range(2)]
        with self.captureOnCommitCallbacks(execute=True):
            tab.delete()
        self.assertEqual(GalleryPhoto.objects.count(), 0)
        for name in names:
            self.assertFalse(media_path(name).exists())


class FaqItemTests(TestCase):
    def test_answer_over_1000_chars_rejected(self):
        item = FaqItem(question="שאלה?", answer="א" * 1001)
        with self.assertRaises(ValidationError):
            item.full_clean()

    def test_items_ordered_by_order_field(self):
        FaqItem.objects.create(question="שנייה?", answer="ב", order=2)
        FaqItem.objects.create(question="ראשונה?", answer="א", order=1)
        self.assertEqual([f.question for f in FaqItem.objects.all()], ["ראשונה?", "שנייה?"])


from django.contrib.auth import get_user_model
from django.urls import reverse


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class ContentAdminTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("owner", "owner@example.com", "pw-123456")

    def test_owner_sees_gallery_and_faq_pages(self):
        self.client.force_login(self.owner)
        photo = make_photo()
        for url in [
            reverse("admin:content_gallerytab_changelist"),
            reverse("admin:content_gallerytab_add"),
            reverse("admin:content_gallerytab_change", args=[photo.tab.pk]),
            reverse("admin:content_faqitem_changelist"),
            reverse("admin:content_faqitem_add"),
        ]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 200)

    def test_tab_page_shows_photo_thumbnail(self):
        self.client.force_login(self.owner)
        photo = make_photo()
        response = self.client.get(reverse("admin:content_gallerytab_change", args=[photo.tab.pk]))
        # The <img> itself, not just Django's "currently: <link>" text for the file field.
        self.assertContains(response, f'<img src="{photo.image.url}"')

    def test_anonymous_redirected_to_login(self):
        for url in [reverse("admin:content_gallerytab_changelist"), reverse("admin:content_faqitem_changelist")]:
            with self.subTest(url=url):
                self.assertEqual(self.client.get(url).status_code, 302)


import json

from django.conf import settings


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class ContentApiTests(TestCase):
    def get_json(self):
        response = self.client.get(reverse("content:api"))
        self.assertEqual(response.status_code, 200)
        return response, json.loads(response.content)

    def test_shape_order_and_absolute_urls(self):
        second = GalleryTab.objects.create(title="חדרי רחצה", order=2)
        first = GalleryTab.objects.create(title="חדרי שינה", order=1)
        make_photo(tab=first, alt_text="שנייה", order=2)
        make_photo(tab=first, alt_text="ראשונה", order=1)
        make_photo(tab=second, alt_text="אמבטיה")
        FaqItem.objects.create(question="ב?", answer="2", order=2)
        FaqItem.objects.create(question="א?", answer="1", order=1)

        _, data = self.get_json()

        self.assertEqual([t["title"] for t in data["gallery"]], ["חדרי שינה", "חדרי רחצה"])
        photos = data["gallery"][0]["photos"]
        self.assertEqual([p["alt"] for p in photos], ["ראשונה", "שנייה"])
        self.assertTrue(photos[0]["url"].startswith("http://testserver/media/gallery/"))
        self.assertEqual((photos[0]["width"], photos[0]["height"]), (1600, 800))
        self.assertEqual(data["faq"], [{"q": "א?", "a": "1"}, {"q": "ב?", "a": "2"}])

    def test_empty_tab_omitted(self):
        GalleryTab.objects.create(title="ריקה")
        make_photo()
        _, data = self.get_json()
        self.assertEqual([t["title"] for t in data["gallery"]], ["חדרי שינה"])

    def test_answer_text_returned_raw(self):
        FaqItem.objects.create(question="<b>שאלה</b>?", answer="שורה 1\nשורה 2 <script>x</script>")
        _, data = self.get_json()
        self.assertEqual(data["faq"][0]["a"], "שורה 1\nשורה 2 <script>x</script>")

    def test_cors_header_is_site_origin(self):
        response, _ = self.get_json()
        self.assertEqual(response["Access-Control-Allow-Origin"], settings.SITE_ORIGIN)

    def test_post_not_allowed(self):
        self.assertEqual(self.client.post(reverse("content:api")).status_code, 405)

    def test_media_served_with_long_cache(self):
        photo = make_photo()
        response = self.client.get(photo.image.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Cache-Control"], "public, max-age=31536000, immutable")
        self.assertTrue(b"".join(response.streaming_content))

    def test_missing_media_is_404(self):
        self.assertEqual(self.client.get("/media/gallery/missing.jpg").status_code, 404)


from io import StringIO

from django.core.management import call_command


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class SeedContentTests(TestCase):
    def seed(self):
        out = StringIO()
        call_command("seed_content", stdout=out)
        return out.getvalue()

    def test_seeds_current_site_content_in_order(self):
        self.seed()
        self.assertEqual(
            [t.title for t in GalleryTab.objects.all()],
            ["פנים הבית", "חדרי שינה", "חדרי רחצה", "בחוץ"],
        )
        self.assertEqual(GalleryPhoto.objects.count(), 15)
        self.assertEqual(FaqItem.objects.count(), 6)
        first = GalleryTab.objects.first().photos.first()
        self.assertEqual(first.alt_text, "סלון")
        self.assertLessEqual(max(first.width, first.height), 1600)
        self.assertTrue(media_path(first.image.name).exists())
        self.assertEqual(FaqItem.objects.last().question, "האם יש בתי כנסת בקרבת המתחם?")

    def test_second_run_changes_nothing(self):
        self.seed()
        names = sorted(GalleryPhoto.objects.values_list("image", flat=True))
        self.assertIn("already seeded", self.seed())
        self.assertEqual(sorted(GalleryPhoto.objects.values_list("image", flat=True)), names)
        self.assertEqual(FaqItem.objects.count(), 6)

    def test_skips_when_owner_already_added_content(self):
        FaqItem.objects.create(question="שאלה של הבעלים?", answer="תשובה")
        self.assertIn("already seeded", self.seed())
        self.assertEqual(GalleryTab.objects.count(), 0)
        self.assertEqual(FaqItem.objects.count(), 1)


from django.db import transaction


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class ReviewFixTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser("owner2", "o2@example.com", "pw-123456")
        self.client.force_login(self.owner)

    def inline_post(self, tab, photos, title=None):
        data = {
            "title": title or tab.title,
            "photos-TOTAL_FORMS": str(len(photos)),
            "photos-INITIAL_FORMS": str(sum(1 for p in photos if p.get("id"))),
            "photos-MIN_NUM_FORMS": "0",
            "photos-MAX_NUM_FORMS": "1000",
        }
        for i, p in enumerate(photos):
            for key, value in p.items():
                data[f"photos-{i}-{key}"] = value
        return data

    def test_tab_saves_even_if_an_existing_photo_file_is_missing(self):
        photo = make_photo()
        media_path(photo.image.name).unlink()  # file lost on disk (volume mistake, manual cleanup)
        url = reverse("admin:content_gallerytab_change", args=[photo.tab.pk])
        data = self.inline_post(photo.tab, [{"id": str(photo.pk), "tab": str(photo.tab.pk), "alt_text": "תיאור חדש", "order": "1"}])
        response = self.client.post(url, data)
        self.assertEqual(response.status_code, 302)
        photo.refresh_from_db()
        self.assertEqual(photo.alt_text, "תיאור חדש")

    def test_rolled_back_replace_keeps_old_file(self):
        photo = make_photo()
        old = photo.image.name
        with self.captureOnCommitCallbacks(execute=True):
            try:
                with transaction.atomic():
                    photo.image = image_upload(color=(1, 2, 3))
                    photo.save()
                    raise RuntimeError("db error during save")
            except RuntimeError:
                pass
        self.assertTrue(media_path(old).exists())

    def test_heic_upload_in_admin_shows_jpg_png_message(self):
        heic = SimpleUploadedFile("IMG_0001.HEIC", b"\x00\x00\x00\x18ftypheic" + b"\x00" * 64)
        data = self.inline_post(None, [{"alt_text": "תמונה", "order": "1", "image": heic}], title="אייפון")
        response = self.client.post(reverse("admin:content_gallerytab_add"), data)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "JPG או PNG")
        self.assertEqual(GalleryTab.objects.count(), 0)


class EnglishFieldTests(TestCase):
    def test_english_fields_default_blank(self):
        tab = GalleryTab.objects.create(title="א")
        photo = make_photo(tab=tab)
        faq = FaqItem.objects.create(question="ש?", answer="ת")
        self.assertEqual((tab.title_en, photo.alt_text_en, faq.question_en, faq.answer_en), ("", "", "", ""))

    def test_faq_answer_en_over_1000_rejected(self):
        faq = FaqItem(question="ש?", answer="ת", answer_en="a" * 1001)
        with self.assertRaises(ValidationError):
            faq.full_clean()

    def test_pick_lang(self):
        from django.test import RequestFactory

        from content.lang import pick_lang

        rf = RequestFactory()
        self.assertEqual(pick_lang(rf.get("/", {"lang": "en"})), "en")
        self.assertEqual(pick_lang(rf.get("/", {"lang": "fr"})), "he")
        self.assertEqual(pick_lang(rf.get("/")), "he")


class ContentApiEnglishTests(TestCase):
    def get_json(self, query="?lang=en"):
        response = self.client.get(reverse("content:api") + query)
        self.assertEqual(response.status_code, 200)
        return json.loads(response.content)

    def test_default_response_has_lang_he_and_old_shape(self):
        make_photo(alt_text="חדר", tab=GalleryTab.objects.create(title="שינה", title_en="Bedrooms"))
        FaqItem.objects.create(question="ש?", answer="ת", question_en="Q?", answer_en="A")
        data = self.get_json("")
        self.assertEqual(set(data), {"lang", "gallery", "faq"})
        self.assertEqual(data["lang"], "he")
        self.assertEqual(data["gallery"][0]["title"], "שינה")
        self.assertEqual(data["gallery"][0]["photos"][0]["alt"], "חדר")
        self.assertEqual(data["faq"], [{"q": "ש?", "a": "ת"}])

    def test_en_returns_english_fields(self):
        tab = GalleryTab.objects.create(title="שינה", title_en="Bedrooms")
        make_photo(tab=tab, alt_text="מיטה", alt_text_en="Double bed")
        FaqItem.objects.create(question="ש?", answer="ת", question_en="Is there a pool?", answer_en="No.")
        data = self.get_json()
        self.assertEqual(data["lang"], "en")
        self.assertEqual(data["gallery"][0]["title"], "Bedrooms")
        self.assertEqual(data["gallery"][0]["photos"][0]["alt"], "Double bed")
        self.assertEqual(data["faq"], [{"q": "Is there a pool?", "a": "No."}])

    def test_en_skips_tab_without_title_en(self):
        make_photo(tab=GalleryTab.objects.create(title="שינה"), alt_text_en="Bed")
        self.assertEqual(self.get_json()["gallery"], [])

    def test_en_skips_faq_missing_question_or_answer(self):
        FaqItem.objects.create(question="א?", answer="א", question_en="Q only")
        FaqItem.objects.create(question="ב?", answer="ב", answer_en="A only")
        FaqItem.objects.create(question="ג?", answer="ג", question_en="Both?", answer_en="Yes.")
        self.assertEqual(self.get_json()["faq"], [{"q": "Both?", "a": "Yes."}])

    def test_en_photo_alt_falls_back_to_english_tab_title_never_hebrew(self):
        make_photo(tab=GalleryTab.objects.create(title="סלון", title_en="Living room"), alt_text="סלון מרווח")
        data = self.get_json()
        self.assertEqual(data["gallery"][0]["photos"][0]["alt"], "Living room")
        self.assertNotIn("סלון", json.dumps(data, ensure_ascii=False))

    def test_unknown_lang_is_hebrew(self):
        FaqItem.objects.create(question="ש?", answer="ת", question_en="Q?", answer_en="A")
        data = self.get_json("?lang=fr")
        self.assertEqual((data["lang"], data["faq"]), ("he", [{"q": "ש?", "a": "ת"}]))

    def test_en_text_returned_raw(self):
        FaqItem.objects.create(question="ש?", answer="ת", question_en="<b>Q</b>?", answer_en="Line 1\nLine 2 <script>x</script>")
        self.assertEqual(self.get_json()["faq"][0]["a"], "Line 1\nLine 2 <script>x</script>")

    def test_query_count_is_three(self):
        make_photo(tab=GalleryTab.objects.create(title="א", title_en="A"))
        FaqItem.objects.create(question="ש?", answer="ת")
        for query in ("?lang=en", ""):
            with self.subTest(query=query), self.assertNumQueries(3):
                self.client.get(reverse("content:api") + query)


class ContentAdminEnglishTests(TestCase):
    def setUp(self):
        owner = get_user_model().objects.create_superuser("owner", "owner@example.com", "pw-123456")
        self.client.force_login(owner)

    def test_english_fields_editable_on_tab_photo_faq_pages(self):
        photo = make_photo()
        response = self.client.get(reverse("admin:content_gallerytab_change", args=[photo.tab.pk]))
        self.assertContains(response, "כותרת באנגלית")
        self.assertContains(response, "תיאור התמונה באנגלית")
        response = self.client.get(reverse("admin:content_faqitem_add"))
        self.assertContains(response, "שאלה באנגלית")
        self.assertContains(response, "תשובה באנגלית")
        self.assertContains(response, "English (מוצג בעמוד האנגלי)")

    def test_list_shows_english_missing_flag(self):
        GalleryTab.objects.create(title="חסרה")
        GalleryTab.objects.create(title="שלמה", title_en="Ready")
        url = reverse("admin:content_gallerytab_changelist")
        self.assertContains(self.client.get(url), "אנגלית מוכנה")
        response = self.client.get(url, {"english": "missing"})
        self.assertContains(response, "חסרה")
        self.assertNotContains(response, "שלמה")
        faq_url = reverse("admin:content_faqitem_changelist")
        FaqItem.objects.create(question="חסרה?", answer="ת")
        FaqItem.objects.create(question="מלאה?", answer="ת", question_en="Q?", answer_en="A")
        response = self.client.get(faq_url, {"english": "missing"})
        self.assertContains(response, "חסרה?")
        self.assertNotContains(response, "מלאה?")


@override_settings(MEDIA_ROOT=TEMP_MEDIA)
class SeedEnglishTests(TestCase):
    def setUp(self):
        call_command("seed_content", stdout=StringIO())
        # seed_content now fills English too; blank it so seed_english has work to do.
        GalleryTab.objects.update(title_en="")
        GalleryPhoto.objects.update(alt_text_en="")
        FaqItem.objects.update(question_en="", answer_en="")

    def run_seed(self, *args):
        out = StringIO()
        call_command("seed_english", *args, stdout=out)
        return out.getvalue()

    def test_dry_run_changes_nothing(self):
        out = self.run_seed()
        self.assertIn("dry run", out)
        self.assertFalse(GalleryTab.objects.exclude(title_en="").exists())
        self.assertFalse(FaqItem.objects.exclude(answer_en="").exists())

    def test_apply_fills_blank_fields_by_hebrew_match(self):
        out = self.run_seed("--apply")
        self.assertIn("unmatched 0", out)
        self.assertEqual(GalleryTab.objects.get(title="חדרי שינה").title_en, "Bedrooms")
        self.assertFalse(GalleryPhoto.objects.filter(alt_text_en="").exists())
        self.assertFalse(FaqItem.objects.filter(question_en="").exists())
        self.assertFalse(FaqItem.objects.filter(answer_en="").exists())

    def test_never_overwrites_owner_english(self):
        GalleryTab.objects.filter(title="חדרי שינה").update(title_en="Sleeping rooms")
        self.run_seed("--apply")
        self.assertEqual(GalleryTab.objects.get(title="חדרי שינה").title_en, "Sleeping rooms")

    def test_reports_unmatched_rows(self):
        FaqItem.objects.create(question="שאלה ישנה?", answer="תשובה ישנה")
        out = self.run_seed("--apply")
        self.assertIn("unmatched 1", out)
        self.assertIn("שאלה ישנה?", out)
        self.assertEqual(FaqItem.objects.get(question="שאלה ישנה?").question_en, "")
