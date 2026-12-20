"""Session-scoped image files for the local Web app."""

from base64 import b64encode
from io import BytesIO
from pathlib import Path
import re
from urllib.parse import urlsplit
from urllib.request import url2pathname
import uuid

from PIL import Image, UnidentifiedImageError


IMAGE_TOOL = "mcp-image__generate_image"
MAX_UPLOAD_BYTES = 10 * 1024 * 1024
MAX_REFERENCES = 4
FORMATS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
MEDIA_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".webp": "image/webp"}
IMAGE_ID = re.compile(r"[a-f0-9]{32}\.(?:png|jpg|webp)")


def image_data_url(path: Path) -> str:
    encoded = b64encode(path.read_bytes()).decode("ascii")
    return f"data:{MEDIA_TYPES[path.suffix]};base64,{encoded}"


def validated_suffix(data: bytes) -> str:
    try:
        with Image.open(BytesIO(data), formats=list(FORMATS)) as image:
            if image.width * image.height > 25_000_000:
                raise ValueError("图片分辨率过高（最多 2500 万像素）")
            if getattr(image, "is_animated", False):
                raise ValueError("请上传静态图片")
            suffix = FORMATS[image.format]
            image.load()
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError, SyntaxError) as exc:
        raise ValueError("请上传有效的 PNG、JPEG 或 WebP 静态图片") from exc
    return suffix


class WebImages:
    def __init__(self, storage: Path, tool_output: Path) -> None:
        self._storage = storage.resolve()
        self._tool_output = tool_output.resolve()

    def _directory(self, session_id: str) -> Path:
        return self._storage / str(uuid.UUID(session_id))

    def find(self, session_id: str, image_id: str) -> Path:
        if not IMAGE_ID.fullmatch(image_id):
            raise FileNotFoundError(image_id)
        directory = self._directory(session_id)
        path = (directory / image_id).resolve()
        if path.parent != directory or not path.is_file():
            raise FileNotFoundError(image_id)
        return path

    def save(self, session_id: str, data: bytes) -> Path:
        image_id = uuid.uuid4().hex + validated_suffix(data)
        directory = self._directory(session_id)
        directory.mkdir(parents=True, exist_ok=True)
        path = directory / image_id
        with path.open("xb") as file:
            file.write(data)
        return path

    def import_result(self, session_id: str, stem: str, resource_uri: str) -> Path:
        uri = urlsplit(resource_uri)
        if uri.scheme != "file" or uri.netloc not in ("", "localhost"):
            raise ValueError("无效的图片工具文件地址")
        path = Path(url2pathname(uri.path)).resolve()
        if path.parent != self._tool_output or path.stem != stem:
            raise ValueError("图片工具返回了意外的文件地址")
        with path.open("rb") as file:
            data = file.read(25 * 1024 * 1024 + 1)
        if len(data) > 25 * 1024 * 1024:
            raise ValueError("生成图片超过 25 MB")
        stored = self.save(session_id, data)
        path.unlink(missing_ok=True)
        return stored

    @staticmethod
    def describe(session_id: str, path: Path) -> dict[str, str]:
        url = f"/api/sessions/{session_id}/images/{path.name}"
        return {"id": path.name, "url": url, "download_url": f"{url}?download=true"}
