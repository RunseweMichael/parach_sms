from datetime import timedelta
from django.utils import timezone
from django.contrib.auth import get_user_model, logout
from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.views import APIView
from rest_framework.authtoken.views import ObtainAuthToken
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny, IsAuthenticated, IsAdminUser
from rest_framework.authentication import TokenAuthentication
from rest_framework.decorators import action, api_view, permission_classes
from decimal import Decimal
from .models import EmailOTP, CustomUser
from .serializers import (
    SendOTPSerializer, VerifyOTPSerializer,
    UserRegistrationSerializer, UserProfileSerializer, SendPasswordResetOTPSerializer,
    ResetPasswordSerializer, AdminUserSerializer, EmailAuthTokenSerializer
)
from .utils import send_otp_email
from admin_panel.permissions import IsSuperAdmin, IsStaffOrSuperAdmin
from django.utils import timezone

User = get_user_model()

class UserViewSet(viewsets.ModelViewSet):
    """
    Handles:
    - Registration (create)
    - Viewing and updating profile
    - Admin/staff management (promote/demote)
    """
    queryset = User.objects.all().order_by('-id')
    serializer_class = UserProfileSerializer
    permission_classes = [IsAuthenticated]
    authentication_classes = [TokenAuthentication]

    def get_permissions(self):
        """Assign permissions dynamically"""
        if self.action in ['create', 'verify_otp', 'resend_otp', 'login', 'list', 'retrieve', 'update', 'destroy']:
            return [AllowAny()]
        elif self.action in ['toggle_staff_role', 'staff_list', 'non_staff_list']:
            return [IsAuthenticated(), IsAdminUser()]
        else:
            return [IsAuthenticated()]

    def update(self, request, *args, **kwargs):
        """
        Handle user updates with special course change logic
        """
        partial = kwargs.pop('partial', False)
        user = self.get_object()
        
        # Check if course is being changed
        new_course_id = request.data.get('course')
        course_changed = False
        old_course = None
        new_course = None
        
        if new_course_id and user.course_id != int(new_course_id):
            course_changed = True
            old_course = user.course
            
            # Import here to avoid circular dependency
            from courses.models import Courses
            try:
                new_course = Courses.objects.get(id=new_course_id)
            except Courses.DoesNotExist:
                return Response(
                    {"error": "Selected course does not exist."},
                    status=status.HTTP_400_BAD_REQUEST
                )
            
            # BUSINESS RULE: Reset payment when course changes
            user.course = new_course
            user.amount_paid = Decimal('0.00')
            user.amount_owed = new_course.price
            user.discounted_price = None  # Reset any discounts
            user.next_due_date = None
            user.dashboard_locked = False
            
            # Save course change first
            user.save(update_fields=[
                'course', 'amount_paid', 'amount_owed', 
                'discounted_price', 'next_due_date', 'dashboard_locked'
            ])
            
            # ✅ Handle Certificate Generation/Update
            from certificates.models import Certificate
            
            # Mark old certificates as obsolete
            if old_course:
                old_certificates = Certificate.objects.filter(
                    student=user,
                    course=old_course,
                    is_obsolete=False
                )
                for cert in old_certificates:
                    cert.is_obsolete = True
                    cert.obsolete_reason = f"Course changed from {old_course.course_name} to {new_course.course_name}"
                    cert.obsolete_date = timezone.now()
                    cert.save()
                    print(f"🗂️ Marked certificate {cert.certificate_number} as obsolete")
            
            # Create new certificate for the new course
            new_certificate = Certificate.objects.create(
                student=user,
                course=new_course,
                issue_date=timezone.now(),
                is_approved=False  # Admin needs to approve
            )
            print(f"📜 Created new certificate {new_certificate.certificate_number} for {new_course.course_name}")
            
            # Log the course change
            print(f"📝 Course changed for {user.email}: {old_course.course_name if old_course else 'None'} → {new_course.course_name}")
        
        # Process other field updates
        serializer = self.get_serializer(user, data=request.data, partial=partial)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        
        # Add notification to response if course changed
        response_data = serializer.data
        if course_changed:
            response_data['warning'] = (
                f"Course changed. Payment reset to ₦0. "
                f"New course price: ₦{new_course.price:,.2f}. "
                f"A new certificate has been created and requires approval."
            )
        
        return Response(response_data, status=status.HTTP_200_OK)

    def create(self, request, *args, **kwargs):
        if "profile_image" not in request.FILES:
            return Response(
                {"profile_image": ["A profile photo is required."]},
                status=status.HTTP_400_BAD_REQUEST,
            )
        serializer = UserRegistrationSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        user = serializer.save()

        # ✅ FIX: Use user.registration_date instead of creating new timezone.now()
        user.next_due_date = user.registration_date.date() - timedelta(days=1)
        user.save(update_fields=['next_due_date'])

        otp = EmailOTP.generate_otp(user, purpose="email_verification")
        send_otp_email(user, otp)

        return Response(
            {"message": "User registered successfully. Check your email for OTP."},
            status=status.HTTP_201_CREATED
        )

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated])
    def me(self, request):
        serializer = UserProfileSerializer(request.user)
        return Response(serializer.data)

    @action(detail=False, methods=['post'], permission_classes=[IsAuthenticated, IsAdminUser])
    def toggle_staff_role(self, request):
        user_id = request.data.get("user_id")
        is_staff_admin = request.data.get("is_staff_admin")

        if user_id is None or is_staff_admin is None:
            return Response(
                {"error": "user_id and is_staff_admin are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({"error": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        user.is_staff_admin = is_staff_admin
        user.save()
        return Response({
            "message": f"User {'promoted' if is_staff_admin else 'demoted'} successfully."
        })

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated, IsAdminUser])
    def staff_list(self, request):
        staff = User.objects.filter(is_staff_admin=True)
        serializer = self.get_serializer(staff, many=True)
        return Response(serializer.data)

    @action(detail=False, methods=['get'], permission_classes=[IsAuthenticated, IsAdminUser])
    def non_staff_list(self, request):
        non_staff = User.objects.filter(is_staff_admin=False, is_superadmin=False)
        serializer = self.get_serializer(non_staff, many=True)
        return Response(serializer.data)


# Keep all other views unchanged
class SendOTPView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    def post(self, request):
        serializer = SendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            return Response({"error": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        otp = EmailOTP.generate_otp(user=user, purpose="email_verification")
        send_otp_email(user, otp)

        return Response({"message": "OTP sent successfully."})


class VerifyOTPView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = VerifyOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']
        code = serializer.validated_data['code']

        try:
            user = User.objects.get(email=email)
        except User.DoesNotExist:
            return Response({"error": "User not found."}, status=status.HTTP_404_NOT_FOUND)

        otp_obj = EmailOTP.objects.filter(user=user, code=code, is_used=False).first()
        if not otp_obj:
            return Response({"error": "Invalid OTP"}, status=status.HTTP_400_BAD_REQUEST)
        if otp_obj.is_expired():
            return Response({"error": "OTP expired"}, status=status.HTTP_400_BAD_REQUEST)

        otp_obj.mark_as_used()
        user.is_active = True
        user.save()
        return Response({"message": "OTP verified, user activated successfully"})


class ResendOTPView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = SendOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']
        user = User.objects.get(email=email)

        EmailOTP.clean_expired_otps()
        otp = EmailOTP.generate_otp(user=user, purpose='email_verification')
        send_otp_email(user, otp)

        return Response({"message": "New OTP sent successfully."})




class CustomAuthToken(ObtainAuthToken):
    serializer_class = EmailAuthTokenSerializer
    permission_classes = [AllowAny]

    def post(self, request, *args, **kwargs):
        serializer = self.serializer_class(
            data=request.data,
            context={'request': request}
        )
        serializer.is_valid(raise_exception=True)

        user = serializer.validated_data['user']

        if not user.is_active:
            return Response(
                {'error': 'User is not active, please verify your email'},
                status=status.HTTP_403_FORBIDDEN
            )

        # 🔐 Generate OTP for login
        otp = EmailOTP.generate_otp(user=user, purpose="login")
        send_otp_email(user, otp)

        return Response({
            "message": "OTP sent to your email",
            "user_id": user.id   # needed for next step
        })



class VerifyLoginOTPView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        user_id = request.data.get("user_id")
        code = request.data.get("code")

        if not user_id or not code:
            return Response(
                {"error": "user_id and OTP are required"},
                status=400
            )

        try:
            user = User.objects.get(id=user_id)
        except User.DoesNotExist:
            return Response({"error": "User not found"}, status=404)

        otp_obj = EmailOTP.objects.filter(
            user=user,
            code=code,
            purpose="login",
            is_used=False
        ).first()

        if not otp_obj:
            return Response({"error": "Invalid OTP"}, status=400)

        if otp_obj.is_expired():
            return Response({"error": "OTP expired"}, status=400)

        otp_obj.mark_as_used()

        # ✅ NOW issue token
        token, _ = Token.objects.get_or_create(user=user)

        return Response({
            "token": token.key,
            "user_id": user.id,
            "username": user.username,
            "role": "admin" if user.is_staff or user.is_superuser else "student"
        })





class UserProfileView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [TokenAuthentication]

    def get(self, request):
        serializer = UserProfileSerializer(request.user, context={'request': request})
        return Response(serializer.data)

    def put(self, request):
        """Allow authenticated users to update their own profile"""
        serializer = UserProfileSerializer(request.user, context={'request': request}, data=request.data, partial=True)
        if serializer.is_valid():
            serializer.save()
            return Response(serializer.data, status=status.HTTP_200_OK)
        return Response(serializer.errors, status=status.HTTP_400_BAD_REQUEST)


class LogoutView(APIView):
    permission_classes = [IsAuthenticated]
    authentication_classes = [TokenAuthentication]

    def post(self, request):
        request.user.auth_token.delete()
        logout(request)
        return Response({"message": "Logged out successfully"})


class SendPasswordResetOTPView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        serializer = SendPasswordResetOTPSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        email = serializer.validated_data['email']

        try:
            user = CustomUser.objects.get(email=email)
        except CustomUser.DoesNotExist:
            return Response({"error": "User not found"}, status=status.HTTP_404_NOT_FOUND)

        EmailOTP.clean_expired_otps()
        otp = EmailOTP.generate_otp(user, purpose='password_reset')
        send_otp_email(user, otp)

        return Response({"message": "Password reset OTP sent to your email."})


class ResetPasswordView(APIView):
    permission_classes = [AllowAny]

    def post(self, request):
        email = request.data.get("email")
        otp = request.data.get("otp")
        new_password = request.data.get("new_password")

        if not all([email, otp, new_password]):
            return Response(
                {"error": "All fields are required."},
                status=status.HTTP_400_BAD_REQUEST
            )

        try:
            otp_record = EmailOTP.objects.get(user__email=email, code=otp, is_used=False)
        except EmailOTP.DoesNotExist:
            return Response(
                {"error": "Invalid or expired OTP."},
                status=status.HTTP_400_BAD_REQUEST
            )

        if otp_record.is_expired():
            return Response({"error": "OTP expired."}, status=status.HTTP_400_BAD_REQUEST)

        user = otp_record.user
        user.set_password(new_password)
        user.save()

        otp_record.is_used = True
        otp_record.save()

        return Response({"message": "Password reset successful."}, status=status.HTTP_200_OK)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def student_dashboard(request):
    user = request.user
    if user.dashboard_locked:
        return Response({
            "locked": True,
            "message": "Your dashboard has been restricted due to incomplete payment. "
                       "Please pay at least 50% of your course fee to regain access."
        }, status=403)

    return Response({
        "locked": False,
        "course": user.course.course_name if user.course else None,
        "amount_paid": float(user.amount_paid),
        "amount_owed": float(user.amount_owed),
        "next_due_date": user.next_due_date,
    })


@api_view(['GET'])
@permission_classes([IsAuthenticated, IsSuperAdmin])
def all_users(request):
    """Return all users for admin panel"""
    users = CustomUser.objects.all()
    serializer = AdminUserSerializer(users, many=True)
    return Response(serializer.data)


@api_view(['GET'])
@permission_classes([IsAuthenticated])
def current_user(request):
    """Return info for currently logged-in user"""
    serializer = AdminUserSerializer(request.user)
    return Response(serializer.data)


class UserManagementViewSet(viewsets.ReadOnlyModelViewSet):
    """ViewSet for managing all users (for admin staff management)"""
    queryset = CustomUser.objects.all()
    serializer_class = UserProfileSerializer
    permission_classes = [IsAuthenticated, IsAdminUser]
    
    def get_queryset(self):
        """Return all users, ordered by email"""
        return CustomUser.objects.all().order_by('email')
    
    @action(detail=False, methods=['get'])
    def staff_list(self, request):
        """Get list of all staff members"""
        staff_users = CustomUser.objects.filter(is_staff_admin=True)
        serializer = self.get_serializer(staff_users, many=True)
        return Response(serializer.data)
    
    @action(detail=False, methods=['get'])
    def non_staff_list(self, request):
        """Get list of non-staff users"""
        non_staff = CustomUser.objects.filter(is_staff_admin=False, is_superadmin=False)
        serializer = self.get_serializer(non_staff, many=True)
        return Response(serializer.data)

        













# Manual Student Creation:
# students/views.py
import random
import string
from decimal import Decimal
from django.core.mail import send_mail
from django.conf import settings
from rest_framework.views import APIView
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from rest_framework import status
from .serializers import UserRegistrationSerializer
from .models import CustomUser

FRONTEND_URL = "https://parach-sms.vercel.app" 
reset_link = f"{FRONTEND_URL}/forgot-password"


class AdminAddStudentView(APIView):
    permission_classes = [IsAdminUser]

    def post(self, request):
        data = request.data.copy()

        # Multipart (photo upload) makes QueryDict.pop() return a list,
        # and boolean fields arrive as the strings "true"/"false".
        # pop_one unwraps both so the logic below works for JSON and
        # multipart requests alike.
        def pop_one(key, default=None):
            value = data.pop(key, default)
            if isinstance(value, list):
                return value[-1] if value else default
            return value

        # Pull out legacy fields before passing to serializer
        legacy_registration_date = pop_one('registration_date')
        is_legacy = str(pop_one('is_legacy_student', False)).lower() in ('true', '1', 'yes')

        password = ''.join(
            random.choices(string.ascii_letters + string.digits, k=8)
        )
        data['password'] = password

        serializer = UserRegistrationSerializer(data=data)
        serializer.is_valid(raise_exception=True)
        student = serializer.save()

        # ✅ Backdate if this is a legacy student
        if legacy_registration_date:
            from django.utils.dateparse import parse_datetime, parse_date
            from django.utils import timezone as tz
            import datetime

            parsed = parse_datetime(legacy_registration_date)
            if not parsed:
                # try date-only format e.g. "2023-05-10"
                d = parse_date(legacy_registration_date)
                if d:
                    parsed = datetime.datetime.combine(d, datetime.time.min)
                    parsed = tz.make_aware(parsed)

            if parsed:
                # bypass auto_now_add by using update() on queryset
                type(student).objects.filter(pk=student.pk).update(
                    registration_date=parsed,
                    is_legacy_student=True
                )
                student.refresh_from_db()

        elif is_legacy:
            # No date given but flagged legacy — set flag only
            type(student).objects.filter(pk=student.pk).update(is_legacy_student=True)
            student.refresh_from_db()

        # Set course billing info
        if student.course:
            student.amount_owed = student.course.price
            student.amount_paid = Decimal('0.00')
            student.next_due_date = None
            student.save(update_fields=['amount_owed', 'amount_paid', 'next_due_date'])

        reset_link = f"{FRONTEND_URL}/forgot-password"

        try:
            send_mail(
                subject="Welcome 🎉 Set Up Your Password",
                message="Please use an email client that supports HTML.",
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[student.email],
                html_message=self.build_email_html(student, reset_link),
                fail_silently=False,
            )
        except Exception as e:
            print("Email failed:", e)

        return Response(
            {
                "message": f"Student {student.name or student.email} added successfully",
                "student_id": student.id,
                "password": password,
                "registration_date": student.registration_date,
                "is_legacy_student": student.is_legacy_student,
            },
            status=status.HTTP_201_CREATED,
        )

    def build_email_html(self, student, reset_link):
        """HTML email template"""
        return f"""
        <div style="font-family: Arial, sans-serif; background:#f4f6f8; padding:30px;">
          <div style="max-width:600px; margin:auto; background:#ffffff;
                      padding:30px; border-radius:8px;">

            <h2 style="color:#333;">
              Welcome, {student.name or 'Student'} 🎉
            </h2>

            <p style="font-size:15px; color:#555;">
              Your student account has been successfully created on our learning platform.
            </p>

            <p style="font-size:15px; color:#555;">
              Click the button below to set your password and get started:
            </p>

            <div style="text-align:center; margin:30px 0;">
              <a href="{reset_link}"
                 style="
                   background:#4CAF50;
                   color:#ffffff;
                   padding:14px 26px;
                   text-decoration:none;
                   font-weight:bold;
                   border-radius:6px;
                   display:inline-block;
                 ">
                Reset Password
              </a>
            </div>

            <p style="font-size:14px; color:#777;">
              If you did not expect this email, you can safely ignore it.
            </p>

            <hr style="border:none; border-top:1px solid #eee; margin:30px 0;">

            <p style="font-size:13px; color:#999;">
              © {2026} Parach ICT Academy • All rights reserved
            </p>
          </div>
        </div>
        """