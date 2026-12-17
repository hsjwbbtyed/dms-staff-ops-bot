from pathlib import Path
from fastapi.testclient import TestClient
from lc.main import create_app

def test_star_preview(settings):
    media = Path(settings.media_dir)/"stars"
    media.mkdir(parents=True)
    for language in ("zh", "en", "es"):
        (media / f"{language}.mp4").write_bytes(b"local test video")
    create_app(settings)
    with TestClient(create_app(settings)) as client:
        path = "/api/v1/courses"
        def films(role):
            return [c for c in client.get(path,headers={"X-Role":role}).json() if c["code"]=="driver-stars-review-v1"]
        assert not films("dsp")
        course, = films("driver")
        headers={"X-Role":"driver"}
        url=path+"/"+str(course["id"])
        titles=set()
        for lang in ("zh","en","es"):
            c=client.get(url,params={"lang":lang},headers=headers).json()
            assert c["media"]["mp4_url"]==f"/media/stars/{lang}.mp4"
            assert c["media"]["duration_s"]==217 and c["lang_used"]==lang
            assert c["machine_translated"]==(lang=="es")
            titles.add(c["title"])
        assert len(titles)==3
