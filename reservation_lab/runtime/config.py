"""Load local environment configuration without shell expansion."""
import os
from pathlib import Path
import re


def load_dotenv(path='.env'):
    """Load simple KEY=value assignments without evaluating or expanding values.

    Existing environment variables win. Matching single/double quotes are
    removed. Comments/blank lines are ignored. Files are limited to 64 KiB.
    Passwords belong in this ignored file or the process environment, not code.
    """
    source = Path(path)
    if not source.exists(): return
    if source.stat().st_size > 65536: raise ValueError('.env exceeds 65536 bytes')
    for number, line in enumerate(source.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith('#'): continue
        if line.startswith('export '): line = line[7:].lstrip()
        key, separator, value = line.partition('=')
        key, value = key.strip(), value.strip()
        if not separator or not re.fullmatch(r'[A-Z_][A-Z0-9_]*', key):
            raise ValueError(f'Invalid .env assignment on line {number}')
        if value[:1] in {'"', "'"}:
            if len(value)<2 or value[-1] != value[0]:
                raise ValueError(f'Unclosed .env quote on line {number}')
            value = value[1:-1]
        os.environ.setdefault(key, value)
