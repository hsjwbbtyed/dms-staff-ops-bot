"""S3 私有桶的 HLS 分片：后端改写 m3u8，分片换成预签名地址。"""
from fastapi.testclient import TestClient

from lc_helpers import course_id
from lc.main import create_app
from lc.storage import S3Storage, rewrite_playlist

PLAYLIST = "#EXTM3U\n#EXT-X-TARGETDURATION:6\n#EXTINF:6.0,\nseg_000.ts\n#EXTINF:6.0,\nseg_001.ts\n#EXT-X-ENDLIST\n"


class FakeS3:
    def __init__(self):
        self.signed = []

    def generate_presigned_url(self, op, Params, ExpiresIn):
        self.signed.append(Params["Key"])
        return f"https://bucket.s3/{Params['Key']}?sig=x"

    def get_object(self, Bucket, Key):
        class B:
            def read(self_inner):
                return PLAYLIST.encode()
        assert Key.endswith(".m3u8")
        return {"Body": B()}


def test_rewrite_playlist_variants_and_segments():
    master = "#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=800000\n720p/index.m3u8\n"
    out = rewrite_playlist(master, "video/a/index.m3u8", lambda k: "S:" + k, lambda rel: "SUB:" + rel)
    assert "SUB:720p/index.m3u8" in out
    out = rewrite_playlist('#EXT-X-MAP:URI="init.mp4"\nseg1.m4s\n', "video/a/720p/index.m3u8", lambda k: "S:" + k, str)
    assert '#EXT-X-MAP:URI="S:video/a/720p/init.mp4"' in out and "S:video/a/720p/seg1.m4s" in out


def test_s3_mode_serves_signed_playlist(settings):
    fake = FakeS3()
    c = TestClient(create_app(settings, storage=S3Storage("b", "us-east-1", "lc/", 600, client=fake)))
    d = c.get(f"/api/v1/courses/{course_id(c, 'pod-four-steps')}").json()
    assert d["media"]["hls_url"].startswith("/api/v1/media/hls/")
    text = c.get(d["media"]["hls_url"]).text
    assert "https://bucket.s3/lc/video/demo/seg_000.ts?sig=x" in text and "seg_001.ts?sig=x" in text
    assert c.get(d["media"]["hls_url"].replace("index.m3u8", "../../secret.m3u8")).status_code in (400, 404)
