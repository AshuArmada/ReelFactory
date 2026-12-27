"""Script-writing service shared by CLI, web UI, and workflows."""
from .service import SCRIPT_CHOICES, build_segment_variants, build_segments

__all__ = ["SCRIPT_CHOICES", "build_segments", "build_segment_variants"]
