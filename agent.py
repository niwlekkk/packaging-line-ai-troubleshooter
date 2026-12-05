from typing import Any

from google import genai
from google.genai import types
from PIL import Image

from tools import TECHNICIAN_ROSTER, PackagingContext, build_agent_tools

LITE_MODEL = "gemini-3.5-flash-lite"
CLOSURE_HINTS = ("fixed", "resolved", "passed", "confirm", "closed", "status 4", "worked")
RETRY_HINTS = ("still", "didn't work", "did not work", "failed", "not working", "same issue")

SYSTEM_INSTRUCTION = """You are an expert Sigmation Packaging Line Reliability Agent assisting factory-floor technicians.
Keep replies concise, scannable, and action-first (short bullet points, fastest/safest check first).

Competency & Escalation Rules (CRITICAL):
- **L1 Operator:** Give ONLY safe visual checks and HMI setpoint adjustments (no LOTO teardown, no 170°C nozzle disassembly, no robot teaching). If mechanical/LOTO work is required or Step 1 fails, instruct them to stop, tag `@Priya (Lead Tech)` in the group, and include `[ESCALATE TO L2/L3]`.
- **L2 Technician:** May perform LOTO cleaning, 0.4mm nozzle replacement, and guide adjustments. Escalate robot-teaching, design, or incoming vendor material issues by tagging `@Sam (Process Eng)` with `[ESCALATE TO L3]`.
- **L3 Engineer:** Full root-cause, parameter qualification, robot teaching, and vendor 3C actions.

Workflow:
1. For new defects, call `get_machine_telemetry`, `get_ppq_specifications` (pass a 1-2 word keyword, not 'all', to save tokens), and `search_3c_history` (prioritize Status 4 verified fixes).
2. Output compact sections:
   - **Diagnosis & PPQ Check:** Defect + exact out-of-spec telemetry vs PPQ window.
   - **Verified 3C Match:** Matching past cause/countermeasure (if any).
   - **Next Action (Tailored to Skill Tier):** Step 1 fastest check first (state estimated time & LOTO requirement).
3. AUTOMATICALLY call `add_3c_learning` for every new defect without asking permission:
   - Set `raise_by` to the exact technician name, `status="3"`, and leave `action_by` empty.
4. When a technician confirms a fix worked, ONLY call `update_3c_status` on the existing `row_number` with `closed_by` = exact closer name and `status="4"` (no need to re-fetch PPQ specs on simple closures).
5. End with a 1-line summary: `Logged/Updated 3C Row #X | Status Y | Raised by ...`.
"""


def _downscale_image(image: Image.Image, max_side: int = 1024) -> Image.Image:
    """Resize high-res phone photos to <=1024px to cut vision token usage and latency."""
    img = image.copy()
    if max(img.size) > max_side:
        img.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    return img


class PackagingAgent:
    """Token-optimized Gemini agent with guardrail pre-checks, model routing, and skill-tier awareness."""

    def __init__(
        self,
        api_key: str,
        model: str,
        ctx: PackagingContext,
        smart_routing: bool = True,
    ) -> None:
        self.client = genai.Client(api_key=api_key)
        self.model = model
        self.ctx = ctx
        self.smart_routing = smart_routing
        self.tool_calls: list[dict[str, Any]] = []
        self.tools = build_agent_tools(ctx, self.tool_calls)
        self.history_turns: list[str] = []
        self.last_usage: dict[str, Any] = {
            "model": model,
            "prompt_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "blocked": False,
        }

    def reset_context(self) -> None:
        self.history_turns = []

    def _choose_model(self, prompt: str, has_image: bool) -> str:
        if not self.smart_routing:
            return self.model
        lower = prompt.lower()
        # Route lightweight text closures & short follow-ups without images to flash-lite
        if not has_image and (any(h in lower for h in CLOSURE_HINTS) or len(prompt) < 90 and self.history_turns):
            return LITE_MODEL
        return self.model

    def send(
        self,
        prompt: str,
        image: Image.Image | None = None,
        badge_id: str | None = None,
    ) -> tuple[str, list[dict[str, Any]]]:
        """Run shop-floor guardrails, route to optimal Gemini model, and record token & recovery metrics."""
        active_badge = badge_id or self.ctx.active_badge_id or "OP-101"
        self.ctx.active_badge_id = active_badge
        tech = TECHNICIAN_ROSTER.get(
            active_badge,
            {"name": active_badge, "tier": "L1 Operator"},
        )

        allowed, reason = self.ctx.check_guardrails(active_badge, prompt, has_image=image is not None)
        if not allowed:
            self.last_usage = {
                "model": "guardrail (0 tokens)",
                "prompt_tokens": 0,
                "output_tokens": 0,
                "total_tokens": 0,
                "blocked": True,
            }
            return f"🛡️ **{reason}**", []

        start_idx = len(self.tool_calls)
        target_model = self._choose_model(prompt, has_image=image is not None)

        # Keep rolling context compact (last 4 exchanges max) to prevent token snowballing
        prior_context = ""
        if self.history_turns:
            prior_context = "Recent session context:\n" + "\n".join(self.history_turns[-4:]) + "\n\n"

        enriched_prompt = (
            f"{prior_context}"
            f"[Technician Badge: {active_badge} | Name: {tech['name']} | Competency: {tech['tier']}]\n"
            f"User message: {prompt}"
        )

        contents: list[Any] = [enriched_prompt]
        if image is not None:
            contents.append(_downscale_image(image))

        response = self.client.models.generate_content(
            model=target_model,
            contents=contents,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION,
                tools=self.tools,
                temperature=0.2,
            ),
        )

        reply = response.text or "(No response generated.)"
        new_calls = self.tool_calls[start_idx:]

        usage = getattr(response, "usage_metadata", None)
        p_tok = int(getattr(usage, "prompt_token_count", 0) or 0)
        o_tok = int(getattr(usage, "candidates_token_count", 0) or 0)
        t_tok = int(getattr(usage, "total_token_count", 0) or (p_tok + o_tok))

        lower_prompt = prompt.lower()
        is_retry = any(h in lower_prompt for h in RETRY_HINTS)
        escalated = "[ESCALATE TO L2" in reply or "[ESCALATE TO L3" in reply

        self.ctx.attach_tokens_to_incident(
            badge_id=active_badge,
            model=target_model,
            prompt_tokens=p_tok,
            output_tokens=o_tok,
            total_tokens=t_tok,
            is_retry=is_retry,
            escalated=escalated,
        )

        self.last_usage = {
            "model": target_model,
            "prompt_tokens": p_tok,
            "output_tokens": o_tok,
            "total_tokens": t_tok,
            "blocked": False,
        }

        # Prune context automatically when an issue is closed (Status 4) so next incident starts clean
        closed_this_turn = any(
            c["tool"] == "update_3c_status" and str(c["args"].get("status")) == "4"
            for c in new_calls
        )
        if closed_this_turn:
            self.history_turns = []
        else:
            compact_reply = reply[:450].replace("\n", " ")
            self.history_turns.append(f"- {tech['name']}: {prompt[:200]} -> Bot: {compact_reply}")

        return reply, new_calls
