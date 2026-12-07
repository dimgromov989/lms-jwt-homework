from celery import shared_task
from dateutil.relativedelta import relativedelta
from django.conf import settings
from django.core.mail import send_mass_mail
from django.db.models import Q
from django.utils import timezone

from .models import Course, User


@shared_task
def notify_course_updated(course_id):
    course = Course.objects.filter(pk=course_id).first()
    if course is None:
        return 0
    recipients = course.subscriptions.filter(
        user__is_active=True,
    ).exclude(user__email="").values_list("user__email", flat=True)
    messages = [
        (
            f"Обновление курса «{course.title}»",
            f"Материалы курса «{course.title}» обновлены. Откройте курс, чтобы ознакомиться с изменениями.",
            settings.DEFAULT_FROM_EMAIL,
            [email],
        )
        for email in recipients
    ]
    return send_mass_mail(messages, fail_silently=False)


@shared_task
def deactivate_inactive_users():
    cutoff = timezone.now() - relativedelta(months=1)
    inactive = Q(last_login__lt=cutoff) | Q(last_login__isnull=True, date_joined__lt=cutoff)
    return User.objects.filter(inactive, is_active=True).update(is_active=False)
