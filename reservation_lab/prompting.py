"""Compose checked-in prompt components without loading arbitrary file paths.

The default email episode needs the shared purpose, email workflow and all four
available tool contracts. Other application callers may explicitly choose only
the task/tool guides they expose. Composition is deterministic, making the
assembled system prompt hash meaningful in episode and evaluation records.
"""
from importlib.resources import files

PROMPT_VERSION = 'reservation-agent-v5-user-validation'
TOOL_GUIDES = ('validate_user_details', 'lookup_availability', 'contact_user', 'make_booking')
TASK_GUIDES = {'email': 'email.md'}


def prompt_paths(task='email', tools=TOOL_GUIDES) -> tuple[str, ...]:
    """Return packaged component names, with shared instructions exactly once.

    Args:
        task: ``'email'`` for email interpretation, or ``None`` for shared/tool
            guidance only. File paths and unknown names are rejected.
        tools: A list or tuple of unique available tool names. Order is retained;
            an empty selection is allowed. Strings, unknown names and duplicates
            raise ValueError. This selects documentation, not runtime permissions.
    """
    if task is not None and (not isinstance(task, str) or task not in TASK_GUIDES):
        raise ValueError('task must be email or None')
    if not isinstance(tools, (tuple, list)) or any(not isinstance(name, str) or name not in TOOL_GUIDES for name in tools):
        raise ValueError('tools must be a list or tuple of known tool names')
    if len(set(tools)) != len(tools):
        raise ValueError('tools must not contain duplicates')
    return ('primary.md',) + ((TASK_GUIDES[task],) if task else ()) + tuple('tools/'+name+'.md' for name in tools)


def compose_prompt(task='email', tools=TOOL_GUIDES) -> str:
    """Load the selected packaged Markdown guides as one system prompt.

    Inputs follow :func:`prompt_paths`. No caller-provided path is opened.
    Missing packaged resources raise their normal filesystem exception so a
    broken installation cannot silently run with incomplete instructions.
    """
    root = files('reservation_lab').joinpath('prompts')
    return '\n\n'.join(root.joinpath(path).read_text(encoding='utf-8').strip() for path in prompt_paths(task, tools)) + '\n'


DIRECTIVE = compose_prompt()
