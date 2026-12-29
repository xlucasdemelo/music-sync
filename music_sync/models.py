"""Songs and collections, and how Spotify's objects become them."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Track:
    uri: str
    isrc: str | None
    title: str
    artists: tuple[str, ...]
    album: str
    album_artist: str
    track_number: int | None
    disc_number: int | None
    release_date: str | None
    duration_ms: int | None
    cover: str | None = None  # address of the album cover

    @property
    def first_artist(self) -> str:
        return self.artists[0] if self.artists else ""

    @property
    def duration_s(self) -> int | None:
        return round(self.duration_ms / 1000) if self.duration_ms else None


@dataclass(frozen=True)
class Collection:
    id: str                       # "liked", "playlist:<spotify id>", "album:<spotify id>"
    kind: str                     # "liked" | "playlist" | "album"
    name: str
    owned: bool                   # True for liked songs and albums
    snapshot_id: str | None       # Spotify's version id, playlists only
    uris: tuple[str, ...] | None  # None = keep the songs already stored
    image: str | None = None      # address of the cover picture


@dataclass
class Snapshot:
    """What one check of Spotify found."""
    profile_id: str
    collections: list[Collection]  # in download order
    songs: dict[str, Track]
    warnings: list[str] = field(default_factory=list)
    followed: list[str] | None = None  # artist names; None = keep what's stored


def _names(objs) -> tuple[str, ...]:
    return tuple(o.get("name", "") for o in (objs or []) if o and o.get("name"))


def track_from_api(obj: dict | None, album: dict | None = None) -> Track | None:
    """Build a Track from a Spotify track object. None for null/local/non-track items."""
    if not obj or obj.get("is_local") or obj.get("type", "track") != "track" or not obj.get("uri"):
        return None
    alb = album if album is not None else (obj.get("album") or {})
    artists = _names(obj.get("artists"))
    album_artists = _names(alb.get("artists"))
    images = [i for i in alb.get("images") or [] if i and i.get("url")]
    return Track(
        uri=obj["uri"],
        isrc=(obj.get("external_ids") or {}).get("isrc") or None,
        title=obj.get("name") or "Unknown",
        artists=artists,
        album=alb.get("name") or "Unknown Album",
        album_artist=album_artists[0] if album_artists else (artists[0] if artists else "Unknown Artist"),
        track_number=obj.get("track_number"),
        disc_number=obj.get("disc_number"),
        release_date=alb.get("release_date"),
        duration_ms=obj.get("duration_ms"),
        cover=max(images, key=lambda i: i.get("width") or 0)["url"] if images else None,
    )
