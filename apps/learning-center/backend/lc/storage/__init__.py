"""文件存储：local（开发，文件放 backend/media，对外 /media/）或 s3（生产，私有桶 + 预签名）。

大视频：上传前用 tools/transcode_hls.sh 切成 HLS（m3u8 + 几秒一段的 .ts），浏览器只下载正在播放的那几段，
不需要整文件加载完才能播。私有桶里 m3u8 写的是相对路径，浏览器拿不到签名，所以 S3 模式下由后端读出 m3u8，
把每个分片改写成预签名地址再返回（rewrite_playlist）。子播放列表（多码率）改写成指回本服务的地址。
"""
from __future__ import annotations

import os
import posixpath
from typing import Callable, Protocol

from ..config import Settings


class Storage(Protocol):
    def url(self, key: str) -> str: ...
    def read_text(self, key: str) -> str: ...
    def put_target(self, key: str, content_type: str) -> dict: ...   # 浏览器直传的目标 {method, url, headers}
    def exists(self, key: str) -> bool: ...
    signs_segments: bool          # True = 需要后端改写 m3u8（私有桶）


def rewrite_playlist(text: str, playlist_key: str, sign: Callable[[str], str], sub_url: Callable[[str], str]) -> str:
    """把 m3u8 里的相对地址改成可直接访问的地址。
    分片（.ts/.m4s/.aac 等）→ sign(完整 key)；子播放列表（.m3u8）→ sub_url(相对 playlist 目录的路径)。"""
    base = posixpath.dirname(playlist_key)
    out = []
    for line in text.splitlines():
        s = line.strip()
        if s and not s.startswith("#") and "://" not in s:
            rel = posixpath.normpath(posixpath.join(base, s))
            out.append(sub_url(posixpath.relpath(rel, base)) if s.split("?")[0].endswith(".m3u8") else sign(rel))
        elif s.startswith("#EXT-X-MAP:") and 'URI="' in s:          # fMP4 初始化段
            pre, uri, post = s.split('"', 2)
            out.append(f'{pre}"{sign(posixpath.normpath(posixpath.join(base, uri)))}"{post.lstrip(chr(34))}')
        else:
            out.append(line)
    return "\n".join(out) + "\n"


class LocalStorage:
    signs_segments = False

    def __init__(self, media_dir: str):
        self.media_dir = media_dir

    def url(self, key: str) -> str:
        return "/media/" + key.lstrip("/")

    def read_text(self, key: str) -> str:
        with open(self.path(key), encoding="utf-8") as f:
            return f.read()

    def path(self, key: str) -> str:
        p = os.path.realpath(os.path.join(self.media_dir, key))
        if not p.startswith(os.path.realpath(self.media_dir) + os.sep):
            raise ValueError("非法路径")
        return p

    def put_target(self, key: str, content_type: str) -> dict:
        return {"method": "PUT", "url": "/api/v1/admin/uploads/local/" + key, "headers": {"Content-Type": content_type}}

    def exists(self, key: str) -> bool:
        return os.path.isfile(self.path(key))


class S3Storage:
    signs_segments = True

    def __init__(self, bucket: str, region: str, prefix: str, ttl: int, client=None):
        if client is None:
            import boto3                          # 凭证走 AWS 默认链（实例角色 / 环境变量），不写进配置
            client = boto3.client("s3", region_name=region or None)
        self.s3, self.bucket, self.prefix, self.ttl = client, bucket, prefix, ttl

    def _k(self, key: str) -> str:
        return self.prefix + key.lstrip("/")

    def url(self, key: str) -> str:
        return self.s3.generate_presigned_url("get_object", Params={"Bucket": self.bucket, "Key": self._k(key)},
                                              ExpiresIn=self.ttl)

    def read_text(self, key: str) -> str:
        return self.s3.get_object(Bucket=self.bucket, Key=self._k(key))["Body"].read().decode("utf-8")

    def put_target(self, key: str, content_type: str) -> dict:
        """浏览器直传 S3（单次 PUT 最大 5 GB），大文件不经过我们的服务器。桶需配 CORS 允许前端域名 PUT。"""
        url = self.s3.generate_presigned_url("put_object", ExpiresIn=self.ttl,
                                             Params={"Bucket": self.bucket, "Key": self._k(key), "ContentType": content_type})
        return {"method": "PUT", "url": url, "headers": {"Content-Type": content_type}}

    def exists(self, key: str) -> bool:
        try:
            self.s3.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except Exception:
            return False


def make_storage(s: Settings) -> Storage:
    if s.storage == "s3":
        if not s.s3_bucket:
            raise SystemExit("LC_STORAGE=s3 需要 LC_S3_BUCKET")
        return S3Storage(s.s3_bucket, s.s3_region, s.s3_prefix, s.sign_ttl_s)
    return LocalStorage(s.media_dir)
