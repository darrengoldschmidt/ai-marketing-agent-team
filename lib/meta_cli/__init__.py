"""
lib/meta_cli — Meta Ads CLI command construction helpers.

Pure offline. Stdlib-only. Builds canonical `meta ads ...` invocations from
action_type + payload tuples. Used by the Approval/Execution agent (#6) so the
CLI string is constructed in ONE place and any future CLI-syntax change lands
in one file.

The agent never invokes the CLI from this module. It only constructs the
command string. Shell invocation is the agent's responsibility — and is the
single chokepoint per D-004.

Public API:
    build_command(action_type, payload) -> str
    validate_command_naming(command, pattern) -> bool
"""

from .commands import build_command, validate_command_naming

__all__ = ["build_command", "validate_command_naming"]
