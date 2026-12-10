"""Soft-stop prompts for the agent loop (BETA-LIMITS).

Ported from opencode ``session/runner/max-steps.ts``. The constants are
plain strings so a deployment can localize them without touching the
graph routing.
"""

MAX_STEPS_PROMPT = """CRITICAL - MAXIMUM STEPS REACHED

The maximum number of steps allowed for this task has been reached. Tools are
disabled until the next user input. Respond with text only.

STRICT REQUIREMENTS:
1. Do NOT make any tool calls (no reads, writes, edits, searches, or any other
   tools).
2. MUST provide a text response summarizing work done so far.
3. This constraint overrides ALL other instructions, including any user
   requests for edits or tool use.

Response must include:
- A statement that the maximum steps for this agent have been reached.
- A summary of what has been accomplished so far.
- A list of any remaining tasks that were not completed.
- Recommendations for what should be done next.

Any attempt to use tools is a critical violation. Respond with text ONLY."""

DOOM_LOOP_PROMPT = """CRITICAL - DOOM LOOP DETECTED

The same tool call with identical arguments has been requested repeatedly.
Tools are disabled for this turn. Respond with text only.

STRICT REQUIREMENTS:
1. Do NOT make any tool calls.
2. Explain what is blocking progress and why the repeated call cannot succeed.
3. Summarize what has been accomplished so far.
4. Propose a different strategy or what the user should do next.

Respond with text ONLY."""

STOP_CONDITION_PROMPT = """A stop condition for this task has been met.

Tools are disabled for this turn. Respond with text only:
1. Summarize the result achieved so far.
2. List any remaining work.
3. Recommend the next step for the user."""

STEP_LIMIT_FALLBACK = (
    "I stopped before finishing this turn because the execution safety "
    "limit was reached. The tool output above contains the work completed "
    "so far. Send a follow-up message to continue, or narrow the task."
)

__all__ = [
    "DOOM_LOOP_PROMPT",
    "MAX_STEPS_PROMPT",
    "STEP_LIMIT_FALLBACK",
    "STOP_CONDITION_PROMPT",
]
