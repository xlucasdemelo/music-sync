from conftest import sp_track

from music_sync.models import track_from_api


def test_track_fields():
    t = track_from_api(sp_track("A", title="Change", artists=("Deftones", "Guest"), album="White Pony",
                                album_artist="Deftones", isrc="US123", duration_ms=229_626,
                                track_number=3, disc_number=1, release_date="2000-06-20"))
    assert t.uri == "spotify:track:A"
    assert t.title == "Change"
    assert t.artists == ("Deftones", "Guest")
    assert t.first_artist == "Deftones"
    assert t.album_artist == "Deftones"
    assert t.album == "White Pony"
    assert t.isrc == "US123"
    assert t.track_number == 3 and t.disc_number == 1
    assert t.release_date == "2000-06-20"
    assert t.duration_s == 230


def test_skips_null_local_episode():
    assert track_from_api(None) is None
    assert track_from_api(sp_track("L", is_local=True)) is None
    assert track_from_api(sp_track("E", type_="episode")) is None


def test_album_argument_supplies_album_details():
    t = track_from_api(sp_track("D", with_album=False),
                       album={"name": "Alb", "release_date": "2000-02-02", "artists": [{"name": "X"}]})
    assert (t.album, t.album_artist, t.release_date) == ("Alb", "X", "2000-02-02")
