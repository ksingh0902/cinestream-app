"""PRMovies source adapter (independent identity, shared HLS/embed resolver)."""
from __future__ import annotations

from config import PRMOVIES_MIRRORS
from ..yomovies import YomoviesAdapter


class PRMoviesAdapter(YomoviesAdapter):
    key = "prmovies"
    label = "pr"
    player_kind = "hls"
    homepage = PRMOVIES_MIRRORS[0] if PRMOVIES_MIRRORS else "https://prmovies.institute"


adapter = PRMoviesAdapter()
