"""后台内容管理：上传 → 保存 → 上架；格式与必填校验；下架/删除对学员的影响；视频自动转 HLS。"""
import shutil
import subprocess
import time

import pytest

from lc_helpers import course_id


def sub_category(client, code="ops-pod"):
    for top in client.get("/api/v1/admin/categories").json():
        for c in top["children"]:
            if c["code"] == code:
                return c["id"]


def upload(client, kind, filename, data: bytes, **hints):
    init = client.post("/api/v1/admin/uploads/init", json={"kind": kind, "filename": filename, "size": len(data)})
    assert init.status_code == 200, init.text
    j = init.json()
    assert j["method"] == "PUT"
    assert client.put(j["url"], content=data, headers=j["headers"]).status_code == 200
    done = client.post("/api/v1/admin/uploads/complete", json={"kind": kind, "key": j["key"], **hints})
    assert done.status_code == 200, done.text
    return done.json()


def tiny_pdf(pages=3) -> bytes:
    from reportlab.pdfgen import canvas
    import io
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    for i in range(pages):
        c.drawString(100, 700, f"page {i + 1}")
        c.showPage()
    c.save()
    return buf.getvalue()


def course_body(client, **over):
    b = {"category_id": sub_category(client), "kind": "pdf", "sort": 0, "required": True, "downloadable": True,
         "audience": "all", "tag_ids": [], "i18n": {"zh": {"title": "POD 拍摄标准（新版）", "summary": "必修"}}}
    b.update(over)
    return b


def test_upload_rules(client):
    bad = client.post("/api/v1/admin/uploads/init", json={"kind": "pdf", "filename": "培训.pptx", "size": 10})
    assert bad.status_code == 400 and "PDF" in bad.json()["detail"]
    assert client.post("/api/v1/admin/uploads/init", json={"kind": "video", "filename": "a.mp4", "size": 6 * 1024 ** 3}).status_code == 400
    init = client.post("/api/v1/admin/uploads/init", json={"kind": "pdf", "filename": "a.pdf", "size": 1}).json()
    assert client.post("/api/v1/admin/uploads/complete", json={"kind": "pdf", "key": init["key"]}).status_code == 400  # 没传
    assert client.put("/api/v1/admin/uploads/local/../etc/passwd", content=b"x").status_code in (400, 404)


def test_create_publish_and_learner_visibility(client):
    f = upload(client, "pdf", "pod.pdf", tiny_pdf(3))
    assert f["pages"] == 3
    body = course_body(client)
    body["i18n"]["zh"].update(asset_key=f["key"], pages=f["pages"])
    body["i18n"]["en"] = {"title": "POD photo standard (new)", "asset_key": f["key"], "pages": 3}
    cid = client.post("/api/v1/admin/courses", json=body).json()["id"]

    learner = lambda: [c["id"] for c in client.get("/api/v1/courses", headers={"X-Role": "driver"}).json()]
    assert cid not in learner()                                                        # 新建默认下架
    row = client.get("/api/v1/admin/courses", params={"q": "POD 拍摄标准"}).json()["items"][0]
    assert row["id"] == cid and not row["published"] and row["category_label"] == "作业标准 / POD 拍摄标准"
    assert row["langs"] == ["en", "zh"]
    assert client.post(f"/api/v1/admin/courses/{cid}/publish", json={"published": True}).json()["published"]
    assert cid in learner()
    d = client.get(f"/api/v1/courses/{cid}?lang=en", headers={"X-Role": "driver"}).json()
    assert d["title"].startswith("POD photo") and d["media"]["pages"] == 3 and d["downloadable"]
    client.post(f"/api/v1/admin/courses/{cid}/publish", json={"published": False})
    assert cid not in learner()                                                        # 下架后学员看不到
    client.delete(f"/api/v1/admin/courses/{cid}")
    assert all(i["id"] != cid for i in client.get("/api/v1/admin/courses").json()["items"])


@pytest.mark.parametrize("over,msg", [
    ({"i18n": {"zh": {"title": ""}}}, "中文标题"),
    ({"i18n": {"zh": {"title": "x" * 101, "asset_key": "uploads/pdf/a.pdf"}}}, "100"),
    ({"i18n": {"zh": {"title": "a"}}}, "上传资料"),
    ({"i18n": {"zh": {"title": "a", "asset_key": "uploads/video/a.mp4"}}}, "PDF"),
    ({"kind": "link", "i18n": {"zh": {"title": "a", "external_url": "irs.gov"}}}, "http"),
    ({"audience": "boss", "i18n": {"zh": {"title": "a", "asset_key": "uploads/pdf/a.pdf"}}}, "受众"),
    ({"category_id": 9999, "i18n": {"zh": {"title": "a", "asset_key": "uploads/pdf/a.pdf"}}}, "分类"),
])
def test_course_validation(client, over, msg):
    r = client.post("/api/v1/admin/courses", json=course_body(client, **over))
    assert r.status_code == 400 and msg in r.json()["detail"]


def test_edit_keeps_records_and_updates_tags(client):
    cid = course_id(client, "sla-kpi")
    cur = client.get(f"/api/v1/admin/courses/{cid}").json()
    tag = client.get("/api/v1/admin/tags").json()[0]["id"]
    body = {"category_id": cur["category_id"], "kind": "pdf", "sort": 3, "required": True, "downloadable": False,
            "audience": cur["audience"], "tag_ids": [tag], "version": "v2",
            "i18n": {k: {kk: v.get(kk) for kk in ("title", "summary", "source", "asset_key", "pages")} for k, v in cur["i18n"].items()}}
    body["i18n"]["zh"]["title"] = "配送时效与考核标准-已编辑"
    assert client.put(f"/api/v1/admin/courses/{cid}", json=body).status_code == 200
    d = client.get(f"/api/v1/courses/{cid}").json()
    assert d["title"].endswith("已编辑") and d["required"] and d["version"] == "v2" and d["status"] == "done"   # 学习记录保留


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="需要 ffmpeg")
def test_video_upload_transcodes_to_hls(client, tmp_path):
    src = tmp_path / "in.mp4"
    subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=15:duration=8",
                    "-f", "lavfi", "-i", "sine=duration=8", "-c:v", "libx264", "-c:a", "aac", "-shortest", str(src)], check=True)
    f = upload(client, "video", "intro.mp4", src.read_bytes())
    assert f["duration_s"] == 8 and f["processing"] == "transcoding"
    body = course_body(client, kind="video")
    body["i18n"]["zh"].update(asset_key=f["key"], duration_s=f["duration_s"])
    cid = client.post("/api/v1/admin/courses", json=body).json()["id"]
    client.post(f"/api/v1/admin/courses/{cid}/publish", json={"published": True})
    for _ in range(60):
        if client.get("/api/v1/admin/uploads/job", params={"key": f["key"]}).json()["status"] == "done":
            break
        time.sleep(0.25)
    media = client.get(f"/api/v1/courses/{cid}").json()["media"]
    assert media["hls_url"].endswith("/index.m3u8")                                   # 转好后课程自动改用 HLS
    assert client.get(media["hls_url"]).status_code == 200
