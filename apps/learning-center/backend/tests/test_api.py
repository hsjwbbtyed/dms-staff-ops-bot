"""学员端接口：筛选、汇总、学习事件驱动的状态流转、学习记录、重新学习、下载留痕、多语言、可配置分类标签。"""
from lc_helpers import course_id


def test_summary_by_audience(client):
    # 演示数据 14 门课：DSP 能看 12 门（2 门只给司机），司机能看 7 门（只给 DSP 的看不到）
    assert client.get("/api/v1/progress/summary").json() == {
        "overall": {"done": 4, "total": 12, "pct": 33}, "required": {"done": 2, "total": 4, "remaining": 2}}
    assert client.get("/api/v1/progress/summary", headers={"X-Role": "driver"}).json()["overall"]["total"] == 7


def test_filters(client):
    get = lambda **p: client.get("/api/v1/courses", params=p).json()
    assert len(get()) == 12
    assert {c["status"] for c in get(status="todo")} == {"todo"} and len(get(status="todo")) == 5
    assert len(get(status="in_progress")) == 3 and len(get(status="done")) == 4
    assert {c["code"] for c in get(category="policy")} == {"1099-compliance", "platform-terms", "vehicle-insurance"}  # 大类含子类
    assert [c["code"] for c in get(category="ops-pod")] == ["pod-four-steps"]                                         # 子类
    assert [c["code"] for c in get(tag="efficiency")] == ["peak-strategy"]
    assert len(get(required_only=True)) == 4
    assert [c["code"] for c in get(q="1099")] == ["1099-compliance"]
    c = get(q="POD")[0]
    assert c["category"]["name"] == "POD 拍摄标准" and c["category"]["parent"]["name"] == "作业标准"


def test_audience_hides_courses(client):
    driver = {c["code"] for c in client.get("/api/v1/courses", headers={"X-Role": "driver"}).json()}
    assert "app-manual-driver" in driver and "1099-compliance" not in driver
    cid = course_id(client, "1099-compliance")
    assert client.get(f"/api/v1/courses/{cid}", headers={"X-Role": "driver"}).status_code == 404


def test_new_user_starts_empty(client):
    s = client.get("/api/v1/progress/summary", headers={"X-User": "driver-1"}).json()
    assert s["overall"] == {"done": 0, "total": 12, "pct": 0}


def test_video_flow_auto_status(client):
    h = {"X-User": "u1"}
    cid = course_id(client, "peak-staffing")                         # 视频 60 秒 = 6 段
    ev = lambda **b: client.post(f"/api/v1/courses/{cid}/events", json=b, headers=h).json()
    assert ev(type="open")["status"] == "in_progress"
    assert ev(type="video_progress", buckets=[0, 1, 5], delta_s=15)["status"] == "in_progress"
    st = ev(type="video_progress", buckets=[2, 3, 4], delta_s=999)   # 覆盖 6/6
    assert st["status"] == "done" and st["progress"] == 1.0 and st["seconds"] == 15 + 60   # 心跳封顶 60 秒
    rec = next(r for r in client.get("/api/v1/records", headers=h).json() if r["id"] == cid)
    assert rec["status"] == "done" and rec["completed_at"] and rec["minutes"] == 1
    st = ev(type="restart")                                          # 重新学习
    assert st["status"] == "in_progress" and st["progress"] == 0 and st["completed_at"] is None


def test_pdf_flow(client):
    h = {"X-User": "u2"}
    cid = course_id(client, "driver-rating-payout")                  # 4 页
    for p in (1, 2, 3):
        assert client.post(f"/api/v1/courses/{cid}/events", json={"type": "pdf_page", "page": p}, headers=h).json()["status"] == "in_progress"
    st = client.post(f"/api/v1/courses/{cid}/events", json={"type": "pdf_page", "page": 4}, headers=h).json()
    assert st["status"] == "done"


def test_link_requires_self_report(client):
    h = {"X-User": "u3"}
    cid = course_id(client, "1099-compliance")
    assert client.post(f"/api/v1/courses/{cid}/events", json={"type": "link_open"}, headers=h).json()["status"] == "in_progress"
    st = client.post(f"/api/v1/courses/{cid}/events", json={"type": "mark_done"}, headers=h).json()
    assert st["status"] == "done" and st["self_reported"] is True


def test_detail_media_and_i18n(client):
    d = client.get(f"/api/v1/courses/{course_id(client, '1099-compliance')}").json()
    assert d["media"]["site"] == "irs.gov" and d["source"].endswith("IRS") and d["cover_url"] is None   # 无封面 = 留空
    v = client.get(f"/api/v1/courses/{course_id(client, 'pod-four-steps')}?lang=es").json()
    assert v["machine_translated"] and v["media"]["hls_url"].endswith(".m3u8")
    assert client.get(f"/api/v1/courses/{course_id(client, 'pod-four-steps')}?lang=en").json()["title"].startswith("POD Photo")
    m = client.get("/api/v1/meta?lang=en").json()
    assert m["categories"][0]["name"] == "Company policy" and m["categories"][0]["children"][0]["name"] == "Management rules"
    assert m["tags"][0]["name"] == "Account"


def test_download_is_logged_but_hidden_from_learner(client):
    cid = course_id(client, "sla-kpi")
    assert client.post(f"/api/v1/courses/{course_id(client, 'pod-four-steps')}/download").status_code == 403  # 没勾可下载
    assert client.post(f"/api/v1/courses/{cid}/download", headers={"X-User": "u4"}).json()["url"].endswith("zh.pdf")
    assert client.get("/api/v1/admin/downloads?user=u4").json()[0]["course_id"] == cid
    assert all("download" not in k for r in client.get("/api/v1/records", headers={"X-User": "u4"}).json() for k in r)


def test_categories_and_tags_are_configurable(client):
    new = client.post("/api/v1/admin/tags", json={"code": "safety", "names": {"zh": "安全", "en": "Safety"}}).json()
    assert any(t["code"] == "safety" for t in client.get("/api/v1/meta").json()["tags"])
    assert client.post("/api/v1/admin/tags", json={"code": "safety", "names": {"zh": "重复"}}).status_code == 400
    assert client.delete(f"/api/v1/admin/tags/{new['id']}").json() == {"ok": True}
    cats = client.get("/api/v1/admin/categories").json()
    policy = next(c for c in cats if c["code"] == "policy")
    legal = next(c for c in policy["children"] if c["code"] == "policy-legal")
    assert client.delete(f"/api/v1/admin/categories/{legal['id']}").status_code == 400     # 还有课程，不能删
    assert client.delete(f"/api/v1/admin/categories/{policy['id']}").status_code == 400    # 还有子类，不能删
    client.put(f"/api/v1/admin/categories/{policy['id']}", json={"code": "policy", "names": {"zh": "公司政策"}, "active": False})
    assert all(c["code"] != "policy" for c in client.get("/api/v1/meta").json()["categories"])  # 停用后前台不显示
    sub = client.post("/api/v1/admin/categories", json={"code": "x-sub", "names": {"zh": "子"}, "parent_id": legal["id"]})
    assert sub.status_code == 400                                                              # 只支持两级
