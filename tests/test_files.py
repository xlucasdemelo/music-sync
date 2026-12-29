from mutagen.id3 import APIC, COMM, ID3, TIT2

from music_sync.models import Track
from music_sync.files import safe_name, target_relpath, verify_mp3, write_tags


def T(**kw):
    base = dict(uri="spotify:track:X", isrc="US1234567890", title="Change",
                artists=("Deftones", "Guest"), album="White Pony", album_artist="Deftones",
                track_number=3, disc_number=1, release_date="2000-06-20", duration_ms=10_000)
    base.update(kw)
    return Track(**base)


def test_safe_name_forbidden_chars():
    assert safe_name('AC/DC: Back?') == 'AC_DC_ Back_'
    assert safe_name('a\\b*c"d<e>f|g') == 'a_b_c_d_e_f_g'


def test_safe_name_empty_and_dots():
    assert safe_name("   ") == "Unknown"
    assert safe_name("...") == "Unknown"
    assert safe_name(" Song. ") == "Song"


def test_safe_name_long_and_emoji():
    name = safe_name("🎸" * 50 + "x" * 150)
    assert len(name) <= 120
    name.encode("utf-8")  # valid
    assert name.startswith("🎸")


def test_target_relpath_layout():
    assert target_relpath(T(), lambda rel: False) == "Deftones/White Pony/Deftones - Change.mp3"


def test_target_relpath_collision():
    taken = {"Deftones/White Pony/Deftones - Change.mp3", "Deftones/White Pony/Deftones - Change (2).mp3"}
    assert target_relpath(T(), taken.__contains__) == "Deftones/White Pony/Deftones - Change (3).mp3"


def test_target_relpath_odd_title():
    rel = target_relpath(T(title="What/Is: This?", album="", album_artist=""), lambda r: False)
    assert rel == "Unknown/Unknown/Deftones - What_Is_ This_.mp3"


def test_verify_mp3_length(mp3_copy, tmp_path):
    f = mp3_copy(10, tmp_path / "a.mp3")
    assert verify_mp3(f, 10)
    assert verify_mp3(f, 14)
    assert not verify_mp3(f, 30)
    assert verify_mp3(f, None)


def test_verify_rejects_non_mp3(tmp_path):
    f = tmp_path / "fake.mp3"
    f.write_text("not audio at all " * 100)
    assert not verify_mp3(f, None)
    assert not verify_mp3(tmp_path / "missing.mp3", None)


def test_write_tags_replaces_and_keeps_art(mp3_copy, tmp_path):
    f = mp3_copy(10, tmp_path / "a.mp3")
    old = ID3()
    old.add(TIT2(encoding=3, text="uploader junk title"))
    old.add(COMM(encoding=3, lang="eng", desc="", text="ripped by xyz"))
    old.add(APIC(encoding=3, mime="image/jpeg", type=3, desc="cover", data=b"\xff\xd8jpegdata"))
    old.save(f)

    write_tags(f, T())

    tags = ID3(f)
    assert tags.version[:2] == (2, 4)
    assert str(tags["TIT2"]) == "Change"
    assert tags["TPE1"].text == ["Deftones", "Guest"]
    assert str(tags["TPE2"]) == "Deftones"
    assert str(tags["TALB"]) == "White Pony"
    assert str(tags["TRCK"]) == "3"
    assert str(tags["TPOS"]) == "1"
    assert str(tags["TDRC"]) == "2000"
    assert str(tags["TSRC"]) == "US1234567890"
    assert str(tags["TXXX:spotify_uri"]) == "spotify:track:X"
    assert not tags.getall("COMM")
    assert tags.getall("APIC")[0].data == b"\xff\xd8jpegdata"


def test_write_tags_file_without_tags(mp3_copy, tmp_path):
    f = mp3_copy(3, tmp_path / "b.mp3")
    write_tags(f, T(isrc=None, release_date=None, track_number=None))
    tags = ID3(f)
    assert str(tags["TIT2"]) == "Change"
    assert "TSRC" not in tags and "TDRC" not in tags and "TRCK" not in tags
