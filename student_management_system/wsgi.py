# """
# WSGI config for student_management_system project.

# It exposes the WSGI callable as a module-level variable named ``application``.

# For more information on this file, see
# https://docs.djangoproject.com/en/4.2/howto/deployment/wsgi/
# """

# import os

# from django.core.wsgi import get_wsgi_application

# os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'student_management_system.settings')

# application = get_wsgi_application()



"""
WSGI config for student_management_system project.

It exposes the WSGI callable as a module-level variable named ``application``.

For more information on this file, see
https://docs.djangoproject.com/en/4.2/howto/deployment/wsgi/
"""

import os
import sys

project_path = '/home/mike96/parach_sms/student_management_system'
if project_path not in sys.path:
    sys.path.append(project_path)

os.environ["DEBUG"] = "False"
os.environ["PAYSTACK_SECRET_KEY"] = "sk_live_41bd36951f773e5fdc9ff94434dd2d0b5a667970"
os.environ["PAYSTACK_PUBLIC_KEY"] = "pk_live_ca70c5613814b3f6c19d9f4a239d6b13c358931b"
os.environ["FRONTEND_URL"] = "https://parach-sms.vercel.app"

from django.core.wsgi import get_wsgi_application

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'student_management_system.settings')

application = get_wsgi_application()
