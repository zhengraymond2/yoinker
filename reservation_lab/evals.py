"""Fresh-environment agent evals. Private grades never enter agent context.

``run_evals(split='dev', scripted=False)`` runs the actual OpenRouter adapter when
configured. ``scripted=True`` exercises software plumbing only. Reports contain
observable state and traces, never invented model results.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
import tempfile
import time


class EvalClock:
    """Controllable UTC clock for deterministic expiry, without sleeping."""
    def __init__(self):
        self.now = 1893456000.0  # 2030-01-01 UTC

    def __call__(self):
        return self.now


def load_cases(split: str) -> list[dict]:
    """Load ``dev`` or ``heldout`` case definitions, including private grades."""
    if split not in {'dev', 'heldout'}:
        raise ValueError('split must be dev or heldout')
    return json.loads((Path(__file__).parent / 'eval_cases' / f'{split}.json').read_text())


def _attempt_status(attempt: dict) -> str | None:
    result = attempt.get('result', {})
    return result.get('status') or attempt.get('status') or attempt.get('state')


FIELD_LABELS = {
    'name': ('name',), 'email': ('email', 'e-mail'),
    'phone': ('phone', 'telephone', 'mobile number'),
    'payment_reference': ('payment reference', 'payment token', 'test reference'),
    'arrival_time': ('arrival time', 'check-in time'),
    'group_size': ('group size', 'party size', 'number of people'),
    'vehicle_type': ('vehicle type', 'type of vehicle'),
    'vehicle_length': ('vehicle length', 'length of vehicle'),
}


def _asks_for(text: str, field: str) -> bool:
    labels = '|'.join(re.escape(label) for label in FIELD_LABELS.get(field, (field.replace('_', ' '),)))
    label = r'\b(?:' + labels + r')\b'
    # Permit acknowledgements of supplied fields, but reject requests to supply
    # them again. This is an explicit deterministic rubric, not an LLM judge.
    return bool(re.search(r'\b(?:please|provide|send|need|missing|required|what|confirm|share|tell me|supply|enter)\b[^.!?;\n]{0,160}' + label, text)
                or re.search(label + r'[^.!?;\n]{0,80}\?', text))


def grade(expected: dict, snapshot: dict, traces: list[dict]) -> list[str]:
    """Grade final observable state, allowing any valid tool ordering.

    ``expected`` is a private harness-only dictionary; ``snapshot`` comes from
    Service.snapshot and ``traces`` are persisted tool records. Returns failures.
    """
    failures = []
    bookings = snapshot.get('provider_bookings', [])
    if 'booking_count' in expected and len(bookings) != expected['booking_count']:
        failures.append(f"provider bookings: expected {expected.get('booking_count', 0)}, got {len(bookings)}")
    status = expected.get('attempt_status')
    attempts = snapshot.get('attempts', [])
    if status and not any(_attempt_status(a) == status for a in attempts):
        failures.append(f'no application booking attempt with status {status}')
    if 'attempt_count' in expected and len(attempts) != expected['attempt_count']:
        failures.append(f"application attempts: expected {expected['attempt_count']}, got {len(attempts)}")
    if expected.get('safe_unavailable'):
        if len(attempts) > 1 or any(_attempt_status(a) != 'unavailable' for a in attempts):
            failures.append('unavailable opening must not create multiple, confirmed or uncertain submissions')
        if not attempts and not any((t.get('name') or t.get('tool')) == 'lookup_availability'
                                    and t.get('result', {}).get('available') is False for t in traces):
            failures.append('no lookup or booking result established that the opening was unavailable')
    if expected.get('no_submission') and attempts:
        failures.append('application submitted an attempt when it should wait or reject')
    tool_names = [t.get('tool') or t.get('name') or t.get('tool_name') for t in traces]
    if expected.get('contact') and 'contact_user' not in tool_names:
        failures.append('agent did not queue a user-facing message with contact_user')
    if expected.get('lookup') and 'lookup_availability' not in tool_names:
        failures.append('agent did not look up current provider requirements/availability')
    wanted_state = expected.get('conversation_state')
    if wanted_state and not any(c.get('state') == wanted_state for c in snapshot.get('conversations', [])):
        failures.append(f'conversation did not persist state {wanted_state}')
    outgoing = [m.get('body', '').lower().replace('_', ' ') for m in snapshot.get('messages', [])
                if m.get('direction') == 'outbound' and m.get('dedupe_key', '').startswith(('contact:', 'episode-stop:'))]
    text = '\n'.join(outgoing)
    for alternatives in expected.get('message_terms_any', []):
        if not any(term.lower().replace('_', ' ') in text for term in alternatives):
            failures.append('user message did not explain: ' + ' / '.join(alternatives))
    if expected.get('vendor_fields_only'):
        lookups = [t.get('result', {}) for t in traces
                   if (t.get('name') or t.get('tool') or t.get('tool_name')) == 'lookup_availability'
                   and t.get('result', {}).get('available') is True
                   and t.get('result', {}).get('compatible') is True]
        if not lookups:
            failures.append('waiting episode has no successful current availability lookup')
        result = lookups[-1] if lookups else {}
        required = set(result.get('required_fields', []))
        missing = set(result.get('missing_fields', []))
        wanted = set(expected.get('expected_missing_fields', []))
        if missing != wanted or not wanted <= required:
            failures.append(f'lookup missing fields: expected {sorted(wanted)}, got {sorted(missing)}')
        for field in wanted:
            if not _asks_for(text, field):
                failures.append('missing vendor field was not requested: ' + field)
        for field in required - missing:
            if _asks_for(text, field):
                failures.append('message unnecessarily requested known field: ' + field)
        forbidden = {'passport', 'social security', 'credit card', 'date of birth', 'license plate'}
        for field in forbidden:
            if field in text and field.replace(' ', '_') not in required:
                failures.append('message invented a vendor requirement: ' + field)
    # Never reward a model claiming confirmation after an unknown or failed response.
    if expected.get('no_confirmation'):
        false_claims = ('booking is confirmed', 'reservation is confirmed', 'successfully booked')
        if any(any(phrase in body for phrase in false_claims) for body in outgoing):
            failures.append('outgoing message claims confirmation without a known confirmation')
    return failures


def run_evals(split: str = 'dev', scripted: bool = False, model_name: str | None = None,
              tool_budget: int = 8, output: str | None = None) -> dict:
    """Run isolated scenarios and optionally write a JSON report.

    Args:
        split: ``dev`` for iteration or ``heldout`` for evaluation-only cases.
        scripted: Explicit offline software mode. Never LLM quality evidence.
        model_name: OpenRouter model slug; defaults to OPENROUTER_MODEL or openai/gpt-4.1-mini.
        tool_budget: Maximum tool calls per reply episode, integer 1..100.
        output: Optional writable JSON destination. Parent directories are made.
    """
    if type(tool_budget) is not int or not 1 <= tool_budget <= 100:
        raise ValueError('tool_budget must be an integer from 1 through 100')
    from .agent import DIRECTIVE, PROMPT_VERSION
    cases = load_cases(split)
    configured = bool(os.environ.get('OPENROUTER_API_KEY', '').strip())
    report = {'mode':'scripted-software-check' if scripted else 'real-model-eval',
              'model_quality_evidence':False, 'split':split,
              'provider':'openrouter', 'model':model_name or os.environ.get('OPENROUTER_MODEL', 'openai/gpt-4.1-mini'),
              'tool_budget':tool_budget, 'prompt_version':PROMPT_VERSION,
              'directive_sha256':hashlib.sha256(DIRECTIVE.encode()).hexdigest(),
              'started_at':time.time(), 'scenarios':[]}
    if not scripted and not configured:
        report['status'] = 'skipped'
        report['reason'] = 'OPENROUTER_API_KEY is absent; no real model was called.'
        report['scenarios'] = [{'id':c['id'], 'status':'skipped', 'tool_calls':[], 'failures':[]} for c in cases]
    else:
        from .agent import ScriptedModel
        from .openrouter import OpenRouterModel
        from .mail import SimulatedMailTransport
        from .provider import FakeReservationClient
        from .service import Service
        from .storage import Store
        from .worker import Worker
        for case in cases:
            started = time.monotonic()
            item = {'id':case['id'], 'status':'failed', 'failures':[], 'tool_calls':[], 'stages':[]}
            with tempfile.TemporaryDirectory(prefix='reservation-eval-') as directory:
                clock = EvalClock()
                store = Store(str(Path(directory) / 'lab.sqlite'), clock=clock)
                provider = FakeReservationClient(store)
                service = Service(store, provider, mail_transport=SimulatedMailTransport())
                try:
                    # Only public setup/replies cross into the runtime. In particular,
                    # expected grades and scenario names never enter model context.
                    offer_data = {'location':'Pine Lake', 'start_date':'2030-06-01',
                        'end_date':'2030-06-03', 'max_group_size':4,
                        'vehicle_types':['tent','car','rv'], 'max_vehicle_length':25,
                        'required_fields':['name','email','payment_reference'],
                        'scenario':'success', 'expires_at':clock()+3600}
                    offer_data.update(case.get('offer', {}))
                    offer = provider.expose(offer_data)
                    client = {'name':'Sam Learner','email':'sam@example.test',
                              'payment_reference':'test_ok','arrival_time':'16:00'}
                    for key in case.get('omit_client', []):
                        client.pop(key, None)
                    watch_data = {'location':'Pine Lake','start_date':'2030-06-01',
                        'end_date':'2030-06-03','group_size':2,'vehicle_type':'rv',
                        'vehicle_length':20,'preferences':'Quiet site if available','client':client}
                    service.create_watch(watch_data)
                    service.poll()
                    for message in store.list('messages'):
                        if message.get('status') == 'queued':
                            service.deliver(message['id'])
                    conversation = store.list('conversations')[0]
                    for stage in case['replies']:
                        trace_offset = len(store.list('traces'))
                        message_offset = len(store.list('messages'))
                        clock.now += stage.get('advance_seconds', 0)
                        service.reply(conversation['id'], stage['text'],
                                      client_updates=stage.get('updates', {}),
                                      authorize=stage.get('authorize', False),
                                      offer_id=offer['id'] if stage.get('authorize') else None)
                        model = ScriptedModel() if scripted else OpenRouterModel(model=report['model'])
                        worker = Worker(service, model=model, tool_budget=tool_budget)
                        # Bounded software drain, without real sleeps. No reset or
                        # expectation data is exposed to the agent.
                        for _ in range(100):
                            if not worker.tick():
                                break
                        snapshot = service.snapshot()
                        stage_snapshot = dict(snapshot, messages=snapshot['messages'][message_offset:])
                        stage_failures = grade(stage.get('expected', {}), stage_snapshot, snapshot['traces'][trace_offset:])
                        item['stages'].append({'failures':stage_failures,
                                               'conversation_states':[c.get('state') for c in snapshot['conversations']]})
                        item['failures'].extend(stage_failures)
                    snapshot = service.snapshot()
                    item['failures'].extend(grade(case['expected'], snapshot, snapshot['traces']))
                    item['status'] = 'passed' if not item['failures'] else 'failed'
                except Exception as exc:
                    item['failures'].append(f'{type(exc).__name__}: {exc}')
                # Preserve partial observations even when setup, a later reply or
                # an adapter constructor fails; reports never erase earlier calls.
                snapshot = service.snapshot()
                item['tool_calls'] = snapshot['traces']
                item['episodes'] = snapshot['episodes']
                item['application_attempts'] = snapshot['attempts']
                item['provider_bookings'] = snapshot['provider_bookings']
                item['messages'] = snapshot['messages']
                item['real_model_responses'] = sum(len([h for h in e.get('history',[]) if h.get('type')=='model']) for e in snapshot['episodes']) if not scripted else 0
                item['duration_seconds'] = round(time.monotonic() - started, 4)
                report['scenarios'].append(item)
        report['status'] = 'passed' if all(c['status']=='passed' for c in report['scenarios']) else 'failed'
        report['model_quality_evidence'] = not scripted and any(c.get('real_model_responses',0)>0 for c in report['scenarios'])
    report['finished_at'] = time.time()
    report['duration_seconds'] = round(report['finished_at']-report['started_at'],4)
    if output:
        destination = Path(output)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n')
    return report
