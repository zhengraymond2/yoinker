"""Offline workflow checks: model fixtures choose actions, never email NLP evals."""
import tempfile
import unittest
from pathlib import Path

from reservation_lab.agent import Agent, TOOL_SCHEMAS
from reservation_lab.scripted import ScriptedModel
from reservation_lab.clients.mail import SimulatedMailTransport
from reservation_lab.service import Service
from reservation_lab.db.storage import Store


class AgentWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory(); self.addCleanup(self.directory.cleanup)
        self.store=Store(Path(self.directory.name)/'lab.sqlite',clock=lambda:2000000000)
        self.service=Service(self.store,mail_transport=SimulatedMailTransport())
        dates={'location':'Cove','start_date':'2035-07-01','end_date':'2035-07-03'}
        self.watch=self.service.create_watch(dict(dates,group_size=2,vehicle_type='car',vehicle_length=4,
            client={'name':'Ada','email':'ada@example.test','payment_reference':'test_ok'}))
        self.offer=self.service.provider.expose(dict(dates,required_fields=['name','email','payment_reference']))

    def event(self):
        self.service.poll(); self.conversation=self.store.list('conversations')[0]
        events=[e for e in self.store.events() if e['kind']=='agent_episode']
        self.assertEqual(len(events),1)
        return events[0]

    def test_opening_detection_queues_agent_work_not_an_application_email(self):
        event=self.event()
        self.assertEqual(self.store.list('messages'),[])
        self.assertEqual(self.conversation['state'],'queued')
        self.assertEqual(event['payload']['trigger'],'opening_detected')

    def test_no_model_and_exhaustion_do_not_generate_customer_fallbacks(self):
        event=self.event()
        result=Agent(self.store,self.service.provider,None).run(self.conversation['id'],event['id'])
        self.assertEqual(result['state'],'model_unconfigured')
        self.assertEqual(self.store.list('messages'),[])
        resume=self.service.resume(self.conversation['id'])
        class Invalid:
            def respond(self,*args): return {'calls':[{'id':'bad','name':'invalid','arguments':{}}]}
        result=Agent(self.store,self.service.provider,Invalid(),1).run(self.conversation['id'],resume['id'])
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('messages'),[])

    def test_model_can_finish_without_email(self):
        event=self.event()
        class Finish:
            def respond(self,context,history,tools):
                if 'finish' not in {t['name'] for t in tools}:return {'calls':[{'id':'guide','name':'open_prompt','arguments':{'name':'outcome'}}]}
                return {'calls':[{'id':'done','name':'finish','arguments':{'outcome':'waiting_for_user','reason':'Wait for user.'}}]}
        result=Agent(self.store,self.service.provider,Finish()).run(self.conversation['id'],event['id'])
        self.assertEqual(result['state'],'waiting_for_user')
        self.assertEqual(self.store.list('messages'),[])

    def test_model_receives_booking_result_then_authors_its_own_reply(self):
        event=self.event()
        Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        for message in self.store.list('messages'):self.service.deliver(message['id'])
        reply=self.service.reply(self.conversation['id'],'Reserve this please.')
        seen=[]
        class Model(ScriptedModel):
            def respond(model,context,history,tools):
                results=[e for e in history if e.get('type')=='tool']
                if results and results[-1]['name']=='make_booking':
                    seen.append(results[-1]['result'])
                    return {'calls':[{'id':'written','name':'contact_user','arguments':{'message':'Ada, your Cove stay is secured.','outcome':'confirmed'}}]}
                return super().respond(context,history,tools)
        result=Agent(self.store,self.service.provider,Model(authorize=True)).run(self.conversation['id'],reply['id'])
        self.assertEqual(result['state'],'confirmed')
        self.assertEqual(seen[0]['status'],'confirmed')
        queued=[m for m in self.store.list('messages') if m['status']=='queued']
        self.assertEqual([m['body'] for m in queued],['Ada, your Cove stay is secured.'])

    def test_navigation_is_allowlisted_and_counts_toward_the_budget(self):
        event=self.event()
        class BadPath:
            def respond(self,*args):return {'calls':[{'id':'path','name':'open_prompt','arguments':{'name':'../../.env'}}]}
        result=Agent(self.store,self.service.provider,BadPath(),2).run(self.conversation['id'],event['id'])
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(result['tool_calls'],2)
        self.assertEqual(self.store.list('messages'),[])
        self.assertTrue(all(t['result']['reason_code']=='invalid_arguments' for t in self.store.list('traces')))

    def test_model_failure_after_booking_sends_no_template_and_can_resume(self):
        event=self.event()
        Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        for message in self.store.list('messages'):self.service.deliver(message['id'])
        reply=self.service.reply(self.conversation['id'],'Please reserve it.')
        class FailAfterBooking(ScriptedModel):
            def respond(model,context,history,tools):
                if any(h.get('name')=='make_booking' for h in history):raise RuntimeError('unavailable')
                return super().respond(context,history,tools)
        result=Agent(self.store,self.service.provider,FailAfterBooking(authorize=True)).run(self.conversation['id'],reply['id'])
        self.assertEqual(result['state'],'model_error')
        self.assertEqual(self.store.get('watches',self.watch['id'])['state'],'confirmed')
        self.assertFalse(any(m['status']=='queued' for m in self.store.list('messages')))
        resumed=self.service.resume(self.conversation['id']);seen=[]
        class Observe(ScriptedModel):
            def respond(model,context,history,tools):
                seen.append(context);return super().respond(context,history,tools)
        done=Agent(self.store,self.service.provider,Observe()).run(self.conversation['id'],resumed['id'])
        self.assertEqual(done['state'],'confirmed')
        self.assertEqual(seen[0]['trigger'],'operator_resume')
        self.assertEqual(seen[0]['event']['payload']['previous_state'],'model_error')
        self.assertEqual(seen[0]['prior_episodes'][-1]['state'],'model_error')
        self.assertEqual(seen[0]['prior_episodes'][-1]['execution_error']['type'],'RuntimeError')
        self.assertEqual(len(self.service.provider.bookings()),1)

    def test_unsupported_model_confirmation_is_rejected_without_an_email(self):
        event=self.event()
        class Invented:
            def respond(self,context,history,tools):
                if 'contact_user' not in {t['name'] for t in tools}:return {'calls':[{'id':'guide','name':'open_prompt','arguments':{'name':'outcome'}}]}
                return {'calls':[{'id':'madeup','name':'contact_user','arguments':{'message':'Confirmed!','outcome':'confirmed'}}]}
        result=Agent(self.store,self.service.provider,Invented(),2).run(self.conversation['id'],event['id'])
        self.assertEqual(result['state'],'budget_exhausted')
        self.assertEqual(self.store.list('traces')[-1]['result']['reason_code'],'outcome_not_supported')
        self.assertEqual(self.store.list('messages'),[])

    def test_booking_schema_explains_exact_evidence_and_fresh_client_version(self):
        booking=next(tool for tool in TOOL_SCHEMAS if tool['name']=='make_booking')
        evidence=booking['parameters']['properties']['authorization']['properties']
        self.assertIn('latest_email.id',evidence['message_id'].get('description',''))
        self.assertIn('lookup_availability',evidence['client_version'].get('description',''))
        self.assertIn('exact',evidence['quote'].get('description',''))
        self.assertIn('latest_email.body',evidence['quote'].get('description',''))
        self.assertIn('conditions',evidence['quote'].get('description',''))

    def test_unexpected_read_failure_is_sanitized_and_returned_to_the_model(self):
        event=self.event()
        Agent(self.store,self.service.provider,ScriptedModel()).run(self.conversation['id'],event['id'])
        for message in self.store.list('messages'):self.service.deliver(message['id'])
        reply=self.service.reply(self.conversation['id'],'Can you check the opening?')
        def unavailable(*args):raise RuntimeError('sensitive-marker')
        self.service.provider.lookup_availability=unavailable
        seen=[]
        class RespondToFailure:
            def respond(self,context,history,tools):
                results=[h for h in history if h.get('type')=='tool' and h.get('name')!='open_prompt']
                exposed={t['name'] for t in tools}
                if not results:
                    if 'lookup_availability' not in exposed:return {'calls':[{'id':'readguide','name':'open_prompt','arguments':{'name':'reservation'}}]}
                    return {'calls':[{'id':'read','name':'lookup_availability','arguments':{'offer_id':context['offer']['id'],'client':context['client']}}]}
                if 'contact_user' not in exposed:return {'calls':[{'id':'outcomeguide','name':'open_prompt','arguments':{'name':'outcome'}}]}
                seen.append(results[-1]['result'])
                return {'calls':[{'id':'respond','name':'contact_user','arguments':{'message':'I could not check Cove just now. Please try again later.','outcome':'failed'}}]}
        result=Agent(self.store,self.service.provider,RespondToFailure()).run(self.conversation['id'],reply['id'])
        self.assertEqual(result['state'],'failed')
        self.assertEqual(seen,[{'status':'failed','reason_code':'tool_error','error_type':'RuntimeError'}])
        self.assertNotIn('sensitive-marker',str(self.store.list('episodes'))+str(self.store.list('traces')))
        queued=[m for m in self.store.list('messages') if m['status']=='queued']
        self.assertEqual([m['body'] for m in queued],['I could not check Cove just now. Please try again later.'])
        self.assertEqual(self.service.provider.bookings(),[])


if __name__=='__main__':unittest.main()
