import json

import seed


class Created:
    """Stands in for the reply of urlopen: a 201 with an empty body."""

    status = 201

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return b"{}"


def test_every_seeded_booking_sends_its_members_and_things_in_the_body(monkeypatch):
    sent = []

    def capture(request, timeout):
        sent.append(json.loads(request.data))
        return Created()

    monkeypatch.setattr(seed.urllib.request, "urlopen", capture)

    seed.main("http://127.0.0.1:8000")

    assert len(sent) == len(seed.SAMPLES)
    for body, (_, time, duration, title, members, things) in zip(sent, seed.SAMPLES):
        assert body == {"date": body["date"], "time": time, "duration": duration, "title": title,
                        "members": members, "things": things}
    assert all(body["members"] for body in sent)
    assert any(body["things"] for body in sent)
