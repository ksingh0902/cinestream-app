from app.api.routes_catalog import _group_ordered_editions, _quality_rank


def test_quality_rank_ordering():
    assert _quality_rank({"quality": "4K"}) > _quality_rank({"quality": "BluRay"})
    assert _quality_rank({"quality": "BluRay"}) > _quality_rank({"quality": "1080p"})
    assert _quality_rank({"quality": "1080p"}) > _quality_rank({"quality": "720p"})
    assert _quality_rank({"quality": "720p"}) > _quality_rank({"quality": "480p"})
    assert _quality_rank({"quality": "480p"}) > _quality_rank({"quality": "HDCAM"})
    assert _quality_rank({"quality": "HDCAM"}) > _quality_rank({"quality": ""})
    # Also detects quality markers inside title when quality field is blank
    assert _quality_rank({"title": "Movie (2026) 1080p WEB-DL"}) == 30
    assert _quality_rank({"title": "Movie (2026) CAM"}) == 5


def test_group_ordered_editions_prefers_provider_priority_over_quality_across_providers():
    items = [
        {"id": 1, "title": "Example Movie", "year": "2026", "source": "movies7", "quality": "4K", "updated_at": 500},
        {"id": 2, "title": "Example Movie", "year": "2026", "source": "moviesdrive", "quality": "720p", "updated_at": 90},
        {"id": 3, "title": "Example Movie", "year": "2026", "source": "yomovies", "quality": "1080p", "updated_at": 200},
    ]
    grouped = _group_ordered_editions(items)
    assert len(grouped) == 1
    assert grouped[0]["id"] == 2
    assert grouped[0]["source"] == "moviesdrive"
    assert grouped[0]["quality"] == "720p"
    assert grouped[0]["available_source_count"] == 3


def test_group_ordered_editions_picks_highest_quality_then_updated_at_within_same_provider():
    items = [
        {"id": 10, "title": "Tie Movie", "year": "2026", "source": "yomovies", "quality": "720p", "updated_at": 500},
        {"id": 11, "title": "Tie Movie", "year": "2026", "source": "yomovies", "quality": "1080p", "updated_at": 100},
        {"id": 12, "title": "Tie Movie", "year": "2026", "source": "yomovies", "quality": "1080p", "updated_at": 300},
    ]
    grouped = _group_ordered_editions(items)
    assert len(grouped) == 1
    assert grouped[0]["id"] == 12
    assert grouped[0]["source"] == "yomovies"
    assert grouped[0]["updated_at"] == 300
