import seed


def test_every_seeded_booking_names_members_and_known_things(monkeypatch):
    sent = []

    def record(base_url, date, time, duration, title, members, things):
        sent.append((title, members, things))
        return 201, {}

    monkeypatch.setattr(seed, "post_booking", record)

    seed.main("http://127.0.0.1:8000")

    assert len(sent) == len(seed.SAMPLES)
    for title, members, things in sent:
        assert members, f"{title} has no member"
        assert set(members) <= {"Alice", "Bob"}
        assert set(things) <= {"car", "PS5"}
    assert any(things for _, _, things in sent)
