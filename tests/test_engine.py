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
        self.service = Service(self.store, self.provider)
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
        self.assertEqual(Agent(self.store,self.provider,ScriptedModel()).run(second['id'],event['id'])['state'],'confirmed')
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
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'client_changed')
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
        service=Service(self.store,ContractOnly())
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
