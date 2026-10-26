from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Finding(StrictModel):
    text: str
    evidence: list[str] = Field(min_length=1)


class Analysis(StrictModel):
    detected_language: Literal["Urdu", "Roman Urdu", "Arabic", "English", "mixed", "unknown"]
    themes: list[Finding]
    hook_patterns: list[Finding]
    formats: list[Finding]
    strengths: list[Finding]
    weaknesses: list[Finding]
    recommendations: list[Finding]
    limitations: list[str]


class Beat(StrictModel):
    start_seconds: int = Field(ge=0)
    end_seconds: int = Field(gt=0)
    role: Literal["hook", "body", "payoff", "cta"]
    text: str


class HashtagGroup(StrictModel):
    size: Literal["big", "mid", "niche"]
    tags: list[str]
    reasoning: str


class ContentPiece(StrictModel):
    title: str
    angle: str
    why_it_will_work: Finding
    hook: str
    alternative_hooks: list[str] = Field(min_length=2, max_length=2)
    script: list[Beat] = Field(min_length=4)
    shot_list: list[str]
    on_screen_text: list[str]
    audio_music_suggestion: str
    cta: str
    caption: str
    description: str
    hashtags: list[HashtagGroup]
    best_posting_time_suggestion: str
    estimated_duration_seconds: int = Field(gt=0, le=600)
    difficulty: Literal["easy", "medium", "hard"]
    references: list[str] = Field(min_length=1)

    @model_validator(mode="after")
    def script_timing(self):
        if (
            self.script[0].role != "hook"
            or self.script[0].start_seconds != 0
            or self.script[0].end_seconds != 3
        ):
            raise ValueError("Script must begin with a 0–3 second hook")
        previous_end = 0
        for beat in self.script:
            if beat.end_seconds <= beat.start_seconds or beat.start_seconds < previous_end:
                raise ValueError("Script beats must be chronological and non-overlapping")
            previous_end = beat.end_seconds
        if previous_end > self.estimated_duration_seconds:
            raise ValueError("Script exceeds estimated duration")
        if not {"hook", "body", "payoff", "cta"}.issubset({beat.role for beat in self.script}):
            raise ValueError("Script requires hook, body, payoff and CTA")
        if {group.size for group in self.hashtags} != {"big", "mid", "niche"}:
            raise ValueError("Include big, mid and niche hashtag groups")
        return self


class Scores(StrictModel):
    hooks: int = Field(ge=0, le=100)
    consistency: int = Field(ge=0, le=100)
    engagement: int = Field(ge=0, le=100)
    content_market_fit: int = Field(ge=0, le=100)
    cta: int = Field(ge=0, le=100)
    hashtags_seo: int = Field(ge=0, le=100)


class Summary(StrictModel):
    score: int = Field(ge=0, le=100)
    sub_scores: Scores
    assessment: Finding


class PlanItem(StrictModel):
    day: int = Field(ge=1, le=30)
    action: str
    evidence: list[str] = Field(min_length=1)


class Audit(StrictModel):
    language: str
    summary: Summary
    strengths: list[Finding]
    weaknesses: list[Finding]
    opportunities: list[Finding]
    quick_wins: list[Finding]
    thirty_day_plan: list[PlanItem] = Field(alias="30_day_plan", min_length=1)
    influencer_insights: list[Finding]
    content_ideas: list[ContentPiece] = Field(min_length=3, max_length=3)
    limitations: list[str]


class DeepDiveItem(StrictModel):
    shortcode: str
    transcript_available: bool
    hook_first_three_seconds: Finding
    structure: Finding
    pacing: Finding
    retention_risks: list[Finding]
    cta_quality: Finding
    improvements: list[Finding]


class DeepDive(StrictModel):
    reels: list[DeepDiveItem]
    limitations: list[str]


class Recommendations(StrictModel):
    answer: str
    recommendations: list[Finding]
    limitations: list[str]


class MemoryFact(StrictModel):
    fact_key: str = Field(max_length=200)
    kind: Literal[
        "profile_fact", "preference", "performance_insight", "content_history", "feedback", "goal"
    ]
    content: str = Field(max_length=2000)
    importance: int = Field(ge=1, le=5)


class MemoryExtraction(StrictModel):
    facts: list[MemoryFact] = Field(max_length=30)
    summary: str = Field(max_length=4000)
