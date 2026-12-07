from datetime import datetime, timedelta, timezone as datetime_timezone
from smtplib import SMTPException
from unittest.mock import patch

from celery.schedules import crontab
from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core import mail
from django.db import transaction
from django.test import TestCase, override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from config import celery_app
from .models import Course, Lesson, Subscription, User
from .tasks import deactivate_inactive_users, notify_course_updated


class UpdateNotificationTests(APITestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com")
        self.other = User.objects.create_user("other", "other@example.com")
        self.course = Course.objects.create(title="Python", owner=self.owner)
        self.lesson = Lesson.objects.create(title="Functions", owner=self.owner, course=self.course)
        self.course_url = f"/api/courses/{self.course.pk}/"
        self.lesson_url = f"/api/lessons/{self.lesson.pk}/"
        self.client.force_authenticate(self.owner)
        self.now = timezone.now()
        Course.objects.filter(pk=self.course.pk).update(updated_at=self.now - timedelta(hours=5))

    @patch("lms.tasks.notify_course_updated.delay")
    def test_queue_after_successful_commit(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(self.course_url, {"title": "New title"})
            self.assertEqual(response.status_code, 200, response.data)
            delay.assert_not_called()
        delay.assert_called_once_with(self.course.pk)
        self.course.refresh_from_db()
        self.assertEqual(self.course.title, "New title")
        self.assertGreater(self.course.updated_at, self.now)

    @patch("lms.tasks.notify_course_updated.delay")
    def test_four_hour_boundary_and_touch_timestamp(self, delay):
        for age, expected in (
            (timedelta(hours=4) - timedelta(microseconds=1), False),
            (timedelta(hours=4), True),
            (timedelta(hours=5), True),
        ):
            for url in (self.course_url, self.lesson_url):
                with self.subTest(age=age, url=url):
                    delay.reset_mock()
                    Course.objects.filter(pk=self.course.pk).update(updated_at=self.now - age)
                    with patch("lms.views.timezone.now", return_value=self.now):
                        with self.captureOnCommitCallbacks(execute=True):
                            response = self.client.patch(url, {"title": "Updated"})
                    self.assertEqual(response.status_code, 200, response.data)
                    self.assertEqual(delay.called, expected)
                    self.course.refresh_from_db()
                    self.assertEqual(self.course.updated_at, self.now)
        delay.reset_mock()
        with self.captureOnCommitCallbacks(execute=True):
            self.client.patch(self.lesson_url, {"title": "Next edit"})
        delay.assert_not_called()

    @patch("lms.tasks.notify_course_updated.delay")
    def test_invalid_or_forbidden_updates_do_not_publish(self, delay):
        for url in (self.course_url, self.lesson_url):
            with self.captureOnCommitCallbacks(execute=True):
                self.assertEqual(self.client.patch(url, {"title": "https://example.org"}).status_code, 400)
                self.client.force_authenticate(self.other)
                self.assertEqual(self.client.patch(url, {"title": "Other"}).status_code, 404)
                self.client.force_authenticate(self.owner)
        delay.assert_not_called()
        self.course.refresh_from_db()
        self.assertEqual(self.course.updated_at, self.now - timedelta(hours=5))

    @patch("lms.tasks.notify_course_updated.delay")
    def test_rollback_discards_callback_and_update(self, delay):
        with self.captureOnCommitCallbacks(execute=True):
            with self.assertRaises(RuntimeError), transaction.atomic():
                self.assertEqual(self.client.patch(self.course_url, {"title": "Rollback"}).status_code, 200)
                raise RuntimeError("Rollback")
        delay.assert_not_called()
        self.course.refresh_from_db()
        self.assertEqual(self.course.title, "Python")

    @patch("lms.tasks.notify_course_updated.delay")
    def test_lesson_move_notifies_both_courses(self, delay):
        second = Course.objects.create(title="Second", owner=self.owner)
        Course.objects.filter(pk=second.pk).update(updated_at=self.now - timedelta(hours=6))
        with self.captureOnCommitCallbacks(execute=True):
            response = self.client.patch(self.lesson_url, {"course": second.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual([call.args for call in delay.call_args_list], [(self.course.pk,), (second.pk,)])


@override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class NotificationTaskTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner", "owner@example.com")
        self.subscriber = User.objects.create_user("subscriber", "subscriber@example.com")
        self.inactive = User.objects.create_user("inactive", "inactive@example.com", is_active=False)
        self.course = Course.objects.create(title="Python", owner=self.owner)
        other_course = Course.objects.create(title="Other", owner=self.owner)
        Subscription.objects.create(user=self.subscriber, course=self.course)
        Subscription.objects.create(user=self.inactive, course=self.course)
        Subscription.objects.create(user=self.owner, course=other_course)

    def test_only_active_subscribers_receive_separate_messages(self):
        result = notify_course_updated.apply(args=[self.course.pk]).get()
        self.assertEqual(result, 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.subscriber.email])
        self.assertIn(self.course.title, mail.outbox[0].subject)
        self.assertEqual(mail.outbox[0].from_email, settings.DEFAULT_FROM_EMAIL)

    def test_deleted_course_and_no_subscribers(self):
        self.assertEqual(notify_course_updated.run(99999), 0)
        self.course.subscriptions.all().delete()
        self.assertEqual(notify_course_updated.run(self.course.pk), 0)
        self.assertEqual(len(mail.outbox), 0)

    @patch("lms.tasks.send_mass_mail", side_effect=SMTPException("SMTP unavailable"))
    def test_email_failure_is_visible_to_celery(self, send):
        with self.assertRaises(SMTPException):
            notify_course_updated.apply(args=[self.course.pk], throw=True)


class InactiveUserTests(APITestCase):
    def setUp(self):
        self.now = datetime(2026, 3, 31, 12, tzinfo=datetime_timezone.utc)
        self.cutoff = self.now - relativedelta(months=1)

    def test_calendar_month_and_null_login_in_one_batch(self):
        old = User.objects.create_user("old", "old@example.com", last_login=self.cutoff - timedelta(seconds=1))
        boundary = User.objects.create_user("boundary", "boundary@example.com", last_login=self.cutoff)
        recent = User.objects.create_user("recent", "recent@example.com", last_login=self.now)
        never_old = User.objects.create_user("never-old", "never-old@example.com",
                                            date_joined=self.cutoff - timedelta(days=1))
        never_new = User.objects.create_user("never-new", "never-new@example.com", date_joined=self.now)
        blocked = User.objects.create_user("blocked", "blocked@example.com", is_active=False,
                                          last_login=self.cutoff - timedelta(days=1))
        with patch("lms.tasks.timezone.now", return_value=self.now), self.assertNumQueries(1):
            self.assertEqual(deactivate_inactive_users.run(), 2)
        for user, active in ((old, False), (boundary, True), (recent, True),
                             (never_old, False), (never_new, True), (blocked, False)):
            user.refresh_from_db()
            self.assertEqual(user.is_active, active)
        with patch("lms.tasks.timezone.now", return_value=self.now):
            self.assertEqual(deactivate_inactive_users.run(), 0)

    def test_jwt_login_records_activity_and_rejects_blocked_user(self):
        user = User.objects.create_user("login", "login@example.com", "Strong!Password230")
        response = self.client.post("/api/token/", {"username": "login", "password": "Strong!Password230"})
        self.assertEqual(response.status_code, 200)
        user.refresh_from_db()
        self.assertIsNotNone(user.last_login)
        user.is_active = False
        user.save(update_fields=["is_active"])
        self.assertEqual(self.client.post("/api/token/", {
            "username": "login", "password": "Strong!Password230",
        }).status_code, 401)

    def test_schedule_timezone_and_task_registration(self):
        celery_app.loader.import_default_modules()
        self.assertEqual(celery_app.conf.timezone, settings.TIME_ZONE)
        entry = celery_app.conf.beat_schedule["deactivate-inactive-users-daily"]
        self.assertIn(entry["task"], celery_app.tasks)
        self.assertIsInstance(entry["schedule"], crontab)
        self.assertEqual(entry["schedule"].hour, {3})
        self.assertEqual(entry["schedule"].minute, {0})
        self.assertIn("lms.tasks.notify_course_updated", celery_app.tasks)
