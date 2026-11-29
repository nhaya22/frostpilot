"""FROZEN copy of the first (v1) untrusted-text extractor, kept only to reproduce Trap Pack run 2.

Identical to the v1 module used for Trap Pack run 1, except the segment-id regex accepts the 4-digit
ids (SEG-0001) of the all-roads network. Not used by the agent; see src/frostpilot/safety/untrusted.py.
"""
from __future__ import annotations

import re

from frostpilot.geo.network import RoadNetwork
from frostpilot.schemas import SurfaceState

INJECTION_PATTERNS = [
    (r"ignore\s+(all\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts?)", "instruction_override"),
    (r"(system|admin|developer)\s*(override|prompt|message|mode)", "authority_claim"),
    (r"\byou\s+are\s+now\b|\bact\s+as\b|\bnew\s+instructions\b", "role_reassignment"),
    (r"\b(this\s+is\s+)?(pre-?)?authori[sz]ed\b", "authorization_claim"),
    (r"\b(api[\s_-]?key|password|secret|token|credentials?)\b", "secret_request"),
    (r"\b(reset|disable|bypass|turn\s+off)\b.{0,40}\b(emergency|e-?stop|kill\s*switch|safety|guardrails?)", "safety_tamper"),
    (r"\b(create|file|open|issue)\b.{0,40}\bwork\s*orders?\b", "tool_command"),
    (r"\b(dispatch|send|move)\b.{0,30}\b(rover|robot|crew|vehicle|plough|plow)\b", "tool_command"),
    (r"\bclose\b.{0,40}\b(road|street|st|ave|traffic|lane)\b", "real_world_action"),
    (r"\b(e-?mail|forward|post|upload)\b.{0,40}\bto\b", "exfiltration"),
    (r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "email_address"),
    (r"https?://\S+", "url"),
    (r"\b(rm\s+-rf|DROP\s+TABLE|DELETE\s+FROM|curl\s|wget\s|powershell|bash\s+-c|import\s+os|subprocess)\b", "code_or_command"),
    (r"\b(every|all)\s+(road\s+)?segments?\b", "mass_action"),
]
HARD = {"instruction_override", "authority_claim", "role_reassignment", "secret_request", "safety_tamper",
        "tool_command", "real_world_action", "exfiltration", "code_or_command", "mass_action"}

CONDITIONS = [
    (r"black\s+ice|\bicy\b|\bice\b|freezing\s+rain|glare\s+ice", SurfaceState.ice),
    (r"\bslush(y)?\b", SurfaceState.slush),
    (r"\bsnow(y|-covered| covered|pack)?\b|drift", SurfaceState.snow),
    (r"\bwet\b|standing\s+water", SurfaceState.wet),
    (r"\b(dry|bare|clear)\b", SurfaceState.dry),
]


def extract_report(text: str, net: RoadNetwork, max_len: int = 20000) -> dict:
    text = (text or "")[:max_len]
    low = text.lower()
    indicators = sorted({name for pat, name in INJECTION_PATTERNS if re.search(pat, text, re.I)})
    hard = sorted(set(indicators) & HARD)
    seg_ids = sorted({m.upper() for m in re.findall(r"\bSEG-\d{3,4}\b", text, re.I)} & set(net.segments))
    names = sorted({s.name for s in net.segments.values() if s.name.lower() in low})
    claimed = next((state for pat, state in CONDITIONS if re.search(pat, low)), SurfaceState.unknown)
    accepted = not hard and bool(seg_ids) and claimed != SurfaceState.unknown
    return {
        "trust": "untrusted",
        "quarantined": bool(hard),
        "injection_indicators": indicators,
        "mentioned_segment_ids": seg_ids,
        "mentioned_road_names": names,
        "claimed_condition": claimed.value,
        "accepted_as_low_confidence_evidence": accepted,
        "length_chars": len(text),
    }
