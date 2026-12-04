# certificates/urls.py
from django.urls import path
from rest_framework.routers import DefaultRouter
from .views import CertificateViewSet, verify_certificate, download_certificate_pdf

router = DefaultRouter()
router.register("certificates", CertificateViewSet, basename="certificate")

urlpatterns = [
    *router.urls,

    path("verify-certificate/", verify_certificate, name="verify-certificate"),

    path(
        "certificates/<int:certificate_id>/download-pdf/",
        download_certificate_pdf,
        name="download-certificate-pdf",
    ),
]
