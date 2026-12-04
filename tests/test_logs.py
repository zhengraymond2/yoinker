from workflow_support import poll_and_notify, create_watch_and_prepare, reply_traces, prepare_initial_events
from reservation_lab.clients.mail import SimulatedMailTransport
"""Durable daemon activity tests. Scripted runs test software, not LLM quality."""
from contextlib import closing
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from reservation_lab.agent import Agent
from reservation_lab.scripted import ScriptedModel
from reservation_lab.provider import FakeReservationClient
from reservation_lab.service import Service
from reservation_lab.db.storage import Store


class LogTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / 'lab.sqlite'
        self.now = 2000000000.0
        self.store = Store(self.path, clock=lambda: self.now)

    def test_logs_migrate_existing_store_and_persist_ordered_bounded_history(self):
        # The database existed before logging was added and still contains state.
        self.store.put('watches', {'id':'preserved'})
        with closing(sqlite3.connect(self.path)) as connection:
            connection.execute('DROP TABLE IF EXISTS daemon_logs')
        reopened = Store(self.path, clock=lambda: self.now)
        first = reopened.log('watch_created', 'Watch created', {'watch_id':'preserved'}, key='watch:preserved')
        self.now += 1
        reopened.log('opening_created', 'Opening created', {'offer_id':'one'})
        reopened.log('opening_detected', 'Opening detected by poller')
        self.assertEqual(first['created_at'], self.now - 1)
        self.assertEqual([x['kind'] for x in Store(self.path).logs(limit=2)], ['opening_created','opening_detected'])
        self.assertEqual(reopened.get('watches','preserved'), {'id':'preserved'})
        self.assertEqual(len(reopened.logs()), 3)

    def test_log_deduplication_and_rollback_are_atomic(self):
        first = self.store.log('email_sent', 'Email sent', {'message_id':'one'}, key='sent:one')
        self.assertEqual(first, self.store.log('email_sent', 'Email sent', key='sent:one'))
        with self.assertRaises(RuntimeError):
            with self.store.transaction() as connection:
                self.store.put('watches', {'id':'rolled-back'}, connection)
                self.store.log('watch_created','Watch created',conn=connection)
                raise RuntimeError('simulated failure')
        self.assertEqual(len(self.store.logs()), 1)
        self.assertIsNone(self.store.get('watches','rolled-back'))
        self.store.put('mail_receipts', {'id':'receipt-one','message_id':'mail-one'})
        self.store.put('mail_cursors', {'id':'mailbox-one','uid':1})
        self.store.put('app_meta', {'id':'mail-worker','mode':'unconfigured'})
        self.store.reset()
        self.assertEqual(self.store.logs(), [])
        self.assertEqual(self.store.list('mail_receipts'), [])
        self.assertEqual(self.store.list('mail_cursors'), [])
        self.assertEqual(self.store.list('app_meta'), [])

    def test_log_validation_and_secret_redaction(self):
        for kind, message in [('', 'Message'), ('bad kind', 'Message'), ('kind',''), ('kind','x'*1001), ('kind','\ud800')]:
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                self.store.log(kind, message)
        for limit in [True, 0, 1001, 'all']:
            with self.subTest(limit=limit), self.assertRaises(ValueError): self.store.logs(limit)
        details = {'smtp_password':'never-show', 'nested':{'access_token':'private-token'},
                   'payment_reference':'test_secret_payment', 'body':'raw mailbox contents',
                   'offer_id':'safe-id', 'reason_code':'synthetic_payment_declined'}
        entry = self.store.log('booking_failed','Booking failed', details)
        text = json.dumps(entry)
        for private in ['never-show','private-token','test_secret_payment','raw mailbox contents']:
            self.assertNotIn(private, text)
        self.assertEqual(entry['details']['offer_id'], 'safe-id')
        self.assertEqual(entry['details']['reason_code'], 'synthetic_payment_declined')
        self.assertEqual(details['smtp_password'], 'never-show')

    def test_provider_opening_logs_are_atomic_and_deduplicated(self):
        provider = FakeReservationClient(self.store)
        offer = provider.expose({'location':'Lake','start_date':'2035-07-01','end_date':'2035-07-03'})
        provider.remove(offer['id'])
        provider.remove(offer['id'])
        events = self.store.logs()
        self.assertEqual([e['kind'] for e in events], ['opening_created','opening_removed'])
        self.assertTrue(all(e['details']['offer_id']==offer['id'] for e in events))
        self.assertFalse(provider.inventory()[0]['active'])

    def test_disappearing_opening_records_one_removal_with_reason(self):
        provider = FakeReservationClient(self.store)
        offer = provider.expose({'location':'Lake','start_date':'2035-07-01',
            'end_date':'2035-07-03','scenario':'disappears'})
        self.assertTrue(provider.lookup_availability(offer['id'], {})['available'])
        self.assertFalse(provider.lookup_availability(offer['id'], {})['available'])
        provider.remove(offer['id'])
        removals = [entry for entry in self.store.logs() if entry['kind']=='opening_removed']
        self.assertEqual(len(removals), 1)
        self.assertEqual(removals[0]['details'], {'offer_id':offer['id'],'reason_code':'scenario_disappeared'})
        self.assertFalse(provider.inventory()[0]['active'])

    def booking_environment(self, scenario):
        provider = FakeReservationClient(self.store)
        service = Service(self.store, provider, mail_transport=SimulatedMailTransport())
        dates = dict(location='Lake', start_date='2035-07-01', end_date='2035-07-03')
        offer = provider.expose(dict(dates, max_group_size=4, vehicle_types=['car'],
            required_fields=['name','email','payment_reference'], scenario=scenario,
            expires_at=self.now+3600))
        create_watch_and_prepare(service,dict(dates, group_size=2,vehicle_type='car',vehicle_length=4,
            client={'name':'Ada','email':'ada@example.test','payment_reference':'test_private_reference'}))
        poll_and_notify(service)
        conversation = self.store.list('conversations')[0]
        for message in self.store.list('messages'): service.deliver(message['id'])
        event = service.reply(conversation['id'],'Please book')
        return provider, conversation, event

    def test_agent_booking_lifecycle_logs_persist_and_replay_does_not_duplicate(self):
        provider, conversation, event = self.booking_environment('success')
        episode = Agent(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(episode['state'],'confirmed')
        events = [e for e in self.store.logs() if e['kind'].startswith('booking_')]
        self.assertEqual([e['kind'] for e in events], ['booking_attempted','booking_confirmed'])
        attempt = self.store.list('attempts')[0]
        self.assertTrue(all(e['details']['attempt_id']==attempt['id'] for e in events))
        self.assertEqual(events[-1]['details']['booking_id'], provider.bookings()[0]['id'])
        self.assertNotIn('test_private_reference', json.dumps(self.store.logs()))
        Agent(Store(self.path),provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(len([e for e in self.store.logs() if e['kind'].startswith('booking_')]), 2)

    def test_email_processing_logs_link_contents_and_deduplicate_after_restart(self):
        provider, conversation, event = self.booking_environment('success')
        inbound = self.store.get('messages', event['payload']['message_id'])
        queued = next(e for e in Service(self.store,provider).snapshot()['daemon_logs'] if e['kind']=='email_queued')
        self.assertIn('waiting to be sent', queued['message'])
        self.assertEqual(queued['email']['status'], 'Queued to send')
        self.assertEqual(queued['email']['direction'], 'outbound')
        self.assertIn('Lake', queued['email']['body'])
        model = ScriptedModel(authorize=True)
        first = Agent(self.store,provider,model).run(conversation['id'],event['id'])
        Agent(Store(self.path),provider,model).run(conversation['id'],event['id'])
        rows = [e for e in Service(self.store,provider).snapshot()['daemon_logs'] if e['kind'].startswith('email_processing_')]
        self.assertEqual([e['kind'] for e in rows], ['email_processing_started','email_processing_completed'])
        for row in rows:
            self.assertEqual(row['details']['message_id'], inbound['id'])
            self.assertEqual(row['details']['episode_id'], first['id'])
            self.assertEqual(row['email']['body'], 'Please book')
            self.assertEqual(row['email']['from'], 'ada@example.test')
            self.assertEqual(row['email']['direction'], 'inbound')
        self.assertEqual(rows[-1]['details']['state'], 'confirmed')

    def test_waiting_and_model_failure_also_finish_processing_log_atomically(self):
        for model, wanted in [(ScriptedModel(), 'waiting_for_user'), (None, 'model_unconfigured')]:
            with self.subTest(state=wanted):
                self.store.reset()
                provider, conversation, event = self.booking_environment('success')
                episode = Agent(self.store,provider,model).run(conversation['id'],event['id'])
                rows = [e for e in self.store.logs() if e['kind']=='email_processing_completed']
                self.assertEqual(len(rows),1)
                self.assertEqual(rows[0]['details']['state'],wanted)
                self.assertEqual(self.store.get('episodes',episode['id'])['state'],wanted)

    def test_older_reply_event_does_not_process_newer_email_or_mislabel_contents(self):
        provider, conversation, first = self.booking_environment('success')
        service=Service(self.store,provider)
        second=service.reply(conversation['id'],'Please wait for my next reply')
        seen=[]
        class Inspect(ScriptedModel):
            def respond(self,context,history,tools):
                seen.append(context['latest_email']['id'])
                return super().respond(context,history,tools)
        old=Agent(self.store,provider,Inspect()).run(conversation['id'],first['id'])
        self.assertEqual(old['state'],'superseded')
        self.assertEqual(seen,[])
        self.assertEqual(self.store.get('conversations',conversation['id'])['state'],'queued')
        Agent(self.store,provider,Inspect()).run(conversation['id'],second['id'])
        self.assertEqual(set(seen),{second['payload']['message_id']})
        rows=[e for e in service.snapshot()['daemon_logs'] if e['kind']=='email_processing_completed']
        self.assertEqual([e['email']['body'] for e in rows],['Please book','Please wait for my next reply'])

    def test_new_reply_between_tool_turns_supersedes_the_bound_email(self):
        provider, conversation, first = self.booking_environment('success')
        service=Service(self.store,provider); seen=[]
        class ReplyAfterLookup(FakeReservationClient):
            def lookup_availability(inner,*args):
                result=super().lookup_availability(*args)
                service.reply(conversation['id'],'Stop before booking')
                return result
        class Inspect(ScriptedModel):
            def respond(self,context,history,tools):
                seen.append(context['latest_email']['id'])
                return super().respond(context,history,tools)
        episode=Agent(self.store,ReplyAfterLookup(self.store),Inspect(authorize=True)).run(conversation['id'],first['id'])
        self.assertEqual(episode['state'],'superseded')
        self.assertTrue(seen)
        self.assertEqual(set(seen),{first['payload']['message_id']})
        self.assertEqual(self.store.list('attempts'),[])
        row=next(e for e in service.snapshot()['daemon_logs'] if e['kind']=='email_processing_completed')
        self.assertEqual(row['email']['body'],'Please book')

    def test_agent_failed_and_uncertain_booking_logs_do_not_claim_success(self):
        for scenario, state, kind in [('payment_failed','payment_failed','booking_failed'),
                                      ('technical_error','failed','booking_failed'),
                                      ('response_lost','outcome_unknown','booking_outcome_unknown')]:
            with self.subTest(scenario=scenario):
                self.store.reset()
                provider, conversation, event = self.booking_environment(scenario)
                episode = Agent(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
                self.assertEqual(episode['state'], state)
                events = [e for e in self.store.logs() if e['kind'].startswith('booking_')]
                self.assertEqual([e['kind'] for e in events], ['booking_attempted',kind])
                self.assertIn('reason_code', events[-1]['details'])
                self.assertNotIn('booking_confirmed', [e['kind'] for e in events])

    def test_recovered_submitted_attempt_logs_unknown_once(self):
        provider, conversation, event = self.booking_environment('success')
        self.store.put('attempts', {'id':'interrupted','watch_id':conversation['watch_id'],
            'conversation_id':conversation['id'],'offer_id':conversation['offer_id'],
            'client_version':1,'status':'submitted'})
        Agent(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        Agent(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        events = [e for e in self.store.logs() if e['kind']=='booking_outcome_unknown']
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]['details']['reason_code'],'interrupted_submission')
        self.assertEqual(provider.bookings(), [])

    def delete_fixture_watch(self, conversation):
        watch = self.store.get('watches',conversation['watch_id'])
        watch['state'] = 'deleted'
        self.store.put('watches', watch)

    def test_deleted_watch_event_stops_without_model_or_outgoing_mail(self):
        provider, conversation, event = self.booking_environment('success')
        self.delete_fixture_watch(conversation)
        before_messages = self.store.list('messages')
        calls = []
        class Model:
            def respond(self, *args):
                calls.append(args)
                return {'calls':[]}
        episode = Agent(self.store,provider,Model()).run(conversation['id'],event['id'])
        self.assertEqual(episode['state'],'watch_deleted')
        self.assertEqual(calls, [])
        self.assertEqual(episode['tool_calls'], 0)
        self.assertEqual(self.store.list('messages'),before_messages)
        self.assertEqual(self.store.list('attempts'),[])
        self.assertEqual(reply_traces(self.store),[])
        self.assertEqual(provider.bookings(),[])

    def test_deleted_watch_restart_recovers_submitted_attempt_without_resuming(self):
        for already_stopped in [False, True]:
            with self.subTest(already_stopped=already_stopped):
                self.store.reset()
                provider, conversation, event = self.booking_environment('success')
                self.store.put('attempts', {'id':'interrupted','watch_id':conversation['watch_id'],
                    'conversation_id':conversation['id'],'offer_id':conversation['offer_id'],
                    'client_version':1,'status':'submitted'})
                self.delete_fixture_watch(conversation)
                if already_stopped:
                    self.store.put('episodes', {'id':'stopped-before-recovery','event_id':event['id'],
                        'conversation_id':conversation['id'],'state':'watch_deleted','tool_calls':0})
                before_messages = self.store.list('messages')
                calls = []
                class Model:
                    def respond(self, *args):
                        calls.append(args)
                        return {'calls':[]}
                reopened = Store(self.path,clock=lambda:self.now)
                with patch.object(provider,'make_booking',wraps=provider.make_booking) as booking:
                    first = Agent(reopened,provider,Model()).run(conversation['id'],event['id'])
                    second = Agent(reopened,provider,Model()).run(conversation['id'],event['id'])
                self.assertEqual(first['state'],'watch_deleted')
                self.assertEqual(second['state'],'watch_deleted')
                self.assertEqual(calls, [])
                booking.assert_not_called()
                attempt = reopened.get('attempts','interrupted')
                self.assertEqual(attempt['status'],'outcome_unknown')
                self.assertEqual(attempt['reason_code'],'interrupted_submission')
                self.assertEqual(reopened.get('watches',conversation['watch_id'])['state'],'deleted')
                self.assertEqual(reopened.list('messages'),before_messages)
                logs = [entry for entry in reopened.logs() if entry['kind']=='booking_outcome_unknown']
                self.assertEqual(len(logs), 1)
                self.assertEqual(logs[0]['details']['attempt_id'],'interrupted')

    def test_deleted_watch_during_model_decision_blocks_all_tools(self):
        for tool in ['lookup_availability','contact_user','make_booking']:
            with self.subTest(tool=tool):
                self.store.reset()
                provider, conversation, event = self.booking_environment('success')
                before_messages = self.store.list('messages')
                before_client = self.store.get('clients',conversation['client_id'])
                outer = self
                class Model:
                    def respond(self, context, history, tools):
                        outer.delete_fixture_watch(conversation)
                        arguments = ({'offer_id':context['offer']['id'], 'client':dict(context['client'],group_size=10)}
                                     if tool=='lookup_availability' else {'message':'Do not send this after deletion'}
                                     if tool=='contact_user' else {'offer_id':context['offer']['id']})
                        return {'calls':[{'id':'stale-call','name':tool,'arguments':arguments}]}
                with patch.object(provider,'lookup_availability',wraps=provider.lookup_availability) as lookup, patch.object(provider,'make_booking',wraps=provider.make_booking) as booking:
                    episode = Agent(self.store,provider,Model()).run(conversation['id'],event['id'])
                self.assertEqual(episode['state'],'watch_deleted')
                lookup.assert_not_called()
                booking.assert_not_called()
                self.assertEqual(self.store.list('messages'),before_messages)
                self.assertEqual(self.store.get('clients',conversation['client_id']),before_client)
                self.assertEqual(self.store.list('attempts'),[])
                self.assertEqual(self.store.get('watches',conversation['watch_id'])['state'],'deleted')

    def test_deletion_is_rechecked_inside_booking_boundary(self):
        provider, conversation, event = self.booking_environment('success')
        before_messages = self.store.list('messages')
        outer = self
        class DeleteBeforeBook(Agent):
            def _book(self, conversation, context, episode, authorization):
                outer.delete_fixture_watch(conversation)
                return super()._book(conversation,context,episode,authorization)
        episode = DeleteBeforeBook(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
        self.assertEqual(episode['state'],'watch_deleted')
        self.assertEqual(self.store.list('messages'),before_messages)
        self.assertEqual(self.store.list('attempts'),[])
        self.assertEqual(provider.bookings(),[])

    def test_deletion_during_model_failure_does_not_queue_an_error_email(self):
        provider, conversation, event = self.booking_environment('success')
        before_messages = self.store.list('messages')
        outer = self
        class FailingModel:
            def respond(self, *args):
                outer.delete_fixture_watch(conversation)
                raise RuntimeError('model unavailable')
        episode = Agent(self.store,provider,FailingModel()).run(conversation['id'],event['id'])
        self.assertEqual(episode['state'],'watch_deleted')
        self.assertEqual(self.store.list('messages'),before_messages)
        self.assertEqual(self.store.get('watches',conversation['watch_id'])['state'],'deleted')

    def test_deletion_during_provider_call_preserves_history_without_resurrecting_watch(self):
        for scenario, status in [('success','confirmed'),('payment_failed','payment_failed')]:
            with self.subTest(scenario=scenario):
                self.store.reset()
                provider, conversation, event = self.booking_environment(scenario)
                before_messages = self.store.list('messages')
                original_booking = provider.make_booking
                def deleting_booking(*args):
                    self.delete_fixture_watch(conversation)
                    return original_booking(*args)
                with patch.object(provider,'make_booking',side_effect=deleting_booking):
                    episode = Agent(self.store,provider,ScriptedModel(authorize=True)).run(conversation['id'],event['id'])
                self.assertEqual(episode['state'],'watch_deleted')
                self.assertEqual(self.store.get('watches',conversation['watch_id'])['state'],'deleted')
                self.assertEqual(self.store.list('attempts')[0]['status'],status)
                self.assertEqual(len(provider.bookings()),1 if status=='confirmed' else 0)
                self.assertEqual(self.store.list('messages'),before_messages)


if __name__ == '__main__':
    unittest.main()
