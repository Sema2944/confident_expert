import logging
from io import BytesIO
from PIL import Image
import boto3
from botocore.config import Config
from config.settings import settings

logger = logging.getLogger(__name__)


def _is_missing_key(exc: Exception) -> bool:
    response = getattr(exc, "response", None)
    if not isinstance(response, dict):
        return False
    code = str((response.get("Error") or {}).get("Code") or "")
    status = (response.get("ResponseMetadata") or {}).get("HTTPStatusCode")
    return code in {"NoSuchKey", "404", "NotFound"} or status == 404


class S3StorageService:
    def __init__(self):
        self._client = None

    @property
    def client(self):
        if self._client is None and settings.s3_access_key:
            self._client = boto3.client(
                's3',
                endpoint_url=settings.s3_endpoint,
                aws_access_key_id=settings.s3_access_key,
                aws_secret_access_key=settings.s3_secret_key,
                config=Config(signature_version='s3v4'),
            )
        return self._client

    @property
    def enabled(self) -> bool:
        return bool(settings.s3_access_key and settings.s3_secret_key)

    def _key(self, user_id: int, item_id: int) -> str:
        return f"photos/{user_id}/{item_id}.jpg"

    def _compress_photo(self, photo_bytes: bytes, max_size: int = 800) -> bytes:
        """Сжимает фото до max_size×max_size, качество 85%"""
        img = Image.open(BytesIO(photo_bytes))
        img = img.convert("RGB")
        img.thumbnail((max_size, max_size), Image.LANCZOS)
        buf = BytesIO()
        img.save(buf, format="JPEG", quality=85, optimize=True)
        return buf.getvalue()

    def upload_photo(self, user_id: int, item_id: int, photo_bytes: bytes, *, compress: bool = True) -> str | None:
        """Сжимает и загружает фото. Возвращает URL или None.

        compress=False — байты уже JPEG нужного размера, второй раз не сжимать.
        """
        if not self.enabled:
            return None
        try:
            compressed = self._compress_photo(photo_bytes) if compress else photo_bytes
            key = self._key(user_id, item_id)
            self.client.put_object(
                Bucket=settings.s3_bucket,
                Key=key,
                Body=compressed,
                ContentType='image/jpeg',
            )
            url = f"{settings.s3_endpoint}/{settings.s3_bucket}/{key}"
            logger.info("Uploaded photo to S3: %s (%d bytes)", key, len(compressed))
            return url
        except Exception:
            logger.exception("Failed to upload photo to S3")
            return None

    def get_photo(self, user_id: int, item_id: int) -> bytes | None:
        """Скачивает фото из S3."""
        if not self.enabled:
            return None
        try:
            key = self._key(user_id, item_id)
            response = self.client.get_object(Bucket=settings.s3_bucket, Key=key)
            return response['Body'].read()
        except Exception:
            logger.exception("Failed to get photo from S3")
            return None

    def _cutout_key(self, user_id: int, item_id: int) -> str:
        return f"cutouts/{user_id}/{item_id}.png"

    def upload_cutout(self, user_id: int, item_id: int, png_bytes: bytes) -> str | None:
        if not self.enabled:
            return None
        try:
            key = self._cutout_key(user_id, item_id)
            self.client.put_object(
                Bucket=settings.s3_bucket,
                Key=key,
                Body=png_bytes,
                ContentType="image/png",
            )
            logger.info("Uploaded cutout to S3: %s (%d bytes)", key, len(png_bytes))
            return f"{settings.s3_endpoint}/{settings.s3_bucket}/{key}"
        except Exception:
            logger.exception("Failed to upload cutout to S3")
            return None

    def get_cutout(self, user_id: int, item_id: int) -> bytes | None:
        if not self.enabled:
            return None
        try:
            key = self._cutout_key(user_id, item_id)
            response = self.client.get_object(Bucket=settings.s3_bucket, Key=key)
            return response["Body"].read()
        except Exception as exc:
            if _is_missing_key(exc):
                logger.debug("Cutout is absent: %s", key)
                return None
            logger.exception("Failed to get cutout from S3")
            return None

    def delete_cutout(self, user_id: int, item_id: int) -> bool:
        if not self.enabled:
            return False
        try:
            self.client.delete_object(Bucket=settings.s3_bucket, Key=self._cutout_key(user_id, item_id))
            return True
        except Exception:
            logger.exception("Failed to delete cutout from S3")
            return False

    def delete_photo(self, user_id: int, item_id: int) -> bool:
        if not self.enabled:
            return False
        try:
            key = self._key(user_id, item_id)
            self.client.delete_object(Bucket=settings.s3_bucket, Key=key)
            return True
        except Exception:
            logger.exception("Failed to delete photo from S3")
            return False


s3_service = S3StorageService()
