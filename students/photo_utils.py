"""Profile-photo processing. Pure Pillow, no Django imports."""
import io
import uuid

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_PHOTO_BYTES = 5 * 1024 * 1024  # 5MB upload limit
MAX_DIMENSION = 800  # longest side after resize, px
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}


class PhotoValidationError(ValueError):
    pass


def process_profile_photo(uploaded_file):
    """Returns (BytesIO of JPEG bytes, filename, size). Raises
    PhotoValidationError with a user-facing message."""
    size = getattr(uploaded_file, "size", None)
    if size is not None and size > MAX_PHOTO_BYTES:
        raise PhotoValidationError("Photo must be 5MB or smaller.")

    try:
        image = Image.open(uploaded_file)
        image.verify()
        uploaded_file.seek(0)
        image = Image.open(uploaded_file)
    except (UnidentifiedImageError, OSError, AttributeError):
        raise PhotoValidationError("Upload a valid JPG, PNG or WebP image.")

    if image.format not in ALLOWED_FORMATS:
        raise PhotoValidationError("Upload a JPG, PNG or WebP image.")

    # Honour phone camera rotation; re-encoding drops EXIF incl. GPS.
    image = ImageOps.exif_transpose(image)
    if image.mode not in ("RGB", "L"):
        background = Image.new("RGB", image.size, (255, 255, 255))
        if image.mode in ("RGBA", "LA", "P"):
            image = image.convert("RGBA")
            background.paste(image, mask=image.split()[-1])
            image = background
        else:
            image = image.convert("RGB")

    image.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.LANCZOS)

    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=85, optimize=True)
    buffer.seek(0)
    return buffer, f"{uuid.uuid4().hex}.jpg", buffer.getbuffer().nbytes