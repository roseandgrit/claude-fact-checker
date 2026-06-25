# Claude Code Fact-Checker Hook

A [Claude Code](https://claude.com/claude-code) **Stop hook** that blocks a response when it
contains confident factual claims that were never backed by a tool call. It pushes the agent to
either verify the claim (run the command, read the file) or hedge it honestly, instead of asserting
things about your repo, your filesystem, or your running system that it never actually checked.

It does not try to judge whether a claim is true. It enforces a simpler, stronger rule: **you don't
get to state a git, file, code, or system fact without having run something that could verify it.**

## The problem it solves

Coding agents are confident. They'll tell you "the PR is merged," "that branch was deleted," "the
container is healthy," or "the function returns the cached value" without ever running `gh pr view`,
`git branch`, `docker ps`, or reading the file. Most of the time they're right. The times they're
wrong are expensive, because the claim *sounds* verified.

This hook makes the agent show its work.

## How it works

It runs on Claude Code's `Stop` event, right before a response is finalized. Five steps:

1. **Reads the response and the transcript.** The hook receives the final assistant message and the
   path to the session transcript on stdin.

2. **Scans the response for claim patterns.** Regexes grouped into four categories of assertions
   that should be backed by evidence:
   - **git** — PR/branch/commit state ("PR #123 is merged", "already up to date", "nothing to push")
   - **file** — file or directory existence ("the file exists", "only exists locally")
   - **code** — confident assertions about behavior ("the handler returns...", "it triggers...")
   - **system** — runtime state ("the container is running", "the port is listening")

3. **Checks whether the claim was actually verified this turn.** Each category maps to the tool calls
   that count as evidence. A git claim needs a `git log/status/show/...` or `gh pr/issue view` in the
   transcript; a file or code claim needs a `Read`, `Grep`, or `Glob`; a system claim needs something
   like `docker`, `ps`, `curl`, or `lsof`. The hook parses the JSONL transcript, walks back to the
   last user message, and collects every tool call made in the current turn.

4. **Ignores hedged and trivial responses.** It skips very short messages and messages that are mostly
   questions, and it ignores any claim wrapped in hedge language ("I think", "let me check",
   "I haven't verified", "probably", "assuming"). Hedging is honest; only confident, unverified
   assertions get caught.

5. **Blocks if it finds unverified claims.** It prints the offending claims to stderr and exits with
   code `2`. On a `Stop` hook, exit `2` tells Claude Code to refuse to end the turn and feed that
   message back to the agent as an instruction: verify these with a tool call, or rewrite them with
   hedge language, and do not just repeat them. A `stop_hook_active` guard prevents an infinite loop:
   if the hook already blocked once this turn, the next attempt is allowed through.

## Install

1. Copy the script into your Claude Code scripts directory:

   ```bash
   mkdir -p ~/.claude/scripts
   cp fact_checker.py ~/.claude/scripts/fact_checker.py
   ```

2. Register it as a `Stop` hook in `~/.claude/settings.json`. If you have no hooks yet, copy
   `settings.example.json` into place. If you already have a `settings.json`, merge in just the
   `Stop` entry:

   ```json
   {
     "hooks": {
       "Stop": [
         {
           "matcher": "",
           "hooks": [
             { "type": "command", "command": "python3 ~/.claude/scripts/fact_checker.py" }
           ]
         }
       ]
     }
   }
   ```

   You can add the fact-checker alongside other `Stop` hooks. Just include it as another entry in the
   `hooks` array.

3. Start a new Claude Code session (hooks load at session start). That's it. There are no
   dependencies beyond Python 3, which Claude Code already requires.

## Configuration

Everything you'd tune lives at the top of `fact_checker.py`:

- **`CLAIM_PATTERNS`** — the regexes that define what counts as a claim. Add patterns for your own
  domain, or remove categories you don't care about. The categories shipped here are tuned to a
  software workflow (git, files, code, system state). If you use Claude Code for non-coding work, this
  is the section to rewrite.
- **`VERIFICATION_TOOLS`** — the map from each claim category to the tool calls that satisfy it. If
  you add a claim category, add its accepted verification tools here too.
- **`HEDGE_PHRASES`** — language that marks a claim as appropriately uncertain, so it passes.
- **`should_skip`** — the rule for which responses are exempt (currently: very short, or mostly
  questions).

### Optional: ignore claims inside code or quotes

Because matching is regex-based, the hook will flag claim-shaped text even when it appears inside
backticks, quotes, or a fenced code block, for example when you're documenting the hook itself or
quoting someone. If that bothers you, strip those spans from the message before scanning in `main()`
(remove fenced code blocks, inline backtick spans, and quoted strings, then run the patterns over
what's left). Genuine assertions almost never live inside backticks, so this removes a common false
positive without weakening real enforcement.

## Requirements and limitations

- Requires Claude Code and Python 3.
- It is a **heuristic**. Being regex-based, it will produce occasional false positives (flagging a
  claim that was fine) and false negatives (missing a novel phrasing). Tune the patterns to taste.
- It only inspects tool calls made in the **current turn** (since the last user message).
- It depends on the shape of Claude Code's JSONL transcript. If a future Claude Code version changes
  that format, the transcript parser may need updating.

## License

MIT. See `LICENSE`.
