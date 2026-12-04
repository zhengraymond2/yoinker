"""Bounded reservation agent and an explicit offline software-test driver.

The model proposes actions. This module, not the model, enforces ownership,
current-client validation, explicit authorization, budgets and durable submissions.
"""
from __future__ import annotations

import time

from .domain import clean_text, validate_client
from .service import Service, new_id, PROCESSING_OUTCOMES
from .prompting import DIRECTIVE, PROMPT_VERSION
from .validators import user_details_message


CLIENT_PROPERTIES = {
    'address': {'type':['string','null']},
    'name': {'type':['string','null']}, 'email': {'type':['string','null']},
    'phone': {'type':['string','null']}, 'group_size': {'type':['integer','null']},
    'vehicle_type': {'type':['string','null'], 'enum':['tent','car','rv',None]},
    'vehicle_length': {'type':['integer','null']}, 'payment_reference': {'type':['string','null']},
    'arrival_time': {'type':['string','null']},
}
CLIENT_SCHEMA = {'type':'object','properties':CLIENT_PROPERTIES,'required':list(CLIENT_PROPERTIES),'additionalProperties':False}
TOOL_SCHEMAS = [
    {'type':'function', 'name':'validate_user_details', 'description':'Check this watch owner\'s registered name, email and saved payment method. Pass the user_id from runtime context. Missing fields require a profile-completion email through contact_user before booking.', 'strict':True,
     'parameters':{'type':'object','properties':{'user_id':{'type':'string'}},'required':['user_id'],'additionalProperties':False}},
    {'type':'function', 'name':'lookup_availability', 'description':'Revalidate the selected reservation with all currently known client details. Returns vendor-supplied requirements and compatibility. Unknown values should be null.', 'strict':True,
     'parameters':{'type':'object','properties':{'offer_id':{'type':'string'},'client':CLIENT_SCHEMA},'required':['offer_id','client'],'additionalProperties':False}},
    {'type':'function', 'name':'contact_user', 'description':'Queue a customer email in this conversation and end this episode. Ask for vendor-returned missing fields or explain a stopping outcome.', 'strict':True,
     'parameters':{'type':'object','properties':{'message':{'type':'string'}},'required':['message'],'additionalProperties':False}},
    {'type':'function', 'name':'make_booking', 'description':'Submit the selected authorized reservation. Application revalidates current details. Never repeat an uncertain submission.', 'strict':True,
     'parameters':{'type':'object','properties':{'offer_id':{'type':'string'},'authorization':{'type':'object','properties':{'message_id':{'type':'string'},'client_version':{'type':'integer','minimum':1},'quote':{'type':'string'}},'required':['message_id','client_version','quote'],'additionalProperties':False}},'required':['offer_id','authorization'],'additionalProperties':False}},
]


class ScriptedModel:
    """Deterministic offline software-test driver; never evidence of LLM quality."""
    configuration = {'kind':'scripted_offline','model':'scripted','prompt_version':PROMPT_VERSION}

    def __init__(self, *, authorize=False, client_updates=None):
        """Inject a fixture decision; this driver never interprets email language.

        ``authorize`` is a software fixture boolean, not runtime consent state.
        ``client_updates`` supplies simulated model extraction for this episode.
        Neither value is included in real-model context or evaluation prompts.
        """
        self.authorize=authorize
        self.client_updates=client_updates or {}

    def respond(self, context: dict, history: list[dict], tools: list[dict]) -> dict:
        """Execute an explicit test decision against public provider results."""
        results = [entry for entry in history if entry.get('type') == 'tool']
        last = results[-1] if results else None
        if last is None:
            call = (('validate_user_details', {'user_id':context['user_id']}) if context.get('user_id') else
                    ('lookup_availability', {'offer_id':context['offer']['id'],'client':dict(context['client'],**self.client_updates)}))
        elif last['name'] == 'validate_user_details' or last['result'].get('profile_path'):
            known = ('Your reservation is already confirmed.' if context['watch_state']=='confirmed' else
                     'The reservation outcome is uncertain. A reservation may exist; I will not submit again.')
            if context['read_only']:
                message = known
                if not last['result'].get('valid'):
                    message += ' For future reservations: '+user_details_message(last['result'])
                call = ('contact_user', {'message':message})
            elif not last['result'].get('valid'):
                call = ('contact_user', {'message':user_details_message(last['result'])})
            else:
                call = ('lookup_availability', {'offer_id':context['offer']['id'],'client':dict(context['client'],**self.client_updates)})
        elif last['name'] == 'lookup_availability':
            result = last['result']
            if not result.get('available'):
                call = ('contact_user', {'message':'This opening is unavailable. No booking was submitted.'})
            elif not result.get('compatible'):
                call = ('contact_user', {'message':'The current group or vehicle is incompatible with this opening. No booking was submitted.'})
            elif result.get('missing_fields'):
                call = ('contact_user', {'message':'Please provide your '+', '.join(field.replace('_',' ') for field in result['missing_fields'])+'.'})
            elif not self.authorize:
                call = ('contact_user', {'message':'Please confirm whether you would like me to book this reservation with your current details.'})
            else:
                call = ('make_booking', {'offer_id':context['offer']['id'],'authorization':{'message_id':context['latest_email']['id'],'client_version':context['client_version'],'quote':context['latest_email']['body']}})
        else:
            call = ('contact_user', {'message':'I have stopped. Please review the booking status before taking another action.'})
        return {'calls':[{'id':new_id(),'name':call[0],'arguments':call[1]}], 'text':'', 'usage':None}


class Agent:
    """Run durable, bounded episodes with four application tools.

    ``tool_budget`` is an integer 1..100 counting every proposed call, including
    invalid calls. A duplicate ``event_id`` reuses its persisted episode/budget.
    Explicit Service.resume starts a new event/budget after recoverable stops.
    """

    def __init__(self, store, provider, model, tool_budget=8):
        if isinstance(tool_budget,bool) or not isinstance(tool_budget,int) or not 1 <= tool_budget <= 100:
            raise ValueError('tool_budget must be an integer from 1 through 100')
        self.store, self.provider, self.model, self.tool_budget = store, provider, model, tool_budget
        self.service = Service(store, provider)

    def _context(self, conversation, episode):
        client = self.store.get('clients', conversation['client_id'])
        offer = self.store.get('offers', conversation['offer_id'])
        watch = self.store.get('watches', conversation['watch_id'])
        public_watch = {key:watch[key] for key in ('location','start_date','end_date','group_size',
                        'vehicle_type','vehicle_length','preferences') if key in watch}
        messages=[{key:m[key] for key in ('id','direction','body','status','sender','created_at',
                    'email_message_id','in_reply_to','references','booking_eligible','read_only','subject','to') if key in m}
                  for m in self.store.list('messages') if m['conversation_id']==conversation['id']]
        latest=next((m for m in messages if m['id']==conversation.get('latest_inbound_id')),None)
        return {'episode_id':episode['id'],'user_id':watch.get('user_id'),'offer':offer,'watch':public_watch,'client':client['details'],
                'client_version':client['version'],'conversation_state':conversation['state'],
                'inbound_revision':conversation.get('inbound_revision',0),
                'latest_email':latest,'messages':messages,
                'read_only':bool(latest and latest.get('read_only')) or watch['state'] in {'confirmed','outcome_unknown','booking'},
                'watch_state':watch['state'],
                'booking_attempts':[a for a in self.store.list('attempts') if a.get('watch_id')==watch['id'] or a['conversation_id']==conversation['id']]}

    def _save(self, episode):
        episode['updated_at'] = self.store.clock()
        self.store.put('episodes', episode)

    def _log_processed(self, episode, conn):
        if not episode.get('message_id'): return
        outcome=PROCESSING_OUTCOMES.get(episode['state'],episode['state'].replace('_',' '))
        self.store.log('email_processing_completed','Finished processing incoming email reply; '+outcome,
            {'message_id':episode['message_id'],'conversation_id':episode['conversation_id'],
             'episode_id':episode['id'],'event_id':episode['event_id'],'state':episode['state']},
            conn=conn,key='email-processed:'+episode['id'])

    def _stop(self, episode, state, message=None, preserve_conversation=False):
        with self.store.transaction() as conn:
            conversation = self.store.get('conversations', episode['conversation_id'], conn)
            watch = self.store.get('watches', conversation['watch_id'], conn)
            if watch['state'] == 'deleted':
                state, message, preserve_conversation = 'watch_deleted', None, False
            if watch['state'] in {'confirmed','outcome_unknown','booking'} and state in {
                    'model_error','model_unconfigured','stopped','budget_exhausted','failed','superseded'}:
                preserve_conversation=True
                prior=next((a for a in self.store.list('attempts',conn)
                    if (a.get('watch_id')==watch['id'] or a['conversation_id']==conversation['id'])
                    and a['status'] in {'confirmed','submitted','outcome_unknown'}),None)
                other=bool(prior and prior['offer_id']!=conversation['offer_id'])
                if prior:
                    episode['related_booking']=self._attempt_reference(prior)
                    conversation['related_booking']=episode['related_booking']
                known=('A different reservation for these dates is already confirmed. No additional booking has been made.'
                       if other and watch['state']=='confirmed' else
                       'A different reservation request for these dates has an uncertain outcome. A reservation may exist; no new submission will be made.'
                       if other else
                       'This reservation is already confirmed. No additional booking has been made.'
                       if watch['state']=='confirmed' else
                       'The existing reservation outcome is uncertain. A reservation may exist; no new submission will be made.')
                conversation['state']='closed_other_offer' if other else 'confirmed' if watch['state']=='confirmed' else 'outcome_unknown'
                self.store.put('conversations',conversation,conn)
                prefix=('I received your newer message and will review it first. ' if state=='superseded' else
                        'I could not process your follow-up right now. ')
                message=prefix+known
            if not preserve_conversation:
                conversation['state'] = state
                if episode.get('related_booking'):
                    conversation['related_booking'] = episode['related_booking']
                self.store.put('conversations', conversation, conn)
            if state in {'confirmed', 'outcome_unknown'}:
                watch['state'] = state
                self.store.put('watches', watch, conn)
            episode.update(state=state, ended_at=self.store.clock())
            self.store.put('episodes', episode, conn)
            self._log_processed(episode,conn)
            if message:
                self.service._queue_message(conn, conversation['id'], message, 'episode-stop:'+episode['id'])
        return episode

    def run(self, conversation_id: str, event_id: str) -> dict:
        """Process one durable reply/resume event, returning persisted episode state.

        IDs must identify the same stored conversation/event. Model errors are
        visible recoverable stops. Confirmed or uncertain attempts cannot submit
        again, including after a crash between provider success and app commit.
        """
        conversation_id = clean_text(conversation_id, 'conversation_id', 128)
        event_id = clean_text(event_id, 'event_id', 128)
        event = next((e for e in self.store.events() if e['id']==event_id), None)
        if not event or event.get('kind') != 'agent_episode' or event['payload'].get('conversation_id') != conversation_id:
            raise ValueError('Event does not belong to this conversation')
        with self.store.transaction() as conn:
            conversation = self.store.get('conversations', conversation_id, conn)
            if not conversation:
                raise ValueError('Unknown conversation')
            # Recover submission uncertainty before terminal/deleted early exits:
            # a watch tombstone must not leave a crashed submission in flight forever.
            attempts = [a for a in self.store.list('attempts', conn)
                        if a.get('watch_id')==conversation['watch_id'] or a['conversation_id']==conversation_id]
            for attempt in attempts:
                if attempt['status'] != 'submitted':
                    continue
                attempt.update(status='outcome_unknown', reason_code='interrupted_submission')
                self.store.put('attempts', attempt, conn)
                watch = self.store.get('watches', conversation['watch_id'], conn)
                if watch['state'] != 'deleted':
                    watch['state'] = 'outcome_unknown'
                    self.store.put('watches', watch, conn)
                self.store.log('booking_outcome_unknown', 'Booking outcome is unknown after an interrupted submission',
                    {'attempt_id':attempt['id'], 'watch_id':conversation['watch_id'],
                     'offer_id':attempt['offer_id'], 'reason_code':'interrupted_submission'},
                    conn=conn, key='booking-outcome:'+attempt['id'])
            episode = next((e for e in self.store.list('episodes', conn) if e['event_id']==event_id), None)
            if episode and episode['state'] != 'running':
                return episode
            recovered = episode is not None
            if episode is None:
                episode = {'id':new_id(), 'conversation_id':conversation_id,'event_id':event_id,
                           'state':'running','tool_calls':0,'budget':self.tool_budget,'history':[],
                           'message_id':event['payload'].get('message_id') or conversation.get('latest_inbound_id'),
                           'started_at':self.store.clock(),'usage':[],
                           'configuration':getattr(self.model,'configuration',{'kind':'unconfigured'}),
                           'prompt_version':PROMPT_VERSION}
                self.store.put('episodes', episode, conn)
            if episode.get('message_id'):
                self.store.log('email_processing_started','Started processing incoming email reply',
                    {'message_id':episode['message_id'],'conversation_id':conversation_id,
                     'episode_id':episode['id'],'event_id':event_id},conn=conn,key='email-processing:'+episode['id'])
        if self.store.get('watches', conversation['watch_id'])['state'] == 'deleted':
            return self._stop(episode, 'watch_deleted')
        if episode.get('message_id') and conversation.get('latest_inbound_id')!=episode['message_id']:
            return self._stop(episode,'superseded',preserve_conversation=True)
        if recovered:
            completed = {e.get('call_id') for e in episode['history'] if e.get('type') == 'tool'}
            pending = [c for e in episode['history'] if e.get('type') == 'model'
                       for c in e.get('calls', []) if c.get('id') not in completed]
            if pending:
                return self._stop(episode,'stopped','Your request was interrupted. No booking has been made; I will wait before taking any further action.')
        if self.model is None:
            return self._stop(episode,'model_unconfigured','Your request is on hold, and no reservation has been made. Please try again later.')
        while episode['tool_calls'] < episode['budget']:
            conversation = self.store.get('conversations', conversation_id)
            if self.store.get('watches', conversation['watch_id'])['state'] == 'deleted':
                return self._stop(episode, 'watch_deleted')
            if episode.get('message_id') and conversation.get('latest_inbound_id')!=episode['message_id']:
                return self._stop(episode,'superseded',preserve_conversation=True)
            context = self._context(conversation, episode)
            started = time.monotonic()
            try:
                response = self.model.respond(context, episode['history'], TOOL_SCHEMAS)
                if not isinstance(response, dict) or not isinstance(response.get('calls', []), list):
                    raise ValueError('Model returned invalid response')
            except Exception as exc:
                episode['error'] = str(exc)[:1000]
                episode['model_seconds'] = episode.get('model_seconds',0)+(time.monotonic()-started)
                return self._stop(episode,'model_error','I could not process your request right now. No reservation has been made. Please try again later.')
            episode['model_seconds'] = episode.get('model_seconds',0)+(time.monotonic()-started)
            if response.get('usage') is not None:
                episode['usage'].append(response['usage'])
            episode['history'].append({'type':'model','output':response.get('output',[]),
                                       'text':response.get('text',''),'calls':response.get('calls',[])})
            self._save(episode)
            if self.store.get('watches', conversation['watch_id'])['state'] == 'deleted':
                return self._stop(episode, 'watch_deleted')
            calls = response.get('calls',[])
            if not calls:
                return self._stop(episode,'stopped','I could not complete your request. No booking has been made.')
            for call in calls:
                if episode['tool_calls'] >= episode['budget']:
                    break
                episode['tool_calls'] += 1
                # Persist consumed budget before tool side effects.
                self._save(episode)
                before = time.monotonic()
                trace_id = new_id()
                name = call.get('name') if isinstance(call,dict) else None
                arguments = call.get('arguments') if isinstance(call,dict) else None
                self.store.put('traces', {'id':trace_id,'episode_id':episode['id'],
                    'conversation_id':conversation_id,'name':name,'arguments':arguments,
                    'result':{'status':'outcome_unknown','reason_code':'tool_execution_interrupted'},
                    'created_at':self.store.clock(),'seconds':None,'sequence':episode['tool_calls']})
                try:
                    result, stop_state = self._tool(name, arguments, context, episode,
                        {'trace_id':trace_id,'call_id':call.get('id',new_id()) if isinstance(call,dict) else new_id(),'started':before})
                except (ValueError, TypeError, KeyError) as exc:
                    result, stop_state = {'status':'failed','reason_code':'invalid_arguments','detail':str(exc)[:500]}, None
                except Exception as exc:
                    result, stop_state = {'status':'failed','reason_code':'tool_error','detail':str(exc)[:500]}, 'failed'
                committed = self.store.get('episodes',episode['id'])
                if committed.get('completed_contact_trace') == trace_id:
                    return committed
                trace = {'id':trace_id,'episode_id':episode['id'],'conversation_id':conversation_id,
                         'name':name,'arguments':arguments,'result':result,'created_at':self.store.clock(),
                         'seconds':time.monotonic()-before,'sequence':episode['tool_calls']}
                entry = {'type':'tool','call_id':call.get('id',new_id()) if isinstance(call,dict) else new_id(),
                         'name':name,'result':result}
                episode['history'].append(entry)
                with self.store.transaction() as conn:
                    self.store.put('traces',trace,conn)
                    self.store.put('episodes',episode,conn)
                if stop_state:
                    if stop_state == 'watch_deleted':
                        return self._stop(episode, stop_state)
                    if stop_state == 'superseded':
                        return self._stop(episode,stop_state,'I received your newer message before booking and will review it first. No booking has been made.',preserve_conversation=True)
                    if name == 'contact_user':
                        return self._stop(episode, stop_state)
                    return self._stop(episode,stop_state,self._outcome_message(result,conversation['offer_id']))
        return self._stop(episode,'budget_exhausted','Your request is paused before completion. I will wait before taking any further action.')

    def _attempt_reference(self, attempt):
        reference = {'attempt_id':attempt['id'],'offer_id':attempt['offer_id'],'status':attempt['status']}
        if attempt.get('result',{}).get('booking_id'):
            reference['booking_id'] = attempt['result']['booking_id']
        return reference

    def _outcome_message(self, result, selected_offer_id=None):
        status = result.get('status','failed')
        if result.get('reason_code')=='existing_attempt' and selected_offer_id and result.get('offer_id')!=selected_offer_id:
            if status=='confirmed':
                return 'A different reservation for these dates is already confirmed. No additional booking has been made.'
            return 'A different reservation request for these dates has an uncertain outcome. A reservation may exist, so I will not make another booking until it is checked.'
        if status == 'confirmed':
            return 'Your reservation is confirmed.'
        if status == 'outcome_unknown':
            return 'The reservation outcome is uncertain. A reservation may exist, so I will not try again until it is checked.'
        if status == 'unavailable':
            return 'This opening is no longer available. No booking has been made.'
        if status == 'payment_failed':
            return 'The payment was declined, so the reservation was not booked.'
        if status == 'needs_information':
            missing=result.get('missing_fields',[])
            return ('Please provide your '+', '.join(field.replace('_',' ') for field in missing)+'.') if missing else 'I need a few more details before I can book this reservation.'
        return 'I could not complete the reservation. No booking has been made.'

    def _tool(self, name, arguments, context, episode, execution=None):
        if not isinstance(arguments,dict):
            raise ValueError('Tool arguments must be an object')
        conversation = self.store.get('conversations',episode['conversation_id'])
        if self.store.get('watches',conversation['watch_id'])['state'] == 'deleted':
            return {'status':'failed','reason_code':'watch_deleted'}, 'watch_deleted'
        if conversation.get('inbound_revision',0) != context['inbound_revision']:
            return {'status':'needs_information','reason_code':'newer_reply'}, 'superseded'
        if name == 'validate_user_details':
            if set(arguments) != {'user_id'}:
                raise ValueError('validate_user_details requires only user_id')
            watch = self.store.get('watches',conversation['watch_id'])
            if not watch.get('user_id') or arguments['user_id'] != watch['user_id']:
                raise ValueError('Tool may only validate the selected watch owner')
            result = self.service.validate_user_details(arguments['user_id'])
            return result, None
        if name == 'contact_user':
            if set(arguments) != {'message'}:
                raise ValueError('contact_user requires only message')
            message = clean_text(arguments['message'],'message',5000)
            if not message:
                raise ValueError('message must not be empty')
            previous = next((e['result'] for e in reversed(episode['history']) if e.get('type')=='tool' and e.get('name')=='lookup_availability'), {})
            readiness = next((e['result'] for e in reversed(episode['history']) if e.get('type')=='tool' and e.get('result',{}).get('profile_path')), {})
            if not previous.get('available',True): state = 'unavailable'
            elif not previous.get('compatible',True): state = 'incompatible'
            elif previous.get('missing_fields') or readiness.get('missing_fields'): state = 'waiting_information'
            else: state = 'waiting_for_user'
            if context['watch_state'] in {'confirmed','outcome_unknown','booking'}:
                prior=next((a for a in context['booking_attempts'] if a['status'] in {'confirmed','submitted','outcome_unknown'}),None)
                if prior: episode['related_booking']=self._attempt_reference(prior)
                state=('closed_other_offer' if prior and prior['offer_id']!=conversation['offer_id'] else
                       'outcome_unknown' if context['watch_state']=='booking' else context['watch_state'])
            result = {'status':'queued','conversation_id':conversation['id'],'reason_code':'message_queued'}
            execution = execution or {'trace_id':new_id(),'call_id':new_id(),'started':time.monotonic()}
            with self.store.transaction() as conn:
                conversation = self.store.get('conversations',conversation['id'],conn)
                if self.store.get('watches',conversation['watch_id'],conn)['state'] == 'deleted':
                    return {'status':'failed','reason_code':'watch_deleted'}, 'watch_deleted'
                if conversation.get('inbound_revision',0) != context['inbound_revision']:
                    return {'status':'needs_information','reason_code':'newer_reply'}, 'superseded'
                self.service._queue_message(conn,conversation['id'],message,'contact:'+episode['id'])
                conversation = self.store.get('conversations',conversation['id'],conn)
                conversation['state'] = state
                if episode.get('related_booking'): conversation['related_booking']=episode['related_booking']
                self.store.put('conversations',conversation,conn)
                episode.update(state=state, ended_at=self.store.clock(),
                               completed_contact_trace=execution['trace_id'])
                episode['history'].append({'type':'tool','call_id':execution['call_id'],
                                           'name':name,'result':result})
                self.store.put('traces', {'id':execution['trace_id'],'episode_id':episode['id'],
                    'conversation_id':conversation['id'],'name':name,'arguments':arguments,
                    'result':result,'created_at':self.store.clock(),
                    'seconds':time.monotonic()-execution['started'],'sequence':episode['tool_calls']},conn)
                # Email, terminal state, tool evidence and history commit together.
                self.store.put('episodes',episode,conn)
                self._log_processed(episode,conn)
            return result, state
        if name not in {'lookup_availability','make_booking'}:
            raise ValueError('Unknown tool name')
        expected = {'offer_id','client'} if name=='lookup_availability' else {'offer_id','authorization'}
        if set(arguments) != expected:
            raise ValueError('Unexpected or missing tool arguments')
        offer_id = clean_text(arguments['offer_id'],'offer_id',128)
        if offer_id != conversation['offer_id']:
            raise ValueError('Tool may only access the selected offer')
        if name == 'lookup_availability':
            if not isinstance(arguments['client'],dict):
                raise ValueError('client must be an object')
            incoming = {k:v for k,v in arguments['client'].items() if v is not None}
            incoming = validate_client(incoming, partial=True)
            if context['read_only'] and dict(context['client'],**incoming)!=context['client']:
                return {'status':'failed','reason_code':'read_only_reply','detail':'Booking state is read-only; do not change client details.'}, None
            with self.store.transaction() as conn:
                conversation = self.store.get('conversations',conversation['id'],conn)
                if self.store.get('watches',conversation['watch_id'],conn)['state'] == 'deleted':
                    return {'status':'failed','reason_code':'watch_deleted'}, 'watch_deleted'
                if conversation.get('inbound_revision',0) != context['inbound_revision']:
                    return {'status':'needs_information','reason_code':'newer_reply'}, 'superseded'
                client = self.store.get('clients',conversation['client_id'],conn)
                if client['version'] != context['client_version']:
                    return {'status':'failed','reason_code':'client_changed','available':False,'compatible':False,'missing_fields':[]}, None
                details = dict(client['details'], **incoming)
                if details != client['details']:
                    client.update(details=details,version=client['version']+1)
                    self.store.put('clients',client,conn)
            result = self.provider.lookup_availability(offer_id,client['details'])
            result['client_version'] = client['version']
            episode['validated'] = {'offer_id':offer_id,'client_version':client['version']}
            return result, None
        return self._book(conversation,context,episode,arguments['authorization'])

    def _book(self, conversation, context, episode, authorization):
        with self.store.transaction() as conn:
            client = self.store.get('clients',conversation['client_id'],conn)
            conversation = self.store.get('conversations',conversation['id'],conn)
            watch = self.store.get('watches',conversation['watch_id'],conn)
            if watch['state'] == 'deleted':
                return {'status':'failed','reason_code':'watch_deleted'}, 'watch_deleted'
            if conversation.get('inbound_revision',0) != context['inbound_revision']:
                return {'status':'needs_information','reason_code':'newer_reply'}, 'superseded'
            attempts = [a for a in self.store.list('attempts',conn)
                        if a.get('watch_id')==conversation['watch_id'] or a['conversation_id']==conversation['id']]
            terminal=next((a for a in attempts if a['status'] in {'confirmed','submitted','outcome_unknown'}),None)
            if terminal:
                status='outcome_unknown' if terminal['status']=='submitted' else terminal['status']
                episode['related_booking']=self._attempt_reference(terminal)
                state='closed_other_offer' if terminal['offer_id']!=conversation['offer_id'] else status
                return dict(terminal.get('result',{}),offer_id=terminal['offer_id'],status=status,reason_code='existing_attempt'),state
            if watch.get('user_id'):
                readiness = self.service.validate_user_details(watch['user_id'], conn)
                if not readiness['valid']:
                    return readiness, None
            if not isinstance(authorization,dict) or set(authorization)!={'message_id','client_version','quote'}:
                raise ValueError('authorization requires message_id, client_version and quote')
            if type(authorization['client_version']) is not int or authorization['client_version']<1:
                raise ValueError('authorization client_version must be a positive integer')
            message_id=clean_text(authorization['message_id'],'message_id',128)
            quote=clean_text(authorization['quote'],'quote',100000)
            message=self.store.get('messages',message_id,conn)
            if (not quote or not message or message['conversation_id']!=conversation['id']
                    or message.get('direction')!='inbound' or message_id!=conversation.get('latest_inbound_id')
                    or not context.get('latest_email') or context['latest_email']['id']!=message_id
                    or not message.get('booking_eligible') or message.get('read_only')
                    or quote not in message['body'] or authorization['client_version']!=client['version']):
                return {'status':'needs_information','reason_code':'authorization_evidence_invalid'}, None
            if context['client_version'] != client['version'] or episode.get('validated') != {'offer_id':conversation['offer_id'],'client_version':client['version']}:
                return {'status':'needs_information','reason_code':'fresh_lookup_required'}, None
            prior = next((a for a in attempts if a['conversation_id']==conversation['id'] and a['client_version']==client['version']),None)
            if prior:
                status = 'outcome_unknown' if prior['status']=='submitted' else prior['status']
                return dict(prior.get('result',{}),status=status,reason_code='existing_attempt'), status
            # Only one reservation per watch, even with multiple matching offers.
            if watch['state'] != 'active':
                return {'status':'failed','reason_code':'watch_not_active'}, 'failed'
            attempt = {'id':new_id(),'conversation_id':conversation['id'],'watch_id':watch['id'],
                       'offer_id':conversation['offer_id'],'client_version':client['version'],
                       'client':client['details'],'authorization':authorization,'status':'submitted','created_at':self.store.clock()}
            self.store.put('attempts',attempt,conn)
            # Freeze watch as soon as a potentially irreversible submission starts.
            watch['state'] = 'booking'
            self.store.put('watches',watch,conn)
            self.store.log('booking_attempted', 'Attempted booking',
                {'attempt_id':attempt['id'], 'watch_id':watch['id'],
                 'conversation_id':conversation['id'], 'offer_id':conversation['offer_id']},
                conn=conn, key='booking-attempted:'+attempt['id'])
        try:
            result = self.provider.make_booking(conversation['offer_id'], client['details'], attempt['id'])
            if result.get('status') not in {'confirmed','needs_information','unavailable','payment_failed','failed','outcome_unknown'}:
                result = {'status':'outcome_unknown','reason_code':'invalid_provider_response'}
        except Exception:
            result = {'status':'outcome_unknown','reason_code':'submission_response_unavailable'}
        with self.store.transaction() as conn:
            attempt.update(status=result['status'],result=result,reason_code=result.get('reason_code'),updated_at=self.store.clock())
            self.store.put('attempts',attempt,conn)
            watch = self.store.get('watches',conversation['watch_id'],conn)
            if watch['state'] != 'deleted':
                watch['state'] = 'confirmed' if result['status']=='confirmed' else 'outcome_unknown' if result['status']=='outcome_unknown' else 'active'
                self.store.put('watches',watch,conn)
            kind = ('booking_confirmed' if result['status']=='confirmed' else
                    'booking_outcome_unknown' if result['status']=='outcome_unknown' else 'booking_failed')
            message = ('Made booking (simulated provider)' if result['status']=='confirmed' else
                       'Booking outcome is unknown; confirmation requires reconciliation' if result['status']=='outcome_unknown' else
                       'Failed booking (simulated provider)')
            details = {'attempt_id':attempt['id'], 'watch_id':watch['id'],
                       'conversation_id':conversation['id'], 'offer_id':conversation['offer_id'],
                       'status':result['status'], 'reason_code':result.get('reason_code')}
            if result.get('booking_id'):
                details['booking_id'] = result['booking_id']
            self.store.log(kind, message, details, conn=conn, key='booking-outcome:'+attempt['id'])
        state = 'waiting_information' if result['status']=='needs_information' else result['status']
        return result, state
