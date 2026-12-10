"""Model-facing loop-guard prompts (BETA-LIMITS).

Kept out of ``app.core.prompt`` on purpose: the graph imports these
constants, while the M-05 prompt builder must stay an injected seam.
"""

from app.prompts.max_steps import (
    DOOM_LOOP_PROMPT,
    MAX_STEPS_PROMPT,
    STEP_LIMIT_FALLBACK,
    STOP_CONDITION_PROMPT,
)

__all__ = [
    "DOOM_LOOP_PROMPT",
    "MAX_STEPS_PROMPT",
    "STEP_LIMIT_FALLBACK",
    "STOP_CONDITION_PROMPT",
]
