"""Upload one local file into a Feishu/Lark Drive folder, as the bot itself (tenant token).

    python -m app.drive_upload FILE --folder=<folder_token> [--name=NAME]

Uses LARK_APP_ID / LARK_APP_SECRET / LARK_DOMAIN from the environment (same as the bot).
The app needs the drive:file:upload scope (published) and must be a collaborator
with edit rights on the folder. Used by deploy/backup-audit-db.sh.
"""
from __future__ import annotations

import os
import sys

from lark_oapi.api.drive.v1 import UploadAllFileRequest, UploadAllFileRequestBody

from .config import Config
from .core.lark import Lark

MAX_SINGLE = 20 * 1024 * 1024        # upload_all accepts up to 20 MB


def upload(lark: Lark, path: str, folder: str, name: str | None = None) -> str:
    """Returns the new file token. Raises RuntimeError with Lark's message on failure."""
    size = os.path.getsize(path)
    if size > MAX_SINGLE:
        raise RuntimeError(f"文件 {size // 1024 // 1024} MB，超过单次上传上限 20 MB")
    name = name or os.path.basename(path)
    with open(path, "rb") as f:
        body = (UploadAllFileRequestBody.builder().file_name(name).parent_type("explorer")
                .parent_node(folder).size(size).file(f).build())
        resp = lark.client.drive.v1.file.upload_all(UploadAllFileRequest.builder().request_body(body).build())
    if not resp.success():
        raise RuntimeError(f"上传失败 code={resp.code} msg={resp.msg}")
    return resp.data.file_token


def main(argv: list[str]) -> int:
    opts = dict(a[2:].split("=", 1) for a in argv if a.startswith("--") and "=" in a)
    files = [a for a in argv if not a.startswith("--")]
    if len(files) != 1 or not opts.get("folder"):
        print(__doc__, file=sys.stderr)
        return 2
    cfg = Config.from_env()
    if not (cfg.lark_app_id and cfg.lark_app_secret):
        print("缺少 LARK_APP_ID / LARK_APP_SECRET（先加载机器人的环境变量文件）", file=sys.stderr)
        return 2
    try:
        token = upload(Lark(cfg), files[0], opts["folder"], opts.get("name"))
    except (RuntimeError, OSError) as e:
        print(e, file=sys.stderr)
        return 1
    print(f"已上传，文件 token：{token}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
