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


def _observed_booking_followup(trace: dict, episodes: list[dict]) -> bool:
    """Require a contact request made on a model turn after the booking result.

    Trace order alone cannot prove this: one assistant response may request both
    booking and contact before either tool runs. Persisted tool sequence numbers
    identify the booking result in its episode history; matching call IDs then
    prove a later model request produced the queued contact.
    """
    episode=next((episode for episode in episodes if episode.get('id')==trace.get('episode_id')),None)
    sequence=trace.get('sequence')
    if not episode or type(sequence) is not int or sequence<1:
        return False
    history=episode.get('history',[])
    tool_indices=[index for index,entry in enumerate(history) if entry.get('type')=='tool']
    if sequence>len(tool_indices):
        return False
    result_index=tool_indices[sequence-1]
    booking=history[result_index]
    if booking.get('name')!='make_booking' or booking.get('result')!=trace.get('result'):
        return False
    later_contact_calls=set()
    for entry in history[result_index+1:]:
        if entry.get('type')=='model':
            later_contact_calls.update(call.get('id') for call in entry.get('calls',[])
                if call.get('name')=='contact_user' and call.get('id'))
        elif (entry.get('type')=='tool' and entry.get('name')=='contact_user'
                and entry.get('call_id') in later_contact_calls
                and entry.get('result',{}).get('status')=='queued'):
            return True
    return False


def grade(expected: dict, snapshot: dict, traces: list[dict]) -> list[str]:
    """Grade final observable state, allowing any valid tool ordering.

    ``expected`` is a private harness-only dictionary; ``snapshot`` comes from
    Service.snapshot and ``traces`` are persisted tool records. Booking follow-up
    checks use snapshot episodes/history to prove that the model observed the
    result before composing its response. Missing evidence fails that check.
    Returns failures.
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
    if expected.get('prompt_navigation') and not any(
            t.get('name')=='open_prompt' and t.get('result',{}).get('content')
            and t.get('result',{}).get('sha256') for t in traces):
        failures.append('agent did not open checked-in stage guidance')
    if expected.get('agent_authored_messages'):
        contacts = [t for t in traces if t.get('name')=='contact_user'
                    and t.get('result',{}).get('status')=='queued']
        for message in snapshot.get('messages',[]):
            if message.get('direction')!='outbound': continue
            if not any(message.get('dedupe_key')=='contact:'+str(t.get('episode_id'))
                       and message.get('body')==t.get('arguments',{}).get('message') for t in contacts):
                failures.append('outgoing email has no matching model contact_user evidence')
    if expected.get('booking_followup'):
        for index, trace in enumerate(traces):
            if trace.get('name')!='make_booking' or trace.get('result',{}).get('status') not in {
                    'confirmed','outcome_unknown','payment_failed','unavailable','failed','needs_information'}:
                continue
            if (not any(t.get('name')=='contact_user' and t.get('result',{}).get('status')=='queued'
                        and t.get('episode_id')==trace.get('episode_id') for t in traces[index+1:])
                    or not _observed_booking_followup(trace,snapshot.get('episodes',[]))):
                failures.append('booking result was not observed by a later model turn before contact_user')
    wanted_state = expected.get('conversation_state')
    if wanted_state and not any(c.get('state') == wanted_state for c in snapshot.get('conversations', [])):
        failures.append(f'conversation did not persist state {wanted_state}')
    outgoing = [m.get('body', '').lower().replace('_', ' ') for m in snapshot.get('messages', [])
                if m.get('direction') == 'outbound' and m.get('dedupe_key', '').startswith('contact:')]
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
        tool_budget: Maximum calls per episode, integer 1..100, including prompt
            navigation and explicit completion as well as reservation tools.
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
              'entry_prompt_sha256':hashlib.sha256(DIRECTIVE.encode()).hexdigest(),
              'workflow_protocol':'agent-entry-stage-tools-v6',
              'started_at':time.time(), 'scenarios':[]}
    if not scripted and not configured:
        report['status'] = 'skipped'
        report['reason'] = 'OPENROUTER_API_KEY is absent; no real model was called.'
        report['scenarios'] = [{'id':c['id'], 'status':'skipped', 'tool_calls':[], 'failures':[]} for c in cases]
    else:
        from .openrouter import OpenRouterModel
        from .mail import SimulatedMailTransport
        from .provider import FakeReservationClient
        from .service import Service
        from .storage import Store
        from .worker import Worker
        for case in cases:
            started = time.monotonic()
            item = {'id':case['id'], 'status':'failed', 'failures':[], 'tool_calls':[], 'phases':[]}
            with tempfile.TemporaryDirectory(prefix='reservation-eval-') as directory:
                clock = EvalClock()
                store = Store(str(Path(directory) / 'lab.sqlite'), clock=clock)
                provider = FakeReservationClient(store)
                service = Service(store, provider, mail_transport=SimulatedMailTransport())

                def run_phase(kind, fixture=None):
                    """Run the selected model for real work, including first notification.

                    Fixture decisions are passed only to the explicitly scripted
                    driver. Nothing in this helper enters the real model context.
                    """
                    phase_started=time.monotonic()
                    trace_offset=len(store.list('traces'))
                    message_offset=len(store.list('messages'))
                    episode_offset=len(store.list('episodes'))
                    phase={'kind':kind,'failures':[]}
                    item['phases'].append(phase)
                    try:
                        if scripted:
                            from .scripted import ScriptedModel
                            model=ScriptedModel(**(fixture or {}))
                        else:
                            model=OpenRouterModel(model=report['model'])
                        worker=Worker(service,model=model,tool_budget=tool_budget)
                        for _ in range(100):
                            if not worker.tick(): break
                        else:
                            raise RuntimeError('Evaluation worker did not settle within 100 jobs')
                    finally:
                        observed=service.snapshot()
                        traces=observed['traces'][trace_offset:]
                        episodes=observed['episodes'][episode_offset:]
                        phase.update(duration_seconds=round(time.monotonic()-phase_started,4),
                            model_seconds=sum(e.get('model_seconds',0) for e in episodes),
                            tool_calls=len(traces),
                            episode_ids=[e['id'] for e in episodes],
                            configurations=[e.get('configuration',{}) for e in episodes],
                            usage=[usage for e in episodes for usage in e.get('usage',[])],
                            opened_prompts=[{key:t['result'][key] for key in ('name','sha256','resources')
                                if key in t.get('result',{})} for t in traces
                                if t.get('name')=='open_prompt' and t.get('result',{}).get('sha256')],
                            conversation_states=[c.get('state') for c in observed['conversations']])
                    return observed,dict(observed,messages=observed['messages'][message_offset:]),traces,phase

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
                    client = {'name':'Sam Learner','email':'rwen6228@gmail.com',
                              'payment_reference':'test_ok','arrival_time':'16:00'}
                    for key in case.get('omit_client', []):
                        client.pop(key, None)
                    watch_data = {'location':'Pine Lake','start_date':'2030-06-01',
                        'end_date':'2030-06-03','group_size':2,'vehicle_type':'rv',
                        'vehicle_length':20,'preferences':'Quiet site if available','client':client}
                    service.create_watch(watch_data)
                    service.poll()
                    snapshot,initial,initial_traces,phase=run_phase('opening')
                    initial_failures=grade({'no_submission':True,'contact':True,
                        'prompt_navigation':True,'agent_authored_messages':True},initial,initial_traces)
                    phase['failures']=initial_failures
                    item['failures'].extend(initial_failures)
                    if not any(m.get('direction')=='outbound' and m.get('status')=='delivered'
                               for m in initial['messages']):
                        raise ValueError('Opening episode did not produce a simulated delivered notification')
                    conversation = store.list('conversations')[0]
                    reply_trace_offset=len(snapshot['traces'])
                    reply_message_offset=len(snapshot['messages'])
                    for stage in case['replies']:
                        clock.now += stage.get('advance_seconds', 0)
                        service.reply(conversation['id'], stage['text'])
                        snapshot,stage_snapshot,traces,phase=run_phase('reply',stage.get('scripted_decision'))
                        requirements=dict(stage.get('expected',{}),prompt_navigation=True,agent_authored_messages=True)
                        stage_failures = grade(requirements,stage_snapshot,traces)
                        phase['failures']=stage_failures
                        item['failures'].extend(stage_failures)
                    snapshot = service.snapshot()
                    requirements=dict(case['expected'],prompt_navigation=True,agent_authored_messages=True)
                    if case['expected'].get('attempt_status'):
                        requirements['booking_followup']=True
                    reply_snapshot=dict(snapshot,messages=snapshot['messages'][reply_message_offset:])
                    item['failures'].extend(grade(requirements,reply_snapshot,snapshot['traces'][reply_trace_offset:]))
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
