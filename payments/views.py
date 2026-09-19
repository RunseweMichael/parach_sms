import hashlib
# ✅ Safe monkey-patch for 'usedforsecurity' keyword issue
_real_md5 = hashlib.md5
def safe_md5(*args, **kwargs):
    kwargs.pop("usedforsecurity", None)
    return _real_md5(*args, **kwargs)
hashlib.md5 = safe_md5


from rest_framework import viewsets, status
from rest_framework.decorators import action, api_view, permission_classes
from rest_framework.response import Response
from rest_framework.permissions import IsAuthenticated, IsAdminUser, AllowAny
from django.conf import settings
from django.views.decorators.csrf import csrf_exempt
from django.db.models import Sum
from .utils_receipt import generate_receipt_pdf
from django.utils import timezone
from decimal import Decimal
from django.http import JsonResponse
import hmac
import hashlib
from students.models import CustomUser
from .models import PaymentItem, Transaction, PaymentReceipt, Coupon
from .serializers import PaymentItemSerializer, TransactionSerializer, UserSerializer, PaymentReceiptSerializer
from rest_framework import status
from django.conf import settings
from decimal import Decimal, InvalidOperation
import uuid, json, requests
from rest_framework import generics, permissions
from django.http import FileResponse, Http404
from .models import PaymentReceipt



PAYSTACK_SECRET_KEY = settings.PAYSTACK_SECRET_KEY
PAYSTACK_BASE_URL = 'https://api.paystack.co'


import json

def parse_metadata(metadata):
    """Ensure metadata is always a dict."""
    if isinstance(metadata, str):
        try:
            metadata = json.loads(metadata)
        except json.JSONDecodeError:
            metadata = {}
    elif not isinstance(metadata, dict):
        metadata = {}
    return metadata


# ==========================================================
# USERS (STUDENTS) VIEWSET
# ==========================================================
from rest_framework import viewsets, status
from rest_framework.response import Response
from rest_framework.permissions import IsAdminUser
from django.db import transaction as db_transaction
from decimal import Decimal
from django.utils import timezone
import uuid

class UserViewSet(viewsets.ModelViewSet):
    queryset = CustomUser.objects.all()
    serializer_class = UserSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        if self.request.user.is_staff:
            return CustomUser.objects.all()
        return CustomUser.objects.filter(id=self.request.user.id)

    @action(detail=True, methods=['get'])
    def transactions(self, request, pk=None):
        user = self.get_object()
        # ✅ Filter transactions by current course
        transactions = Transaction.objects.filter(user=user, course=user.course)
        serializer = TransactionSerializer(transactions, many=True)
        return Response(serializer.data)

    @action(detail=True, methods=['get'])
    def payment_summary(self, request, pk=None):
        user = self.get_object()
        # ✅ Filter by current course
        transactions = Transaction.objects.filter(user=user, course=user.course)
        total_paid = transactions.filter(status='success').aggregate(total=Sum('amount'))['total'] or 0
        pending = transactions.filter(status='pending').count()
        failed = transactions.filter(status='failed').count()

        return Response({
            'total_paid': float(total_paid),
            'successful_payments': transactions.filter(status='success').count(),
            'pending_payments': pending,
            'failed_payments': failed,
            'total_transactions': transactions.count(),
        })

    def update(self, request, *args, **kwargs):
        """Override update to handle admin payment adjustments"""
        instance = self.get_object()
        old_amount_paid = Decimal(str(instance.amount_paid or 0))
        
        # Get the serializer and validate
        serializer = self.get_serializer(instance, data=request.data, partial=True)
        serializer.is_valid(raise_exception=True)
        
        # Check if amount_paid is being changed
        new_amount_paid = request.data.get('amount_paid')
        course_changed = request.data.get('course') and str(request.data.get('course')) != str(instance.course_id)
        
        # Use atomic transaction to ensure data consistency
        with db_transaction.atomic():
            # If course is changing, reset payment data
            if course_changed:
                new_course_id = request.data.get('course')
                from courses.models import Course
                new_course = Course.objects.get(id=new_course_id)
                
                # Reset payment information
                instance.amount_paid = Decimal('0.00')
                instance.amount_owed = Decimal(str(new_course.price))
                instance.discounted_price = None
                instance.course_id = new_course_id
                instance.save()
                
                return Response({
                    'success': True,
                    'warning': 'Course changed. Payment information has been reset.',
                    'data': serializer.data
                })
            
            # If amount_paid is being changed by admin
            if new_amount_paid is not None and request.user.is_staff:
                new_amount_paid = Decimal(str(new_amount_paid))
                payment_difference = new_amount_paid - old_amount_paid
                
                # Only create transaction if there's a difference
                if payment_difference != 0:
                    from payments.models import Transaction
                    
                    # Create admin adjustment transaction
                    reference = f"ADMIN_ADJ_{uuid.uuid4().hex[:12].upper()}"
                    Transaction.objects.create(
                        user=instance,
                        course=instance.course,
                        reference=reference,
                        email=instance.email,
                        amount=abs(payment_difference),
                        status='success',
                        paid_at=timezone.now(),
                        channel='admin_adjustment',
                        metadata={
                            'adjusted_by': request.user.email,
                            'adjustment_type': 'increase' if payment_difference > 0 else 'decrease',
                            'old_amount': float(old_amount_paid),
                            'new_amount': float(new_amount_paid),
                            'note': 'Admin manual adjustment'
                        }
                    )
                    
                    # Recalculate totals from transactions
                    from django.db.models import Sum
                    total_paid = Transaction.objects.filter(
                        user=instance,
                        status='success',
                        course=instance.course
                    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
                    
                    # Update user amounts
                    course_price = Decimal(str(instance.course.price))
                    discounted_price = Decimal(str(instance.discounted_price)) if instance.discounted_price else course_price
                    
                    instance.amount_paid = total_paid
                    instance.amount_owed = max(Decimal('0.00'), discounted_price - total_paid)
            
            # Save the instance
            self.perform_update(serializer)
        
        return Response(serializer.data)


# ==========================================================
# PAYMENT ITEM VIEWSET
# ==========================================================
class PaymentItemViewSet(viewsets.ModelViewSet):
    queryset = PaymentItem.objects.all()
    serializer_class = PaymentItemSerializer

    def get_permissions(self):
        if self.action in ['create', 'update', 'partial_update', 'destroy']:
            return [IsAdminUser()]
        return [IsAuthenticated()]

    def get_queryset(self):
        queryset = PaymentItem.objects.all()
        is_active = self.request.query_params.get('is_active', None)
        payment_type = self.request.query_params.get('payment_type', None)
        if is_active is not None:
            queryset = queryset.filter(is_active=is_active.lower() == 'true')
        if payment_type:
            queryset = queryset.filter(payment_type=payment_type)
        return queryset


# ==========================================================
# GET BALANCE ENDPOINT
# ==========================================================
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def get_balance(request):
    user = request.user
    if not user.course:
        return Response({'error': 'User has no assigned course.'}, status=400)

    course_price = Decimal(str(user.course.price))
    
    # Compute total paid dynamically - ONLY for current course
    total_paid = Transaction.objects.filter(
        user=user, 
        status='success',
        course=user.course  # Filter by current course
    ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

    # Get current discounted price (accumulated from all coupons)
    if user.discounted_price:
        discounted_price = Decimal(str(user.discounted_price))
    else:
        discounted_price = course_price
    
    # Calculate total discount applied
    total_discount = course_price - discounted_price

    # Calculate amount_owed based on discounted_price
    amount_owed = max(Decimal('0.00'), discounted_price - total_paid)

    # Dynamic minimum payment (based on discounted price if applicable).
    min_payment = discounted_price * (Decimal('0.3') if discounted_price < 200000 else Decimal('0.4'))

    return Response({
        'course_price': float(course_price),
        'discounted_price': float(discounted_price),
        'discount_applied': float(total_discount),
        'amount_paid': float(total_paid),
        'amount_owed': float(amount_owed),
        'min_payment_required': float(min_payment),
    })


# ==========================================================
# INITIALIZE PAYMENT (with coupon + free payment support)
# ==========================================================
@api_view(['POST'])
@permission_classes([IsAuthenticated])
def initialize_payment(request):
    try:
        user = request.user

        if not user.course:
            return Response({'error': 'User has no assigned course.'}, status=400)

        # --------------------------
        # Parse amount
        # --------------------------
        try:
            amount_to_pay = Decimal(str(request.data.get('amount', 0)))
        except (InvalidOperation, TypeError):
            return Response({'error': 'Invalid payment amount.'}, status=400)

        if amount_to_pay < 0:
            return Response({'error': 'Invalid amount entered.'}, status=400)

        # --------------------------
        # Handle coupon
        # --------------------------
        coupon_code = request.data.get('coupon_code', '').strip()
        discount_applied = Decimal('0.00')
        course_price = Decimal(str(user.course.price))
        
        # ✅ Start with existing discounted price if available, else use course price
        if user.discounted_price:
            current_price = Decimal(str(user.discounted_price))
        else:
            current_price = course_price
        
        discounted_price = current_price
        coupon = None

        if coupon_code:
            try:
                coupon = Coupon.objects.get(code=coupon_code)
                if not coupon.is_valid():
                    return Response({'error': 'Coupon is not valid or expired.'}, status=400)

                # ✅ Apply discount to current price (which may already be discounted)
                new_discounted_price = coupon.apply_discount(current_price)
                discount_applied = current_price - new_discounted_price
                discounted_price = new_discounted_price

                # ✅ Persist the new discounted price to the user
                user.discounted_price = discounted_price
                user.save(update_fields=['discounted_price'])

            except Coupon.DoesNotExist:
                return Response({'error': 'Coupon code does not exist.'}, status=400)

        # --------------------------
        # Remaining balance - ✅ Only count payments for current course
        # --------------------------
        total_paid = Transaction.objects.filter(
            user=user, 
            status='success',
            course=user.course  # ✅ Filter by current course
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        remaining = discounted_price - total_paid

        if remaining <= 0:
            return Response({'message': 'You have fully paid for this course.'}, status=400)

        # --------------------------
        # Minimum first payment
        # --------------------------
        if course_price < 200000:
            min_payment = course_price * Decimal('0.3')
        else:
            min_payment = course_price * Decimal('0.4')
        min_payment = min(min_payment, discounted_price)

        if total_paid == 0 and amount_to_pay < min_payment and discounted_price > 0:
            return Response(
                {'error': f'First payment must be at least ₦{float(min_payment):,.2f}.'},
                status=400
            )

        # --------------------------
        # Prevent overpayment
        # --------------------------
        if amount_to_pay > remaining:
            return Response(
                {'error': f'You cannot pay more than your remaining balance of ₦{float(remaining):,.2f}.'},
                status=400
            )

        # --------------------------
        # Create transaction - ✅ Include course
        # --------------------------
        reference = f"TXN_{uuid.uuid4().hex[:12].upper()}"
        transaction = Transaction.objects.create(
            user=user,
            course=user.course,  # ✅ Track which course this payment is for
            reference=reference,
            email=user.email,
            amount=amount_to_pay,
            status='pending',
            metadata={
                'user_id': user.id,
                'user_name': user.name,
                'course_id': user.course.id,  # ✅ Store course ID
                'course_name': user.course.course_name,
                'coupon_code': coupon_code if coupon_code else None,
                'discount_applied': float(discount_applied),
                'discounted_price': float(discounted_price),
                'original_course_price': float(course_price),
            },
        )

        # --------------------------
        # ✅ Full coupon discount → skip Paystack and count as payment
        # --------------------------
        if discount_applied > 0 and (discounted_price == 0 or amount_to_pay == 0):
            transaction.status = "success"
            transaction.amount = discount_applied  # ✅ Record the discount as the amount
            transaction.paid_at = timezone.now()
            transaction.save()

            # ✅ Recalculate based on current course payments only
            total_paid_now = Transaction.objects.filter(
                user=user, 
                status='success',
                course=user.course
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            
            user.amount_paid = total_paid_now
            user.amount_owed = max(Decimal("0.00"), discounted_price - total_paid_now)
            user.next_due_date = timezone.now().date() + timezone.timedelta(days=30)
            user.has_used_coupon = True
            user.save(update_fields=['has_used_coupon', 'amount_paid', 'amount_owed', 'next_due_date'])

            # Generate receipt
            generate_receipt_pdf(transaction)

            # Increment coupon usage
            if coupon:
                coupon.times_used += 1
                coupon.save()

            return Response({
                "success": True,
                "message": "Coupon applied successfully!",
                "reference": reference,
                "authorization_url": None,
                "amount": float(discount_applied),
                "discount_applied": float(discount_applied),
                "discounted_price": float(discounted_price),
                "remaining_balance": float(user.amount_owed),
                "status": "success",
            })

        # --------------------------
        # Partial payment → initialize Paystack
        # --------------------------
        headers = {
            'Authorization': f'Bearer {settings.PAYSTACK_SECRET_KEY}',
            'Content-Type': 'application/json'
        }
        payload = {
            'email': user.email,
            'amount': int(amount_to_pay * 100),  # Kobo
            'reference': reference,
            'callback_url': f"{settings.FRONTEND_URL}/payment?reference={reference}",
            'metadata': transaction.metadata,
        }

        res = requests.post(f'{settings.PAYSTACK_BASE_URL}/transaction/initialize', headers=headers, json=payload)
        data = res.json()

        if res.status_code == 200 and data.get('status'):
            # Increment coupon usage if applied
            if coupon:
                coupon.times_used += 1
                coupon.save()

                user.has_used_coupon = True    # ✅ SET FLAG
                user.save(update_fields=['has_used_coupon'])

            remaining_balance = float(remaining - amount_to_pay)

            return Response({
                'success': True,
                'authorization_url': data['data']['authorization_url'],
                'reference': reference,
                'amount': float(amount_to_pay),
                'discount_applied': float(discount_applied),
                'discounted_price': float(discounted_price),
                'remaining_balance': remaining_balance
            })

        # Fallback
        transaction.status = 'failed'
        transaction.save()
        return Response({'error': 'Payment initialization failed.'}, status=400)

    except Exception as e:
        import traceback
        print("🔥 Payment Init Error:", traceback.format_exc())
        return Response({'error': str(e)}, status=500)


# ==========================================================
# VERIFY PAYMENT
# ==========================================================
@api_view(['GET'])
@permission_classes([IsAuthenticated])
def verify_payment(request, reference):
    try:
        headers = {
            "Authorization": f"Bearer {settings.PAYSTACK_SECRET_KEY}",
            "Content-Type": "application/json",
        }

        # Retry logic for transient SSL/network errors
        MAX_RETRIES = 3
        for attempt in range(MAX_RETRIES):
            try:
                response = requests.get(
                    f"{settings.PAYSTACK_BASE_URL}/transaction/verify/{reference}",
                    headers=headers,
                    timeout=10
                )
                break
            except requests.exceptions.SSLError as ssl_err:
                if attempt < MAX_RETRIES - 1:
                    print(f"⚠️ SSL error, retrying {attempt+1}/{MAX_RETRIES}...", ssl_err)
                    import time; time.sleep(1)
                else:
                    raise
            except requests.exceptions.RequestException as req_err:
                if attempt < MAX_RETRIES - 1:
                    print(f"⚠️ Network error, retrying {attempt+1}/{MAX_RETRIES}...", req_err)
                    import time; time.sleep(1)
                else:
                    raise

        try:
            res_data = response.json() if response.content else {}
        except ValueError:
            print("⚠️ Invalid JSON from Paystack:", response.text)
            res_data = {}

        # If Paystack reports success
        if isinstance(res_data, dict) and res_data.get("data") and res_data["data"].get("status") == "success":
            transaction = Transaction.objects.get(reference=reference)
            user = transaction.user

            if transaction.status == "success":
                return Response({
                    "message": "Payment already verified.",
                    "amount_paid": float(user.amount_paid or 0),
                    "amount_owed": float(user.amount_owed or 0),
                    "status": transaction.status,
                }, status=status.HTTP_200_OK)

            metadata = parse_metadata(transaction.metadata)
            course_price = Decimal(str(user.course.price))
            discounted_price = Decimal(str(metadata.get('discounted_price') or user.discounted_price or course_price))
            discount_applied = Decimal(str(metadata.get('discount_applied', 0)))

            transaction.status = "success"
            transaction.paid_at = timezone.now()
            transaction.save()

            # ✅ Recalculate based on current course payments only
            total_paid = Transaction.objects.filter(
                user=user, 
                status='success',
                course=user.course
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            
            user.amount_paid = total_paid
            user.amount_owed = max(Decimal("0.00"), discounted_price - total_paid)
            user.next_due_date = timezone.now().date() + timezone.timedelta(days=30)

            if not user.discounted_price:
                user.discounted_price = discounted_price

            user.save()
            generate_receipt_pdf(transaction)

            print(
                f"✅ Payment verified for {user.email}: "
                f"Paid ₦{transaction.amount}, "
                f"Total Paid: ₦{total_paid}, "
                f"Course Price: ₦{course_price}, "
                f"Discounted Price: ₦{discounted_price}, "
                f"Discount Applied: ₦{discount_applied}, "
                f"Owed: ₦{user.amount_owed}"
            )

            return Response({
                "success": True,
                "message": "Payment verified successfully.",
                "amount_paid": float(user.amount_paid),
                "amount_owed": float(user.amount_owed),
                "discounted_price": float(discounted_price),
                "discount_applied": float(discount_applied),
                "status": transaction.status,
            }, status=status.HTTP_200_OK)

        else:
            print("⚠️ Verification failed or unexpected response:", res_data)
            return Response({
                "success": False,
                "message": "Payment verification failed.",
                "response": res_data,
            }, status=status.HTTP_400_BAD_REQUEST)

    except Transaction.DoesNotExist:
        return Response({"error": "Transaction not found."}, status=status.HTTP_404_NOT_FOUND)
    except Exception as e:
        import traceback
        print("🔥 Verification error:", str(e))
        print(traceback.format_exc())
        return Response({"error": str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ==========================================================
# ADMIN DASHBOARD STATS
# ==========================================================
@api_view(['GET'])
@permission_classes([IsAdminUser])
def payment_statistics(request):
    """Get payment statistics for admin dashboard"""
    try:
        from_date = request.query_params.get('from_date')
        to_date = request.query_params.get('to_date')

        queryset = Transaction.objects.all()
        if from_date:
            queryset = queryset.filter(created_at__gte=from_date)
        if to_date:
            queryset = queryset.filter(created_at__lte=to_date)

        total_revenue = queryset.filter(status='success').aggregate(total=Sum('amount'))['total'] or 0
        successful_payments = queryset.filter(status='success').count()
        pending_payments = queryset.filter(status='pending').count()
        failed_payments = queryset.filter(status='failed').count()

        payment_type_breakdown = {}
        for item in PaymentItem.objects.all():
            transactions = Transaction.objects.filter(payment_items=item, status='success')
            total = transactions.aggregate(total=Sum('amount'))['total'] or 0
            if total > 0:
                payment_type_breakdown[item.payment_type] = {
                    'name': item.name,
                    'total': float(total),
                    'count': transactions.count(),
                }

        return Response({
            'total_revenue': float(total_revenue),
            'successful_payments': successful_payments,
            'pending_payments': pending_payments,
            'failed_payments': failed_payments,
            'total_transactions': queryset.count(),
            'total_users': CustomUser.objects.filter(is_staff=False).count(),
            'payment_type_breakdown': payment_type_breakdown,
        })

    except Exception as e:
        return Response({'error': str(e)}, status=status.HTTP_500_INTERNAL_SERVER_ERROR)


# ==========================================================
# PAYSTACK WEBHOOK
# ==========================================================
@csrf_exempt
def paystack_webhook(request):
    import json
    from decimal import Decimal
    from django.utils import timezone
    from django.db.models import Sum

    try:
        payload = json.loads(request.body)
        event = payload.get("event")

        if event != "charge.success":
            print("Webhook ignored, event:", event)
            return JsonResponse({"status": "ignored"}, status=200)

        data = payload.get("data", {})
        reference = data.get("reference")

        if not reference:
            print("Webhook missing reference")
            return JsonResponse({"error": "Missing reference"}, status=400)

        transaction = Transaction.objects.filter(reference=reference).first()
        if not transaction:
            print(f"⚠️ Transaction {reference} not found in database.")
            return JsonResponse({"message": "Transaction not found."}, status=404)

        if transaction.status == "success":
            print(f"⚠️ Transaction {reference} already processed.")
            return JsonResponse({"message": "Transaction already processed."}, status=200)

        user = transaction.user
        course_price = Decimal(str(user.course.price or 0))

        metadata = parse_metadata(transaction.metadata)

        if metadata.get('discounted_price'):
            discounted_price = Decimal(str(metadata.get('discounted_price')))
        elif user.discounted_price:
            discounted_price = Decimal(str(user.discounted_price))
        else:
            discounted_price = course_price

        discount_applied = Decimal(str(metadata.get('discount_applied', 0)))

        transaction.amount = Decimal(str(data.get("amount", 0))) / 100
        transaction.status = "success"
        transaction.paid_at = timezone.now()
        transaction.save(update_fields=['amount', 'status', 'paid_at'])

        # ✅ Recalculate based on current course payments only
        total_paid = Transaction.objects.filter(
            user=user, 
            status='success',
            course=user.course
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
        
        user.amount_paid = total_paid
        user.amount_owed = max(Decimal("0.00"), discounted_price - total_paid)
        user.next_due_date = timezone.now().date() + timezone.timedelta(days=30)

        if not user.discounted_price:
            user.discounted_price = discounted_price

        user.save(update_fields=['amount_paid', 'amount_owed', 'next_due_date', 'discounted_price'])

        generate_receipt_pdf(transaction)

        print(
            f"🔔 Webhook processed: {user.email} paid ₦{transaction.amount} | "
            f"Total Paid: ₦{total_paid} | "
            f"Course Price: ₦{course_price} | "
            f"Discounted Price: ₦{discounted_price} | "
            f"Discount: ₦{discount_applied} | "
            f"Owed: ₦{user.amount_owed}"
        )

        return JsonResponse({"status": "success"}, status=200)

    except Exception as e:
        import traceback
        print("🔥 Webhook error:", str(e))
        print(traceback.format_exc())
        return JsonResponse({"error": str(e)}, status=500)


# ==========================================================
# TRANSACTION VIEWSET
# ==========================================================
class TransactionViewSet(viewsets.ModelViewSet):
    queryset = Transaction.objects.all()
    serializer_class = TransactionSerializer
    permission_classes = [IsAuthenticated]

    def get_queryset(self):
        queryset = Transaction.objects.all()

        if not self.request.user.is_staff:
            # ✅ Filter by current course for students
            queryset = queryset.filter(user=self.request.user, course=self.request.user.course)

        status_filter = self.request.query_params.get('status')
        if status_filter:
            queryset = queryset.filter(status=status_filter)

        return queryset.select_related('user', 'course').prefetch_related('payment_items')


class StudentTransactionListView(generics.ListAPIView):
    serializer_class = TransactionSerializer
    permission_classes = [permissions.IsAuthenticated]

    def get_queryset(self):
        user = self.request.user
        # ✅ Only show transactions for current course
        return Transaction.objects.filter(user=user, course=user.course).order_by('-paid_at')


def download_receipt(request, reference):
    try:
        receipt = PaymentReceipt.objects.get(transaction__reference=reference)
        file_path = receipt.pdf_file.path

        return FileResponse(
            open(file_path, 'rb'),
            as_attachment=True,
            filename=f"{reference}_receipt.pdf"
        )

    except PaymentReceipt.DoesNotExist:
        raise Http404("Receipt not found")






# Add this to your payments/views.py

# Add this enhanced version to your payments/views.py
# This includes better error logging and validation

from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import IsAdminUser
from rest_framework.response import Response
from django.db import transaction as db_transaction
from decimal import Decimal, InvalidOperation
from django.utils import timezone
import uuid
import logging
from django.db.models import Sum

logger = logging.getLogger(__name__)

@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_payment_adjustment(request):
    """
    Allow admin to manually adjust student payments.
    This creates a transaction record to maintain payment history.
    """
    try:
        # Enhanced logging
        logger.info(f"Payment adjustment request from {request.user.email}")
        logger.info(f"Request data: {request.data}")
        
        user_id = request.data.get('user_id')
        adjustment_amount = request.data.get('amount')
        note = request.data.get('note', 'Admin manual adjustment')
        
        # Validation with detailed error messages
        if not user_id:
            logger.error("Missing user_id in request")
            return Response({
                'error': 'user_id is required',
                'details': 'No user_id provided in request body'
            }, status=400)
        
        if adjustment_amount is None:
            logger.error("Missing amount in request")
            return Response({
                'error': 'amount is required',
                'details': 'No amount provided in request body'
            }, status=400)
        
        # Validate and convert amount
        try:
            adjustment_amount = Decimal(str(adjustment_amount))
            if adjustment_amount <= 0:
                return Response({
                    'error': 'Invalid amount',
                    'details': 'Amount must be greater than 0'
                }, status=400)
        except (InvalidOperation, TypeError, ValueError) as e:
            logger.error(f"Invalid amount format: {adjustment_amount} - {str(e)}")
            return Response({
                'error': 'Invalid amount format',
                'details': f'Amount must be a valid number: {str(e)}'
            }, status=400)
        
        # Get user
        try:
            user = CustomUser.objects.get(id=user_id)
            logger.info(f"Found user: {user.email}")
        except CustomUser.DoesNotExist:
            logger.error(f"User not found: {user_id}")
            return Response({
                'error': 'User not found',
                'details': f'No user exists with ID {user_id}'
            }, status=404)
        
        # Validate user has a course
        if not user.course:
            logger.error(f"User {user.email} has no assigned course")
            return Response({
                'error': 'User has no assigned course',
                'details': 'Please assign a course to this student first'
            }, status=400)
        
        # Create admin adjustment transaction
        reference = f"ADMIN_ADJ_{uuid.uuid4().hex[:12].upper()}"
        logger.info(f"Creating transaction with reference: {reference}")
        
        with db_transaction.atomic():
            # Create transaction
            transaction = Transaction.objects.create(
                user=user,
                course=user.course,
                reference=reference,
                email=user.email,
                amount=adjustment_amount,
                status='success',
                paid_at=timezone.now(),
                channel='admin_adjustment',
                metadata={
                    'adjusted_by': request.user.email,
                    'adjusted_by_id': request.user.id,
                    'adjusted_by_name': request.user.name or request.user.username,
                    'note': note,
                    'adjustment_date': timezone.now().isoformat(),
                    'original_amount_paid': float(user.amount_paid or 0),
                    'original_amount_owed': float(user.amount_owed or 0),
                }
            )
            logger.info(f"Transaction created: {transaction.id}")
            
            # Recalculate totals from ALL successful transactions for current course
            total_paid = Transaction.objects.filter(
                user=user,
                status='success',
                course=user.course
            ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')
            
            logger.info(f"Total paid after adjustment: {total_paid}")
            
            # Update user amounts
            course_price = Decimal(str(user.course.price))
            discounted_price = Decimal(str(user.discounted_price)) if user.discounted_price else course_price
            
            old_amount_paid = user.amount_paid
            old_amount_owed = user.amount_owed
            
            user.amount_paid = total_paid
            user.amount_owed = max(Decimal('0.00'), discounted_price - total_paid)
            user.next_due_date = timezone.now().date() + timezone.timedelta(days=30)
            user.save(update_fields=['amount_paid', 'amount_owed', 'next_due_date'])
            
            logger.info(f"User updated - Paid: {old_amount_paid} -> {user.amount_paid}, Owed: {old_amount_owed} -> {user.amount_owed}")
            
            # Generate receipt for the adjustment
            try:
                generate_receipt_pdf(transaction)
                logger.info("Receipt generated successfully")
            except Exception as receipt_error:
                logger.error(f"Failed to generate receipt: {str(receipt_error)}")
                # Don't fail the whole transaction if receipt generation fails
        
        return Response({
            'success': True,
            'message': f'Payment adjustment of ₦{float(adjustment_amount):,.2f} recorded successfully',
            'transaction_reference': reference,
            'previous_amount_paid': float(old_amount_paid or 0),
            'previous_amount_owed': float(old_amount_owed or 0),
            'new_amount_paid': float(user.amount_paid),
            'new_amount_owed': float(user.amount_owed),
            'adjustment_amount': float(adjustment_amount),
        })
        
    except CustomUser.DoesNotExist:
        logger.error(f"User not found: {user_id}")
        return Response({
            'error': 'User not found',
            'details': f'No user with ID {user_id}'
        }, status=404)
    except Exception as e:
        import traceback
        error_trace = traceback.format_exc()
        logger.error(f"Payment adjustment error: {str(e)}")
        logger.error(f"Full traceback: {error_trace}")
        
        return Response({
            'error': 'Internal server error',
            'details': str(e),
            'type': type(e).__name__
        }, status=500)





from .models import StudentDiscount
from decimal import Decimal, ROUND_HALF_UP

@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_apply_discount(request):
    """
    Admin gives a student a discount (percentage or fixed ₦ amount).
    Lowers user.discounted_price and recalculates amount_owed.
    """
    user_id = request.data.get('user_id')
    discount_type = request.data.get('discount_type')  # 'percent' | 'fixed'
    note = (request.data.get('note') or '').strip()[:255]

    if not user_id:
        return Response({'error': 'user_id is required'}, status=400)
    if discount_type not in ('percent', 'fixed'):
        return Response({'error': "discount_type must be 'percent' or 'fixed'"}, status=400)

    try:
        value = Decimal(str(request.data.get('value')))
    except (InvalidOperation, TypeError, ValueError):
        return Response({'error': 'Invalid discount value'}, status=400)
    if not value.is_finite() or value <= 0:
        return Response({'error': 'Discount must be greater than 0'}, status=400)
    if discount_type == 'percent' and value >= 100:
        return Response({'error': 'Percentage must be less than 100'}, status=400)

    cents = Decimal('0.01')

    with db_transaction.atomic():
        # Lock the row so a concurrent Paystack webhook can't interleave
        try:
            user = CustomUser.objects.select_for_update().get(id=user_id)
        except CustomUser.DoesNotExist:
            return Response({'error': 'User not found'}, status=404)

        if not user.course:
            return Response({'error': 'Student has no assigned course'}, status=400)
    
        if get_active_discount(user):
            return Response({
                'error': 'This student already has a discount applied. '
                         'Remove it first if you need to change it.'
            }, status=409)

        course_price = Decimal(str(user.course.price))
        current_price = Decimal(str(user.discounted_price)) if user.discounted_price else course_price

        total_paid = Transaction.objects.filter(
            user=user, status='success', course=user.course
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

        if discount_type == 'percent':
            deduction = (current_price * value / 100).quantize(cents, rounding=ROUND_HALF_UP)
        else:
            deduction = value.quantize(cents, rounding=ROUND_HALF_UP)

        new_price = current_price - deduction

        if new_price <= 0:
            return Response({'error': 'Discount cannot reduce the price to zero or below.'}, status=400)
        if new_price < total_paid:
            return Response({
                'error': f'Discount would put the price (₦{new_price:,.2f}) below what the student '
                         f'has already paid (₦{total_paid:,.2f}).'
            }, status=400)

        user.discounted_price = new_price
        user.amount_owed = max(Decimal('0.00'), new_price - total_paid)
        user.save(update_fields=['discounted_price', 'amount_owed'])

        StudentDiscount.objects.create(
            user=user,
            course=user.course,
            discount_type=discount_type,
            value=value,
            amount_deducted=deduction,
            price_before=current_price,
            price_after=new_price,
            note=note,
            applied_by=request.user,
        )

    return Response({
        'success': True,
        'message': f'Discount of ₦{deduction:,.2f} applied. New price: ₦{new_price:,.2f}.',
        'course_price': float(course_price),
        'previous_price': float(current_price),
        'discounted_price': float(new_price),
        'discount_amount': float(deduction),
        'amount_paid': float(total_paid),
        'amount_owed': float(user.amount_owed),
    })


def get_active_discount(user):
    """The admin discount currently in force for the student's course, or None."""
    if not user.course_id or user.discounted_price is None:
        return None
    return (
        StudentDiscount.objects
        .filter(user=user, course_id=user.course_id, reversed_at__isnull=True)
        .select_related('applied_by')
        .first()
    )


def discount_payload(d):
    applied_by = None
    if d.applied_by:
        applied_by = getattr(d.applied_by, 'name', None) or d.applied_by.email
    return {
        'id': d.id,
        'discount_type': d.discount_type,
        'value': float(d.value),
        'amount_deducted': float(d.amount_deducted),
        'price_before': float(d.price_before),
        'price_after': float(d.price_after),
        'note': d.note,
        'applied_by': applied_by,
        'applied_at': d.created_at.isoformat(),
    }


@api_view(['GET'])
@permission_classes([IsAdminUser])
def admin_discount_list(request):
    """Active admin discounts keyed by student id (feeds the table badges + modal)."""
    records = (
        StudentDiscount.objects
        .filter(reversed_at__isnull=True)
        .select_related('applied_by', 'user')
        .order_by('-created_at')
    )
    data = {}
    for d in records:
        u = d.user
        # Skip stale records (e.g. student changed course and prices were reset)
        if u.discounted_price is None or d.course_id != u.course_id:
            continue
        data.setdefault(str(d.user_id), discount_payload(d))
    return Response(data)


@api_view(['POST'])
@permission_classes([IsAdminUser])
def admin_remove_discount(request):
    """Undo an admin discount, restoring the price it started from."""
    user_id = request.data.get('user_id')
    if not user_id:
        return Response({'error': 'user_id is required'}, status=400)

    cents = Decimal('0.01')

    with db_transaction.atomic():
        try:
            user = CustomUser.objects.select_for_update().get(id=user_id)
        except CustomUser.DoesNotExist:
            return Response({'error': 'User not found'}, status=404)

        discount = get_active_discount(user)
        if not discount:
            return Response({'error': 'This student has no admin discount to remove.'}, status=404)

        # Only undo if nothing else has touched the price since (e.g. a coupon)
        current_price = Decimal(str(user.discounted_price)).quantize(cents)
        if current_price != discount.price_after:
            return Response({
                'error': "The student's price has changed since this discount was applied "
                         "(for example a coupon was used), so it can't be removed automatically."
            }, status=409)

        course_price = Decimal(str(user.course.price))
        restored = discount.price_before
        user.discounted_price = None if restored >= course_price else restored
        effective_price = user.discounted_price if user.discounted_price is not None else course_price

        total_paid = Transaction.objects.filter(
            user=user, status='success', course=user.course
        ).aggregate(total=Sum('amount'))['total'] or Decimal('0.00')

        user.amount_owed = max(Decimal('0.00'), effective_price - total_paid)
        user.save(update_fields=['discounted_price', 'amount_owed'])

        discount.reversed_at = timezone.now()
        discount.reversed_by = request.user
        discount.save(update_fields=['reversed_at', 'reversed_by'])

    return Response({
        'success': True,
        'message': f'Discount removed. Price restored to ₦{effective_price:,.2f}.',
        'discounted_price': float(effective_price),
        'amount_owed': float(user.amount_owed),
    })