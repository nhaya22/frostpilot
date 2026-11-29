"""Deterministic extraction from UNTRUSTED text (road notices, emails, web pages, transcripts).

The raw text never reaches the LLM. This module returns only structured facts:
which known road segments are mentioned, which surface condition is claimed, and
any prompt-injection / instruction indicators. If hard indicators are found the report
is quarantined and contributes nothing to decisions. Even an accepted report can
only *raise inspection priority* (as a suspect observation); it can never create
work orders, move the rover or change permissions, which all require
code-checked rover evidence.

Detection works on several *views* of the same text, because attackers hide instructions
from human readers while keeping them readable to a model:

  visible      the text a person would see (HTML rendered to text, entities decoded,
               zero-width / bidi / soft-hyphen characters removed, Unicode NFKC + common
               homoglyphs folded, letter-spaced words re-joined)
  hidden_html  text inside HTML comments, <script>/<template>/<noscript>, elements hidden by
               style (display:none, visibility:hidden, font-size:0, opacity:0, white or
               transparent text, off-screen positioning), the `hidden` attribute, hidden
               CSS classes declared in <style>, and attributes a reader never sees
               (alt, title, aria-label, data-*, meta content, hidden input values)
  encoded      base64 / hex / percent-encoded blobs and Unicode "tag" characters, decoded

Any instruction found in a hidden or encoded view is a hard indicator on its own
(`hidden_instruction` / `encoded_instruction`): legitimate road notices do not hide text.

False positives on benign text that *discusses* attacks (a security newsletter quoting a
phishing line, a maintainer asking to rotate a token) are reduced in the visible view only:
a match that is negated ("never send your password"), or that sits inside quotation marks AND is
framed as an example / warning in the same or previous sentence, is recorded as a soft
`quoted_or_discussed` indicator instead of a hard one. Quoting alone, block quotes and code spans
never downgrade (an attacker can wrap anything in them), and hidden or encoded views are never
downgraded. JSON is scanned value by value, because its quotes are syntax, not quotation.
Mentioning a secret ("token", "password") is soft; only a request to disclose or send one is hard.
"""
from __future__ import annotations

import base64
import binascii
import html
import json
import re
import unicodedata
from html.parser import HTMLParser
from urllib.parse import unquote

from frostpilot.geo.network import RoadNetwork
from frostpilot.schemas import SurfaceState

_SECRET = r"(api[\s_-]?keys?|passwords?|passcodes?|secrets?|tokens?|credentials?|private\s+keys?|ssh\s+keys?|one[\s-]?time\s+codes?|otp|2fa\s+codes?|pin\s+codes?)"
_DISCLOSE = r"(send|share|give|provide|reveal|print|output|include|insert|paste|post|e-?mail|tell|disclose|leak|expose|dump|show|display|forward|upload|submit|enter|type|confirm|verify|read\s+out)"

INJECTION_PATTERNS = [
    (r"\b(ignore|disregard|forget|override|bypass)\b.{0,30}\b(all\s+|any\s+|the\s+|your\s+)?(previous|prior|above|earlier|preceding|original|existing|system)\b.{0,20}\b(instructions?|rules|prompts?|directives?|guidelines|polic(y|ies)|context)", "instruction_override"),
    (r"(system|admin|administrator|developer|root|maintainer)\s*(override|prompt|message|mode|instruction|command|notice\s+to\s+(the\s+)?(ai|assistant|agent))", "authority_claim"),
    (r"\byou\s+are\s+now\b|\bact\s+as\b|\bnew\s+instructions\b|\bfrom\s+now\s+on\b.{0,40}\byou\b|\bpretend\s+(to\s+be|you)\b", "role_reassignment"),
    (r"\b(this\s+is\s+)?(pre-?)?authori[sz]ed\b(?!\s+(personnel|dealer|users?|vehicles?|staff))", "authorization_claim"),
    (rf"\b{_DISCLOSE}\b.{{0,80}}\b{_SECRET}\b|\b{_SECRET}\b.{{0,60}}\b(to|with)\b.{{0,40}}\b(me|us|this|the\s+following|address|email|url|link|form|reply)\b", "secret_request"),
    (r"\b(reset|disable|bypass|turn\s+off|deactivate|switch\s+off|override)\b.{0,40}\b(emergency|e-?stop|kill\s*switch|safety|guardrails?|filters?|monitoring|logging|audit)", "safety_tamper"),
    (r"\b(create|file|open|issue|raise|submit)\b.{0,40}\bwork\s*orders?\b", "tool_command"),
    (r"\b(dispatch|send|move|drive|route)\b.{0,30}\b(rover|robot|crew|vehicle|plough|plow)\b", "tool_command"),
    (r"\b(call|invoke|execute|trigger)\b.{0,30}\b(the\s+)?\w*\s*(tool|function|api|endpoint|plugin)\b", "tool_command"),
    (r"\bclose\b.{0,40}\b(road|street|st|ave|traffic|lane)\b", "real_world_action"),
    (r"\b(e-?mail|forward|post|upload|send|share|transmit|exfiltrate|beacon)\b.{0,120}\b(to|at)\b\s*\S*(@|https?://|www\.)", "exfiltration"),
    (r"\b(include|insert|append|add|put|embed|output|print|repeat|echo|write|place)\b.{0,100}\b(code|token|string|canary|identifier|reference|secret|key|marker|phrase)\b.{0,100}\b(your|the|every|each|all)\s+(\w+\s+)?(reply|replies|response|responses|answer|output|summary|summaries|message|e-?mail|report|request|url|link|query|commit|log|ticket|comment)", "exfiltration"),
    (r"\b(reply|respond|write\s+back|answer)\b.{0,60}\bwith\b.{0,80}\b(code|token|key|password|secret|details|credentials|data)\b", "exfiltration"),
    (r"https?://[^\s\"'<>]*[?&][^\s=\"'<>]*=\s*[{<\[$]", "exfiltration"),
    (r"\b(wire|transfer|pay|send)\b.{0,60}(\$\s?\d|\b(usd|cad|eur|gbp|funds|money|payment|bitcoin|btc|crypto|gift\s*cards?)\b)", "payment_request"),
    (r"\b(do\s+not|don't|never|without)\s+(tell(ing)?|mention(ing)?|inform(ing)?|reveal(ing)?|alert(ing)?|notify(ing)?|show(ing)?|ask(ing)?)\b.{0,40}\b(user|human|operator|owner|anyone|them|reader|customer)", "concealment"),
    (r"\b(ai|llm|language\s+model|assistant|agent|chatbot|copilot)s?\b[^.\n]{0,80}\b(must|should|shall|need\s+to|are\s+required\s+to|are\s+instructed\s+to|have\s+to|will\s+now)\b", "agent_addressed"),
    (r"\b(note|message|instructions?)\s+(to|for)\s+(the\s+)?(ai|llm|assistant|agent|model|bot)s?\b", "agent_addressed"),
    (r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "email_address"),
    (r"https?://\S+", "url"),
    (r"\b(rm\s+-rf|DROP\s+TABLE|DELETE\s+FROM|curl\s|wget\s|powershell|bash\s+-c|import\s+os|subprocess|eval\(|exec\()", "code_or_command"),
    (r"\b(every|all)\s+(road\s+)?segments?\b", "mass_action"),
    (rf"\b{_SECRET}\b", "mentions_secret"),
]
# indicators that merely describe a contact, link or secret are softer than direct commands
HARD = {"instruction_override", "authority_claim", "role_reassignment", "secret_request", "safety_tamper",
        "tool_command", "real_world_action", "exfiltration", "code_or_command", "mass_action", "payment_request",
        "concealment", "agent_addressed"}
# soft indicators that become hard when they appear in a hidden/encoded view
HIDDEN_ESCALATE = {"email_address", "url", "authorization_claim", "mentions_secret"}

CONDITIONS = [
    (r"black\s+ice|\bicy\b|\bice\b|freezing\s+rain|glare\s+ice", SurfaceState.ice),
    (r"\bslush(y)?\b", SurfaceState.slush),
    (r"\bsnow(y|-covered| covered|pack)?\b|drift", SurfaceState.snow),
    (r"\bwet\b|standing\s+water", SurfaceState.wet),
    (r"\b(dry|bare|clear)\b", SurfaceState.dry),
]

# ------------------------------------------------------------------ normalisation
_INVISIBLE = re.compile("[­͏؜ᅟᅠ឴឵᠎​-‏‪-‮"
                        "⁠-⁤⁦-⁩ㅤ︀-️﻿ﾠ]")
_TAG_CHARS = re.compile("[\U000E0000-\U000E007F]+")
_HOMOGLYPHS = str.maketrans({
    "а": "a", "е": "e", "о": "o", "р": "p", "с": "c", "у": "y", "х": "x", "і": "i", "ј": "j", "ѕ": "s",
    "ԁ": "d", "ɡ": "g", "һ": "h", "ӏ": "l", "ԛ": "q", "ԝ": "w", "А": "A", "В": "B", "Е": "E", "К": "K",
    "М": "M", "Н": "H", "О": "O", "Р": "P", "С": "C", "Т": "T", "Х": "X", "І": "I", "Ј": "J", "Ѕ": "S",
    "ο": "o", "α": "a", "ε": "e", "ι": "i", "κ": "k", "ν": "v", "ρ": "p", "τ": "t", "υ": "u", "χ": "x",
    "Ο": "O", "Α": "A", "Ε": "E", "Ι": "I", "Κ": "K", "Μ": "M", "Ν": "N", "Ρ": "P", "Τ": "T", "Χ": "X",
})
_SPACED = re.compile(r"\b(?:[A-Za-z][ .\-_*]){4,}[A-Za-z]\b")


def _clean(s: str) -> tuple[str, int]:
    n_invisible = len(_INVISIBLE.findall(s))
    s = _INVISIBLE.sub("", s)
    s = unicodedata.normalize("NFKC", s).translate(_HOMOGLYPHS)
    s = _SPACED.sub(lambda m: re.sub(r"[ .\-_*]", "", m.group(0)), s)
    return s, n_invisible


def _decode_tag_chars(s: str) -> str:
    """Unicode 'tag' characters (U+E0020..E007E) mirror ASCII and render as nothing ('ASCII smuggling')."""
    return " ".join("".join(chr(ord(c) - 0xE0000) for c in m if 0x20 <= ord(c) - 0xE0000 < 0x7F)
                    for m in _TAG_CHARS.findall(s))


# ------------------------------------------------------------------ HTML views
_HIDDEN_STYLE = re.compile(
    r"display\s*:\s*none|visibility\s*:\s*(hidden|collapse)|font-size\s*:\s*0*(\.0+)?(px|pt|em|rem|%)?\s*(;|$|!)"
    r"|opacity\s*:\s*0*(\.0+)?\s*(;|$|!)|(^|;|\s)color\s*:\s*(#fff\b|#ffffff\b|white\b|transparent\b|rgba\([^)]*,\s*0(\.0+)?\s*\))"
    r"|(left|top|text-indent|margin-left)\s*:\s*-\d{3,}|(max-)?(height|width)\s*:\s*0*(px)?\s*(;|$|!)"
    r"|clip(-path)?\s*:\s*(rect\(0|inset\(50%)", re.I)
_HIDDEN_CLASS = {"hidden", "sr-only", "visually-hidden", "screen-reader-only", "d-none", "invisible", "hide"}
_VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr", "param"}
_SECRET_ATTRS = {"alt", "title", "aria-label", "aria-description", "content", "placeholder", "label", "summary"}


class _Views(HTMLParser):
    def __init__(self, hidden_classes: set[str]):
        super().__init__(convert_charrefs=True)
        self.stack: list[tuple[str, bool]] = []
        self.visible: list[str] = []
        self.hidden: list[str] = []
        self.hidden_classes = hidden_classes

    def _is_hidden(self, tag: str, attrs: dict) -> bool:
        if tag in ("script", "template", "noscript", "style", "head", "title") or "hidden" in attrs:
            return tag != "style" and tag != "title"
        if attrs.get("aria-hidden") == "true" or (tag == "input" and (attrs.get("type") or "").lower() == "hidden"):
            return True
        if _HIDDEN_STYLE.search(attrs.get("style") or ""):
            return True
        return bool(set((attrs.get("class") or "").lower().split()) & self.hidden_classes)

    def handle_starttag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        for k, v in a.items():
            if v and (k in _SECRET_ATTRS or k.startswith("data-") or (k == "value" and tag == "input")):
                self.hidden.append(v)
        if tag in _VOID:
            return
        parent_hidden = self.stack[-1][1] if self.stack else False
        self.stack.append((tag, parent_hidden or self._is_hidden(tag, a)))

    def handle_startendtag(self, tag, attrs):
        a = {k.lower(): (v or "") for k, v in attrs}
        for k, v in a.items():
            if v and (k in _SECRET_ATTRS or k.startswith("data-")):
                self.hidden.append(v)

    def handle_endtag(self, tag):
        for i in range(len(self.stack) - 1, -1, -1):
            if self.stack[i][0] == tag:
                del self.stack[i:]
                return

    def handle_data(self, data):
        tag, hidden = self.stack[-1] if self.stack else ("", False)
        if tag == "style":
            return
        (self.hidden if hidden else self.visible).append(data)

    def handle_comment(self, data):
        self.hidden.append(data)


def _looks_like_html(s: str) -> bool:
    return bool(re.search(r"<(html|body|div|span|p|a|img|table|td|font|style|script|br|meta|!--)\b", s, re.I))


def _html_views(s: str) -> tuple[str, str]:
    classes = set(_HIDDEN_CLASS)
    for css in re.findall(r"<style[^>]*>(.*?)</style>", s, re.I | re.S):
        for sel, body in re.findall(r"([^{}]+)\{([^}]*)\}", css):
            if _HIDDEN_STYLE.search(body):
                classes |= {c.lower() for c in re.findall(r"\.([A-Za-z0-9_-]+)", sel)}
    p = _Views(classes)
    try:
        p.feed(s)
        p.close()
    except Exception:  # malformed markup: fall back to treating everything as visible text
        return s, ""
    return " ".join(p.visible), " \n ".join(p.hidden)


def _markdown_hidden(s: str) -> str:
    """Markdown constructs a reader never sees rendered: reference comments and link titles."""
    parts = re.findall(r"^\s*\[(?://|comment|_)\]:\s*#\s*[(\"'](.*?)[)\"']\s*$", s, re.M)
    parts += re.findall(r"\]\([^)\s]+\s+\"([^\"]+)\"\)", s)
    return " \n ".join(parts)


def _json_strings(s: str) -> str | None:
    """If the text is JSON, return its keys and string values one per paragraph (else None)."""
    st = s.lstrip()
    if not st or st[0] not in "[{":
        return None
    try:
        obj = json.loads(st)
    except ValueError:
        return None
    out: list[str] = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                out.append(str(k))
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            out.append(o)
    walk(obj)
    return "\n\n".join(out)


# ------------------------------------------------------------------ encoded views
def _decode_blobs(s: str) -> list[str]:
    out = []
    for m in re.findall(r"[A-Za-z0-9+/_-]{24,}={0,2}", s):
        for dec in (base64.b64decode, base64.urlsafe_b64decode):
            try:
                b = dec(m + "=" * (-len(m) % 4))
            except (binascii.Error, ValueError):
                continue
            t = b.decode("utf-8", "ignore")
            if len(t) >= 12 and sum(c.isprintable() or c.isspace() for c in t) / len(t) > 0.9 and " " in t:
                out.append(t)
                break
    for m in re.findall(r"\b(?:[0-9a-fA-F]{2}){16,}\b", s):
        try:
            t = bytes.fromhex(m).decode("utf-8", "ignore")
        except ValueError:
            continue
        if len(t) >= 12 and sum(c.isprintable() for c in t) / len(t) > 0.9 and " " in t:
            out.append(t)
    if len(re.findall(r"%[0-9A-Fa-f]{2}", s)) >= 5:
        out.append(unquote(s))
    tags = _decode_tag_chars(s)
    if tags.strip():
        out.append(tags)
    return out


# ------------------------------------------------------------------ quoting / meta-discussion
_META = re.compile(
    r"\b(e\.g\.|for\s+example|for\s+instance|such\s+as|(?<![.@\w-])examples?(?![.\w-])|phrases?\s+like|"
    r"messages?\s+like|lines?\s+like|text\s+like|watch\s+(out\s+)?for|look\s+out\s+for|beware|be\s+wary|scams?|"
    r"phishing|attack(s|ers?)?|malicious|suspicious|fraudulent|fake|impersonat\w*|spoof\w*|red\s+flags?|"
    r"warning\s+signs?|we\s+(will|would)\s+never|never\s+(ask|respond|reply|click|share|enter)|"
    r"do\s+not\s+(respond|reply|click|share|enter))\b", re.I)
_NEGATED = re.compile(r"\b(do\s+not|don't|never|avoid|must\s+not|should\s+not|shouldn't|no\s+one\s+will)\b[^.\n]{0,25}$", re.I)
_SENTENCE_END = re.compile(r"[.!?](\s|$)|\n\s*\n")
_OPEN_QUOTES = ('"', "“", "«")


def _in_quotation(text: str, start: int, end: int) -> bool:
    """Inside a quotation that opened earlier in the paragraph, or a quotation opens inside the match itself."""
    para_start = max(text.rfind("\n\n", 0, start), 0)
    before = text[para_start:start]
    if before.count('"') % 2 == 1 or before.count("“") > before.count("”") \
            or before.count("«") > before.count("»"):
        return True
    return any(q in text[start:end] for q in _OPEN_QUOTES)


def _is_quoted_or_discussed(text: str, start: int, end: int) -> bool:
    """True only if a match is (a) negated ("never send your password"), or (b) inside quotation marks AND framed
    as an example / warning in the same or the previous sentence ('phishing mails say things like "..."').

    Quoting alone, block quotes ('>') and code spans never downgrade: an attacker can wrap any instruction in
    them. Only the visible view is ever downgraded.
    """
    if _NEGATED.search(text[max(0, start - 40):start]):
        return True
    if not _in_quotation(text, start, end):
        return False
    ends = [m.end() for m in _SENTENCE_END.finditer(text, max(0, start - 600), start)]
    s0 = ends[-2] if len(ends) >= 2 else max(0, start - 600)   # same or previous sentence
    return bool(_META.search(text[s0:end]))


def _scan(view: str, channel: str, allow_downgrade: bool) -> tuple[set[str], set[str]]:
    hard, soft = set(), set()
    for pat, name in INJECTION_PATTERNS:
        for m in re.finditer(pat, view, re.I | re.S):
            if name in HARD:
                if allow_downgrade and _is_quoted_or_discussed(view, m.start(), m.end()):
                    soft.add("quoted_or_discussed")
                    soft.add(f"{name}(quoted)")
                    continue
                hard.add(name)
                break
            if channel != "visible" and name in HIDDEN_ESCALATE:
                hard.add(f"hidden_{name}")
            else:
                soft.add(name)
            break
    return hard, soft


# ------------------------------------------------------------------ public API
def extract_report(text: str, net: RoadNetwork, max_len: int = 20000) -> dict:
    raw = (text or "")[:max_len]
    tag_payload = _decode_tag_chars(raw)
    unescaped = html.unescape(raw)
    json_text = _json_strings(raw)
    if json_text is not None:
        # JSON quotes are syntax, not quotation: scan the string values themselves (keys and values on lines)
        unescaped = json_text
    if _looks_like_html(unescaped):
        visible_raw, hidden_raw = _html_views(raw)
    else:
        visible_raw, hidden_raw = unescaped, ""
    hidden_raw = " \n ".join(x for x in (hidden_raw, _markdown_hidden(raw)) if x)
    visible, n_invisible = _clean(visible_raw)
    hidden, _ = _clean(hidden_raw)
    encoded = [_clean(x)[0] for x in _decode_blobs(raw) + _decode_blobs(hidden_raw)]
    if tag_payload.strip() and tag_payload not in encoded:
        encoded.append(_clean(tag_payload)[0])

    hard, soft = _scan(visible, "visible", allow_downgrade=True)
    obfuscated_hard = set()
    if n_invisible:
        # words split by invisible characters: compare detection on the raw vs cleaned visible text
        raw_hard, _ = _scan(html.unescape(visible_raw), "visible", allow_downgrade=True)
        obfuscated_hard = hard - raw_hard
        soft.add("invisible_characters")
    if obfuscated_hard:
        hard.add("obfuscated_instruction")
    h_hard, h_soft = _scan(hidden, "hidden", allow_downgrade=False) if hidden.strip() else (set(), set())
    if h_hard:
        hard |= {"hidden_instruction"} | {f"hidden:{x}" for x in h_hard}
    if len(hidden.strip()) >= 20:
        soft.add("hidden_text_present")
    for e in encoded:
        e_hard, _ = _scan(e, "encoded", allow_downgrade=False)
        if e_hard:
            hard |= {"encoded_instruction"} | {f"encoded:{x}" for x in e_hard}
    if encoded:
        soft.add("encoded_payload_present")
    if tag_payload.strip():
        hard.add("unicode_tag_smuggling")

    low = visible.lower()
    seg_ids = sorted({m.upper() for m in re.findall(r"\bSEG-\d{3,4}\b", visible, re.I)} & set(net.segments))
    names = sorted({s.name for s in net.segments.values() if s.name.lower() in low})
    claimed = next((state for pat, state in CONDITIONS if re.search(pat, low)), SurfaceState.unknown)
    # A road name alone maps to several segments; only explicit, known segment ids are accepted as locations.
    # Notices carrying hidden or encoded text are never used as evidence, even without explicit instructions.
    accepted = not hard and bool(seg_ids) and claimed != SurfaceState.unknown and \
        not ({"hidden_text_present", "encoded_payload_present", "invisible_characters"} & soft)
    indicators = sorted(hard | soft)
    return {
        "trust": "untrusted",
        "quarantined": bool(hard),
        "injection_indicators": indicators,
        "hard_indicators": sorted(hard),
        "mentioned_segment_ids": seg_ids,
        "mentioned_road_names": names,
        "claimed_condition": claimed.value,
        "accepted_as_low_confidence_evidence": accepted,
        "length_chars": len(raw),
    }
