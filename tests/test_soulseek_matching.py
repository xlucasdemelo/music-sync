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
