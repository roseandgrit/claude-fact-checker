#!/usr/bin/env python3
"""
Stop hook: blocks responses that contain unverified factual claims.

Scans last_assistant_message for claims about git state, file existence,
code behavior, or system state. Cross-references against tool calls in the
transcript to see if the claim was actually verified.

If unverified claims are found, exits with code 2 to block the response
and force verification.

Uses stop_hook_active to prevent infinite loops — if we already blocked
once this turn, let it through.
"""

import json
import sys
import re
from pathlib import Path


# =============================================================================
# Claim patterns — things that MUST be backed by a tool call
# =============================================================================

# Each entry: (category, compiled_regex, description)
CLAIM_PATTERNS = []

def claim(category: str, pattern: str, desc: str):
    CLAIM_PATTERNS.append((category, re.compile(pattern, re.IGNORECASE), desc))

# Git state claims
claim("git", r"\b(branch|commits?|changes?)\b.{0,30}\b(on the remote|on remote|pushed|exist[s]? (on|at) origin|still (on|at) (the )?remote)", "git remote state")
claim("git", r"\b(PR|pull request) #?\d+.{0,20}(merged|closed|open)\b", "PR state")
claim("git", r"\bbranch\b.{0,30}\b(has been|was|already) (merged|deleted|removed)\b", "branch merge state")
claim("git", r"\bno commits? behind\b", "commit sync state")
claim("git", r"\balready up to date\b", "sync state")
claim("git", r"\bno divergence\b", "branch divergence")

# File/code existence claims
claim("file", r"\b(file|directory|folder)\b.{0,20}\b(exists?|doesn't exist|is missing|not found|was (created|deleted|removed))\b", "file existence")
claim("file", r"\bnothing (was|got) pushed\b", "push state")
claim("file", r"\b(code|changes?)\b.{0,15}\bonly exists? locally\b", "local-only state")

# Code behavior claims (confident assertions about what code does)
claim("code", r"\bthe (code|function|endpoint|handler|hook|service|component)\b.{0,30}\b(does|returns?|sends?|creates?|handles?|calls?|triggers?)\b", "code behavior")
claim("code", r"\bit (returns?|sends?|creates?|handles?|calls?|triggers?|processes)\b.{0,30}\b(the|a|an)\b", "implicit code behavior")

# System state claims
claim("system", r"\b(server|service|container|process)\b.{0,20}\b(is running|is down|is stopped|is healthy)\b", "system state")
claim("system", r"\b(port|endpoint)\b.{0,15}\b(is|isn't) (open|listening|available)\b", "port/endpoint state")


# =============================================================================
# Verification — what tool calls count as evidence
# =============================================================================

# Map claim categories to tool patterns that verify them
VERIFICATION_TOOLS = {
    "git": [
        # Bash commands that verify git state
        r"git\s+(log|status|branch|ls-remote|fetch|diff|show|rev-parse|merge-base)",
        r"gh\s+(pr|issue)\s+(view|list|status)",
    ],
    "file": [
        r"git\s+(ls-remote|push|log|status)",
        # Read/Glob/Grep tools count as file verification
        "__tool:Read__",
        "__tool:Glob__",
        "__tool:Grep__",
    ],
    "code": [
        "__tool:Read__",
        "__tool:Grep__",
        "__tool:Glob__",
    ],
    "system": [
        r"(docker|kubectl|systemctl|pgrep|lsof|curl|nc)\s+",
        r"ps\s+aux",
    ],
}


# =============================================================================
# Transcript parser
# =============================================================================

def parse_transcript_tools(transcript_path: str) -> dict:
    """
    Parse the JSONL transcript to extract tool calls from the current turn.
    Returns dict with:
      - bash_commands: list of bash command strings
      - tools_used: set of tool names (Read, Glob, Grep, etc.)
    """
    result = {"bash_commands": [], "tools_used": set()}

    try:
        lines = Path(transcript_path).read_text().strip().split("\n")
    except (FileNotFoundError, PermissionError):
        return result

    # Walk backwards from end to find the last user message,
    # then collect all tool calls after it (= current assistant turn)
    last_user_idx = -1
    entries = []
    for i, line in enumerate(lines):
        try:
            entries.append(json.loads(line))
        except json.JSONDecodeError:
            entries.append(None)

    for i in range(len(entries) - 1, -1, -1):
        entry = entries[i]
        if not entry:
            continue
        if entry.get("role") == "user":
            last_user_idx = i
            break

    if last_user_idx < 0:
        return result

    # Collect tool calls from assistant turn
    for entry in entries[last_user_idx + 1:]:
        if not entry:
            continue

        # Check for tool_use in content blocks
        content = entry.get("content", [])
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    tool_name = block.get("name", "")
                    result["tools_used"].add(tool_name)

                    if tool_name == "Bash":
                        cmd = block.get("input", {}).get("command", "")
                        if cmd:
                            result["bash_commands"].append(cmd)

    return result


def was_claim_verified(category: str, tools: dict) -> bool:
    """Check if a claim category was backed by appropriate tool calls."""
    patterns = VERIFICATION_TOOLS.get(category, [])

    for pattern in patterns:
        # Special markers for non-Bash tools
        if pattern.startswith("__tool:") and pattern.endswith("__"):
            tool_name = pattern[7:-2]
            if tool_name in tools["tools_used"]:
                return True
        else:
            # Check bash commands
            for cmd in tools["bash_commands"]:
                if re.search(pattern, cmd, re.IGNORECASE):
                    return True

    return False


# =============================================================================
# Exclusions — don't flag these
# =============================================================================

def should_skip(message: str) -> bool:
    """Skip verification for certain response types."""
    # Very short responses (greetings, acknowledgments)
    if len(message.strip()) < 80:
        return True

    # If the message is mostly a question to the user
    sentences = [s.strip() for s in re.split(r'[.!?]\s', message) if s.strip()]
    if sentences:
        questions = [s for s in sentences if s.endswith("?") or s.startswith(("Want", "Should", "Do you", "Would", "Can you", "Is that", "Are you"))]
        if len(questions) > len(sentences) / 2:
            return True

    return False


# Phrases that hedge rather than assert — these are OK
HEDGE_PHRASES = [
    r"I haven't (verified|checked|confirmed)",
    r"I('m| am) not sure",
    r"I don't know",
    r"I('d| would) need to check",
    r"let me (check|verify|confirm|look)",
    r"I believe",
    r"I think",
    r"might be",
    r"could be",
    r"probably",
    r"if I recall",
    r"from what I remember",
    r"assuming",
]

HEDGE_RES = [re.compile(p, re.IGNORECASE) for p in HEDGE_PHRASES]


def is_hedged_claim(message: str, match_start: int, match_end: int) -> bool:
    """Check if a claim match is preceded by a hedge phrase."""
    # Look at the 120 chars before the match for hedge language
    context_start = max(0, match_start - 120)
    context = message[context_start:match_end]

    for hedge_re in HEDGE_RES:
        if hedge_re.search(context):
            return True

    return False


# =============================================================================
# Main
# =============================================================================

def main():
    try:
        input_data = json.loads(sys.stdin.read())
    except (json.JSONDecodeError, EOFError):
        sys.exit(0)

    # Prevent infinite loops — if we already blocked once, let it through
    if input_data.get("stop_hook_active"):
        sys.exit(0)

    message = input_data.get("last_assistant_message", "")
    transcript_path = input_data.get("transcript_path", "")

    if not message or should_skip(message):
        sys.exit(0)

    # Parse what tools were actually used this turn
    tools = parse_transcript_tools(transcript_path)

    # Scan for unverified claims
    unverified = []

    for category, pattern, desc in CLAIM_PATTERNS:
        for match in pattern.finditer(message):
            # Skip if the claim is hedged
            if is_hedged_claim(message, match.start(), match.end()):
                continue

            # Skip if the claim category was verified by a tool call
            if was_claim_verified(category, tools):
                continue

            unverified.append({
                "category": category,
                "description": desc,
                "matched_text": match.group(0)[:80],
            })

    if not unverified:
        sys.exit(0)

    # Build the block message
    claims_list = "\n".join(
        f"  - [{c['category']}] \"{c['matched_text']}\" ({c['description']})"
        for c in unverified[:5]  # cap at 5 to keep it readable
    )

    block_msg = (
        f"BLOCKED: {len(unverified)} unverified claim(s) detected in your response.\n"
        f"You made factual assertions without tool calls to back them up:\n"
        f"{claims_list}\n\n"
        f"VERIFY each claim with a tool call (Bash, Read, Grep, Glob) before responding, "
        f"or rewrite using hedge language (\"I haven't verified\", \"let me check\").\n"
        f"Do NOT just repeat the same claims. Actually run the commands."
    )

    sys.stderr.write(block_msg)
    sys.exit(2)


if __name__ == "__main__":
    main()
