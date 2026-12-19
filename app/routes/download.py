"""Distribution endpoints: the APK and the TWA asset links."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from ..config import get_settings

router = APIRouter(tags=["download"])


@router.get("/download/apk")
async def download_apk() -> Any:
    """Serve the Bubblewrap TWA build of the PWA.

    The APK is produced by CI (``make apk``).  When it is not present the
    endpoint explains how to build it rather than returning a broken file.
    """

    settings = get_settings()
    apk = settings.apk_path
    if not apk.exists():
        return JSONResponse(
            status_code=503,
            content={
                "error": "apk_not_built",
                "message": "The APK is built by CI. Run `make apk` to build it locally.",
                "expected_path": str(apk),
            },
        )
    return FileResponse(
        path=apk,
        media_type="application/vnd.android.package-archive",
        filename="AnonymousV1.5.apk",
    )


@router.get("/download/apk/info")
async def apk_info() -> dict[str, Any]:
    """Metadata about the APK, including its checksum for the asset links."""

    settings = get_settings()
    apk = settings.apk_path
    if not apk.exists():
        return {"built": False, "path": str(apk)}

    data = apk.read_bytes()
    return {
        "built": True,
        "path": str(apk),
        "size": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        "sha256_cert": settings.android_sha256,
        "package": settings.android_package,
    }


@router.get("/.well-known/assetlinks.json")
async def assetlinks() -> JSONResponse:
    """Digital Asset Links for the trusted web activity."""

    settings = get_settings()
    if not settings.android_sha256:
        return JSONResponse(
            status_code=503,
            content=[
                {
                    "relation": ["delegate_permission/common.handle_all_urls"],
                    "target": {
                        "namespace": "android_app",
                        "package_name": settings.android_package,
                        "sha256_cert_fingerprints": [],
                    },
                }
            ],
        )
    return JSONResponse(
        content=[
            {
                "relation": ["delegate_permission/common.handle_all_urls"],
                "target": {
                    "namespace": "android_app",
                    "package_name": settings.android_package,
                    "sha256_cert_fingerprints": [settings.android_sha256],
                },
            }
        ]
    )


@router.get("/download/manifest.json")
async def twa_manifest() -> dict[str, Any]:
    """The Bubblewrap project manifest used to build the APK."""

    settings = get_settings()
    return {
        "packageId": settings.android_package,
        "host": settings.assetlinks_origin,
        "name": "Anonymous V1.5",
        "displayName": "Anonymous V1.5",
        "startUrl": "/",
        "iconUrl": "/icons/icon-512.png",
        "splashScreenFadeOutDuration": 300,
        "backgroundColor": "#07090b",
        "themeColor": "#00ff9c",
        "navigationColor": "#07090b",
        "navigationBarColor": "#07090b",
        "display": "standalone",
        "orientation": "portrait",
        "preferDarkTheme": True,
        "launcherName": "ANON15",
    }
