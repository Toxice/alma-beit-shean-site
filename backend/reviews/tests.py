import json
import os
import subprocess
import sys
from datetime import date, timedelta
from io import StringIO
from pathlib import Path
from unittest import mock
from urllib.error import URLError

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from reviews import views
from reviews.models import Review

VALID_POST = {"author_name": "נועה לוי", "text": "חופשה נהדרת, המקום מאובזר ונקי.", "stay_month": 7, "stay_year": 2025}


def make_review(**overrides):
    fields = dict(
        author_name="דנה כהן",
        text="היה מקסים, נקי ושקט. נחזור!",
        stay_month=8,
        stay_year=2025,
    )
    fields.update(overrides)
    return Review(**fields)


class ReviewModelTests(TestCase):
    def test_valid_review_passes_and_defaults_to_pending(self):
        review = make_review()
        review.full_clean()
        review.save()
        self.assertFalse(review.is_approved)

    def test_future_stay_date_rejected(self):
        today = date.today()
        year, month = (today.year + 1, 1) if today.month == 12 else (today.year, today.month + 1)
        with self.assertRaises(ValidationError):
            make_review(stay_year=year, stay_month=month).full_clean()

    def test_current_month_allowed(self):
        today = date.today()
        make_review(stay_year=today.year, stay_month=today.month).full_clean()

    def test_text_too_short_rejected(self):
        with self.assertRaises(ValidationError):
            make_review(text="קצר").full_clean()

    def test_text_too_long_rejected(self):
        with self.assertRaises(ValidationError):
            make_review(text="א" * 1001).full_clean()

    def test_month_out_of_range_rejected(self):
        with self.assertRaises(ValidationError):
            make_review(stay_month=13).full_clean()

    def test_year_before_first_year_rejected(self):
        with self.assertRaises(ValidationError):
            make_review(stay_year=2019).full_clean()

    def test_name_required(self):
        with self.assertRaises(ValidationError):
            make_review(author_name="").full_clean()

    def test_ordering_newest_stay_first(self):
        make_review(stay_year=2024, stay_month=5).save()
        make_review(stay_year=2025, stay_month=1).save()
        make_review(stay_year=2024, stay_month=11).save()
        got = [(r.stay_year, r.stay_month) for r in Review.objects.all()]
        self.assertEqual(got, [(2025, 1), (2024, 11), (2024, 5)])

    def test_new_review_defaults_to_site_source(self):
        review = make_review()
        review.save()
        self.assertEqual(review.source, Review.Source.SITE)
        self.assertIsNone(review.external_id)

    def test_many_site_reviews_without_external_id_allowed(self):
        make_review().save()
        make_review().save()  # two NULL external_ids must not clash
        self.assertEqual(Review.objects.count(), 2)


@override_settings(SITE_ORIGIN="https://alma-hosting.co.il")
class ReviewsApiTests(TestCase):
    def setUp(self):
        make_review(text="מאושרת ומומלצת מאוד", is_approved=True).save()
        make_review(text="ממתינה לאישור עדיין").save()

    def test_returns_only_approved(self):
        data = self.client.get(reverse("reviews:api")).json()
        self.assertEqual([r["text"] for r in data["reviews"]], ["מאושרת ומומלצת מאוד"])

    def test_payload_has_exact_keys_no_personal_data(self):
        review = self.client.get(reverse("reviews:api")).json()["reviews"][0]
        self.assertEqual(set(review), {"name", "name_he", "text", "stay_month", "stay_year", "text_he", "source", "language"})

    def test_payload_includes_source(self):
        make_review(text="מאירבנבי עם מקור", is_approved=True, source=Review.Source.AIRBNB, external_id="42").save()
        sources = {r["text"]: r["source"] for r in self.client.get(reverse("reviews:api")).json()["reviews"]}
        self.assertEqual(sources, {"מאושרת ומומלצת מאוד": "site", "מאירבנבי עם מקור": "airbnb"})

    def test_cors_header_allows_only_site_origin(self):
        response = self.client.get(reverse("reviews:api"))
        self.assertEqual(response["Access-Control-Allow-Origin"], "https://alma-hosting.co.il")

    def test_not_cached_so_approval_shows_immediately(self):
        self.assertEqual(self.client.get(reverse("reviews:api"))["Cache-Control"], "no-cache")

    def test_post_not_allowed(self):
        self.assertEqual(self.client.post(reverse("reviews:api")).status_code, 405)


class WriteReviewTests(TestCase):
    def test_form_open_without_login(self):
        response = self.client.get(reverse("reviews:write"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="author_name"')
        self.assertNotContains(response, "אישור")

    def test_submit_creates_pending_review(self):
        response = self.client.post(reverse("reviews:write"), VALID_POST)
        self.assertRedirects(response, reverse("reviews:thanks"))
        review = Review.objects.get()
        self.assertEqual(review.author_name, "נועה לוי")
        self.assertFalse(review.is_approved)

    def test_cannot_self_approve(self):
        self.client.post(reverse("reviews:write"), {**VALID_POST, "is_approved": "on"})
        self.assertFalse(Review.objects.get().is_approved)

    def test_future_date_shows_hebrew_error_and_saves_nothing(self):
        response = self.client.post(
            reverse("reviews:write"), {**VALID_POST, "stay_month": 12, "stay_year": date.today().year + 1}
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "תאריך השהות לא יכול להיות בעתיד.")
        self.assertFalse(Review.objects.exists())

    def test_honeypot_filled_is_silently_dropped(self):
        response = self.client.post(reverse("reviews:write"), {**VALID_POST, "website": "http://spam"})
        self.assertRedirects(response, reverse("reviews:thanks"))
        self.assertFalse(Review.objects.exists())

    def test_thanks_page(self):
        response = self.client.get(reverse("reviews:thanks"))
        self.assertContains(response, "תודה על ההמלצה!")
        self.assertNotContains(response, "אישור")


class ManagePanelTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user("owner", password="pw-owner-123", is_staff=True)
        self.guest = User.objects.create_user("guest", password="pw-guest-123")
        self.review = make_review()
        self.review.save()

    def make_airbnb(self):
        review = make_review(text="ייבוא מאירבנבי מאושר", is_approved=True, source=Review.Source.AIRBNB, external_id="77")
        review.save()
        return review

    def test_delete_on_airbnb_review_hides_it(self):
        review = self.make_airbnb()
        self.client.force_login(self.owner)
        self.client.post(reverse("reviews:manage_action", args=[review.pk]), {"action": "delete"})
        review.refresh_from_db()  # still exists, so the next import won't recreate it
        self.assertFalse(review.is_approved)

    def test_panel_labels_airbnb_and_offers_no_delete(self):
        review = self.make_airbnb()
        self.client.force_login(self.owner)
        html = self.client.get(reverse("reviews:manage")).content.decode()
        start = html.rindex("<article", 0, html.index(review.text))
        card = html[start : html.index("</article>", start)]
        self.assertIn("Airbnb", card)
        self.assertNotIn('value="delete"', card)
        self.assertIn('value="delete"', html)  # the site review still has its delete button

    def test_anonymous_redirected_to_themed_login(self):
        response = self.client.get(reverse("reviews:manage"))
        self.assertRedirects(response, "/reviews/manage/login/?next=/reviews/manage/", fetch_redirect_response=False)
        self.assertTemplateUsed(self.client.get("/reviews/manage/login/"), "reviews/manage_login.html")

    def test_non_staff_forbidden(self):
        self.client.force_login(self.guest)
        # 403, not a redirect: login page would bounce a logged-in user straight back (loop).
        self.assertEqual(self.client.get(reverse("reviews:manage")).status_code, 403)

    def test_owner_sees_pending_review(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("reviews:manage"))
        self.assertContains(response, self.review.text)

    def test_panel_links_to_gallery_and_faq_editing(self):
        self.client.force_login(self.owner)
        response = self.client.get(reverse("reviews:manage"))
        self.assertContains(response, f'href="{reverse("admin:content_gallerytab_changelist")}"')
        self.assertContains(response, f'href="{reverse("admin:content_faqitem_changelist")}"')

    def test_admin_links_back_to_panel(self):
        self.owner.is_superuser = True
        self.owner.save()
        self.client.force_login(self.owner)
        response = self.client.get(reverse("admin:content_faqitem_changelist"))
        self.assertContains(response, f'href="{reverse("reviews:manage")}"')

    def test_owner_login_with_password(self):
        response = self.client.post("/reviews/manage/login/", {"username": "owner", "password": "pw-owner-123"})
        self.assertRedirects(response, reverse("reviews:manage"), fetch_redirect_response=False)

    def test_approve_hide_delete(self):
        self.client.force_login(self.owner)
        url = reverse("reviews:manage_action", args=[self.review.pk])
        self.client.post(url, {"action": "approve"})
        self.review.refresh_from_db()
        self.assertTrue(self.review.is_approved)
        self.client.post(url, {"action": "hide"})
        self.review.refresh_from_db()
        self.assertFalse(self.review.is_approved)
        self.client.post(url, {"action": "delete"})
        self.assertFalse(Review.objects.exists())

    def test_action_requires_post_and_staff(self):
        url = reverse("reviews:manage_action", args=[self.review.pk])
        self.client.force_login(self.guest)
        self.client.post(url, {"action": "approve"})
        self.review.refresh_from_db()
        self.assertFalse(self.review.is_approved)
        self.client.force_login(self.owner)
        self.assertEqual(self.client.get(url).status_code, 405)

    def test_logout(self):
        self.client.force_login(self.owner)
        self.client.post(reverse("reviews:manage_logout"))
        self.assertEqual(self.client.get(reverse("reviews:manage")).status_code, 302)


class ReviewAdminTests(TestCase):
    def test_admin_cannot_delete_airbnb_review(self):
        from django.contrib.admin.sites import site

        admin = site._registry[Review]
        owner = get_user_model().objects.create_superuser("root", password="pw-root-123")
        request = mock.Mock(user=owner)
        airbnb = make_review(source=Review.Source.AIRBNB, external_id="9")
        airbnb.save()
        site_review = make_review()
        site_review.save()
        self.assertFalse(admin.has_delete_permission(request, airbnb))
        self.assertTrue(admin.has_delete_permission(request, site_review))


class AbuseLimitTests(TestCase):
    def setUp(self):
        cache.clear()
        get_user_model().objects.create_user("owner", password="pw-owner-123", is_staff=True)

    def test_write_capped_per_hour_nothing_saved(self):
        Review.objects.bulk_create([make_review() for _ in range(views.REVIEWS_PER_HOUR)])
        response = self.client.post(reverse("reviews:write"), VALID_POST)
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, VALID_POST["text"], status_code=429)  # typed text not lost
        self.assertEqual(Review.objects.count(), views.REVIEWS_PER_HOUR)

    def test_write_cap_ignores_older_reviews(self):
        Review.objects.bulk_create([make_review() for _ in range(views.REVIEWS_PER_HOUR)])
        Review.objects.update(created_at=timezone.now() - timedelta(hours=2))
        self.assertRedirects(self.client.post(reverse("reviews:write"), VALID_POST), reverse("reviews:thanks"))

    def test_login_locked_after_failures_even_with_right_password(self):
        url = reverse("reviews:manage_login")
        for _ in range(views.LOGIN_FAILURES_LIMIT):
            self.assertEqual(self.client.post(url, {"username": "owner", "password": "wrong"}).status_code, 200)
        response = self.client.post(url, {"username": "owner", "password": "pw-owner-123"})
        self.assertEqual(response.status_code, 429)
        self.assertNotIn("_auth_user_id", self.client.session)

    def test_failure_after_counter_expired_starts_fresh(self):
        url = reverse("reviews:manage_login")
        self.client.post(url, {"username": "owner", "password": "wrong"})
        cache.delete(views.LOGIN_FAILURES_KEY + ":")  # expired or evicted; no CF header = the shared key
        self.assertEqual(self.client.post(url, {"username": "owner", "password": "wrong"}).status_code, 200)
        self.assertEqual(cache.get(views.LOGIN_FAILURES_KEY + ":"), 1)

    def test_ipv6_addresses_of_one_64_prefix_share_a_lock(self):
        # An attacker owns a whole /64; a counter per full address would give every guess a fresh counter.
        get_user_model().objects.create_user("owner3", password="a-correct-pass-123", is_staff=True)
        url = reverse("reviews:manage_login")
        for i in range(views.LOGIN_FAILURES_LIMIT):
            self.client.post(url, {"username": "owner3", "password": "wrong"}, HTTP_CF_CONNECTING_IP=f"2001:db8:1:2::{i + 1:x}")
        good = {"username": "owner3", "password": "a-correct-pass-123"}
        self.assertEqual(self.client.post(url, good, HTTP_CF_CONNECTING_IP="2001:db8:1:2:ffff::9").status_code, 429)
        self.assertEqual(self.client.post(url, good, HTTP_CF_CONNECTING_IP="2001:db8:1:3::1").status_code, 302)

    def test_lock_is_per_client_ip(self):
        get_user_model().objects.create_user("owner2", password="a-correct-pass-123", is_staff=True)
        url = reverse("reviews:manage_login")
        for _ in range(views.LOGIN_FAILURES_LIMIT):
            self.client.post(url, {"username": "owner2", "password": "wrong"}, HTTP_CF_CONNECTING_IP="1.1.1.1")
        good = {"username": "owner2", "password": "a-correct-pass-123"}
        self.assertEqual(self.client.post(url, good, HTTP_CF_CONNECTING_IP="1.1.1.1").status_code, 429)
        self.assertEqual(self.client.post(url, good, HTTP_CF_CONNECTING_IP="2.2.2.2").status_code, 302)

    def test_successful_login_not_counted(self):
        url = reverse("reviews:manage_login")
        for _ in range(views.LOGIN_FAILURES_LIMIT + 1):
            self.assertEqual(self.client.post(url, {"username": "owner", "password": "pw-owner-123"}).status_code, 302)
            self.client.logout()

    def test_admin_login_goes_through_throttled_page(self):
        response = self.client.get("/alma-manage-x7/login/?next=/alma-manage-x7/")
        self.assertRedirects(response, "/reviews/manage/login/?next=/alma-manage-x7/", fetch_redirect_response=False)

    def test_admin_served_at_private_path(self):
        self.client.login(username="owner", password="pw-owner-123")
        self.assertEqual(self.client.get("/alma-manage-x7/").status_code, 200)

    def test_short_manage_url_redirects_to_panel(self):
        for path in ("/manage", "/manage/"):
            self.assertRedirects(self.client.get(path), "/reviews/manage/", fetch_redirect_response=False)

    def test_default_admin_path_not_found(self):
        self.assertEqual(self.client.get("/admin/").status_code, 404)


@override_settings(ORIGIN_AUTH_SECRET="s3cret-from-cloudflare")
class OriginAuthTests(TestCase):
    """Only Cloudflare knows the secret header, so direct hits on Railway are refused."""

    def test_request_without_header_refused(self):
        self.assertEqual(self.client.get(reverse("reviews:api")).status_code, 403)

    def test_wrong_header_refused(self):
        self.assertEqual(self.client.get(reverse("reviews:api"), HTTP_X_ORIGIN_AUTH="nope").status_code, 403)

    def test_non_ascii_header_refused_not_crashing(self):
        self.assertEqual(self.client.get(reverse("reviews:api"), HTTP_X_ORIGIN_AUTH="é").status_code, 403)

    def test_right_header_allowed(self):
        response = self.client.get(reverse("reviews:api"), HTTP_X_ORIGIN_AUTH="s3cret-from-cloudflare")
        self.assertEqual(response.status_code, 200)

    @override_settings(ALLOWED_HOSTS=["healthcheck.railway.app"])
    def test_railway_healthcheck_exempt(self):
        response = self.client.get(reverse("reviews:api"), HTTP_HOST="healthcheck.railway.app")
        self.assertEqual(response.status_code, 200)

    @override_settings(ORIGIN_AUTH_SECRET="")
    def test_disabled_when_secret_unset(self):
        self.assertEqual(self.client.get(reverse("reviews:api")).status_code, 200)


class ProdSettingsTests(TestCase):
    """Load settings the way Railway does; the test runner overrides some settings in-process."""

    def test_railway_healthcheck_host_allowed(self):
        env = dict(
            os.environ,
            RAILWAY_ENVIRONMENT_NAME="production",
            SECRET_KEY="test-secret",
            ALLOWED_HOSTS="api.alma-hosting.co.il",
            DJANGO_SETTINGS_MODULE="config.settings",
        )
        code = "import json, django; django.setup(); from django.conf import settings as s; print(json.dumps([s.ALLOWED_HOSTS, s.SECURE_HSTS_SECONDS, s.DATA_UPLOAD_MAX_MEMORY_SIZE]))"
        out = subprocess.run(
            [sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True, check=True,
        )
        hosts, hsts, body_cap = json.loads(out.stdout)
        self.assertIn("healthcheck.railway.app", hosts)
        self.assertGreater(hsts, 0)
        self.assertLessEqual(body_cap, 64 * 1024)


class WebBootTests(TestCase):
    """The web service must refuse to start without its production variables; the cron service must not need them."""

    REQUIRED = ("ORIGIN_AUTH_SECRET", "SITE_ORIGIN", "MEDIA_ROOT")

    def run_in_prod(self, code, **extra):
        env = {k: v for k, v in os.environ.items() if k not in self.REQUIRED}
        env.update(
            RAILWAY_ENVIRONMENT_NAME="production", SECRET_KEY="test-secret",
            ALLOWED_HOSTS="api.alma-hosting.co.il", DJANGO_SETTINGS_MODULE="config.settings", **extra,
        )
        return subprocess.run(
            [sys.executable, "-c", code], env=env, cwd=Path(__file__).resolve().parent.parent,
            capture_output=True, text=True,
        )

    def test_web_boot_refuses_missing_prod_variables(self):
        result = self.run_in_prod("import config.wsgi")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ORIGIN_AUTH_SECRET", result.stderr)

    def test_web_boot_works_with_all_prod_variables(self):
        result = self.run_in_prod(
            "import config.wsgi", ORIGIN_AUTH_SECRET="s", SITE_ORIGIN="https://alma-hosting.co.il", MEDIA_ROOT="/tmp/media"
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_cron_style_settings_load_without_them(self):
        result = self.run_in_prod("import django; django.setup()")
        self.assertEqual(result.returncode, 0, result.stderr)


class SettingsHardeningTests(TestCase):
    def test_errors_are_logged_to_console(self):
        # Without this, a production 500 prints nothing to the Railway logs.
        self.assertIn("console", settings.LOGGING["root"]["handlers"])

    def test_short_password_rejected(self):
        with self.assertRaises(ValidationError):
            validate_password("123456")

    def test_long_password_accepted(self):
        validate_password("a-long-enough-pass")


FIXTURE = Path(__file__).resolve().parent / "fixtures" / "apify_sample.json"
IMPORT_URLOPEN = "reviews.management.commands.import_airbnb_reviews.urlopen"


def apify_returns(payload):
    """Patch urlopen so the command receives `payload` as the Apify response body."""
    fake = mock.patch(IMPORT_URLOPEN)
    urlopen = fake.start()
    body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
    urlopen.return_value.__enter__.return_value.read.return_value = body
    return fake, urlopen


def sample_items():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@mock.patch.dict(
    os.environ, {"APIFY_TOKEN": "test-token", "AIRBNB_LISTING_URL": "https://www.airbnb.com/rooms/1771157482793114563"}
)
class ImportAirbnbReviewsTests(TestCase):
    def setUp(self):
        patcher = mock.patch(
            "reviews.management.commands.import_airbnb_reviews.translate_to_hebrew", return_value="תרגום לעברית"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        names = mock.patch("reviews.management.commands.import_airbnb_reviews.transliterate_name_to_hebrew", return_value="שם")
        names.start()
        self.addCleanup(names.stop)

    def run_import(self, payload):
        fake, urlopen = apify_returns(payload)
        self.addCleanup(fake.stop)
        out = StringIO()
        call_command("import_airbnb_reviews", stdout=out, stderr=StringIO())
        return out.getvalue(), urlopen

    def test_imports_new_reviews_pending_with_airbnb_source(self):
        out, _ = self.run_import(sample_items())
        self.assertEqual(Review.objects.count(), 3)
        self.assertTrue(all(not r.is_approved and r.source == Review.Source.AIRBNB for r in Review.objects.all()))
        dana = Review.objects.get(external_id="1100000000000000001")
        self.assertEqual((dana.author_name, dana.stay_month, dana.stay_year), ("Dana", 8, 2026))
        self.assertIn("fetched 3, created 3, skipped 0", out)

    def test_numeric_id_stored_as_string(self):
        self.run_import(sample_items())
        self.assertTrue(Review.objects.filter(external_id="1100000000000000002").exists())

    def test_second_run_creates_nothing(self):
        self.run_import(sample_items())
        out, _ = self.run_import(sample_items())
        self.assertEqual(Review.objects.count(), 3)
        self.assertIn("created 0, skipped 3", out)

    def test_approved_review_stays_approved_after_reimport(self):
        self.run_import(sample_items())
        Review.objects.filter(external_id="1100000000000000001").update(is_approved=True)
        self.run_import(sample_items())
        self.assertTrue(Review.objects.get(external_id="1100000000000000001").is_approved)

    def test_long_text_cut_to_1000_with_ellipsis(self):
        item = dict(sample_items()[0], text="א" * 1500)
        self.run_import([item])
        text = Review.objects.get().text
        self.assertEqual(len(text), 1000)
        self.assertTrue(text.endswith("…"))

    def test_airbnb_line_breaks_become_newlines(self):
        # Airbnb review text carries <br/> tags; the site shows text as-is, so they'd appear literally.
        self.run_import([dict(sample_items()[0], text="נקי מאוד!<br/>מומלץ<br>בחום<BR />")])
        self.assertEqual(Review.objects.get().text, "נקי מאוד!\nמומלץ\nבחום")

    def test_long_name_cut_to_100(self):
        item = dict(sample_items()[0], reviewer={"firstName": "ש" * 150})
        self.run_import([item])
        self.assertEqual(len(Review.objects.get().author_name), 100)

    def test_unusable_items_skipped(self):
        good = sample_items()[0]
        items = [
            good,
            dict(good, id=None),
            dict(good, id="no-text", text="   "),
            "not-a-dict",
        ]
        out, _ = self.run_import(items)
        self.assertEqual(list(Review.objects.values_list("external_id", flat=True)), ["1100000000000000001"])
        self.assertIn("created 1, skipped 3", out)

    def test_non_string_fields_skipped_not_crash(self):
        good = sample_items()[0]
        items = [dict(good, id="num-text", text=123), dict(good, id="num-name", reviewer={"firstName": 5}), good]
        out, _ = self.run_import(items)
        self.assertIn("created 2, skipped 1", out)
        self.assertEqual(Review.objects.get(external_id="num-name").author_name, "אורח/ת")

    def test_item_with_bad_date_skipped_others_imported(self):
        good, other = sample_items()[:2]
        self.run_import([dict(good, createdAt="yesterday"), other])
        self.assertEqual(list(Review.objects.values_list("external_id", flat=True)), ["1100000000000000002"])

    def test_duplicate_id_in_one_response_created_once(self):
        item = sample_items()[0]
        self.run_import([item, dict(item)])
        self.assertEqual(Review.objects.count(), 1)

    def test_empty_response_changes_nothing(self):
        make_review(is_approved=True).save()
        out, _ = self.run_import([])
        self.assertEqual(Review.objects.count(), 1)
        self.assertIn("fetched 0, created 0, skipped 0", out)

    def test_apify_http_error_raises_and_saves_nothing(self):
        fake = mock.patch(IMPORT_URLOPEN, side_effect=URLError("boom"))
        fake.start()
        self.addCleanup(fake.stop)
        with self.assertRaises(CommandError):
            call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())
        self.assertFalse(Review.objects.exists())

    def test_invalid_json_raises_and_saves_nothing(self):
        with self.assertRaises(CommandError):
            self.run_import(b"<html>gateway error</html>")
        self.assertFalse(Review.objects.exists())

    def test_non_list_response_raises_and_saves_nothing(self):
        with self.assertRaises(CommandError):
            self.run_import({"error": {"type": "run-failed"}})
        self.assertFalse(Review.objects.exists())

    def test_sends_token_as_header_and_listing_url_in_body(self):
        _, urlopen = self.run_import([])
        request = urlopen.call_args.args[0]
        self.assertEqual(request.get_header("Authorization"), "Bearer test-token")
        self.assertNotIn("test-token", request.full_url)
        self.assertIn("1771157482793114563", request.data.decode())

    def sent_listing_urls(self, urlopen):
        return [json.loads(c.args[0].data)["startUrls"][0]["url"] for c in urlopen.call_args_list]

    @mock.patch.dict(os.environ, {"AIRBNB_LISTING_URL": ""})
    def test_scrapes_both_listings_by_default(self):
        _, urlopen = self.run_import([])
        self.assertEqual(len(urlopen.call_args_list), 2)
        urls = " ".join(self.sent_listing_urls(urlopen))
        self.assertIn("1771157482793114563", urls)
        self.assertIn("1799308351489748449", urls)

    @mock.patch.dict(os.environ, {"AIRBNB_LISTING_URL": "https://a/1, https://a/2 ,"})
    def test_env_var_lists_comma_separated_listings(self):
        _, urlopen = self.run_import([])
        self.assertEqual(self.sent_listing_urls(urlopen), ["https://a/1", "https://a/2"])

    @mock.patch.dict(os.environ, {"AIRBNB_LISTING_URL": ""})
    def test_reviews_of_both_listings_are_imported(self):
        first, second = sample_items()[:2]
        fake = mock.patch(IMPORT_URLOPEN)
        urlopen = fake.start()
        self.addCleanup(fake.stop)
        urlopen.return_value.__enter__.return_value.read.side_effect = [json.dumps([first]).encode(), json.dumps([second]).encode()]
        out = StringIO()
        call_command("import_airbnb_reviews", stdout=out, stderr=StringIO())
        self.assertEqual(Review.objects.count(), 2)
        self.assertIn("fetched 2, created 2", out.getvalue())

    @mock.patch.dict(os.environ, {"AIRBNB_LISTING_URL": ""})
    def test_one_listing_failing_saves_the_other_and_exits_nonzero(self):
        fake = mock.patch(IMPORT_URLOPEN)
        urlopen = fake.start()
        self.addCleanup(fake.stop)
        ok = mock.MagicMock()
        ok.__enter__.return_value.read.return_value = json.dumps(sample_items()[:1]).encode()
        urlopen.side_effect = [ok, URLError("boom")]
        with self.assertRaisesMessage(CommandError, "1 listing(s) failed"):
            call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Review.objects.count(), 1)

    @mock.patch.dict(os.environ, {"AIRBNB_LISTING_URL": ""})
    def test_all_listings_failing_saves_nothing(self):
        fake = mock.patch(IMPORT_URLOPEN, side_effect=URLError("boom"))
        fake.start()
        self.addCleanup(fake.stop)
        with self.assertRaisesMessage(CommandError, "2 listing(s) failed"):
            call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())
        self.assertFalse(Review.objects.exists())

    def test_asks_only_for_10_newest_reviews(self):
        # Apify bills per review returned; the cap keeps the daily cost flat as the listing grows.
        _, urlopen = self.run_import([])
        body = json.loads(urlopen.call_args.args[0].data)
        self.assertEqual((body["maxReviewsPerListing"], body["sortBy"]), (10, "most-recent"))

    @mock.patch.dict(os.environ, {"APIFY_TOKEN": ""})
    def test_missing_token_raises_clear_error(self):
        with self.assertRaisesMessage(CommandError, "APIFY_TOKEN"):
            call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())


class ReviewLanguageFieldTests(TestCase):
    def test_language_defaults_blank(self):
        self.assertEqual(Review._meta.get_field("language").default, "")

    def test_save_sets_language_when_blank(self):
        for text, expected in [
            ("היה מקסים ונקי, נחזור בשמחה", "he"),
            ("Отличное место, всё чисто", "ru"),
            ("Great stay, very clean place", "en"),
        ]:
            with self.subTest(expected=expected):
                review = make_review(text=text)
                review.save()
                self.assertEqual(review.language, expected)

    def test_save_keeps_language_when_set(self):
        review = make_review(text="Great stay, very clean place", language="other")
        review.save()
        self.assertEqual(Review.objects.get(pk=review.pk).language, "other")


class DetectLanguageTests(TestCase):
    def test_detect(self):
        from reviews.language import detect_language

        for text, expected in [
            ("היה מקסים ונקי", "he"),
            ("Great stay, very clean", "en"),
            ("Отличное место", "ru"),
            ("1234 !!!", ""),
            ("המלון Hilton היה נקי", "he"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(detect_language(text), expected)


class MigrationBackfillTests(TestCase):
    def test_backfill_fills_language_for_existing_rows(self):
        import importlib

        from django.apps import apps

        he = make_review(text="היה מקסים ונקי, נחזור בשמחה")
        ru = make_review(text="Отличное место, всё чисто")
        for review in (he, ru):
            review.save()
        Review.objects.update(language="")
        backfill = importlib.import_module("reviews.migrations.0004_review_language").backfill_language
        backfill(apps, None)
        self.assertEqual(Review.objects.get(pk=he.pk).language, "he")
        self.assertEqual(Review.objects.get(pk=ru.pk).language, "ru")


class ReviewsApiLangTests(TestCase):
    def setUp(self):
        make_review(text="Отличное место, всё чисто", is_approved=True).save()

    def get(self, query=""):
        return self.client.get(reverse("reviews:api") + query).json()

    def test_each_review_has_exact_keys(self):
        for review in self.get()["reviews"]:
            self.assertEqual(set(review), {"name", "name_he", "stay_month", "stay_year", "text", "text_he", "source", "language"})

    def test_response_includes_lang(self):
        self.assertEqual(self.get()["lang"], "he")
        self.assertEqual(self.get("?lang=en")["lang"], "en")
        self.assertEqual(self.get("?lang=fr")["lang"], "he")

    def test_text_is_original_for_every_lang(self):
        he, en = self.get("?lang=he")["reviews"][0], self.get("?lang=en")["reviews"][0]
        self.assertEqual(he["text"], en["text"])
        self.assertEqual((he["text"], he["language"]), ("Отличное место, всё чисто", "ru"))

    def test_text_he_blank_when_missing(self):
        self.assertEqual(self.get()["reviews"][0]["text_he"], "")

    def test_text_he_returned_when_present_and_text_stays_original(self):
        Review.objects.update(text_he="מקום מצוין, הכל נקי")
        for query in ("", "?lang=en"):
            review = self.get(query)["reviews"][0]
            self.assertEqual((review["text"], review["text_he"]), ("Отличное место, всё чисто", "מקום מצוין, הכל נקי"))


@mock.patch.dict(
    os.environ, {"APIFY_TOKEN": "test-token", "AIRBNB_LISTING_URL": "https://www.airbnb.com/rooms/1771157482793114563"}
)
class ImportKeepsOriginalTests(TestCase):
    def test_russian_item_saved_original_with_language_and_pending(self):
        item = dict(sample_items()[0], text="Отличное место, всё чисто")
        fake, urlopen = apify_returns([item])
        self.addCleanup(fake.stop)
        patcher = mock.patch(
            "reviews.management.commands.import_airbnb_reviews.translate_to_hebrew", return_value="תרגום"
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        names = mock.patch("reviews.management.commands.import_airbnb_reviews.transliterate_name_to_hebrew", return_value="שם")
        names.start()
        self.addCleanup(names.stop)
        call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())
        review = Review.objects.get()
        self.assertEqual((review.text, review.language, review.is_approved), ("Отличное место, всё чисто", "ru", False))
        self.assertEqual(urlopen.call_count, 1)  # only the Airbnb fetch; translation is mocked
        self.assertIn("api.apify.com", urlopen.call_args.args[0].full_url)


class ReviewAdminLanguageTests(TestCase):
    def setUp(self):
        from django.contrib.admin.sites import site

        self.admin = site._registry[Review]

    def test_language_editable_and_listed_and_filterable(self):
        self.assertNotIn("language", self.admin.readonly_fields)
        self.assertIn("language", self.admin.list_display)
        self.assertIn("language", self.admin.list_filter)


class NewFieldsHaveDbDefaultTests(TestCase):
    """Old code (deploy window, rollback) inserts rows without the new columns; Postgres needs a DB-side default."""

    def test_new_blank_fields_have_db_default(self):
        from content.models import FaqItem, GalleryPhoto, GalleryTab

        fields = [
            Review._meta.get_field("language"), Review._meta.get_field("text_he"),
            GalleryTab._meta.get_field("title_en"), GalleryPhoto._meta.get_field("alt_text_en"),
            FaqItem._meta.get_field("question_en"), FaqItem._meta.get_field("answer_en"),
        ]
        for field in fields:
            self.assertEqual(field.db_default, "", field.name)


class ReviewTextHeTests(TestCase):
    def test_text_he_defaults_blank(self):
        review = make_review()
        review.save()
        self.assertEqual(review.text_he, "")

    def test_text_he_over_1000_rejected(self):
        with self.assertRaises(ValidationError):
            make_review(text_he="א" * 1001).full_clean()

    def test_save_does_not_touch_text(self):
        review = make_review(text="Lovely apartment, very clean.", text_he="דירה מקסימה")
        review.save()
        review.refresh_from_db()
        self.assertEqual(review.text, "Lovely apartment, very clean.")


class ReviewAdminTranslationTests(TestCase):
    def setUp(self):
        from django.contrib.admin.sites import site

        self.admin = site._registry[Review]
        self.root = get_user_model().objects.create_superuser("root2", password="pw-root2-Xk39")

    def test_text_he_editable_in_admin(self):
        review = make_review()
        review.save()
        self.client.force_login(self.root)
        html = self.client.get(reverse("admin:reviews_review_change", args=[review.pk])).content.decode()
        self.assertIn("תרגום לעברית", html)

    def test_list_shows_translated_flag(self):
        self.assertIn("translated", self.admin.list_display)
        self.assertEqual(self.admin.translated(make_review(text_he="תרגום")), True)
        self.assertEqual(self.admin.translated(make_review()), False)


class ManagePanelTranslationTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user("owner3", password="pw-owner3-Xk39", is_staff=True)
        self.client.force_login(self.owner)

    def test_panel_shows_translation_under_original(self):
        make_review(text="Lovely apartment, very clean.", text_he="דירה מקסימה ונקייה", source=Review.Source.AIRBNB, external_id="5").save()
        html = self.client.get(reverse("reviews:manage")).content.decode()
        self.assertIn("Lovely apartment, very clean.", html)
        self.assertIn("דירה מקסימה ונקייה", html)

    def test_panel_without_translation_shows_only_original(self):
        make_review().save()
        html = self.client.get(reverse("reviews:manage")).content.decode()
        self.assertNotIn("תרגום לעברית:", html)


TRANSLATE = "reviews.management.commands.import_airbnb_reviews.translate_to_hebrew"
NAME_TRANSLIT_STUB = "reviews.management.commands.import_airbnb_reviews.transliterate_name_to_hebrew"
RUSSIAN = "Отличное место, всё чисто"


@mock.patch.dict(
    os.environ, {"APIFY_TOKEN": "test-token", "AIRBNB_LISTING_URL": "https://www.airbnb.com/rooms/1771157482793114563"}
)
class ImportTranslationTests(TestCase):
    def run_import(self, payload, translator):
        fake, _ = apify_returns(payload)
        self.addCleanup(fake.stop)
        patcher = mock.patch(TRANSLATE, translator)
        patcher.start()
        self.addCleanup(patcher.stop)
        names = mock.patch(NAME_TRANSLIT_STUB, mock.Mock(return_value="שם"))
        names.start()
        self.addCleanup(names.stop)
        out = StringIO()
        call_command("import_airbnb_reviews", stdout=out, stderr=StringIO())
        return out.getvalue()

    def russian_item(self, **extra):
        return dict(sample_items()[0], text=RUSSIAN, **extra)

    def test_foreign_review_saved_with_original_and_translation(self):
        out = self.run_import([self.russian_item()], mock.Mock(return_value="תרגום"))
        review = Review.objects.get()
        self.assertEqual((review.text, review.text_he, review.is_approved), (RUSSIAN, "תרגום", False))
        self.assertIn("translated 1, held 0", out)

    def test_hebrew_review_never_calls_translator(self):
        translator = mock.Mock()
        self.run_import([dict(sample_items()[1])], translator)
        translator.assert_not_called()
        self.assertEqual(Review.objects.get().text_he, "")

    def test_translation_longer_than_1000_is_clipped(self):
        self.run_import([self.russian_item()], mock.Mock(return_value="א" * 1500))
        text_he = Review.objects.get().text_he
        self.assertEqual(len(text_he), 1000)
        self.assertTrue(text_he.endswith("…"))

    def test_untranslatable_saves_without_text_he_and_run_succeeds(self):
        from reviews.translate import UntranslatableError

        out = self.run_import([self.russian_item()], mock.Mock(side_effect=UntranslatableError("refused")))
        review = Review.objects.get()
        self.assertEqual((review.text, review.text_he, review.is_approved), (RUSSIAN, "", False))
        self.assertIn("held 1", out)

    def failing_for_russian(self):
        from reviews.translate import TranslationError

        def translator(text):
            if text == RUSSIAN:
                raise TranslationError("outage")
            return "תרגום"

        return translator

    def test_translation_error_does_not_save_that_review_and_run_fails(self):
        items = [self.russian_item(), sample_items()[1]]
        with self.assertRaises(CommandError):
            self.run_import(items, self.failing_for_russian())
        self.assertEqual(list(Review.objects.values_list("external_id", flat=True)), [str(sample_items()[1]["id"])])

    def test_next_run_retries_and_creates_once(self):
        item = self.russian_item()
        with self.assertRaises(CommandError):
            self.run_import([item], self.failing_for_russian())
        self.run_import([item], mock.Mock(return_value="תרגום"))
        review = Review.objects.get(external_id=str(item["id"]))
        self.assertEqual(Review.objects.count(), 1)
        self.assertEqual(review.text_he, "תרגום")

    def test_missing_key_behaves_like_translation_error(self):
        fake, _ = apify_returns([self.russian_item(), sample_items()[1]])
        self.addCleanup(fake.stop)
        env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
        with mock.patch.dict(os.environ, env, clear=True):
            with self.assertRaises(CommandError):
                call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())
        self.assertEqual(Review.objects.count(), 1)  # only the Hebrew one


TRANSLATE_CMD = "reviews.management.commands.translate_reviews.translate_to_hebrew"


class TranslateReviewsCommandTests(TestCase):
    def run_command(self, translator, *args):
        out = StringIO()
        with mock.patch(TRANSLATE_CMD, translator), mock.patch(
            "reviews.management.commands.translate_reviews.transliterate_name_to_hebrew", mock.Mock(return_value="שם")
        ):
            try:
                call_command("translate_reviews", *args, stdout=out, stderr=StringIO())
            finally:
                self.out = out.getvalue()

    def foreign(self, ext="1", **extra):
        review = make_review(text="Lovely apartment, spotless and quiet.", source=Review.Source.AIRBNB, external_id=ext, **extra)
        review.save()
        return review

    def test_dry_run_changes_nothing_and_lists(self):
        review = self.foreign()
        translator = mock.Mock()
        self.run_command(translator)
        translator.assert_not_called()
        review.refresh_from_db()
        self.assertEqual(review.text_he, "")
        self.assertIn("would translate 1", self.out)

    def test_apply_fills_text_he_only(self):
        review = self.foreign(is_approved=True)
        self.run_command(mock.Mock(return_value="דירה מקסימה"), "--apply")
        review.refresh_from_db()
        self.assertEqual((review.text, review.text_he, review.is_approved), ("Lovely apartment, spotless and quiet.", "דירה מקסימה", True))
        self.assertIn("translated 1", self.out)

    def test_skips_hebrew_reviews_and_reviews_that_have_text_he(self):
        make_review().save()  # Hebrew
        edited = self.foreign(text_he="נוסח של הבעלים")
        translator = mock.Mock(return_value="אחר")
        self.run_command(translator, "--apply")
        translator.assert_not_called()
        edited.refresh_from_db()
        self.assertEqual(edited.text_he, "נוסח של הבעלים")

    def test_second_apply_changes_nothing(self):
        self.foreign()
        translator = mock.Mock(return_value="דירה מקסימה")
        self.run_command(translator, "--apply")
        self.run_command(translator, "--apply")
        self.assertEqual(translator.call_count, 1)

    def test_apply_clips_long_translation(self):
        review = self.foreign()
        self.run_command(mock.Mock(return_value="א" * 1500), "--apply")
        review.refresh_from_db()
        self.assertEqual(len(review.text_he), 1000)
        self.assertTrue(review.text_he.endswith("…"))

    def test_failure_continues_and_exits_nonzero(self):
        from reviews.translate import TranslationError

        first, second = self.foreign("1"), self.foreign("2")
        calls = []

        def translator(text):
            calls.append(text)
            if len(calls) == 1:
                raise TranslationError("outage")
            return "דירה מקסימה"

        with self.assertRaises(CommandError):
            self.run_command(translator, "--apply")
        done = Review.objects.exclude(text_he="").count()
        self.assertEqual((len(calls), done), (2, 1))


NAME_TRANSLIT = "reviews.management.commands.import_airbnb_reviews.transliterate_name_to_hebrew"
NAME_TRANSLIT_CMD = "reviews.management.commands.translate_reviews.transliterate_name_to_hebrew"


@mock.patch.dict(
    os.environ, {"APIFY_TOKEN": "test-token", "AIRBNB_LISTING_URL": "https://www.airbnb.com/rooms/1771157482793114563"}
)
class ImportNameTests(TestCase):
    def run_import(self, payload, name_fn):
        fake, _ = apify_returns(payload)
        self.addCleanup(fake.stop)
        for target, value in ((TRANSLATE, mock.Mock(return_value="תרגום")), (NAME_TRANSLIT, name_fn)):
            patcher = mock.patch(target, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        call_command("import_airbnb_reviews", stdout=StringIO(), stderr=StringIO())

    def test_foreign_name_gets_hebrew_form_and_original_stays(self):
        self.run_import([dict(sample_items()[0], reviewer={"firstName": "Dana"})], mock.Mock(return_value="דנה"))
        review = Review.objects.get()
        self.assertEqual((review.author_name, review.author_name_he), ("Dana", "דנה"))

    def test_hebrew_name_never_calls_transliterator(self):
        name_fn = mock.Mock()
        self.run_import([dict(sample_items()[1], reviewer={"firstName": "נועה"})], name_fn)
        name_fn.assert_not_called()
        self.assertEqual(Review.objects.get().author_name_he, "")

    def test_name_failure_never_blocks_the_review(self):
        from reviews.translate import TranslationError

        self.run_import([dict(sample_items()[0], reviewer={"firstName": "Dana"})], mock.Mock(side_effect=TranslationError("outage")))
        review = Review.objects.get()
        self.assertEqual((review.author_name, review.author_name_he, review.text_he), ("Dana", "", "תרגום"))


class TranslateReviewsNamesTests(TestCase):
    def run_command(self, name_fn, *args):
        out = StringIO()
        with mock.patch(TRANSLATE_CMD, mock.Mock(return_value="תרגום")), mock.patch(NAME_TRANSLIT_CMD, name_fn):
            call_command("translate_reviews", *args, stdout=out, stderr=StringIO())
        return out.getvalue()

    def test_apply_fills_missing_hebrew_name_even_when_text_is_already_translated(self):
        review = make_review(author_name="Dana", text="Lovely apartment, spotless and quiet.", text_he="דירה", source=Review.Source.AIRBNB, external_id="9")
        review.save()
        self.run_command(mock.Mock(return_value="דנה"), "--apply")
        review.refresh_from_db()
        self.assertEqual((review.author_name, review.author_name_he), ("Dana", "דנה"))

    def test_apply_never_overwrites_owner_edited_hebrew_name(self):
        review = make_review(author_name="Dana", author_name_he="דאנה", text="Lovely apartment, spotless and quiet.", text_he="דירה")
        review.save()
        name_fn = mock.Mock(return_value="דנה")
        self.run_command(name_fn, "--apply")
        name_fn.assert_not_called()
        review.refresh_from_db()
        self.assertEqual(review.author_name_he, "דאנה")

    def test_dry_run_changes_nothing(self):
        review = make_review(author_name="Dana", text="דירה מקסימה, נקייה ושקטה מאוד.")
        review.save()
        name_fn = mock.Mock()
        out = self.run_command(name_fn)
        name_fn.assert_not_called()
        review.refresh_from_db()
        self.assertEqual(review.author_name_he, "")
        self.assertIn("would translate 0, names 1", out)


class ReviewAuthorNameHeTests(TestCase):
    def test_defaults_blank_and_db_default(self):
        review = make_review()
        review.save()
        self.assertEqual(review.author_name_he, "")
        self.assertEqual(Review._meta.get_field("author_name_he").db_default, "")

    def test_api_has_name_he(self):
        make_review(author_name="Dana", author_name_he="דנה", is_approved=True).save()
        self.assertEqual(self.client.get(reverse("reviews:api")).json()["reviews"][0]["name_he"], "דנה")
