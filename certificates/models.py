from django.db import models
from django.utils import timezone
from django.conf import settings
from students.models import CustomUser
from courses.models import Courses
from django.db.models.signals import post_save
from django.dispatch import receiver
import uuid
import logging
logger = logging.getLogger(__name__)


class Certificate(models.Model):
    id = models.AutoField(primary_key=True)
    student = models.ForeignKey(
        settings.AUTH_USER_MODEL, 
        on_delete=models.CASCADE, 
        related_name="certificates"
    )
    course = models.ForeignKey(
        "courses.Courses", 
        on_delete=models.SET_NULL, 
        null=True, 
        blank=True
    )
    issue_date = models.DateTimeField(null=True, blank=True)
    is_approved = models.BooleanField(default=False)
    certificate_file = models.FileField(upload_to="certificates/", blank=True, null=True)
    certificate_number = models.CharField(max_length=50, blank=True, unique=True)
    
    # ✅ NEW: Track if certificate is obsolete (course changed)
    is_obsolete = models.BooleanField(default=False)
    obsolete_reason = models.TextField(blank=True, null=True)
    
    # ✅ NEW: Track when certificate was made obsolete
    obsolete_date = models.DateTimeField(null=True, blank=True)

    def save(self, *args, **kwargs):
        if not self.certificate_number:
            self.certificate_number = f"CERT-{timezone.now().strftime('%Y%m%d')}-{uuid.uuid4().hex[:6].upper()}"
        super().save(*args, **kwargs)

    def __str__(self):
        student_name = getattr(self.student, "name", None) or getattr(self.student, "username", "Unknown Student")
        course_name = getattr(self.course, "course_name", "No Course")
        status = " [OBSOLETE]" if self.is_obsolete else ""
        return f"{student_name} - {course_name}{status}"
    
    class Meta:
        ordering = ['-issue_date']











# Add to certificates/models.py (below your existing Certificate model)

from students.models import CustomUser
from courses.models import Courses

@receiver(post_save, sender=CustomUser)
def regenerate_cert_on_student_change(sender, instance, **kwargs):
    """Only regenerate if name-related fields changed."""
    # Django doesn't give us old values in post_save,
    # so we use update_fields to detect targeted saves
    update_fields = kwargs.get("update_fields")
    
    # If update_fields is specified, only trigger on name fields
    name_fields = {"name", "first_name", "last_name", "username"}
    if update_fields and not name_fields.intersection(set(update_fields)):
        return  # Not a name change, skip
    
    certs = Certificate.objects.filter(
        student=instance,
        is_approved=True,
        is_obsolete=False
    ).select_related("course")
    
    for cert in certs:
        _regenerate_certificate(cert)


@receiver(post_save, sender=Courses)
def regenerate_cert_on_course_change(sender, instance, **kwargs):
    """Only regenerate if course_name or skills changed."""
    update_fields = kwargs.get("update_fields")
    
    cert_fields = {"course_name", "skills"}
    if update_fields and not cert_fields.intersection(set(update_fields)):
        return
    
    certs = Certificate.objects.filter(
        course=instance,
        is_approved=True,
        is_obsolete=False
    ).select_related("student")
    
    for cert in certs:
        _regenerate_certificate(cert)


# In _regenerate_certificate(), before calling generate_certificate_image:
def _regenerate_certificate(cert):
    from .utils import generate_certificate_image
    import os
    from django.conf import settings

    # ✅ Delete old file from disk before regenerating
    if cert.certificate_file:
        old_path = os.path.join(settings.MEDIA_ROOT, cert.certificate_file.name)
        if os.path.exists(old_path):
            os.remove(old_path)
            logger.info(f"Deleted old certificate file: {old_path}")

    try:
        cert_path = generate_certificate_image(
            student=cert.student,
            course_name=cert.course.course_name,
            issue_date=cert.issue_date,
            certificate_number=cert.certificate_number,
            skills=cert.course.skills,
        )
        cert.certificate_file.name = cert_path
        cert.save(update_fields=["certificate_file"])
        logger.info(f"Auto-regenerated certificate {cert.certificate_number}")
    except Exception as e:
        logger.error(f"Failed to auto-regenerate certificate {cert.certificate_number}: {e}")