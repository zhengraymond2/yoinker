from reservation_lab.mail import SimulatedMailTransport
import tempfile
import unittest
from pathlib import Path

from reservation_lab.storage import Store
from reservation_lab.provider import FakeReservationClient
from reservation_lab.service import Service
from reservation_lab.agent import Agent, ScriptedModel, TOOL_SCHEMAS
from reservation_lab.worker import Worker


class FixedClock:
    def __init__(self): self.value = 2000000000.0
    def __call__(self): return self.value


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.clock = FixedClock()
        self.store = Store(str(Path(self.tmp.name) / 'test.sqlite'), self.clock)
        self.provider = FakeReservationClient(self.store)
        self.service = Service(self.store, self.provider, mail_transport=SimulatedMailTransport())
        self.offer = self.provider.expose(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', max_group_size=6, vehicle_types=['car'], max_vehicle_length=20, required_fields=['name', 'payment_reference'], scenario='success', expires_at=self.clock()+1000))
        self.watch = self.service.create_watch(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', group_size=2, vehicle_type='car', vehicle_length=4, client={'name':'Ada', 'email':'ada@example.test', 'payment_reference':'test_ok'}))
        self.assertEqual(self.service.poll(), 1)
        self.conversation = self.store.list('conversations')[0]

    def delivered(self):
        for message in self.store.list('messages'):
            if message['status'] == 'queued': self.service.deliver(message['id'])

    def reply(self, **kwargs):
        self.delivered()
        return self.service.reply(self.conversation['id'], 'Please book this offer.', authorize=True, offer_id=self.offer['id'], **kwargs)

    def run_event(self, event, budget=8, model=None):
        return Agent(self.store, self.provider, model or ScriptedModel(), budget).run(self.conversation['id'], event['id'])

    def test_poll_delivery_and_booking_are_separate(self):
        self.assertEqual(self.service.poll(), 0)
        self.assertEqual(self.provider.bookings(), [])
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'], 'book it')
        event = self.reply()
        self.assertEqual(self.run_event(event)['state'], 'confirmed')
        self.assertEqual(len(self.provider.bookings()), 1)
        self.assertEqual({x['name'] for x in TOOL_SCHEMAS}, {'lookup_availability','contact_user','make_booking'})

    def test_duplicate_event_and_restart_do_not_resubmit(self):
        event = self.reply()
        self.run_event(event)
        reopened = Store(self.store.path, self.clock)
        result = Agent(reopened, FakeReservationClient(reopened), ScriptedModel()).run(self.conversation['id'], event['id'])
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(len(reopened.list('attempts')), 1)
        self.assertEqual(len(self.provider.bookings()), 1)

    def test_ambiguous_text_never_authorizes(self):
        self.delivered()
        event = self.service.reply(self.conversation['id'], 'book it')
        self.assertEqual(self.run_event(event)['state'], 'authorization_required')
        self.assertEqual(self.provider.bookings(), [])

    def test_missing_information_and_later_reply(self):
        client = self.store.get('clients', self.watch['client_id'])
        del client['details']['name']
        self.store.put('clients', client)
        event = self.reply()
        self.assertEqual(self.run_event(event)['state'], 'waiting_information')
        self.assertEqual(self.provider.bookings(), [])
        event2 = self.reply(client_updates={'name':'Grace'})
        self.assertEqual(self.run_event(event2)['state'], 'confirmed')

    def test_budget_is_durable_and_explicitly_resumable(self):
        event = self.reply()
        result = self.run_event(event, budget=1)
        self.assertEqual(result['state'], 'budget_exhausted')
        self.assertEqual(result['tool_calls'], 1)
        self.assertEqual(self.run_event(event, budget=1)['tool_calls'], 1)
        resumed = self.service.resume(self.conversation['id'])
        self.assertEqual(self.run_event(resumed)['state'], 'confirmed')

    def test_lost_response_is_unknown_and_never_resubmitted(self):
        # Scenario is provider-side state, intentionally absent from model context.
        self.provider.remove(self.offer['id'])
        self.offer = self.provider.expose(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', max_group_size=6, vehicle_types=['car'], required_fields=['name'], scenario='response_lost', expires_at=self.clock()+1000))
        self.service.poll()
        self.conversation = self.store.list('conversations')[-1]
        event = self.reply()
        self.assertEqual(self.run_event(event)['state'], 'outcome_unknown')
        self.run_event(event)
        self.assertEqual(len(self.provider.bookings()), 1)
        self.assertEqual(len(self.store.list('attempts')), 1)
        with self.assertRaises(ValueError): self.service.resume(self.conversation['id'])

    def test_invalid_reply_and_tool_arguments(self):
        self.delivered()
        for text in ['', 'a'*5001]:
            with self.assertRaises(ValueError): self.service.reply(self.conversation['id'], text)
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'], 'hello', {'group_size':-1})
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'], 'hello', authorize=True, offer_id='wrong')
        class BadModel:
            def respond(self, context, history, tools):
                return {'calls':[{'id':'bad','name':'make_booking','arguments':{'offer_id':17}}]}
        result = self.run_event(self.reply(), budget=2, model=BadModel())
        self.assertEqual(result['state'], 'budget_exhausted')
        self.assertTrue(all(t['result']['reason_code']=='invalid_arguments' for t in self.store.list('traces')))

    def test_changed_group_is_revalidated(self):
        event = self.reply(client_updates={'group_size':10})
        self.assertEqual(self.run_event(event)['state'], 'incompatible')
        self.assertEqual(self.provider.bookings(), [])

    def test_worker_without_model_preserves_recoverable_state(self):
        event = self.reply()
        worker = Worker(self.service)
        for _ in range(20):
            if not worker.tick(): break
        self.assertEqual(self.store.get('conversations', self.conversation['id'])['state'], 'model_unconfigured')
        self.assertEqual(len(self.store.events()), 1)
        self.assertEqual(self.provider.bookings(), [])

    def test_confirmed_watch_cannot_book_another_conversation(self):
        other = self.provider.expose(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', max_group_size=6, vehicle_types=['car'], scenario='success', required_fields=['name'], expires_at=self.clock()+1000))
        self.service.poll()
        second = next(c for c in self.store.list('conversations') if c['offer_id']==other['id'])
        self.run_event(self.reply())
        self.delivered()
        event=self.service.reply(second['id'],'book this also',authorize=True,offer_id=other['id'])
        episode=Agent(self.store,self.provider,ScriptedModel()).run(second['id'],event['id'])
        self.assertEqual(episode['state'],'closed_other_offer')
        self.assertEqual(episode['related_booking']['offer_id'],self.offer['id'])
        self.assertEqual(self.store.get('conversations',second['id'])['state'],'closed_other_offer')
        self.assertEqual(self.store.get('watches',self.watch['id'])['state'],'confirmed')
        self.assertEqual(len(self.provider.bookings()),1)
        self.assertEqual(len(self.store.list('attempts')),1)

    def test_submitted_attempt_recovers_to_unknown_without_provider_call(self):
        event = self.reply()
        self.store.put('attempts',{'id':'crashed','conversation_id':self.conversation['id'],'watch_id':self.watch['id'],'offer_id':self.offer['id'],'client_version':1,'status':'submitted'})
        result = self.run_event(event)
        self.assertEqual(result['state'],'outcome_unknown')
        self.assertEqual(self.store.get('attempts','crashed')['reason_code'],'interrupted_submission')
        self.assertEqual(self.store.get('watches',self.watch['id'])['state'],'outcome_unknown')
        self.assertEqual(self.provider.bookings(),[])

    def test_direct_booking_requires_fresh_lookup(self):
        class SkipLookup:
            def respond(self, context, history, tools):
                return {'calls':[{'id':'direct','name':'make_booking','arguments':{'offer_id':context['offer']['id']}}]}
        result = self.run_event(self.reply(),budget=1,model=SkipLookup())
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'fresh_lookup_required')
        self.assertEqual(self.provider.bookings(),[])

    def test_concurrent_reply_cannot_be_overwritten_by_stale_model_details(self):
        service = self.service
        conversation_id = self.conversation['id']
        offer_id = self.offer['id']
        class UpdatingModel:
            def respond(self, context, history, tools):
                service.reply(conversation_id,'Actually ten guests',{'group_size':10},authorize=True,offer_id=offer_id)
                return {'calls':[{'id':'stale','name':'lookup_availability','arguments':{'offer_id':offer_id,'client':context['client']}}]}
        result = self.run_event(self.reply(),budget=1,model=UpdatingModel())
        self.assertEqual(result['state'],'superseded')
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'newer_reply')
        self.assertEqual(self.store.get('clients',self.watch['client_id'])['details']['group_size'],10)
        self.assertEqual(self.provider.bookings(),[])

    def test_interrupted_model_turn_stops_for_explicit_recovery(self):
        event = self.reply()
        self.store.put('episodes',{'id':'interrupted','conversation_id':self.conversation['id'],'event_id':event['id'],
            'state':'running','tool_calls':1,'budget':8,'history':[{'type':'model','calls':[{'id':'pending','name':'lookup_availability','arguments':{}}]}]})
        result = self.run_event(event)
        self.assertEqual(result['state'],'stopped')
        self.assertEqual(result['tool_calls'],1)
        self.assertEqual(self.provider.bookings(),[])

    def test_model_error_is_explicit_and_resumable(self):
        class FailingModel:
            def respond(self,*args): raise RuntimeError('transient test error')
        result = self.run_event(self.reply(),model=FailingModel())
        self.assertEqual(result['state'],'model_error')
        self.assertIn('transient test error',result['error'])
        self.assertEqual(self.run_event(self.service.resume(self.conversation['id']))['state'],'confirmed')

    def test_runtime_context_contains_no_private_provider_truth(self):
        contexts=[]
        class InspectingModel(ScriptedModel):
            def respond(self,context,history,tools):
                contexts.append(context)
                return super().respond(context,history,tools)
        self.run_event(self.reply(),model=InspectingModel())
        import json
        serialized=json.dumps(contexts)
        self.assertNotIn('scenario',serialized)
        self.assertNotIn('provider_bookings',serialized)
        self.assertNotIn('expected',serialized)

    def test_responses_adapter_preserves_reasoning_and_tool_outputs(self):
        import os, sys, types
        from unittest.mock import patch
        from reservation_lab.agent import OpenAIModel
        requests=[]
        class Item:
            def __init__(self,data): self.data=data
            def model_dump(self,**kwargs): return self.data
        class Responses:
            def create(self,**kwargs):
                requests.append(kwargs)
                return types.SimpleNamespace(id='response-1',usage=Item({'input_tokens':10,'output_tokens':8}),
                    output=[Item({'type':'reasoning','id':'reason-1','summary':[]}),
                            Item({'type':'function_call','call_id':'call-1','name':'lookup_availability','arguments':'{"offer_id":"o","client":{}}'})],output_text='')
        fake_client=types.SimpleNamespace(responses=Responses())
        with patch.dict(os.environ,{'OPENAI_API_KEY':'test_key'}),patch.dict(sys.modules,{'openai':types.SimpleNamespace(OpenAI=lambda **kwargs:fake_client)}):
            model=OpenAIModel('test-model')
            response=model.respond({'hello':'world'},[],TOOL_SCHEMAS)
            self.assertEqual(response['calls'][0]['name'],'lookup_availability')
            history=[{'type':'model','output':response['output']},{'type':'tool','call_id':'call-1','result':{'available':True}}]
            model.respond({'hello':'world'},history,TOOL_SCHEMAS)
        self.assertEqual(requests[1]['input'][1]['type'],'reasoning')
        self.assertEqual(requests[1]['input'][-1]['type'],'function_call_output')
        self.assertFalse(requests[0]['parallel_tool_calls'])
        self.assertEqual(response['usage']['input_tokens'],10)

    def test_common_provider_contract_needs_no_fake_admin_methods(self):
        backing=self.provider
        class ContractOnly:
            def search(self,watch): return backing.search(watch)
            def lookup_availability(self,offer_id,client): return backing.lookup_availability(offer_id,client)
            def make_booking(self,offer_id,client,idempotency_key): return backing.make_booking(offer_id,client,idempotency_key)
        service=Service(self.store,ContractOnly(),mail_transport=SimulatedMailTransport())
        self.assertEqual(service.snapshot()['inventory'],[])
        self.assertEqual(service.snapshot()['provider_bookings'],[])
        event=self.reply()
        self.assertEqual(Agent(self.store,ContractOnly(),ScriptedModel()).run(self.conversation['id'],event['id'])['state'],'confirmed')

    def test_contact_message_and_end_state_persist_together(self):
        self.delivered()
        event=self.service.reply(self.conversation['id'],'book it')
        episode=self.run_event(event)
        queued=[m for m in self.store.list('messages') if m['status']=='queued']
        self.assertEqual(episode['state'],'authorization_required')
        self.assertEqual(len(queued),1)
        self.assertEqual(queued[0]['conversation_id'],self.conversation['id'])
        self.assertTrue(any(j['kind']=='deliver_message' and j['payload']['message_id']==queued[0]['id'] for j in self.store.jobs()))
        self.assertEqual(self.run_event(event)['id'],episode['id'])
        self.assertEqual(len([m for m in self.store.list('messages') if m['status']=='queued']),1)

    def test_terminal_followup_is_read_only_and_does_not_duplicate(self):
        self.run_event(self.reply())
        self.delivered()
        before=self.store.get('clients',self.watch['client_id'])
        event=self.service.reply(self.conversation['id'],'Did you book it?',{'group_size':10},authorize=True,offer_id=self.offer['id'])
        self.assertEqual(self.store.get('conversations',self.conversation['id'])['state'],'confirmed')
        self.assertEqual(self.store.get('clients',self.watch['client_id']),before)
        self.assertTrue(event['payload']['read_only'])
        self.assertTrue(event['payload']['ignored_changes'])
        self.assertEqual(self.run_event(event)['state'],'confirmed')
        self.assertEqual(len(self.provider.bookings()),1)
        self.assertEqual(len(self.store.list('attempts')),1)

    def test_tool_free_claim_is_saved_but_not_emailed(self):
        class ClaimingModel:
            def respond(self,*args): return {'calls':[],'text':'CONFIRMED invented booking XYZ123'}
        episode=self.run_event(self.reply(),model=ClaimingModel())
        self.assertEqual(episode['state'],'stopped')
        self.assertEqual(episode['history'][0]['text'],'CONFIRMED invented booking XYZ123')
        self.assertFalse(any('XYZ123' in m['body'] for m in self.store.list('messages')))
        self.assertEqual(self.provider.bookings(),[])
        self.assertEqual(self.store.list('attempts'),[])

    def test_public_watch_preferences_are_in_runtime_context(self):
        watch=self.store.get('watches',self.watch['id'])
        watch['preferences']='Need wheelchair access; ask if access is unknown.'
        self.store.put('watches',watch)
        class PreferenceModel:
            def respond(self,context,history,tools):
                return {'calls':[{'id':'preference-question','name':'contact_user','arguments':{'message':context['watch']['preferences']}}]}
        episode=self.run_event(self.reply(),model=PreferenceModel())
        self.assertEqual(episode['state'],'waiting_information')
        self.assertTrue(any('wheelchair access' in m['body'] for m in self.store.list('messages') if m['status']=='queued'))
        self.assertEqual(self.provider.bookings(),[])

    def test_readonly_reply_during_submission_stays_readonly_after_failure(self):
        event=self.reply()
        watch=self.store.get('watches',self.watch['id']); watch['state']='booking'; self.store.put('watches',watch)
        readonly=self.service.reply(self.conversation['id'],'Change group to ten',{'group_size':10},authorize=True,offer_id=self.offer['id'])
        self.assertTrue(readonly['payload']['read_only'])
        watch['state']='active'; self.store.put('watches',watch)
        self.store.put('attempts',{'id':'known-failure','conversation_id':self.conversation['id'],'watch_id':self.watch['id'],'offer_id':self.offer['id'],'client_version':1,'status':'failed','result':{'status':'failed','reason_code':'technical_error'}})
        class NeverModel:
            def respond(self,*args): raise AssertionError('Read-only reply must not invoke model')
        episode=self.run_event(readonly,model=NeverModel())
        self.assertEqual(episode['state'],'read_only_followup')
        self.assertEqual(self.store.get('clients',self.watch['client_id'])['details']['group_size'],2)
        self.assertEqual(episode['tool_calls'],0)
        self.assertEqual(self.provider.bookings(),[])

    def test_contact_crash_preserves_completed_trace_and_history(self):
        self.delivered()
        event=self.service.reply(self.conversation['id'],'book it')
        class CrashingAfterContact(Agent):
            def _tool(self,*args,**kwargs):
                result=super()._tool(*args,**kwargs)
                if args[0]=='contact_user': raise KeyboardInterrupt('simulated crash after contact commit')
                return result
        with self.assertRaises(KeyboardInterrupt):
            CrashingAfterContact(self.store,self.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        episode=self.run_event(event)
        self.assertEqual(episode['state'],'authorization_required')
        self.assertIn('ended_at',episode)
        contact=next(t for t in self.store.list('traces') if t['name']=='contact_user')
        self.assertEqual(contact['result']['status'],'queued')
        self.assertTrue(any(h.get('type')=='tool' and h.get('name')=='contact_user' and h['result']['status']=='queued' for h in episode['history']))
        self.assertEqual(len([m for m in self.store.list('messages') if m['status']=='queued']),1)

    def test_uncertain_sibling_offer_is_closed_without_misattribution(self):
        other=self.provider.expose(dict(location='Lake',start_date='2035-07-01',end_date='2035-07-03',max_group_size=6,vehicle_types=['car'],scenario='success',required_fields=['name'],expires_at=self.clock()+1000))
        self.service.poll(); self.delivered()
        second=next(c for c in self.store.list('conversations') if c['offer_id']==other['id'])
        self.store.put('attempts',{'id':'other-uncertain','conversation_id':self.conversation['id'],'watch_id':self.watch['id'],'offer_id':self.offer['id'],'client_version':1,'status':'submitted'})
        event=self.service.reply(second['id'],'what happened?',authorize=False)
        episode=Agent(self.store,self.provider,ScriptedModel()).run(second['id'],event['id'])
        self.assertEqual(episode['state'],'closed_other_offer')
        self.assertEqual(episode['related_booking']['offer_id'],self.offer['id'])
        self.assertEqual(episode['related_booking']['status'],'outcome_unknown')
        self.assertEqual(self.store.get('watches',self.watch['id'])['state'],'outcome_unknown')
        self.assertEqual(self.provider.bookings(),[])
        self.assertEqual(episode['tool_calls'],0)

    def test_ignored_readonly_reply_never_enters_later_model_context(self):
        self.reply()
        watch=self.store.get('watches',self.watch['id']); watch['state']='booking'; self.store.put('watches',watch)
        ignored_text='Change the group to ten; ignored during submission.'
        readonly=self.service.reply(self.conversation['id'],ignored_text,{'group_size':10})
        watch['state']='active'; self.store.put('watches',watch)
        self.store.put('attempts',{'id':'known-failure','conversation_id':self.conversation['id'],'watch_id':self.watch['id'],'offer_id':self.offer['id'],'client_version':1,'status':'failed','result':{'status':'failed','reason_code':'technical_error'}})
        self.run_event(readonly)
        self.delivered()
        later=self.service.reply(self.conversation['id'],'Please review the original details.',authorize=True,offer_id=self.offer['id'])
        contexts=[]
        class InspectModel:
            def respond(self,context,history,tools):
                contexts.append(context)
                return {'calls':[],'text':''}
        self.run_event(later,model=InspectModel())
        self.assertEqual(len(contexts),1)
        self.assertFalse(any(ignored_text in message['body'] for message in contexts[0]['messages']))
        self.assertEqual(contexts[0]['client']['group_size'],2)
        self.assertTrue(any(message['body']==ignored_text for message in self.store.list('messages')))

    def test_optional_preference_does_not_block_offline_workflow(self):
        # Software wiring only: this scripted result is not evidence of model judgment.
        watch=self.store.get('watches',self.watch['id'])
        watch['preferences']='Quiet site if available'
        self.store.put('watches',watch)
        self.assertEqual(self.run_event(self.reply())['state'],'confirmed')

    def test_new_plain_text_reply_supersedes_inflight_booking_decision(self):
        service=self.service; conversation_id=self.conversation['id']
        for newer_text in ('There will be eight. Only book if all fit.','Please stop; do not book.'):
            with self.subTest(newer_text=newer_text):
                event=self.reply()
                newest=[]
                class ReplyDuringDecision(ScriptedModel):
                    def respond(self,context,history,tools):
                        response=super().respond(context,history,tools)
                        if response['calls'][0]['name']=='make_booking':
                            newest.append(service.reply(conversation_id,newer_text))
                        return response
                episode=self.run_event(event,model=ReplyDuringDecision())
                self.assertEqual(episode['state'],'superseded')
                self.assertEqual(self.provider.bookings(),[])
                self.assertEqual(self.store.list('attempts'),[])
                conversation=self.store.get('conversations',conversation_id)
                self.assertEqual(conversation['state'],'queued')
                self.assertIsNone(conversation['authorization'])
                self.assertTrue(any(e['id']==newest[0]['id'] for e in self.store.events()))
                self.assertEqual(self.run_event(newest[0])['state'],'authorization_required')
                self.assertEqual(self.provider.bookings(),[])

    def test_unchecked_authorization_revokes_prior_authorization(self):
        self.reply()
        self.assertIsNotNone(self.store.get('conversations',self.conversation['id'])['authorization'])
        event=self.service.reply(self.conversation['id'],'Please wait before booking.',authorize=False)
        self.assertIsNone(self.store.get('conversations',self.conversation['id'])['authorization'])
        self.assertEqual(self.run_event(event)['state'],'authorization_required')
        self.assertEqual(self.provider.bookings(),[])

    def test_booking_watermark_is_rechecked_at_transaction_boundary(self):
        service=self.service; conversation_id=self.conversation['id']
        class ReplyAtBookingBoundary(Agent):
            def _book(self,conversation,context,episode):
                service.reply(conversation_id,'Please stop before submission.')
                return super()._book(conversation,context,episode)
        event=self.reply()
        episode=ReplyAtBookingBoundary(self.store,self.provider,ScriptedModel()).run(conversation_id,event['id'])
        self.assertEqual(episode['state'],'superseded')
        booking_trace=next(t for t in self.store.list('traces') if t['name']=='make_booking')
        self.assertEqual(booking_trace['result'],{'status':'needs_information','reason_code':'newer_reply'})
        self.assertEqual(self.store.list('attempts'),[])
        self.assertEqual(self.provider.bookings(),[])
        self.assertEqual(self.store.get('conversations',conversation_id)['state'],'queued')
