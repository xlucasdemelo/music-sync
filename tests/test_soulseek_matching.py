from conftest import T

from music_sync.downloaders.soulseek.matching import Candidate, queries_for, rank


def cand(path, **kw):
    base = dict(username="u", path=path, size=8_000_000, ext="mp3", bitrate=320, duration=200,
                free_slot=True, speed=1_000_000, queue=0)
    base.update(kw)
    return Candidate(**base)


def test_rank_penalizes_live_by_default():
    ranked = rank([cand("Band - Song live.mp3", username="v"), cand("Band - Song.mp3")], "band song", 0)
    assert ranked[0].path == "Band - Song.mp3"
    assert ranked[1].score < ranked[0].score


def test_rank_exempt_words_not_penalized():
    ranked = rank([cand("Band - Song live.mp3", username="v"), cand("Band - Song.mp3")], "band song", 0,
                  exempt=frozenset({"live"}))
    assert ranked[0].score == ranked[1].score


def test_rank_rejects_unsuitable_files():
    bad = [cand("Band - Song.flac", ext="flac"), cand("Band - Song.mp3", bitrate=128),
           cand("Band - Song.mp3", duration=300), cand("Other - Song.mp3")]
    assert rank(bad, "band song", 192, want_duration_s=200) == []


def test_wildcard_query_masks_each_artist_word():
    t = T("u1", artist="The Smashing Pumpkins", title="1979 - Remastered 2012")
    assert queries_for(t)[-1] == ("*he *mashing *umpkins 1979", "The Smashing Pumpkins 1979")
    assert queries_for(T("u2", artist="X", title="Los Angeles"))[-1] == ("X Los Angeles", "X Los Angeles")


def test_rank_keeps_best_first_when_a_user_has_the_file_twice():
    results = [cand("A\\Band - Song.mp3", username="twice", queue=0), cand("Band - Song.mp3", username="other", queue=5),
               cand("B\\Band - Song.mp3", username="twice", queue=30)]
    assert [(c.username, c.queue) for c in rank(results, "band song", 0)] == [("twice", 0), ("other", 5)]


def fits(path, title):
    return bool(rank([cand(path)], f"Artist {title}", 0, title=title))


def test_title_must_be_in_the_file_name_not_just_the_folder():
    """Seen for real: "Evil" fetched another song from the EP called Evil."""
    assert not rank([cand("music\\Yanamaste\\Yanamaste - Evil\\06 - Ohohoi.mp3")], "Yanamaste Evil", 0, title="Evil")
    assert rank([cand("music\\Yanamaste\\Yanamaste - Evil\\01 - Evil.mp3")], "Yanamaste Evil", 0, title="Evil")


def test_title_words_are_whole_words_however_they_are_punctuated():
    assert not fits("Artist\\03 Devil.mp3", "Evil")
    assert fits("Artist\\03 dont look back.mp3", "Don't Look Back")
    assert fits("Artist\\03 Don_t Look Back.mp3", "Don’t Look Back")
    assert fits("Artist\\Artist-Dont.mp3", "Don't")
    assert fits("Artist\\13 Chauffeur.mp3", "The Chauffeur")
    assert fits("Artist\\14 - A‐OK.mp3", "A-OK")  # another kind of hyphen
    assert fits("Artist\\03 Canção.mp3", "Cancao")
    assert fits("Artist\\03 anything.mp3", "愛")  # nothing left to compare: the length check decides
