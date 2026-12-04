"""Load checked-in guidance selected by the model, without choosing its stage.

The initial system message contains only primary.md. The model requests a named
stage with open_prompt; ordinary code reads that allowlisted bundle. Tool results
retain the exact content, resource list and hash for replay and evaluation.
"""
import hashlib
from importlib.resources import files

PROMPT_VERSION = 'reservation-agent-v7-deferred-profile-validation'
STAGE_RESOURCES = {
    'watch': ('watch.md', 'tools/open_prompt.md', 'tools/validate_user_details.md',
              'tools/contact_user.md', 'tools/finish.md'),
    'email': ('email.md', 'tools/open_prompt.md', 'tools/validate_user_details.md',
              'tools/contact_user.md', 'tools/finish.md'),
    'reservation': ('reservation.md', 'tools/open_prompt.md',
                    'tools/lookup_availability.md', 'tools/make_booking.md'),
    'outcome': ('outcome.md', 'tools/open_prompt.md', 'tools/contact_user.md', 'tools/finish.md'),
    'recovery': ('recovery.md', 'tools/open_prompt.md', 'tools/contact_user.md', 'tools/finish.md'),
}
STAGE_NAMES = tuple(STAGE_RESOURCES)


def open_stage(name: str) -> dict:
    """Read one model-selected prompt bundle; do not infer a business stage.

    Args:
        name: Exact stage name: watch, email, reservation, outcome or recovery.
            Paths, extensions, unknown names and non-string values are rejected.

    Returns:
        Dictionary containing name, content (stage and relevant tool guides),
        sha256 (hex digest of UTF-8 content), and resources (ordered packaged
        Markdown paths). Loading neither executes tools nor changes workflow.
        Missing installation resources fail visibly instead of dropping rules.
    """
    if not isinstance(name, str) or name not in STAGE_RESOURCES:
        raise ValueError('name must be one of: '+', '.join(STAGE_NAMES))
    root = files('reservation_lab').joinpath('prompts')
    resources = STAGE_RESOURCES[name]
    content = '\n\n'.join(root.joinpath(path).read_text(encoding='utf-8').strip()
                           for path in resources) + '\n'
    return {'name': name, 'content': content,
            'sha256': hashlib.sha256(content.encode()).hexdigest(),
            'resources': list(resources)}


DIRECTIVE = files('reservation_lab').joinpath('prompts/primary.md').read_text(encoding='utf-8')
