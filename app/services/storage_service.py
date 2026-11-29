from __future__ import annotations

import hashlib
from pathlib import Path
import time
import uuid

from fastapi import HTTPException, UploadFile, status
import httpx

from ..config import settings

ALLOWED_MIME_TYPES = {"image/jpeg", "image/png", "image/webp"}


def detect_image_extension_from_magic(header: bytes) -> tuple[str, str] | None:
    """
    Inspect magic bytes of uploaded file to guarantee it is a genuine JPEG, PNG, or WebP image.
    """
    if header.startswith(b"\xff\xd8\xff"):
        return "jpg", "image/jpeg"
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png", "image/png"
    if len(header) >= 12 and header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


async def upload_product_image(file: UploadFile) -> str:
    if file.content_type and file.content_type.lower() not in ALLOWED_MIME_TYPES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Unsupported file type. Only JPEG, PNG, and WebP images are allowed.",
        )

    max_bytes = settings.max_upload_size_mb * 1024 * 1024
    chunks: list[bytes] = []
    total_read = 0

    while True:
        chunk = await file.read(65536)
        if not chunk:
            break
        total_read += len(chunk)
        if total_read > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail=f"Image exceeds maximum allowed size of {settings.max_upload_size_mb} MB.",
            )
        chunks.append(chunk)

    if total_read < 16:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded image file is empty or corrupted.",
        )

    content = b"".join(chunks)
    detected = detect_image_extension_from_magic(content[:16])
    if detected is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid image content signature. Allowed formats: JPEG, PNG, WebP.",
        )
    ext, verified_mime = detected

    # Cloud upload via Cloudinary in production (or whenever STORAGE_BACKEND=cloudinary)
    if settings.storage_backend == "cloudinary":
        if not (
            settings.cloudinary_cloud_name
            and settings.cloudinary_api_key
            and settings.cloudinary_api_secret
        ):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Cloudinary storage credentials are not configured.",
            )
        timestamp = str(int(time.time()))
        folder = "fastapi_shop_products"
        sig_payload = f"folder={folder}&timestamp={timestamp}{settings.cloudinary_api_secret}"
        signature = hashlib.sha1(sig_payload.encode("utf-8")).hexdigest()

        upload_url = (
            f"https://api.cloudinary.com/v1_1/{settings.cloudinary_cloud_name}/image/upload"
        )
        async with httpx.AsyncClient(timeout=25.0) as client:
            resp = await client.post(
                upload_url,
                data={
                    "api_key": settings.cloudinary_api_key,
                    "timestamp": timestamp,
                    "folder": folder,
                    "signature": signature,
                },
                files={"file": (f"{uuid.uuid4().hex}.{ext}", content, verified_mime)},
            )
        if resp.status_code >= 400:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Failed to upload image to cloud storage.",
            )
        body = resp.json()
        secure_url = body.get("secure_url")
        if not secure_url:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail="Cloud storage response missing image URL.",
            )
        return str(secure_url)

    # Guard against ephemeral filesystem usage in production!
    if settings.app_env == "production":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                "Local filesystem uploads are disabled in production (ephemeral Render disk). "
                "Provide an external HTTPS image_url or configure STORAGE_BACKEND=cloudinary."
            ),
        )

    images_dir = Path(settings.images_dir)
    images_dir.mkdir(parents=True, exist_ok=True)
    safe_filename = f"{uuid.uuid4().hex}.{ext}"
    dest = images_dir / safe_filename
    dest.write_bytes(content)
    return f"/static/images/{safe_filename}"
