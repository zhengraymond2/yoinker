"""Offline state-machine tests; fixture decisions do not test LLM language quality."""
from reservation_lab.clients.mail import SimulatedMailTransport
import copy
import tempfile
import unittest
from pathlib import Path

from reservation_lab.db.storage import Store
from reservation_lab.provider import FakeReservationClient
from reservation_lab.service import Service
from reservation_lab.agent import Agent, ScriptedModel, TOOL_SCHEMAS
from reservation_lab.runtime.worker import Worker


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
        self.watch = self.service.create_watch(dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03', group_size=2, vehicle_type='car', vehicle_length=4, preferences='Quiet site if available', client={'name':'Ada', 'email':'rwen6228@gmail.com', 'payment_reference':'test_ok'}))
        self.assertEqual(self.service.poll(), 1)
        self.conversation = self.store.list('conversations')[0]

    def delivered(self):
        for message in self.store.list('messages'):
            if message['status'] == 'queued': self.service.deliver(message['id'])

    def reply(self, text='Please book this offer.', **metadata):
        self.delivered()
        return self.service.reply(self.conversation['id'], text, **metadata)

    def run_event(self, event, budget=8, model=None):
        return Agent(self.store, self.provider, model or ScriptedModel(authorize=True), budget).run(self.conversation['id'], event['id'])

    def test_poll_delivery_and_booking_are_separate(self):
        self.assertEqual(self.service.poll(), 0)
        self.assertEqual(self.provider.bookings(), [])
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'], 'Book this site')
        event = self.reply()
        self.assertEqual(self.run_event(event)['state'], 'confirmed')
        self.assertEqual(len(self.provider.bookings()), 1)
        self.assertEqual({x['name'] for x in TOOL_SCHEMAS}, {'validate_user_details','lookup_availability','contact_user','make_booking'})
        self.assertNotIn('authorization',self.store.get('conversations',self.conversation['id']))
        evidence=self.store.list('attempts')[0]['authorization']
        self.assertEqual(evidence['message_id'],event['payload']['message_id'])

    def test_duplicate_event_and_restart_do_not_resubmit(self):
        event = self.reply()
        self.run_event(event)
        reopened = Store(self.store.path, self.clock)
        result = Agent(reopened, FakeReservationClient(reopened), ScriptedModel()).run(self.conversation['id'], event['id'])
        self.assertEqual(result['state'], 'confirmed')
        self.assertEqual(len(reopened.list('attempts')), 1)
        self.assertEqual(len(self.provider.bookings()), 1)

    def test_fixture_can_choose_to_wait_without_application_parsing(self):
        event=self.reply('book it')
        self.assertEqual(self.run_event(event,model=ScriptedModel())['state'],'waiting_for_user')
        self.assertEqual(self.provider.bookings(),[])
        # The same natural-language body can be acted on by an explicit fixture
        # decision. Semantics are a model responsibility, not a regex gate.
        event=self.reply('book it')
        self.assertEqual(self.run_event(event,model=ScriptedModel(authorize=True))['state'],'confirmed')

    def test_missing_information_then_model_extracted_reply(self):
        client=self.store.get('clients',self.watch['client_id']); del client['details']['name']; self.store.put('clients',client)
        self.assertEqual(self.run_event(self.reply())['state'],'waiting_information')
        event=self.reply('My name is Grace. Please reserve it.')
        self.assertNotIn('name',self.store.get('clients',self.watch['client_id'])['details'])
        result=self.run_event(event,model=ScriptedModel(authorize=True,client_updates={'name':'Grace'}))
        self.assertEqual(result['state'],'confirmed')
        self.assertEqual(self.store.list('attempts')[0]['client']['name'],'Grace')
        self.assertEqual(self.store.list('attempts')[0]['authorization']['client_version'],2)

    def test_changed_group_is_revalidated_by_tool_before_booking(self):
        event=self.reply('Actually there are ten guests. Book only if we fit.')
        self.assertEqual(self.store.get('clients',self.watch['client_id'])['details']['group_size'],2)
        result=self.run_event(event,model=ScriptedModel(authorize=True,client_updates={'group_size':10}))
        self.assertEqual(result['state'],'incompatible')
        self.assertEqual(self.provider.bookings(),[])
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'group_size_exceeded')

    def test_budget_is_durable_and_explicitly_resumable(self):
        event=self.reply(); result=self.run_event(event,budget=1)
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.run_event(event,budget=1)['tool_calls'],1)
        self.assertEqual(self.run_event(self.service.resume(self.conversation['id']))['state'],'confirmed')

    def test_lost_response_unknown_cannot_be_resubmitted(self):
        self.provider.remove(self.offer['id'])
        self.offer=self.provider.expose(dict(location='Lake',start_date='2035-07-01',end_date='2035-07-03',max_group_size=6,vehicle_types=['car'],required_fields=['name'],scenario='response_lost',expires_at=self.clock()+1000))
        self.service.poll(); self.conversation=self.store.list('conversations')[-1]
        event=self.reply()
        self.assertEqual(self.run_event(event)['state'],'outcome_unknown')
        self.assertEqual(len(self.provider.bookings()),1)
        followup=self.reply('Did you book it? Do not submit again.')
        self.assertEqual(self.run_event(followup)['state'],'outcome_unknown')
        self.assertEqual(len(self.store.list('attempts')),1)
        with self.assertRaises(ValueError): self.service.resume(self.conversation['id'])

    def test_invalid_input_is_rejected_and_invalid_tool_calls_consume_budget(self):
        self.delivered()
        for text in ('','a'*100001,'bad\x00input'):
            with self.assertRaises(ValueError): self.service.reply(self.conversation['id'],text)
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'],'hello',sender='wrong@example.test')
        with self.assertRaises(ValueError): self.service.reply(self.conversation['id'],'hello',booking_eligible='yes')
        class BadModel:
            def respond(self,*args): return {'calls':[{'id':'bad','name':'make_booking','arguments':{'offer_id':17}}]}
        result=self.run_event(self.reply(),budget=2,model=BadModel())
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertTrue(all(t['result']['reason_code']=='invalid_arguments' for t in self.store.list('traces')))

    def test_worker_without_model_preserves_recoverable_state(self):
        self.reply(); worker=Worker(self.service)
        for _ in range(20):
            if not worker.tick(): break
        self.assertEqual(self.store.get('conversations',self.conversation['id'])['state'],'model_unconfigured')
        self.assertEqual(self.provider.bookings(),[])

    def test_confirmed_watch_cannot_book_another_offer(self):
        other=self.provider.expose(dict(location='Lake',start_date='2035-07-01',end_date='2035-07-03',max_group_size=6,vehicle_types=['car'],required_fields=['name'],expires_at=self.clock()+1000))
        self.service.poll(); second=next(c for c in self.store.list('conversations') if c['offer_id']==other['id'])
        self.run_event(self.reply()); self.delivered()
        event=self.service.reply(second['id'],'Book this too')
        episode=Agent(self.store,self.provider,ScriptedModel(authorize=True)).run(second['id'],event['id'])
        self.assertEqual(episode['state'],'closed_other_offer')
        self.assertEqual(episode['related_booking']['offer_id'],self.offer['id'])
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('different reservation',notice)
        self.assertNotIn('Your reservation is confirmed',notice)
        self.delivered()
        followup=self.service.reply(second['id'],'What is happening with this opening?')
        class Failing:
            def respond(self,*args): raise RuntimeError('model unavailable')
        failed=Agent(self.store,self.provider,Failing()).run(second['id'],followup['id'])
        self.assertEqual(failed['state'],'model_error')
        self.assertEqual(failed['related_booking']['offer_id'],self.offer['id'])
        self.assertEqual(self.store.get('conversations',second['id'])['state'],'closed_other_offer')
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('different reservation',notice)
        self.assertNotIn('This reservation is already confirmed',notice)
        self.assertEqual(len(self.provider.bookings()),1)
        self.assertEqual(len(self.store.list('attempts')),1)

    def test_submitted_attempt_recovers_to_unknown_before_model_context(self):
        event=self.reply()
        self.store.put('attempts',{'id':'crashed','conversation_id':self.conversation['id'],'watch_id':self.watch['id'],'offer_id':self.offer['id'],'client_version':1,'status':'submitted'})
        seen=[]
        class Observe(ScriptedModel):
            def respond(model,context,history,tools):
                seen.append(copy.deepcopy(context)); return super().respond(context,history,tools)
        result=self.run_event(event,model=Observe())
        self.assertEqual(result['state'],'outcome_unknown')
        self.assertEqual(seen[0]['booking_attempts'][0]['status'],'outcome_unknown')
        self.assertEqual(self.store.get('attempts','crashed')['reason_code'],'interrupted_submission')
        self.assertEqual(self.provider.bookings(),[])

    def test_direct_booking_requires_fresh_lookup(self):
        class SkipLookup(ScriptedModel):
            def respond(self,context,history,tools):
                return {'calls':[{'id':'direct','name':'make_booking','arguments':{'offer_id':context['offer']['id'],'authorization':{'message_id':context['latest_email']['id'],'client_version':context['client_version'],'quote':context['latest_email']['body']}}}]}
        result=self.run_event(self.reply(),budget=1,model=SkipLookup())
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'fresh_lookup_required')
        self.assertEqual(self.provider.bookings(),[])

    def test_concurrent_reply_supersedes_old_model_decision(self):
        service=self.service; cid=self.conversation['id']; newest=[]
        class NewReply(ScriptedModel):
            def respond(self,context,history,tools):
                response=super().respond(context,history,tools)
                if response['calls'][0]['name']=='make_booking': newest.append(service.reply(cid,'Stop, do not book'))
                return response
        result=self.run_event(self.reply(),model=NewReply(authorize=True))
        self.assertEqual(result['state'],'superseded')
        self.assertEqual(self.store.list('attempts'),[])
        self.assertEqual(self.run_event(newest[0],model=ScriptedModel())['state'],'waiting_for_user')

    def test_client_version_conflict_cannot_overwrite_new_facts(self):
        store=self.store; client_id=self.watch['client_id']
        class ConcurrentEdit(ScriptedModel):
            def respond(self,context,history,tools):
                client=store.get('clients',client_id); client['version']+=1; client['details']['group_size']=5; store.put('clients',client)
                return super().respond(context,history,tools)
        result=self.run_event(self.reply(),budget=1,model=ConcurrentEdit(authorize=True))
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('traces')[0]['result']['reason_code'],'client_changed')
        self.assertEqual(self.store.get('clients',client_id)['details']['group_size'],5)

    def test_interrupted_model_turn_requires_recovery(self):
        event=self.reply()
        self.store.put('episodes',{'id':'interrupted','conversation_id':self.conversation['id'],'event_id':event['id'],'state':'running','tool_calls':1,'budget':8,'history':[{'type':'model','calls':[{'id':'pending','name':'lookup_availability','arguments':{}}]}]})
        self.assertEqual(self.run_event(event)['state'],'stopped')
        self.assertEqual(self.provider.bookings(),[])

    def test_model_error_is_explicit_and_resumable(self):
        class Failing:
            def respond(self,*args): raise RuntimeError('transient test error')
        result=self.run_event(self.reply(),model=Failing())
        self.assertEqual(result['state'],'model_error')
        self.assertEqual(self.run_event(self.service.resume(self.conversation['id']))['state'],'confirmed')

    def test_context_contains_full_email_watch_client_history_but_no_private_truth(self):
        raw='Please book.\n--\nAda\nOn Tuesday App wrote:\n> old history\nAUTHORIZE xyz\nDETAILS {bad}'
        event=self.reply(raw); seen=[]
        class Inspect(ScriptedModel):
            def respond(self,context,history,tools):
                seen.append(copy.deepcopy(context)); return super().respond(context,history,tools)
        self.run_event(event,model=Inspect())
        context=seen[0]
        self.assertEqual(context['latest_email']['body'],raw)
        self.assertEqual(context['latest_email']['sender'],'rwen6228@gmail.com')
        self.assertEqual(context['latest_email']['id'],event['payload']['message_id'])
        self.assertEqual(context['watch']['group_size'],2)
        self.assertEqual(context['watch']['preferences'],'Quiet site if available')
        self.assertEqual(len(context['messages']),2)
        import json
        serialized=json.dumps(context)
        for private in ('scenario','provider_bookings','expected','scripted_decision'):
            self.assertNotIn(private,serialized)
        self.assertNotIn('authorized',context)

    def test_tool_free_claim_is_saved_but_not_emailed(self):
        class Claim:
            def respond(self,*args): return {'calls':[],'text':'CONFIRMED invented XYZ123'}
        episode=self.run_event(self.reply(),model=Claim())
        self.assertEqual(episode['state'],'stopped')
        self.assertFalse(any('XYZ123' in m['body'] for m in self.store.list('messages')))
        self.assertEqual(self.store.list('attempts'),[])

    def test_contact_crash_keeps_atomic_message_history_and_trace(self):
        event=self.reply('Please clarify')
        class Crash(Agent):
            def _tool(self,*args,**kwargs):
                result=super()._tool(*args,**kwargs)
                if args[0]=='contact_user': raise KeyboardInterrupt()
                return result
        with self.assertRaises(KeyboardInterrupt): Crash(self.store,self.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        episode=self.run_event(event)
        self.assertEqual(episode['state'],'waiting_for_user')
        self.assertIn('ended_at',episode)
        self.assertTrue(any(h.get('type')=='tool' and h.get('name')=='contact_user' for h in episode['history']))
        self.assertEqual(len([m for m in self.store.list('messages') if m['status']=='queued']),1)
        finished=[row for row in self.store.logs() if row['kind']=='email_processing_completed']
        self.assertEqual(len(finished),1)
        self.assertEqual(finished[0]['details']['episode_id'],episode['id'])
        self.assertEqual(finished[0]['details']['state'],'waiting_for_user')

    def test_booking_watermark_rechecked_at_transaction_boundary(self):
        service=self.service; cid=self.conversation['id']
        class Boundary(Agent):
            def _book(self,conversation,context,episode,authorization):
                service.reply(cid,'Stop before submission')
                return super()._book(conversation,context,episode,authorization)
        event=self.reply()
        result=Boundary(self.store,self.provider,ScriptedModel(authorize=True)).run(cid,event['id'])
        self.assertEqual(result['state'],'superseded')
        self.assertEqual(self.store.list('attempts'),[])

    def test_model_evidence_rejects_stale_foreign_quote_and_version(self):
        # Mutations simulate malformed model tool outputs, not language grading.
        for mutation in ('stale','foreign','quote','version','ineligible'):
            with self.subTest(mutation=mutation):
                old=self.reply('Earlier message'); event=self.reply('Please reserve this current opening')
                store=self.store; cid=self.conversation['id']
                if mutation=='ineligible':
                    msg=store.get('messages',event['payload']['message_id']); msg['booking_eligible']=False; store.put('messages',msg)
                class InvalidEvidence(ScriptedModel):
                    def respond(self,context,history,tools):
                        response=super().respond(context,history,tools)
                        call=response['calls'][0]
                        if call['name']=='make_booking':
                            auth=call['arguments']['authorization']
                            if mutation=='stale': auth['message_id']=old['payload']['message_id']
                            elif mutation=='foreign':
                                message=store.get('messages',auth['message_id']); message['id']='foreign'; message['conversation_id']='someone-else'; store.put('messages',message); auth['message_id']='foreign'
                            elif mutation=='quote': auth['quote']='invented consent'
                            elif mutation=='version': auth['client_version']+=1
                        return response
                result=self.run_event(event,budget=2,model=InvalidEvidence(authorize=True))
                self.assertEqual(result['state'],'budget_exhausted')
                traces=[t for t in store.list('traces') if t['episode_id']==result['id']]
                self.assertEqual(traces[-1]['result']['reason_code'],'authorization_evidence_invalid')
                self.assertEqual(store.list('attempts'),[])

    def test_terminal_email_still_reaches_agent_with_history_and_booking_status(self):
        self.run_event(self.reply()); event=self.reply('Did it book? Please change our group to ten.')
        seen=[]
        class Followup:
            def respond(self,context,history,tools):
                seen.append(context)
                return {'calls':[{'id':'reply','name':'contact_user','arguments':{'message':'Your reservation is confirmed; I have not changed it.'}}]}
        result=self.run_event(event,model=Followup())
        self.assertEqual(result['state'],'confirmed')
        self.assertTrue(seen[0]['read_only'])
        self.assertEqual(seen[0]['booking_attempts'][0]['status'],'confirmed')
        self.assertIn('group to ten',seen[0]['latest_email']['body'])
        self.assertEqual(self.store.get('clients',self.watch['client_id'])['details']['group_size'],2)
        self.assertEqual(len(self.store.list('attempts')),1)

    def test_readonly_lookup_cannot_apply_new_client_edits(self):
        self.run_event(self.reply()); event=self.reply('Change group to ten')
        result=self.run_event(event,budget=1,model=ScriptedModel(client_updates={'group_size':10}))
        self.assertEqual(self.store.list('traces')[-1]['result']['reason_code'],'read_only_reply')
        self.assertEqual(self.store.get('clients',self.watch['client_id'])['details']['group_size'],2)
        self.assertEqual(len(self.store.list('attempts')),1)

    def test_common_provider_contract_needs_no_fake_admin_methods(self):
        backing=self.provider
        class ContractOnly:
            def search(self,watch): return backing.search(watch)
            def lookup_availability(self,offer_id,client): return backing.lookup_availability(offer_id,client)
            def make_booking(self,offer_id,client,idempotency_key): return backing.make_booking(offer_id,client,idempotency_key)
        event=self.reply()
        service=Service(self.store,ContractOnly(),mail_transport=SimulatedMailTransport())
        self.assertEqual(service.snapshot()['inventory'],[])
        self.assertEqual(Agent(self.store,ContractOnly(),ScriptedModel(authorize=True)).run(self.conversation['id'],event['id'])['state'],'confirmed')

    def test_terminal_followup_failures_never_deny_existing_reservation(self):
        self.run_event(self.reply())
        class ModelError:
            def respond(self,*args): raise RuntimeError('offline failure')
        class NoCalls:
            def respond(self,*args): return {'calls':[]}
        for known in ('confirmed','outcome_unknown'):
            for failure in ('model_error','model_unconfigured','stopped','budget_exhausted'):
                with self.subTest(known=known,failure=failure):
                    watch=self.store.get('watches',self.watch['id']); watch['state']=known; self.store.put('watches',watch)
                    conversation=self.store.get('conversations',self.conversation['id']); conversation['state']=known; self.store.put('conversations',conversation)
                    attempt=self.store.list('attempts')[0]; attempt['status']=known; self.store.put('attempts',attempt)
                    event=self.reply('Please tell me the current status')
                    model={'model_error':ModelError(),'model_unconfigured':None,'stopped':NoCalls(),'budget_exhausted':ScriptedModel()}[failure]
                    result=Agent(self.store,self.provider,model,tool_budget=1 if failure=='budget_exhausted' else 8).run(self.conversation['id'],event['id'])
                    self.assertEqual(result['state'],failure)
                    self.assertEqual(self.store.get('conversations',self.conversation['id'])['state'],known)
                    self.assertEqual(self.store.get('watches',self.watch['id'])['state'],known)
                    notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
                    self.assertNotIn('No reservation has been made',notice)
                    self.assertIn('already confirmed' if known=='confirmed' else 'may exist',notice)
                    self.assertEqual(len(self.store.list('attempts')),1)

    def test_uncertain_sibling_guard_and_model_failure_refer_to_different_offer(self):
        self.provider.remove(self.offer['id'])
        details=dict(location='Lake',start_date='2035-07-01',end_date='2035-07-03',max_group_size=6,vehicle_types=['car'],required_fields=['name'],expires_at=self.clock()+1000)
        lost=self.provider.expose(dict(details,scenario='response_lost'))
        other=self.provider.expose(details)
        self.service.poll()
        self.offer=lost
        self.conversation=next(c for c in self.store.list('conversations') if c['offer_id']==lost['id'])
        second=next(c for c in self.store.list('conversations') if c['offer_id']==other['id'])
        self.assertEqual(self.run_event(self.reply())['state'],'outcome_unknown')
        self.delivered()
        event=self.service.reply(second['id'],'Please reserve this other opening')
        result=Agent(self.store,self.provider,ScriptedModel(authorize=True)).run(second['id'],event['id'])
        self.assertEqual(result['state'],'closed_other_offer')
        self.assertEqual(result['related_booking']['offer_id'],lost['id'])
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('different reservation request',notice)
        self.assertIn('uncertain',notice)
        self.delivered()
        followup=self.service.reply(second['id'],'Can you explain this other opening?')
        result=Agent(self.store,self.provider,None).run(second['id'],followup['id'])
        self.assertEqual(result['state'],'model_unconfigured')
        self.assertEqual(result['related_booking']['offer_id'],lost['id'])
        self.assertEqual(self.store.get('conversations',second['id'])['related_booking']['offer_id'],lost['id'])
        self.assertEqual(self.store.get('conversations',second['id'])['state'],'closed_other_offer')
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('different reservation request',notice)
        self.assertIn('uncertain',notice)
        self.assertNotIn('No reservation has been made',notice)
        self.assertEqual(len(self.store.list('attempts')),1)
        self.assertEqual(len(self.provider.bookings()),1)

    def test_superseded_terminal_followup_preserves_known_outcome(self):
        self.run_event(self.reply()); event=self.reply('What is my reservation status?')
        service=self.service; cid=self.conversation['id']
        class NewerMessage(ScriptedModel):
            def respond(self,context,history,tools):
                service.reply(cid,'Please review my newer question first')
                return super().respond(context,history,tools)
        result=self.run_event(event,model=NewerMessage())
        self.assertEqual(result['state'],'superseded')
        self.assertEqual(self.store.get('conversations',cid)['state'],'confirmed')
        notice=next(m for m in self.store.list('messages') if m['status']=='queued')['body']
        self.assertIn('already confirmed',notice)
        self.assertNotIn('No booking has been made',notice)
        self.assertEqual(len(self.store.list('attempts')),1)
