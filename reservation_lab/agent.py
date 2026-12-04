"""Bounded reservation runtime: models choose workflow and customer communication.

The model proposes actions. This module, not the model, enforces ownership,
current-client validation, explicit authorization, budgets and durable submissions.
"""
from __future__ import annotations

from copy import deepcopy
import time

from .domain import clean_text, validate_client
from .service import Service, new_id, PROCESSING_OUTCOMES
from .prompting import PROMPT_VERSION, open_stage


CLIENT_PROPERTIES = {
    'address': {'type':['string','null']},
    'name': {'type':['string','null']}, 'email': {'type':['string','null']},
    'phone': {'type':['string','null']}, 'group_size': {'type':['integer','null']},
    'vehicle_type': {'type':['string','null'], 'enum':['tent','car','rv',None]},
    'vehicle_length': {'type':['integer','null']}, 'payment_reference': {'type':['string','null']},
    'arrival_time': {'type':['string','null']},
}
OUTCOMES = ('waiting_for_opening','waiting_for_user','waiting_information','unavailable','incompatible','payment_failed',
            'failed','confirmed','outcome_unknown','closed_other_offer','stopped')

CLIENT_SCHEMA = {'type':'object','properties':CLIENT_PROPERTIES,'required':list(CLIENT_PROPERTIES),'additionalProperties':False}
TOOL_SCHEMAS = [
    {'type':'function', 'name':'validate_user_details', 'description':'After an opening is detected, return this watch owner\'s saved name, email and payment-method readiness, required fields and missing fields. Only the persisted watch owner may be checked.', 'strict':True,
     'parameters':{'type':'object','properties':{'user_id':{'type':'string'}},'required':['user_id'],'additionalProperties':False}},
    {'type':'function', 'name':'lookup_availability', 'description':'Revalidate the selected reservation with all currently known client details. Returns vendor-supplied requirements and compatibility. Unknown values should be null.', 'strict':True,
     'parameters':{'type':'object','properties':{'offer_id':{'type':'string'},'client':CLIENT_SCHEMA},'required':['offer_id','client'],'additionalProperties':False}},
    {'type':'function', 'name':'contact_user', 'description':'Queue the message you wrote in this conversation and finish with your explicit outcome. Do not invent provider confirmation.', 'strict':True,
     'parameters':{'type':'object','properties':{'message':{'type':'string'},'outcome':{'type':'string','enum':list(OUTCOMES),'description':'Choose waiting_information for missing required fields; waiting_for_user for permission or a choice after facts are complete; waiting_for_opening for an active watch without an opening. Other outcomes must reflect the observed facts.'}},'required':['message','outcome'],'additionalProperties':False}},
    {'type':'function', 'name':'make_booking',
     'description':'Submit the selected authorized reservation. Application revalidates current details. Never repeat an uncertain submission.',
     'strict':True,
     'parameters':{'type':'object','properties':{
         'offer_id':{'type':'string','description':'Selected opening identifier from context.offer.id. The requested stay remains the watch dates.'},
         'authorization':{'type':'object',
             'description':'Evidence of current customer permission for this opening and the current validated details. Interpret consent from the whole email; the application verifies provenance and freshness.',
             'properties':{
                 'message_id':{'type':'string','description':'Use the latest inbound local message ID from latest_email.id. This is not the transport header Message-ID or the offer ID.'},
                 'client_version':{'type':'integer','minimum':1,'description':'Use the current client_version returned by a fresh successful lookup_availability after applying all supplied changes. Revalidate whenever client details change.'},
                 'quote':{'type':'string','description':'Copy an exact contiguous substring of latest_email.body expressing the customer current permission. Include conditions and changed facts affecting that permission. Never paraphrase, invent text, omit qualifying conditions, or use old quoted or forwarded consent.'}},
             'required':['message_id','client_version','quote'],'additionalProperties':False}},
         'required':['offer_id','authorization'],'additionalProperties':False}},
    {'type':'function','name':'open_prompt','description':'Open checked-in guidance for the stage you select. Navigation consumes the same durable action budget as other calls.','strict':True,
     'parameters':{'type':'object','properties':{'name':{'type':'string','enum':['watch','email','reservation','outcome','recovery']}},'required':['name'],'additionalProperties':False}},
    {'type':'function','name':'finish','description':'Finish without sending an email. Choose an outcome and explain your reason from the observed facts.','strict':True,
     'parameters':{'type':'object','properties':{'outcome':{'type':'string','enum':list(OUTCOMES),'description':'Choose waiting_information for missing required fields; waiting_for_user for permission or a choice after facts are complete; waiting_for_opening for an active watch without an opening. Other outcomes must reflect the observed facts.'},'reason':{'type':'string'}},'required':['outcome','reason'],'additionalProperties':False}},
]


class Agent:
    """Run durable, bounded episodes whose workflow is selected by the model.

    ``tool_budget`` is an integer 1..100 counting every proposed call, including
    invalid calls. A duplicate ``event_id`` reuses its persisted episode/budget.
    Explicit Service.resume starts a new event/budget after recoverable stops.
    """

    def __init__(self, store, provider, model, tool_budget=8):
        if isinstance(tool_budget,bool) or not isinstance(tool_budget,int) or not 1 <= tool_budget <= 100:
            raise ValueError('tool_budget must be an integer from 1 through 100')
        self.store, self.provider, self.model, self.tool_budget = store, provider, model, tool_budget
        self.service = Service(store, provider)

    def available_tools(self, episode):
        """Expose only tool contracts read by this episode through open_prompt.

        Capabilities are derived from the persisted resource manifest, not from
        event types, booking statuses or application-selected workflow stages.
        A new episode starts with only the prompt reader, even after recovery.
        """
        resources={resource for opened in episode.get('opened_prompts',[])
                   for resource in opened.get('resources',[]) if isinstance(resource,str)}
        return deepcopy([tool for tool in TOOL_SCHEMAS if tool['name']=='open_prompt'
                         or 'tools/'+tool['name']+'.md' in resources])

    def _context(self, conversation, episode):
        client = self.store.get('clients', conversation['client_id'])
        offer = self.store.get('offers', conversation['offer_id']) if conversation.get('offer_id') else None
        watch = self.store.get('watches', conversation['watch_id'])
        public_watch = {key:watch[key] for key in ('location','start_date','end_date','group_size',
                        'vehicle_type','vehicle_length','preferences') if key in watch}
        messages=[{key:m[key] for key in ('id','direction','body','status','sender','created_at',
                    'email_message_id','in_reply_to','references','booking_eligible','read_only','subject','to') if key in m}
                  for m in self.store.list('messages') if m['conversation_id']==conversation['id']]
        latest=next((m for m in messages if m['id']==conversation.get('latest_inbound_id')),None)
        event=next(e for e in self.store.events() if e['id']==episode['event_id'])
        related=[{key:c[key] for key in ('id','watch_id','offer_id','state','created_at') if key in c} for c in self.store.list('conversations') if c['watch_id']==watch['id'] and c['id']!=conversation['id']]
        related_ids={c['id'] for c in related}
        related_messages=[{key:m[key] for key in ('id','conversation_id','direction','body','status','sender','to','subject','created_at') if key in m} for m in self.store.list('messages') if m['conversation_id'] in related_ids]
        events=[e for e in self.store.events() if e.get('payload',{}).get('conversation_id') in related_ids|{conversation['id']} or e.get('payload',{}).get('watch_id')==watch['id']]
        account=self.store.get('accounts',watch['user_id']) if watch.get('user_id') else None
        profile={key:account[key] for key in ('id','name','email','phone','address','preferences','arrival_time') if key in account} if account else None
        if profile is not None:
            profile['payment_method_present']=any(m.get('user_id')==watch['user_id'] for m in self.store.list('payment_methods'))
        result_keys={'status','reason_code','offer_id','booking_id','available','compatible','required_fields','missing_fields','constraints','client_version','user_id','valid','profile_path','message_id','outcome','name','sha256','resources'}
        prior_episodes=[]
        for prior in self.store.list('episodes'):
            if prior['conversation_id']!=conversation['id'] or prior['id']==episode['id']: continue
            summary={key:prior[key] for key in ('id','event_id','state','tool_calls','budget','started_at','ended_at','prompt_version','outcome_reason') if key in prior}
            summary['configuration']={key:value for key,value in prior.get('configuration',{}).items() if key in {'kind','provider','model','resolved_model','prompt_version','entry_prompt_sha256'}}
            summary['tool_results']=[{'name':h['name'],'result':{key:value for key,value in h['result'].items() if key in result_keys}} for h in prior.get('history',[]) if h.get('type')=='tool']
            if prior.get('error'):summary['execution_error']={'type':prior.get('error_type','ModelError')}
            prior_episodes.append(summary)
        return {'episode_id':episode['id'],'prior_episodes':prior_episodes,'event':event,'trigger':event['payload'].get('trigger'),
                'events':events,'related_conversations':related,'related_messages':related_messages,'jobs':[{'id':j['id'],'kind':j['kind'],'state':j['state'],'attempts':j['attempts']} for j in self.store.jobs() if j['payload'].get('conversation_id')==conversation['id']],
                'profile':profile,'communication':{'recipient':self.service._recipient(conversation),'sender':self.service._mailbox()},'user_id':watch.get('user_id'),'offer':offer,'watch':public_watch,'client':client['details'],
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

    def _stop(self, episode, state, preserve_conversation=False):
        """Persist a mechanical execution stop; never compose a customer email."""
        with self.store.transaction() as conn:
            conversation=self.store.get('conversations',episode['conversation_id'],conn)
            if self.store.get('watches',conversation['watch_id'],conn)['state']=='deleted':
                state='watch_deleted'
            if not preserve_conversation:
                conversation['state']=state
                self.store.put('conversations',conversation,conn)
            episode.update(state=state,ended_at=self.store.clock())
            self.store.put('episodes',episode,conn)
            self._log_processed(episode,conn)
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
                return self._stop(episode,'stopped')
        if self.model is None:
            return self._stop(episode,'model_unconfigured')
        while episode['tool_calls'] < episode['budget']:
            conversation = self.store.get('conversations', conversation_id)
            if self.store.get('watches', conversation['watch_id'])['state'] == 'deleted':
                return self._stop(episode, 'watch_deleted')
            if episode.get('message_id') and conversation.get('latest_inbound_id')!=episode['message_id']:
                return self._stop(episode,'superseded',preserve_conversation=True)
            context = self._context(conversation, episode)
            tools=self.available_tools(episode)
            exposed_names=frozenset(tool['name'] for tool in tools)
            started = time.monotonic()
            try:
                response = self.model.respond(context, episode['history'], tools)
                if not isinstance(response, dict) or not isinstance(response.get('calls', []), list):
                    raise ValueError('Model returned invalid response')
            except Exception as exc:
                episode['error'] = str(exc)[:1000]
                episode['error_type'] = type(exc).__name__
                episode['model_seconds'] = episode.get('model_seconds',0)+(time.monotonic()-started)
                return self._stop(episode,'model_error')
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
                return self._stop(episode,'stopped')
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
                    if name not in exposed_names:
                        raise ValueError('Tool was not exposed; open its prompt guide before using it')
                    result, stop_state = self._tool(name, arguments, context, episode,
                        {'trace_id':trace_id,'call_id':call.get('id',new_id()) if isinstance(call,dict) else new_id(),'started':before})
                except (ValueError, TypeError, KeyError) as exc:
                    result, stop_state = {'status':'failed','reason_code':'invalid_arguments','detail':str(exc)[:500]}, None
                except Exception as exc:
                    result, stop_state = {'status':'failed','reason_code':'tool_error','error_type':type(exc).__name__}, None
                committed = self.store.get('episodes',episode['id'])
                if committed.get('completed_terminal_trace') == trace_id:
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
                        return self._stop(episode,stop_state,preserve_conversation=True)
                    if name == 'contact_user':
                        return self._stop(episode, stop_state)
                    return self._stop(episode,stop_state)
        return self._stop(episode,'budget_exhausted')

    def _attempt_reference(self, attempt):
        reference = {'attempt_id':attempt['id'],'offer_id':attempt['offer_id'],'status':attempt['status']}
        if attempt.get('result',{}).get('booking_id'):
            reference['booking_id'] = attempt['result']['booking_id']
        return reference

    def _model_completion(self, name, arguments, conversation, context, episode, execution):
        expected={'message','outcome'} if name=='contact_user' else {'outcome','reason'}
        if set(arguments)!=expected or arguments.get('outcome') not in OUTCOMES:
            raise ValueError('A supported explicit outcome and the documented arguments are required')
        state=arguments['outcome']
        text=clean_text(arguments['message'] if name=='contact_user' else arguments['reason'],
                        'message' if name=='contact_user' else 'reason',5000 if name=='contact_user' else 1000)
        if not text: raise ValueError('Message or finish reason must not be empty')
        execution=execution or {'trace_id':new_id(),'call_id':new_id(),'started':time.monotonic()}
        with self.store.transaction() as conn:
            conversation=self.store.get('conversations',conversation['id'],conn)
            if self.store.get('watches',conversation['watch_id'],conn)['state']=='deleted':
                return {'status':'failed','reason_code':'watch_deleted'},'watch_deleted'
            if conversation.get('inbound_revision',0)!=context['inbound_revision']:
                return {'status':'needs_information','reason_code':'newer_reply'},'superseded'
            attempts=[a for a in self.store.list('attempts',conn) if a.get('watch_id')==conversation['watch_id'] or a['conversation_id']==conversation['id']]
            required_status={'confirmed':{'confirmed'},'outcome_unknown':{'submitted','outcome_unknown'},'closed_other_offer':{'submitted','outcome_unknown','confirmed'}}.get(state)
            matching=[a for a in attempts if required_status and a['status'] in required_status and
                      ((a['offer_id']!=conversation.get('offer_id')) if state=='closed_other_offer' else (a['offer_id']==conversation.get('offer_id')))]
            if required_status and not matching:
                return {'status':'failed','reason_code':'outcome_not_supported','outcome':state},None
            if matching:
                episode['related_booking']=self._attempt_reference(matching[0])
                conversation['related_booking']=episode['related_booking']
            if name=='contact_user':
                message=self.service._queue_message(conn,conversation['id'],text,'contact:'+episode['id'])
                result={'status':'queued','conversation_id':conversation['id'],'message_id':message['id'],'reason_code':'message_queued','outcome':state}
            else:
                result={'status':'finished','reason_code':'model_finished','outcome':state}
                episode['outcome_reason']=text
            conversation['state']=state
            self.store.put('conversations',conversation,conn)
            episode.update(state=state,ended_at=self.store.clock(),completed_terminal_trace=execution['trace_id'])
            episode['history'].append({'type':'tool','call_id':execution['call_id'],'name':name,'result':result})
            self.store.put('traces',{'id':execution['trace_id'],'episode_id':episode['id'],'conversation_id':conversation['id'],
                'name':name,'arguments':arguments,'result':result,'created_at':self.store.clock(),
                'seconds':time.monotonic()-execution['started'],'sequence':episode['tool_calls']},conn)
            self.store.put('episodes',episode,conn)
            self._log_processed(episode,conn)
        return result,state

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
            if not conversation.get('offer_id'):
                raise ValueError('User details are checked only after an opening is detected')
            watch = self.store.get('watches',conversation['watch_id'])
            if not watch.get('user_id') or arguments['user_id'] != watch['user_id']:
                raise ValueError('Tool may only validate the selected watch owner')
            result = self.service.validate_user_details(arguments['user_id'])
            return result, None
        if name=='open_prompt':
            if set(arguments)!={'name'}: raise ValueError('open_prompt requires only name')
            result=open_stage(arguments['name'])
            episode.setdefault('opened_prompts',[]).append({'name':result['name'],'sha256':result['sha256'],'resources':result.get('resources',[])})
            return result,None
        if name in {'contact_user','finish'}:
            return self._model_completion(name,arguments,conversation,context,episode,execution)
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
            incoming = validate_client(incoming)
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
                return dict(terminal.get('result',{}),offer_id=terminal['offer_id'],status=status,reason_code='existing_attempt'),None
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
                return dict(prior.get('result',{}),offer_id=prior['offer_id'],status=status,reason_code='existing_attempt'), None
            # Only one reservation per watch, even with multiple matching offers.
            if watch['state'] != 'active':
                return {'status':'failed','reason_code':'watch_not_active'}, None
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
        return result, None
