"""Validate employee attachments locally. A remote URL must never reach a CLI media flag."""

import asyncio
import base64
import ipaddress
import re
import ssl
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
import certifi
from PIL import Image as PillowImage

from astrbot.api.message_components import Image
from astrbot.core.utils.media_utils import file_uri_to_path, is_file_uri


def _public(address):
    ip = ipaddress.ip_address(address)
    if not ip.is_global or ip.is_multicast:
        raise ValueError("Attachment host must be public.")


class _PublicResolver(aiohttp.resolver.ThreadedResolver):
    async def resolve(self, *args, **kwargs):
        records = await super().resolve(*args, **kwargs)
        for record in records:
            _public(record["host"])
        return records


async def _download(url, path, limit):
    parts = urlsplit(url)
    if (
        parts.scheme != "https"
        or not parts.hostname
        or parts.username is not None
        or parts.port not in (None, 443)
    ):
        raise ValueError("A secure attachment URL is required.")
    # aiohttp skips DNS resolution for literal addresses.
    try:
        ip = ipaddress.ip_address(parts.hostname)
    except ValueError:
        pass
    else:
        _public(ip)
    connector = aiohttp.TCPConnector(
        resolver=_PublicResolver(),
        ssl=ssl.create_default_context(cafile=certifi.where()),
    )
    async with aiohttp.ClientSession(
        connector=connector, timeout=aiohttp.ClientTimeout(total=30)
    ) as client:
        async with client.get(url, allow_redirects=False) as response:
            if (
                response.status != 200
                or (response.content_length or 0) > limit
                or response.content_type in {"text/html", "application/json"}
            ):
                raise ValueError("Invalid attachment response.")
            with path.open("xb") as output:
                async for chunk in response.content.iter_chunked(65536):
                    if output.tell() + len(chunk) > limit:
                        raise ValueError("Attachment is too large.")
                    output.write(chunk)


def _check(path, image, limit):
    if path.is_symlink() or not path.is_file() or not 0 < path.stat().st_size <= limit:
        raise ValueError("Invalid attachment.")
    if image:
        with PillowImage.open(path) as picture:
            if (
                picture.format not in ("JPEG", "PNG", "WEBP", "GIF", "BMP")
                or picture.width * picture.height > 40000000
            ):
                raise ValueError("Unsupported image.")
            picture.verify()
        with PillowImage.open(path) as picture:
            picture.load()
            return "." + picture.format.lower()
    return ""


async def prepare_attachment(part, directory, index):
    image = isinstance(part, Image)
    limit = (5 if image else 20) * 1024 * 1024
    ref = (part.url or (part.file if image else part.file_) or "").strip()
    try:
        temporary = ref.startswith(("https://", "http://", "base64://"))
        if temporary:
            suffix = Path(urlsplit(ref).path).suffix if not image else ""
            path = Path(directory) / (
                str(index) + (suffix if re.fullmatch(r"\.\w{1,10}", suffix) else ".bin")
            )
            if ref.startswith("base64://"):
                if len(ref) > 2 * limit:
                    raise ValueError("Attachment is too large.")
                await asyncio.to_thread(
                    path.write_bytes, base64.b64decode(ref[9:], validate=True)
                )
            else:
                await _download(ref, path, limit)
        else:
            path = Path(file_uri_to_path(ref) if is_file_uri(ref) else ref)
        suffix = await asyncio.to_thread(_check, path, image, limit)
        if temporary and suffix:
            path = path.rename(path.with_suffix(suffix))
        return {
            "kind": "image" if image else "file",
            "path": str(path.resolve(strict=True)),
        }
    except Exception:
        raise ValueError("附件下载或校验失败，未发送消息或原链接。") from None
