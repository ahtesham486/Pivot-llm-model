from app.services.influencer_discovery import (
    discovery_search_prompt,
    extract_instagram_handles,
    handle_from_instagram_url,
    normalize_handle,
)


def test_extracts_exact_profile_urls_and_rejects_reserved_paths():
    text = """
    Good: https://www.instagram.com/earnovalab/
    Also @pivot.creators and https://instagram.com/ali.coach
    Bad: https://www.instagram.com/reel/ABC123/
    Bad: https://www.instagram.com/explore/tags/pakistan/
    Bad: https://www.instagram.com/p/XYZ/
    """
    urls = [
        "https://www.instagram.com/earnovalab/?utm_source=openai",
        "https://www.instagram.com/reel/ABC123/",
        "https://www.ft.com/not-instagram",
    ]
    handles = extract_instagram_handles(text, *urls)
    assert "earnovalab" in handles
    assert "pivot.creators" in handles
    assert "ali.coach" in handles
    assert "reel" not in {h.lower() for h in handles}
    assert "explore" not in {h.lower() for h in handles}


def test_handle_from_instagram_url_strict():
    assert handle_from_instagram_url("https://www.instagram.com/Saad_Siraj/") == "Saad_Siraj"
    assert handle_from_instagram_url("https://www.instagram.com/reels/foo/") is None
    assert normalize_handle("explore") is None


def test_discovery_prompt_includes_niche_and_locale():
    prompt = discovery_search_prompt(
        {
            "niche": "finance",
            "sub_niche": "side hustle",
            "target_audience": {"location": "Pakistan", "language": "Roman Urdu"},
        },
        current_year=2026,
    )
    assert "finance" in prompt
    assert "Pakistan" in prompt
    assert "Roman Urdu" in prompt
    assert "StarNgage" in prompt
    assert "https://www.instagram.com/USERNAME/" in prompt
