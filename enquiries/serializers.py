from rest_framework import serializers
from django.core.mail import send_mail
from django.conf import settings
from .models import Enquiry


class EnquirySerializer(serializers.ModelSerializer):
    has_registered = serializers.BooleanField(read_only=True)
    class Meta:
        model = Enquiry
        fields = '__all__'
        read_only_fields = ['created_at']

    def validate_consent(self, value):
        """Ensure the user has given consent before submitting the enquiry."""
        if not value:
            raise serializers.ValidationError("Consent must be given to submit an enquiry.")
        return value

    def validate_center(self, value):
        if value and value not in [choice[0] for choice in Enquiry.CENTER_CHOICES]:
            raise serializers.ValidationError("Invalid center selected.")
        return value

    def validate_phone(self, value):
        """Basic validation for phone number format (optional)."""
        if not value.isdigit():
            raise serializers.ValidationError("Phone number must contain only digits.")
        if len(value) < 10:
            raise serializers.ValidationError("Phone number must be at least 10 digits long.")
        return value

    def create(self, validated_data):
        """Send email notifications when a new enquiry is created."""
        enquiry = Enquiry.objects.create(**validated_data)

        from_email = f"Parach ICT Academy <{settings.DEFAULT_FROM_EMAIL}>"

        # --- 1️⃣ Notify Admin (Styled HTML) ---
        admin_subject = f"📩 New Enquiry from {enquiry.name}"

        admin_plain_message = (
            f"New enquiry received:\n\n"
            f"Name: {enquiry.name}\n"
            f"Email: {enquiry.email}\n"
            f"Phone: {enquiry.phone}\n"
            f"Gender: {enquiry.gender}\n"
            f"Center: {enquiry.center}\n"
            f"Course: {enquiry.course}\n"
            f"Message: {enquiry.message}\n\n"
            f"Please log in to the admin panel to manage this enquiry."
        )

        admin_html_message = f"""
        <html>
        <body style="font-family: Arial, sans-serif; background-color: #f4f6f8; padding: 20px;">
            <div style="max-width: 600px; margin: auto; background: white; padding: 20px; border-radius: 8px;
                        box-shadow: 0 2px 8px rgba(0,0,0,0.1);">
                
                <h2 style="color: #0066cc;">📩 New Enquiry Received</h2>
                <p><strong>Name:</strong> {enquiry.name}</p>
                <p><strong>Email:</strong> {enquiry.email}</p>
                <p><strong>Phone:</strong> {enquiry.phone}</p>
                <p><strong>Gender:</strong> {enquiry.gender}</p>
                <p><strong>Course:</strong> {enquiry.course}</p>
                <p><strong>Message:</strong></p>
                <blockquote style="background:#f8f9fa; padding:10px; border-left:3px solid #0066cc; color:#333;">
                    {enquiry.message}
                </blockquote>
                <p style="margin-top:20px;">
                    <a href="parach-sms.vercel.app/login" style="background:#0066cc; color:white; 
                    padding:10px 15px; text-decoration:none; border-radius:5px;">Open Admin Panel</a>
                </p>
                <hr>
                <p style="font-size:13px; color:#555;">
                    <strong>Sent from Parach Academy Enquiry System</strong><br>
                    <a href="mailto:{settings.DEFAULT_FROM_EMAIL}" style="color:#0066cc;">{settings.DEFAULT_FROM_EMAIL}</a>
                </p>
            </div>
        </body>
        </html>
        """

        try:
            send_mail(
                admin_subject,
                admin_plain_message,
                from_email,
                [settings.ADMIN_EMAIL],
                fail_silently=True,
                html_message=admin_html_message
            )
        except Exception as e:
            print("Admin email failed:", e)
            

        # --- 2️⃣ HTML Auto-Reply to User ---
        user_subject = f"Thanks for contacting us, {enquiry.name}!"
        plain_message = (
            f"Hi {enquiry.name},\n\n"
            f"Thank you for enquiring about our {enquiry.course} course.\n"
            f"Our team will reach out soon.\n\n"
            f"Best regards,\n"
            f"The Parach Team"
        )

        html_message = f"""
<!DOCTYPE html>
<html lang="en" style="margin:0; padding:0;">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Thank You for Your Enquiry</title>
</head>

<body style="font-family:Arial, sans-serif; background:#f5f7fa; padding:0; margin:0;">
    <table width="100%" cellpadding="0" cellspacing="0" style="padding:40px 0;">
        <tr>
            <td align="center">
                <table width="600" cellpadding="0" cellspacing="0"
                       style="background:#ffffff; border-radius:12px; overflow:hidden; box-shadow:0 4px 15px rgba(0,0,0,0.1);">

                    <!-- Header -->
                    <tr>
                        <td style="background:#1e293b; padding:30px 20px; text-align:center;">
                            <img src="https://parachictacademy.com.ng/wp-content/uploads/2019/08/Parach-computers-ibadan-logo-1-e1565984209812.png"
                                 alt="Parach ICT Academy"
                                 style="max-width:180px; height:auto; margin-bottom:15px;">
                            <h2 style="color:#ffffff; margin:0; font-size:22px;">
                                Thank You for Your Enquiry!
                            </h2>
                        </td>
                    </tr>

                    <!-- Body -->
                    <tr>
                        <td style="padding:30px;">
                            <p style="font-size:15px; color:#444;">
                                Hello <strong>{enquiry.name}</strong>,
                            </p>

                            <p style="font-size:15px; color:#555; line-height:1.6;">
                                Thank you for reaching out to <strong>Parach ICT Academy</strong>.
                                We’ve received your enquiry about the
                                <strong>{enquiry.course}</strong> course.
                            </p>

                            <p style="font-size:15px; color:#555; line-height:1.6;">
                                One of our team members will contact you shortly with more details.
                            </p>

                            <!-- User Message Box -->
                            <div style="background:#f8fafc; border-left:4px solid #3b82f6; padding:15px; margin:25px 0; border-radius:6px;">
                                <p style="margin:0 0 8px 0; font-size:14px; color:#333; font-weight:bold;">
                                    📝 Your Message
                                </p>
                                <p style="margin:0; font-size:14px; color:#555; line-height:1.6;">
                                    {enquiry.message}
                                </p>
                            </div>

                            <!-- CTA Button -->
                            <div style="text-align:center; margin:30px 0;">
                                <a href="https://parachictacademy.com.ng/wp-content/uploads/2025/07/Tech-schools-in-Ibadan_Parach-Course-List.pdf"
                                   style="background:#3b82f6; color:#ffffff; text-decoration:none;
                                          padding:14px 28px; border-radius:6px;
                                          display:inline-block; font-weight:bold; font-size:15px;">
                                    📄 Download Course List & Pricing
                                </a>
                            </div>

                            <!-- Contact Info -->
                            <div style="background:#f8fafc; border-left:4px solid #3b82f6; padding:15px; margin:20px 0; border-radius:6px;">
                                <p style="margin:0 0 10px 0; font-size:15px; color:#333; font-weight:bold;">
                                    📞 Need Urgent Assistance?
                                </p>
                                <ul style="font-size:14px; color:#555; line-height:1.8; margin:0; padding-left:20px;">
                                    <li>Call: <a href="tel:+2347055247562" style="color:#3b82f6; text-decoration:none;">+234 705 524 7562</a></li>
                                    <li>WhatsApp: <a href="https://wa.me/message/UJKCEH4WSDYFL1" style="color:#3b82f6; text-decoration:none;" target="_blank">Chat with us</a></li>
                                    <li>Email: <a href="mailto:{settings.DEFAULT_FROM_EMAIL}" style="color:#3b82f6; text-decoration:none;">{settings.DEFAULT_FROM_EMAIL}</a></li>
                                </ul>
                            </div>

                            <p style="font-size:15px; color:#555; margin-top:25px;">
                                Best regards,<br>
                                <strong>The Parach ICT Academy Team</strong>
                            </p>
                        </td>
                    </tr>

                    <!-- Footer -->
                    <tr>
                        <td style="background:#f0f3f8; padding:20px; text-align:center;">
                            <p style="margin:0; font-size:13px; color:#7a7a7a;">
                                Parach ICT Academy
                            </p>
                            <p style="margin:5px 0 0 0; font-size:12px; color:#999;">
                                Building Tech Skills for Tomorrow
                            </p>
                        </td>
                    </tr>

                </table>
            </td>
        </tr>
    </table>
</body>
</html>
"""

        try:
            send_mail(
                user_subject,
                plain_message,
                from_email,
                [enquiry.email],
                fail_silently=True,
                html_message=html_message
            )
        except Exception as e:
            print("Auto-reply email failed:", e)

        return enquiry
