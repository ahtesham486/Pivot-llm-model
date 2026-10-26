from datetime import datetime

from pydantic import BaseModel, Field, field_validator


class Music(BaseModel):
    song_name: str | None = None
    artist_name: str | None = None
    uses_original_audio: bool | None = None


class Comment(BaseModel):
    text: str = ""
    likes_count: int | None = None


class ReelNormalized(BaseModel):
    shortcode: str
    url: str
    product_type: str | None = None
    caption: str = ""
    hashtags: list[str] = Field(default_factory=list)
    mentions: list[str] = Field(default_factory=list)
    likes_count: int | None = None
    comments_count: int | None = None
    play_count: int | None = None
    view_count: int | None = None
    duration: float | None = None
    timestamp: datetime | None = None
    is_pinned: bool = False
    music: Music | None = None
    tagged_users: list[str] = Field(default_factory=list)
    coauthors: list[str] = Field(default_factory=list)
    paid_partnership: bool = False
    transcript: str | None = None
    first_comment: str | None = None
    latest_comments: list[Comment] = Field(default_factory=list)

    @field_validator("likes_count", "comments_count", "play_count", "view_count", mode="before")
    @classmethod
    def hidden_count(cls, value):
        return None if value is None or value < 0 else value

    @field_validator("transcript", mode="before")
    @classmethod
    def empty_transcript(cls, value):
        return None if not value or str(value).strip() in {"", "."} else str(value).strip()


class ProfileNormalized(BaseModel):
    username: str
    name: str = ""
    biography: str = ""
    followers: int | None = None
    following: int | None = None
    media_count: int | None = None
    external_url: str | None = None
    is_private: bool = False


def normalize_profile(item):
    return ProfileNormalized(
        username=item.get("username", ""),
        name=item.get("fullName") or item.get("name") or "",
        biography=item.get("biography") or "",
        followers=item.get("followersCount", item.get("followers_count")),
        following=item.get("followsCount", item.get("follows_count")),
        media_count=item.get("postsCount", item.get("media_count")),
        external_url=item.get("externalUrl"),
        is_private=bool(item.get("private", False)),
    )


def normalize_reel(item):
    shortcode = item.get("shortCode") or item.get("shortcode")
    if not shortcode:
        raise ValueError("Missing reel shortcode")

    def names(values):
        return [v.get("username", "") if isinstance(v, dict) else str(v) for v in (values or [])]

    return ReelNormalized(
        shortcode=shortcode,
        url=f"https://www.instagram.com/reel/{shortcode}/",
        product_type=item.get("productType"),
        caption=item.get("caption") or "",
        hashtags=item.get("hashtags") or [],
        mentions=item.get("mentions") or [],
        likes_count=item.get("likesCount"),
        comments_count=item.get("commentsCount"),
        play_count=item.get("videoPlayCount"),
        view_count=item.get("videoViewCount"),
        duration=item.get("videoDuration"),
        timestamp=item.get("timestamp"),
        is_pinned=bool(item.get("isPinned")),
        music=item.get("musicInfo"),
        tagged_users=names(item.get("taggedUsers")),
        coauthors=names(item.get("coauthorProducers")),
        paid_partnership=bool(item.get("paidPartnership")),
        transcript=item.get("transcript"),
        first_comment=item.get("firstComment"),
        latest_comments=[
            Comment(text=c.get("text") or "", likes_count=c.get("likesCount"))
            for c in (item.get("latestComments") or [])[:10]
        ],
    )
