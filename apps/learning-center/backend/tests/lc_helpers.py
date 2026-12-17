def course_id(client, code):
    return next(c["id"] for c in client.get("/api/v1/courses").json() if c["code"] == code)
